"""Shared state for self-hosted publishing through Postiz.

A sibling of server/uploadpost_service.py, kept separate for the same reason
that one is kept separate from the YouTube service: the two providers share no
configuration, and a change to one must not be able to break the other.

What is different from the paid provider this replaces:

* The endpoint is **configuration, not a constant**. A self-hosted instance
  lives wherever its owner put it, so `base_url` is a setting, defaults to the
  compose file's own port, and is validated before anything is saved.
* The account per platform is **chosen, not guessed**. One instance can hold
  two YouTube channels or a personal and a company LinkedIn page, so the map
  of platform -> integration id is stored with the rest of the settings.
* Nothing is metered. There are no credits, no monthly allowance and no plan,
  which is the entire point of running the backend yourself.

The API key goes through core/secrets.py, not into the settings blob.
"""

import json
import re
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import secrets

SETTINGS_KEY = "postiz"
KEY_SECRET = "postiz_key"

# Where the bundled docker-compose stack publishes itself. Choosing a port the
# rest of the world does not use keeps this from colliding with anything a
# creator already runs; Postiz's own compose file maps 4007 by default.
DEFAULT_BASE_URL = "http://localhost:4007"

DEFAULTS = {
    "enabled": False,
    "base_url": DEFAULT_BASE_URL,
    # platform -> integration id, from the account picker. Empty means "use the
    # first enabled channel for that platform", which is what a single-account
    # instance needs and nobody must configure.
    "accounts": {},
    "platforms": [],
    "common_description": "",
    "max_upload_mb": 512,
    # Shown in the settings panel, so "which instance was I using" survives a
    # restart even if the host is down.
    "last_seen_at": "",
    "last_seen_name": "",
}


def load_settings(db) -> dict:
    try:
        stored = json.loads(db.get_flag(SETTINGS_KEY, "") or "{}")
    except (ValueError, TypeError):
        stored = {}
    merged = {**DEFAULTS, **(stored if isinstance(stored, dict) else {})}
    if not isinstance(merged.get("accounts"), dict):
        merged["accounts"] = {}
    return merged


def save_settings(db, patch: dict) -> dict:
    merged = {**load_settings(db), **{k: v for k, v in patch.items() if k in DEFAULTS}}
    db.set_flag(SETTINGS_KEY, json.dumps(merged))
    return merged


def is_enabled(db) -> bool:
    return bool(load_settings(db).get("enabled"))


# ---- the API key -----------------------------------------------------------


def save_key(data_dir: Path, api_key: str) -> None:
    secrets.save(Path(data_dir), KEY_SECRET, {"api_key": (api_key or "").strip()})


def load_key(data_dir: Path) -> str:
    got = secrets.load(Path(data_dir), KEY_SECRET) or {}
    return str(got.get("api_key") or "")


def has_key(data_dir: Path) -> bool:
    return bool(load_key(data_dir))


def wipe_key(data_dir: Path) -> bool:
    return secrets.wipe(Path(data_dir), KEY_SECRET)


def key_tail(data_dir: Path) -> str:
    key = load_key(data_dir)
    return key[-4:] if len(key) > 8 else ""


def make_client(data_dir: Path, base_url: str = ""):
    from publish.postiz import PostizClient

    url = base_url or DEFAULT_BASE_URL
    return PostizClient(url, load_key(Path(data_dir)))


def client_from_settings(db, data_dir: Path):
    return make_client(data_dir, load_settings(db).get("base_url") or DEFAULT_BASE_URL)


def max_upload_bytes(db) -> int:
    try:
        mb = int(load_settings(db).get("max_upload_mb") or 512)
    except (TypeError, ValueError):
        mb = 512
    return max(16, min(4096, mb)) * 1024 * 1024


def resolve_accounts(db, client) -> dict:
    """The integration used per platform, honouring the creator's choice.

    A saved id is only used while it still exists and is still enabled: Postiz
    deletes an integration when its channel is disconnected, and a stale id
    would otherwise fail every publish with "unknown integration" instead of
    falling back to the channel that is actually there.
    """
    saved = load_settings(db).get("accounts") or {}
    live = {}
    for row in client.integrations():
        if row["platform"] and not row["disabled"]:
            live.setdefault(row["platform"], []).append(row)

    chosen: dict[str, dict] = {}
    for platform, rows in live.items():
        wanted = str(saved.get(platform) or "")
        match = next((r for r in rows if r["id"] == wanted), None) if wanted else None
        chosen[platform] = match or rows[0]
    return chosen


def make_publisher(db, data_dir: Path):
    from publish.postiz import PostizPublisher

    client = client_from_settings(db, data_dir)
    return PostizPublisher(client, resolve_accounts(db, client))


# ---- status ----------------------------------------------------------------


def health(db, data_dir: Path, *, probe: bool = False) -> dict:
    """Is the instance there, and does it accept us.

    `probe` actually calls Postiz. Without it this answers from what is known
    locally, which is what a 5-second poll of the settings page should do: the
    status line must not hammer a laptop's Docker container.
    """
    settings = load_settings(db)
    out = {
        "reachable": False,
        "authorised": False,
        "base_url": settings.get("base_url") or DEFAULT_BASE_URL,
        "accounts": 0,
        "platforms": [],
        "last_seen_at": settings.get("last_seen_at") or "",
        "last_seen_name": settings.get("last_seen_name") or "",
        "error": "",
    }
    if not probe:
        return out
    if not has_key(data_dir):
        out["error"] = "No API key yet."
        return out
    client = client_from_settings(db, data_dir)
    try:
        connected = client.is_connected()
        out["reachable"] = True
        out["authorised"] = bool(connected)
        if not connected:
            out["error"] = "Postiz answered, but it did not accept that API key."
            return out
        rows = client.integrations()
        out["accounts"] = len(rows)
        out["platforms"] = sorted({r["platform"] for r in rows if r["platform"] and not r["disabled"]})
        out["last_seen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out["last_seen_name"] = instance_name(client.root)
        save_settings(
            db, {"last_seen_at": out["last_seen_at"], "last_seen_name": out["last_seen_name"]}
        )
    except Exception as e:
        out["error"] = getattr(e, "message", "") or str(e)[:300]
    return out


def instance_name(root: str) -> str:
    """A short label for the instance, so the UI can name it in one line."""
    parsed = urllib.parse.urlsplit(root)
    host = parsed.netloc or root
    return host[:60]


def status_payload(db, data_dir: Path) -> dict:
    """What the renderer is allowed to know. No key, ever."""
    settings = load_settings(db)
    return {
        "enabled": bool(settings.get("enabled")),
        "has_key": has_key(data_dir),
        "key_tail": key_tail(data_dir),
        "base_url": settings.get("base_url") or DEFAULT_BASE_URL,
        "instance": instance_name(settings.get("base_url") or DEFAULT_BASE_URL),
        "accounts": settings.get("accounts") or {},
        "platforms": settings.get("platforms") or [],
        "common_description": settings.get("common_description") or "",
        "max_upload_mb": int(settings.get("max_upload_mb") or 512),
        "last_seen_at": settings.get("last_seen_at") or "",
        "last_seen_name": settings.get("last_seen_name") or "",
        "storage": secrets.backend_name(),
    }


def resolve_project(db, client) -> str:
    """Nothing to resolve: the self-hosted backends have no project concept.

    The paid provider this replaced hung every account off a "project" it made
    on first use, so the publish path had to ask for one. Postiz and OpenPost
    key everything by workspace or by the account itself, so there is no id to
    remember and nothing to create. The function stays because the code that
    calls it is provider-agnostic, and a caller should not have to know which
    backend is active.
    """
    return ""


# ---- clip text -------------------------------------------------------------


def tags_of(clip) -> list[str]:
    """A clip's hashtags, stored as a JSON list in one column."""
    raw = clip["hashtags"] if "hashtags" in clip.keys() else ""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    # One tag per word. Clips made before analysis/metadata.py split them can
    # carry "#creatorname#drama#apology" as a single entry, which would go
    # into a caption as one unreadable hashtag.
    out: list[str] = []
    for entry in parsed:
        for part in re.split(r"[#\s]+", str(entry)):
            if part.strip() and part not in out:
                out.append(part.strip())
    return out


def record_outcomes(db, clip_id: int, clip, result, *, scheduled_for: str = "",
                    caption="", visibility="", provider: str = "postiz") -> None:
    """Write one row per platform for a finished fan-out.

    `scheduled_for` is when the post is actually due, kept so a run spread over
    days is visible in Clips Kitty instead of only in Postiz's calendar.
    `caption` is the text that actually went out and `visibility` the one that
    was asked for, either as one value or {platform: value}. They are kept
    because a post's own text is the only way to check afterwards that a
    hashtag, a mention or a credit made it — upstream added the two columns and
    the watcher passes them, so the service has to store them.
    """
    from server import posts

    for outcome in result.outcomes:
        fields = {
            "provider": provider,
            "video_id": (clip["video_id"] if clip is not None else "") or "",
            "start_s": (clip["start_s"] if clip is not None else 0) or 0,
            "end_s": (clip["end_s"] if clip is not None else 0) or 0,
            "state": outcome.state,
            "post_id": outcome.post_id,
            "post_url": outcome.post_url,
            "error": outcome.error,
        }
        # Only written when there is one: a status refresh learns states, it
        # does not start a fan-out, and an empty string here would erase the
        # request id the rows were grouped under.
        if result.request_id:
            fields["request_id"] = result.request_id
        if scheduled_for:
            fields["scheduled_for"] = scheduled_for
        sent_caption = posts.for_platform(caption, outcome.platform)
        if sent_caption:
            fields["caption"] = sent_caption
        sent_visibility = posts.for_platform(visibility, outcome.platform)
        if sent_visibility:
            fields["visibility"] = sent_visibility
        db.record_clip_publish(clip_id, outcome.platform, fields)


def record_refresh(db, clip_id: int, result, *, known=None) -> int:
    """Write what a status check learned: state, ids, link and error only.

    A refresh must never write the post's identity, caption or time: the row's
    clip_id may by now be a re-rendered clip with a different window, while
    those fields describe the post that actually went out.

    With `known`, the request's rows as stored, an outcome that only repeats
    its row is not written, nor one for a platform sent again since under a
    newer request (server/posts.py news). Returns how many were written.
    """
    from server import posts

    outcomes = result.outcomes if known is None else posts.news(known, result)
    for outcome in outcomes:
        fields = {
            "state": outcome.state,
            "post_id": outcome.post_id,
            "post_url": outcome.post_url,
            "error": outcome.error,
        }
        if result.request_id:
            fields["request_id"] = result.request_id
        db.record_clip_publish(clip_id, outcome.platform, fields)
    return len(outcomes)


# ---- scheduling ------------------------------------------------------------


def committed_times(db) -> list[str]:
    """Every slot already spoken for, so a new batch queues behind them.

    A daily budget is per day, not per batch. Without this, publishing a second
    video while the first is still going out puts two runs on the same days and
    the platform rejects the overflow.
    """
    rows = db.conn.execute(
        "SELECT state, scheduled_for, updated_at FROM clip_publishes "
        "WHERE state IN ('queued', 'processing', 'published', 'sending')"
    ).fetchall()
    today = datetime.now(timezone.utc).date().isoformat()
    out: list[str] = []
    for r in rows:
        when = r["scheduled_for"] or ""
        if r["state"] == "published":
            stamp = when or (r["updated_at"] or "")
            if not stamp.startswith(today):
                continue
            when = stamp
        if when:
            out.append(when)
    return out


# The start of the description analysis/metadata.py wrote when the model could
# not, until it stopped. Existing clips still carry it.
FALLBACK_PREFIX = "Clip from: "

# The daily budget used when a request asks to publish but says nothing about
# spacing. Five a day is the shape that keeps every platform happy: YouTube
# allows a handful of uploads a day per API project, and a burst of 37 clips
# sent at once lost 32 of them.
DEFAULT_PER_DAY = 5


def first_slot_at(day_start: str, *, now: datetime | None = None) -> datetime:
    """The next moment, local time, that is `day_start` ("HH:MM")."""
    from datetime import timedelta

    from publish.schedule import MIN_LEAD_SECONDS

    hours, minutes = (int(part) for part in day_start.split(":", 1))
    earliest = (now or datetime.now().astimezone()) + timedelta(seconds=MIN_LEAD_SECONDS + 60)
    first = earliest.replace(hour=hours, minute=minutes, second=0, microsecond=0)
    if first < earliest:
        first += timedelta(days=1)
    return first.astimezone(timezone.utc)


def schedule_times(db, count: int, *, per_day: int, gap_hours: float = 1,
                   start_at: str = "", day_start: str = "") -> list[str]:
    """When each of `count` posts goes out on a daily budget.

    One copy for the publish and for the plan shown before it, so the plan a
    person agrees to is the schedule that is sent. `day_start` ("HH:MM", local)
    puts each day's first post at that time; empty starts as soon as allowed.
    """
    from datetime import timedelta

    from publish.schedule import MIN_LEAD_SECONDS, daily_after, to_rfc3339

    if not count or not per_day:
        return []
    first = datetime.now(timezone.utc) + timedelta(seconds=MIN_LEAD_SECONDS + 60)
    if day_start and not start_at:
        first = first_slot_at(day_start)
    if start_at:
        try:
            first = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        except ValueError:
            start_at = ""
    return daily_after(
        [] if start_at else committed_times(db),
        int(count),
        int(per_day),
        float(gap_hours or 1),
        to_rfc3339(first),
    )


# States in which a clip counts as sent, or on its way, to a platform.
ALIVE = ("queued", "processing", "published", "sending")

# How long a post may sit at "sending" before it is treated as interrupted.
# Allow for local compression as well as the upload and post requests before
# treating a slow send as interrupted.
STALE_SENDING_SECONDS = 45 * 60


def already_sent(db, clip, platforms: list[str]) -> set[str]:
    """The platforms this clip already went to, or is on its way to.

    Matched on the clip's lasting identity as well as its id, because a
    re-render gives the same clip a new id. A failure or a skip holds nothing:
    those are exactly what a retry is for.

    Deliberately not filtered by provider: a clip published through the paid
    provider before this rewrite must not be published a second time just
    because the provider changed.
    """
    marks = ",".join("?" * len(ALIVE))
    rows = db.conn.execute(
        f"SELECT platform FROM clip_publishes WHERE state IN ({marks}) AND "
        "(clip_id = ? OR (video_id != '' AND video_id = ? AND start_s = ? AND end_s = ?))",
        (*ALIVE, clip["id"], clip["video_id"] or "", clip["start_s"], clip["end_s"]),
    ).fetchall()
    return {r["platform"] for r in rows} & set(platforms)


def caption_for(clip, *, standing: str = "", footer: str = "", hashtags=None,
                lead_hashtags=None, ai_hashtags: bool = True) -> str:
    """The text a post carries: headline, body, standing text, hashtags.

    Split out of publish_clips so a draft and a real publish cannot produce
    two different captions for the same clip.
    """
    headline = (clip["title"] or clip["hook"] or "").strip()
    body = (clip["description"] or "").strip()
    # What analysis/metadata.py used to write when the model failed. A caption
    # announcing it is a clip of someone else's video got TikTok posts flagged
    # as unoriginal, so an old one is never sent.
    fallback_caption = body.startswith(FALLBACK_PREFIX)
    if fallback_caption:
        body = ""
    if headline and not body.casefold().startswith(headline.casefold()):
        text = (headline + "\n\n" + body).strip()
    else:
        text = body or headline
    if standing:
        text = (text + "\n\n" + standing).strip()
    if (footer or "").strip():
        text = (text + "\n\n" + footer.strip()).strip()

    tags = tags_of(clip) if ai_hashtags else []
    if fallback_caption:
        tags = [t for t in tags if t.lower() != "clips"]
    for extra in hashtags or []:
        cleaned = str(extra).lstrip("#").strip()
        if cleaned and cleaned.lower() not in {t.lower() for t in tags}:
            tags.append(cleaned)
    lead = []
    for extra in lead_hashtags or []:
        cleaned = str(extra).lstrip("#").strip()
        if cleaned and cleaned.lower() not in {t.lower() for t in lead}:
            lead.append(cleaned)
    if lead:
        chosen = {t.lower() for t in lead}
        tags = lead + [t for t in tags if t.lower() not in chosen]
    if tags:
        text = (text + "\n\n" + " ".join("#" + t for t in tags)).strip()
    return text


def publish_clips(
    db,
    data_dir: Path,
    *,
    clip_ids: list[int],
    platforms: list[str],
    hashtags: list[str] | None = None,
    every_hours: float = 0,
    start_at: str = "",
    overrides: dict | None = None,
    exclude: dict | None = None,
    per_day: int = 0,
    gap_hours: float = 1,
    footer: str = "",
    once: bool = False,
    remember: bool = True,
    lead_hashtags: list[str] | None = None,
    ai_hashtags: bool = True,
    day_start: str = "",
    draft: bool = False,
    publisher=None,
    provider: str = "postiz",
) -> dict:
    """Publish a set of clips, optionally spaced out over time.

    Lives here rather than in the route because several callers need it: the
    /postiz/batch endpoint, the worker finishing a job that was asked to
    publish when it was queued (server/jobs.py), and watched channels
    (server/automation.py). A second copy of this loop would drift from the
    first the moment either changed.

    One post per clip, because each clip is different media. The spacing is
    sent to Postiz's own scheduler rather than timed here, so a run stretching
    over days keeps going with Clips Kitty closed.

    `once` is for callers nobody is watching, which may run this again for the
    same clips after a restart or to retry failures. Postiz has no idempotency
    key, so the guard is here: a clip already sent or on its way to a platform
    is left alone, and each send is recorded as "sending" before any request
    goes out, so reconcile_sending can settle it if Clips Kitty stops halfway.
    Without `once` nothing changes: a person pressing Publish again means it.

    `draft` creates the post in Postiz without scheduling it, for the "review
    in Postiz first" workflow; nothing is recorded as sent, because nothing
    was.
    """
    from datetime import datetime, timedelta
    from datetime import timezone as tz
    from pathlib import Path as _Path

    from publish.errors import PublishError

    settings = load_settings(db)
    publisher = publisher or make_publisher(db, data_dir)
    standing = (settings.get("common_description") or "").strip()

    start = datetime.now(tz.utc)
    if start_at:
        try:
            start = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        except ValueError:
            start = datetime.now(tz.utc)

    slot_times = schedule_times(
        db, len(clip_ids), per_day=per_day, gap_hours=gap_hours, start_at=start_at,
        day_start=day_start,
    )

    # Exceptions, keyed by clip id. JSON turns integer keys into strings on
    # the way in, so both are accepted rather than one silently missing.
    skip_map: dict[int, set[str]] = {}
    for key, values in (exclude or {}).items():
        try:
            skip_map[int(key)] = {str(v) for v in values}
        except (TypeError, ValueError):
            continue

    started: list[dict] = []
    skipped: list[dict] = []
    slot = 0
    for index, clip_id in enumerate(clip_ids):
        clip = db.get_clip(clip_id)
        if clip is None:
            skipped.append({"clip_id": clip_id, "reason": "no such clip"})
            continue

        # Some platforms are stricter than others, so a clip that is fine on
        # one is held back from another rather than dropped everywhere.
        wanted = [p for p in platforms if p not in skip_map.get(clip_id, set())]
        if not wanted:
            skipped.append({"clip_id": clip_id, "reason": "excluded from every platform"})
            continue
        if not (clip["path"] and _Path(clip["path"]).exists()):
            skipped.append({"clip_id": clip_id, "reason": "no rendered file yet"})
            continue
        if once:
            sent = already_sent(db, clip, wanted)
            wanted = [p for p in wanted if p not in sent]
            if not wanted:
                # Not a slot: nothing is being sent.
                skipped.append({"clip_id": clip_id, "reason": "already sent"})
                continue

        text = caption_for(
            clip,
            standing=standing,
            footer=footer,
            hashtags=hashtags,
            lead_hashtags=lead_hashtags,
            ai_hashtags=ai_hashtags,
        )

        when = ""
        if slot_times:
            # `slot` counts clips actually being sent, not the loop index: a
            # clip skipped for being excluded or unrendered must not burn one
            # of the day's five slots.
            when = slot_times[slot] if slot < len(slot_times) else slot_times[-1]
        elif every_hours or start_at:
            at = start + timedelta(hours=every_hours * slot)
            # Postiz refuses a time in the past; the first slot of a
            # "starting now" run would otherwise be a second or two behind by
            # the time it arrives.
            if at <= datetime.now(tz.utc):
                at = datetime.now(tz.utc) + timedelta(minutes=2)
            when = at.isoformat()

        request_id = ""
        uploaded: list[str] = []
        if once or draft:
            from uuid import uuid4

            request_id = uuid4().hex

        on_media = None
        if once:
            for platform in wanted:
                db.record_clip_publish(clip_id, platform, {
                    "provider": provider, "video_id": clip["video_id"] or "",
                    "start_s": clip["start_s"] or 0, "end_s": clip["end_s"] or 0,
                    "state": "sending", "post_id": "", "post_url": "", "error": "",
                    "request_id": request_id, "scheduled_for": when,
                })

            def on_media(media_id, clip_id=clip_id, targets=tuple(wanted), uploaded=uploaded):
                uploaded.append(media_id)
                for platform in targets:
                    db.record_clip_publish(clip_id, platform, {"media_id": media_id})

        extra = {"on_media": on_media} if on_media is not None else {}
        try:
            result = publisher.start(
                _Path(clip["path"]),
                platforms=wanted,
                title=(clip["title"] or clip["hook"] or f"Clip {clip_id}").strip(),
                text=text,
                scheduled_for=when,
                overrides=overrides or {},
                group=request_id,
                draft=draft,
                **extra,
            )
        except PublishError as e:
            # One clip's problem must not cost the rest of the batch.
            skipped.append({"clip_id": clip_id, "reason": e.message})
            if once and not (uploaded and e.retryable):
                # Refused outright, or stopped before the upload landed: no
                # post exists, so it is safe to send again — on a backoff if
                # the reason was the network or a rate limit, and not at all
                # when it was something only the creator can fix.
                for platform in wanted:
                    mark_failed(
                        db,
                        clip_id,
                        platform,
                        e.message,
                        retryable=bool(e.retryable),
                        attempts=attempts_for(db, clip_id, platform) + 1,
                    )
            # A timeout after the upload may or may not have created the post.
            # That row stays "sending" for reconcile_sending to settle.
            continue

        if not draft:
            record_outcomes(db, clip_id, clip, result, scheduled_for=when)
        started.append(
            {
                "clip_id": clip_id,
                "request_id": result.request_id,
                "scheduled_for": when,
                "draft": draft,
            }
        )
        slot += 1

    if remember and not draft:
        save_settings(db, {"platforms": platforms})
    return {"started": started, "skipped": skipped}


def reconcile_sending(db, data_dir: Path, *, older_than: float = STALE_SENDING_SECONDS) -> dict:
    """Settle posts Clips Kitty stopped in the middle of sending.

    A row still at "sending" long after any send could have finished means the
    app stopped between writing it and learning the result. Postiz has no
    lookup by our own id, so whether a post exists cannot be proven from here —
    which is exactly why it is reported as a failure with a plain instruction
    instead of being quietly retried (that would post it twice) or quietly
    marked published (that would be a lie).
    """
    from datetime import timedelta

    cutoff = (datetime.now() - timedelta(seconds=older_than)).isoformat(timespec="seconds")
    rows = db.conn.execute(
        "SELECT clip_id, platform FROM clip_publishes WHERE state = 'sending' AND updated_at <= ?",
        (cutoff,),
    ).fetchall()
    if not rows:
        return {"adopted": 0, "failed": 0}

    message = (
        "Clips Kitty stopped before Postiz confirmed this post. Check the channel in "
        "Postiz, then retry or delete it here."
    )
    for row in rows:
        db.record_clip_publish(int(row["clip_id"]), row["platform"],
                               {"state": "failed", "error": message})
    return {"adopted": 0, "failed": len(rows)}


def in_flight(db) -> list[str]:
    """Request ids with at least one destination still unfinished."""
    rows = db.conn.execute(
        "SELECT DISTINCT request_id FROM clip_publishes "
        "WHERE request_id != '' AND state IN ('queued', 'processing') "
        "ORDER BY created_at DESC"
    ).fetchall()
    return [r["request_id"] for r in rows]


def pending_posts(db, *, limit: int = 200) -> list[dict]:
    """Rows Postiz has taken but not yet delivered, with their post ids.

    Refresh needs a time window for the list endpoint, so the scheduled time
    travels with each row. A post with no scheduled time was "now" and is
    already inside the window.
    """
    rows = db.conn.execute(
        "SELECT clip_id, platform, post_id, scheduled_for, updated_at, request_id "
        "FROM clip_publishes "
        "WHERE state IN ('queued', 'processing') AND post_id != '' "
        "ORDER BY updated_at ASC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [
        {
            "clip_id": int(r["clip_id"]),
            "platform": r["platform"],
            "post_id": r["post_id"],
            "scheduled_for": r["scheduled_for"] or "",
            "updated_at": r["updated_at"] or "",
            "request_id": r["request_id"] or "",
        }
        for r in rows
    ]


def _window_for(rows: list[dict]) -> tuple[str, str]:
    """The date range that covers every pending post, padded either side.

    One list call per refresh instead of one per post, and padding covers the
    clock skew between this PC and the instance plus a post scheduled for the
    end of a run.
    """
    from datetime import timedelta

    stamps: list[datetime] = []
    for row in rows:
        text = row["scheduled_for"] or row["updated_at"]
        try:
            stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (ValueError, AttributeError):
            continue
        # A row's updated_at is written by the database without a zone; it is
        # UTC, and comparing a naive stamp with an aware one raises.
        stamps.append(stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc))
    now = datetime.now(timezone.utc)
    low = min(stamps) if stamps else now
    high = max(stamps) if stamps else now
    low = min(low, now) - timedelta(days=2)
    high = max(high, now) + timedelta(days=3)
    return (
        low.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        high.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
    )


def due_in_flight(db, *, now=None, provider: str = "postiz") -> list[str]:
    """The in-flight requests that are due, soonest first.

    A watch spreads its clips over days, so the newest requests are the ones
    due last: checking those first leaves a day-one post unchecked for a week.
    A request is due at the earliest due time of its rows (server/posts.py);
    one due more than two minutes from now is left out, since there is nothing
    to learn about a post that has not gone out, and so is one due more than
    fourteen days ago, as Upload-Post's are (posts.FOLLOW_DAYS).
    """
    from server import posts

    current = posts.as_utc(now)
    rows = db.conn.execute(
        "SELECT request_id, created_at, scheduled_for FROM clip_publishes "
        "WHERE request_id != '' AND state IN ('queued', 'processing') AND provider = ?",
        (provider,),
    ).fetchall()
    earliest: dict[str, object] = {}
    for row in rows:
        due = posts.due_time(row, now=current)
        if due is None:
            continue
        if row["request_id"] not in earliest or due < earliest[row["request_id"]]:
            earliest[row["request_id"]] = due
    horizon = current + timedelta(minutes=2)
    return [
        request_id
        for request_id, due in sorted(earliest.items(), key=lambda pair: pair[1])
        if due <= horizon
    ]


def refresh_missing_urls(db, data_dir: Path, *, now=None) -> dict:
    """Ask again about posts the backend called published without a link.

    Some providers answer "published" before a URL exists. Each of those is
    asked about again for a day after it was due (server/posts.py
    missing_url_requests) instead of being shown as "link not known yet"
    forever.
    """
    from server import posts

    ids = posts.missing_url_requests(db, PROVIDER_NAME, now=now)
    return refresh_in_flight(db, data_dir, ids=ids, now=now)


def refresh_in_flight(db, data_dir: Path, *, limit: int = 60, publisher=None,
                      ids=None, now=None, last_checked: dict | None = None) -> dict:
    """Ask Postiz what became of everything still in the air.

    Without this a batch stays at "queued" forever: Postiz delivers at its own
    pace and nothing in Clips Kitty would ever look again, leaving no way to
    tell a slow queue from a failure.

    Failures are counted, not raised. A refresh is a read; one unreachable
    request must not stop the rest being updated.
    """
    from publish.errors import PublishError

    rows = pending_posts(db, limit=limit)
    if ids is not None:
        wanted = set(ids)
        rows = [row for row in rows if row["request_id"] in wanted]
    if not rows:
        return {"checked": 0, "updated": 0, "still_waiting": 0, "failed": 0}

    if publisher is None:
        try:
            publisher = make_publisher(db, data_dir)
        except Exception:
            # The instance is unreachable before the first read. That is one
            # failed refresh, not a crash and not a lost row.
            return {
                "checked": 0,
                "updated": 0,
                "still_waiting": len(rows),
                "failed": 1,
            }
    start, end = _window_for(rows)

    by_clip: dict[int, list[dict]] = {}
    for row in rows:
        by_clip.setdefault(row["clip_id"], []).append(row)

    updated = failed = 0
    start_date, end_date = start, end
    for clip_id, group in by_clip.items():
        wanted = [(r["platform"], r["post_id"]) for r in group]
        try:
            result = publisher.check(wanted, start=start_date, end=end_date)
        except PublishError:
            failed += 1
            continue
        except Exception:
            failed += 1
            continue
        if result.outcomes:
            result.request_id = group[0]["request_id"]
            record_outcomes(db, clip_id, db.get_clip(clip_id), result)
            updated += 1

    return {
        "checked": len(by_clip),
        "updated": updated,
        "still_waiting": len(pending_posts(db)),
        "failed": failed,
    }


def refresh_clip(db, data_dir: Path, clip_id: int, *, publisher=None) -> dict:
    """Refresh the posts of one clip. Used by the per-clip Refresh button."""
    rows = [
        r
        for r in pending_posts(db, limit=1000)
        if r["clip_id"] == clip_id
    ]
    if not rows:
        return {"checked": 0, "updated": 0}
    publisher = publisher or make_publisher(db, data_dir)
    start, end = _window_for(rows)
    result = publisher.check([(r["platform"], r["post_id"]) for r in rows], start=start, end=end)
    if result.outcomes:
        record_outcomes(db, clip_id, db.get_clip(clip_id), result)
    return {"checked": len(rows), "updated": len(result.outcomes)}


def retry_failed(db, data_dir: Path, *, clip_ids: list[int] | None = None,
                 platforms: list[str] | None = None, once: bool = True,
                 publisher=None, provider: str = "postiz") -> dict:
    """Send the destinations that failed, and only those.

    A retry that resent everything would double-post the ones that worked, so
    the rows are narrowed first and handed to the ordinary loop with `once`
    on. Destinations already published are excluded by that same guard.
    """
    params: list = []
    where = ["state = 'failed'"]
    if clip_ids:
        where.append(f"clip_id IN ({','.join('?' * len(clip_ids))})")
        params.extend(int(c) for c in clip_ids)
    if platforms:
        where.append(f"platform IN ({','.join('?' * len(platforms))})")
        params.extend(platforms)
    rows = db.conn.execute(
        f"SELECT clip_id, platform FROM clip_publishes WHERE {' AND '.join(where)}",
        tuple(params),
    ).fetchall()
    by_clip: dict[int, list[str]] = {}
    for row in rows:
        by_clip.setdefault(int(row["clip_id"]), []).append(row["platform"])
    if not by_clip:
        return {"retried": 0, "clips": 0}

    # `once` treats only ALIVE states as sent, so a failed row is retried and
    # a published one is left alone. The exclude map narrows each clip to the
    # destinations that actually failed, because publishing a clip to a
    # platform that already has it would post it twice.
    everywhere = sorted({p for ps in by_clip.values() for p in ps})
    exclude = {
        str(clip_id): [p for p in everywhere if p not in platforms_of]
        for clip_id, platforms_of in by_clip.items()
        if len(platforms_of) < len(everywhere)
    }
    out = publish_clips(
        db,
        data_dir,
        clip_ids=list(by_clip),
        platforms=everywhere,
        exclude=exclude,
        once=once,
        remember=False,
        publisher=publisher,
        provider=provider,
    )
    return {
        "retried": sum(len(p) for p in by_clip.values()),
        "clips": len(by_clip),
        "started": out["started"],
        "skipped": out["skipped"],
    }


# How a failed destination is retried: 1 min, 4, 16, 64, then every 4 hours
# until the cap is reached. Short enough that a rate limit resolves itself
# during a session, long enough that a locked-out platform is not hammered.
RETRY_BASE_SECONDS = 60
RETRY_MAX_SECONDS = 4 * 60 * 60
RETRY_MAX_ATTEMPTS = 6


def backoff_seconds(attempts: int) -> int:
    """The wait before attempt number `attempts + 1`."""
    return min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * (4 ** max(0, attempts)))


def attempts_for(db, clip_id: int, platform: str) -> int:
    row = db.conn.execute(
        "SELECT attempts FROM clip_publishes WHERE clip_id = ? AND platform = ?",
        (int(clip_id), platform),
    ).fetchone()
    return int(row["attempts"] or 0) if row is not None else 0


def mark_failed(db, clip_id: int, platform: str, error: str, *, retryable: bool,
                attempts: int = 0) -> None:
    """Record a failure and, when it is worth retrying, when to try again.

    A failure that cannot succeed on its own — a platform the account never
    connected, a board nobody picked — is not scheduled for a retry: it would
    fail again in a minute and the row would flap.
    """
    from datetime import timedelta

    fields = {
        "state": "failed",
        "error": (error or "")[:300],
        "attempts": int(attempts),
        "next_retry_at": "",
    }
    if retryable and attempts < RETRY_MAX_ATTEMPTS:
        due = datetime.now(timezone.utc) + timedelta(seconds=backoff_seconds(attempts))
        fields["next_retry_at"] = due.isoformat(timespec="seconds")
    db.record_clip_publish(clip_id, platform, fields)


def due_retries(db, *, limit: int = 50) -> list[dict]:
    """Failures that are due for another attempt, soonest first."""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = db.conn.execute(
        "SELECT clip_id, platform, attempts, next_retry_at, error FROM clip_publishes "
        "WHERE state = 'failed' AND next_retry_at != '' AND next_retry_at <= ? "
        "ORDER BY next_retry_at ASC LIMIT ?",
        (now, int(limit)),
    ).fetchall()
    return [
        {
            "clip_id": int(r["clip_id"]),
            "platform": r["platform"],
            "attempts": int(r["attempts"] or 0),
            "error": r["error"] or "",
        }
        for r in rows
    ]


def auto_retry(db, data_dir: Path, *, limit: int = 20, publisher=None,
               provider: str = "postiz") -> dict:
    """Retry the destinations whose backoff has run out. Bounded per call.

    Called by the publish worker's periodic tick, so a rate limit or a dropped
    connection resolves itself while the app is open, and the attempt record
    makes another call after a restart neither lose the row nor hammer it.
    """
    due = due_retries(db, limit=limit)
    if not due:
        return {"retried": 0, "clips": 0}
    by_clip: dict[int, list[str]] = {}
    attempts: dict[tuple[int, str], int] = {}
    for row in due:
        by_clip.setdefault(row["clip_id"], []).append(row["platform"])
        attempts[(row["clip_id"], row["platform"])] = row["attempts"] + 1

    everywhere = sorted({p for ps in by_clip.values() for p in ps})
    exclude = {
        str(clip_id): [p for p in everywhere if p not in platforms_of]
        for clip_id, platforms_of in by_clip.items()
        if len(platforms_of) < len(everywhere)
    }
    # Claim the attempt before sending, so a crash mid-retry does not reset the
    # backoff to its first step.
    for (clip_id, platform), count in attempts.items():
        db.record_clip_publish(
            clip_id, platform, {"state": "failed", "attempts": count, "next_retry_at": ""}
        )

    # `once` sends only what is not already alive, so the platforms that had
    # already succeeded are not sent a second time.
    out = publish_clips(
        db,
        data_dir,
        clip_ids=list(by_clip),
        platforms=everywhere,
        exclude=exclude,
        once=True,
        remember=False,
        publisher=publisher,
        provider=provider,
    )
    return {"retried": len(due), "clips": len(by_clip), "started": out["started"],
            "skipped": out["skipped"]}


def upcoming(db, *, limit: int = 200) -> list[dict]:
    """What is due, soonest first, with the clip's own title.

    The point of storing scheduled_for: a run spread across eight days is a
    plan, and a plan you cannot see is indistinguishable from a queue that
    silently dropped your posts.
    """
    rows = db.conn.execute(
        "SELECT p.clip_id, p.platform, p.state, p.scheduled_for, p.post_url, "
        "       p.error, c.title, c.hook "
        "FROM clip_publishes p LEFT JOIN clips c ON c.id = p.clip_id "
        "WHERE p.scheduled_for != '' AND p.state IN ('queued', 'processing', 'published') "
        "ORDER BY p.scheduled_for ASC LIMIT ?",
        (int(limit),),
    ).fetchall()
    out = []
    for r in rows:
        out.append(
            {
                "clip_id": r["clip_id"],
                "platform": r["platform"],
                "state": r["state"],
                "scheduled_for": r["scheduled_for"],
                "post_url": r["post_url"] or "",
                "error": r["error"] or "",
                "title": (r["title"] or r["hook"] or f"Clip {r['clip_id']}"),
            }
        )
    return out


def history(db, *, limit: int = 50) -> list[dict]:
    """Everything Clips Kitty has sent, newest first, for the history panel."""
    rows = db.recent_clip_publishes(limit=limit)
    out = []
    for r in rows:
        keys = r.keys()
        out.append(
            {
                "clip_id": r["clip_id"],
                "platform": r["platform"],
                "provider": r["provider"] or "",
                "state": r["state"],
                "post_url": r["post_url"] or "",
                "error": r["error"] or "",
                "scheduled_for": r["scheduled_for"] or "",
                "updated_at": r["updated_at"] or "",
                "title": (r["hook"] if "hook" in keys and r["hook"] else f"Clip {r['clip_id']}"),
            }
        )
    return out


# ---- the facade the routes use --------------------------------------------
# server/postiz_api.py is mounted once per backend and talks to whichever
# service module it was given. These are the provider-specific names it needs
# so the route bodies stay identical for both.
PROVIDER_NAME = "postiz"

from publish.postiz import PLATFORM_LABELS, VIDEO_PLATFORMS, normalize_base_url  # noqa: E402,F401
