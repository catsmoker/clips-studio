"""Postiz: a self-hosted, open-source publishing backend.

Postiz (https://github.com/gitroomhq/postiz-app, AGPL-3.0) is a scheduler you
run yourself. That is the whole reason it is here: Clips Kitty should not need
anybody's subscription to post a clip. One instance holds the social accounts,
does the per-platform OAuth dance, keeps the calendar, and delivers the posts —
so Clips Kitty keeps doing what it is good at (finding and rendering clips) and
hands the finished file to something that already knows how to publish.

The API surface used here is Postiz's Public API v1:

* ``GET  /is-connected``   — is that URL a Postiz and does the key work
* ``GET  /integrations``   — the connected accounts ("channels" in the UI)
* ``POST /upload``         — put the clip in Postiz's media library
* ``POST /posts``          — create, schedule or draft a post, one entry per
                             destination inside a single request
* ``GET  /posts``          — what became of a post (QUEUE/PUBLISHED/ERROR/DRAFT)
* ``DELETE /posts/{id}``   — withdraw a scheduled post

Differences from the paid providers this replaces, all of which the caller has
to know about:

* **The key is a plain header value**, not a Bearer token: ``Authorization:
  <api-key>``. Postiz reads the *value*, so "Bearer x" is a key that fails.
* **Self-hosted and cloud have different base URLs.** A self-hosted instance
  serves the API under ``/api/public/v1``; the cloud uses
  ``api.postiz.com/public/v1``. ``normalize_base_url`` accepts whichever form a
  person pastes and finds the API under it.
* **Status is per post, not per fan-out.** One create request answers with one
  post id per destination, so each destination is tracked and refreshed on its
  own. That is strictly better than a single opaque id: a platform that fails
  does not hide the ones that worked.
* **There are no credits and no per-post metering.** The only limit is
  ``API_LIMIT`` (90 creates an hour by default, 30 in the shipped compose
  file), which is generous for clips and is still reported as a rate limit so
  the retry path looks the same as everywhere else.

Stdlib only, like the rest of `publish/`.
"""

import json
import math
import re
import subprocess
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from core import binaries
from publish.base import FanOutResult, PlatformOutcome
from publish.errors import (
    AuthRequired,
    NotConnected,
    PublishError,
    QuotaExceeded,
    RateLimited,
)
from publish.multipart import encode as _encode_multipart

TIMEOUT = 30
UPLOAD_TIMEOUT = 900

# Postiz streams the file into its own storage and has no documented single
# request ceiling for media, so this is a guard against handing a 4 GB file to
# an instance that will reject it late, not a provider rule. Anything larger is
# re-encoded first, the same way an oversized clip was handled for the paid
# provider this replaces.
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

API_SUFFIX = "/api/public/v1"
CLOUD_URL = "https://api.postiz.com/public/v1"

# Postiz calls them integration identifiers; Clips Kitty has always called the
# destinations platforms. Two identifiers can point at one platform
# (instagram-standalone is a standalone Instagram login, linkedin-page a
# company page), so the mapping is many-to-one and the account picker decides
# which one is used.
IDENTIFIER_PLATFORMS = {
    "youtube": "youtube",
    "tiktok": "tiktok",
    "instagram": "instagram",
    "instagram-standalone": "instagram",
    "facebook": "facebook",
    "x": "x",
    "threads": "threads",
    "linkedin": "linkedin",
    "linkedin-page": "linkedin",
    "bluesky": "bluesky",
    "pinterest": "pinterest",
}

# The identifier used when a platform has more than one spelling and the
# creator has not chosen an account yet.
PREFERRED_IDENTIFIER = {
    "instagram": "instagram",
    "linkedin": "linkedin",
}

# Every destination this module will publish a video to, in the order Clips
# Kitty offers them. Anything Postiz supports that is not here (Reddit,
# Discord, WordPress, ...) is left out on purpose: Clips Kitty makes short
# vertical video, and offering a destination that would reject the file is
# worse than not offering it.
VIDEO_PLATFORMS = (
    "youtube",
    "instagram",
    "facebook",
    "tiktok",
    "x",
    "threads",
    "bluesky",
    "linkedin",
    "pinterest",
)

PLATFORM_LABELS = {
    "youtube": "YouTube",
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "facebook": "Facebook",
    "x": "X",
    "threads": "Threads",
    "linkedin": "LinkedIn",
    "bluesky": "Bluesky",
    "pinterest": "Pinterest",
}


class PostizError(PublishError):
    """A Postiz failure that is not one of the shared classes."""


def _detail(payload: dict, body: str) -> str:
    """Postiz reports errors as a message plus a list of field failures."""
    if isinstance(payload, dict):
        for key in ("message", "error", "detail"):
            value = payload.get(key)
            if isinstance(value, list):
                joined = "; ".join(str(v) for v in value if str(v).strip())
                if joined:
                    return joined[:500]
            elif value:
                return str(value)[:500]
    return (body or "").strip()[:500]


def _classify(status: int, payload: dict, body: str, base_url: str) -> PublishError:
    detail = _detail(payload, body)
    lowered = detail.lower()

    if status == 401:
        return AuthRequired(
            "Postiz did not accept that API key. Open Postiz, go to Settings -> "
            "Developers, and copy the key again.",
            detail=detail,
        )
    if status == 403:
        return AuthRequired(
            "That Postiz API key works, but it cannot reach this post. Check that "
            "the key belongs to the workspace the channels are connected to.",
            detail=detail,
        )
    if status == 404:
        return NotConnected(
            "Postiz does not know that channel or post any more. Reconnect the "
            "account in Postiz, then reload Clips Kitty.",
            detail=detail,
        )
    if status == 429:
        return RateLimited(
            "Postiz asked us to slow down. It allows a limited number of posts an "
            "hour on the public API; this one will be retried.",
            detail=detail,
        )
    if status == 402 or "credit" in lowered or "subscription" in lowered:
        return QuotaExceeded(
            "That Postiz instance says the plan is out of credits. A self-hosted "
            "instance has no credits — check you are not pointed at Postiz Cloud.",
            detail=detail,
        )
    if status >= 500:
        err = PostizError(
            "Postiz had a server error. It will be retried.",
            detail=detail,
        )
        err.retryable = True
        return err
    if status == 413:
        return PostizError(
            "Postiz refused the clip as too large. Raise its upload limit, or "
            "shorten the clip.",
            detail=detail,
        )
    return PostizError(f"Postiz rejected the request. {detail}", detail=detail)


def normalize_base_url(value: str) -> str:
    """The instance root, from whatever a person pasted.

    Accepts ``http://localhost:4007``, ``http://localhost:4007/``, the API root
    ``http://localhost:4007/api/public/v1`` and the cloud host. Returns the
    scheme and host only, because the API path is appended from one place and
    a doubled ``/api/public/v1/api/public/v1`` is the classic mistake.
    """
    text = (value or "").strip()
    if not text:
        raise PostizError("Enter the address of your Postiz instance.")
    if "://" not in text:
        text = "http://" + text
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise PostizError(
            "That does not look like a web address. It should look like "
            "http://localhost:4007"
        )
    if parsed.username or parsed.password:
        raise PostizError("Leave the username and password out of the address.")
    if parsed.query or parsed.fragment:
        raise PostizError("Leave anything after the address out — just the host and port.")

    path = parsed.path.rstrip("/")
    for suffix in (API_SUFFIX, "/public/v1", "/api"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def api_base(root: str) -> str:
    """The public API root under an instance root."""
    return root.rstrip("/") + API_SUFFIX


def _human_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size // (1024 * 1024)} MB"
    return f"{max(1, size // 1024)} KB"


def _compress_for_upload(video: Path, output: Path, max_bytes: int) -> None:
    """Encode the entire clip, with headroom for audio and MP4 overhead.

    Carried over from the paid-provider path this replaces, where an over-size
    clip was refused outright. Shelling out to the FFmpeg Clips Kitty already
    ships is cheaper than asking the creator to re-render.
    """
    failure = (
        f"Could not compress this clip under {_human_bytes(max_bytes)}. Shorten it, "
        "or raise the upload limit in Settings."
    )
    options = {
        "capture_output": True,
        "check": True,
        "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0),
    }
    try:
        probe = subprocess.run(
            [
                binaries.ffprobe(),
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video),
            ],
            timeout=30,
            **options,
        )
        duration = float(probe.stdout)
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError("invalid duration")
        budget = int(max_bytes * 0.95 * 8 / duration)
        for _ in range(3):
            audio = min(128_000, max(24_000, budget // 8))
            bitrate = budget - audio
            if bitrate < 16_000:
                break
            subprocess.run(
                [
                    binaries.ffmpeg(), "-nostdin", "-v", "error", "-y",
                    "-i", str(video), "-map", "0:v:0", "-map", "0:a:0?",
                    "-c:v", "libx264", "-preset", "fast", "-pix_fmt", "yuv420p",
                    "-b:v", str(bitrate), "-maxrate", str(bitrate),
                    "-bufsize", str(bitrate * 2), "-c:a", "aac",
                    "-b:a", str(audio), "-movflags", "+faststart", str(output),
                ],
                timeout=1800,
                **options,
            )
            size = output.stat().st_size
            if 0 < size <= max_bytes:
                return
            if not size:
                break
            budget = int(budget * min(0.85, max_bytes / size * 0.9))
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise PostizError(failure) from e
    raise PostizError(failure)


# Postiz ids are opaque strings from Prisma/cuid. Anything else is a bug in the
# caller, and the check is what keeps an id from walking the request off its
# endpoint — quote() alone leaves "/" intact.
_ID_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _safe_id(value: str) -> str:
    value = (value or "").strip()
    if not _ID_SHAPE.fullmatch(value):
        raise PostizError("That does not look like a Postiz id.")
    return urllib.parse.quote(value, safe="")


class PostizClient:
    """Everything Clips Kitty needs from one Postiz instance.

    The key lives here and is never returned by any method, the same rule the
    other provider clients follow.
    """

    def __init__(self, base_url: str, api_key: str = "", *, port_hint: str = ""):
        self.root = normalize_base_url(base_url)
        self.api = api_base(self.root)
        self._key = (api_key or "").strip()
        self.port_hint = port_hint

    # ---- transport -------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        files: list[tuple[str, Path]] | None = None,
        fields: list[tuple[str, str]] | None = None,
        timeout: int = TIMEOUT,
    ):
        if not self._key:
            raise NotConnected(
                "No Postiz API key is set. Add one under Settings -> Publishing."
            )
        url = self.api + path
        if params:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v not in (None, "")}
            )
        headers = {"Authorization": self._key, "Accept": "application/json"}
        data = None
        if files is not None:
            data, content_type = _encode_multipart(list(fields or []), files)
            headers["Content-Type"] = content_type
        elif json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", "replace")
            except OSError:
                body = ""
            try:
                parsed = json.loads(body) if body else {}
            except ValueError:
                parsed = {}
            raise _classify(
                int(e.code), parsed if isinstance(parsed, dict) else {}, body, self.root
            ) from e
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            err = PostizError(
                f"Could not reach Postiz at {self.root}. Is the instance running?",
                detail=str(reason)[:200],
            )
            err.retryable = True
            raise err from e
        except TimeoutError as e:
            err = PostizError("Postiz did not respond in time.", detail="timeout")
            err.retryable = True
            raise err from e

        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError as e:
            raise PostizError(
                "Postiz sent a reply Clips Kitty could not read.",
                detail=f"{self.root} answered with something that is not JSON. "
                "Check the address points at the Postiz app, not a proxy error page.",
            ) from e

    # ---- account ---------------------------------------------------------

    def probe(self) -> str:
        """Is anything answering at this address, key or not?

        Used by the setup screen to watch a container come up before there is
        an API key to try. Returns "ready", "error" for a 5xx, and "" for no
        answer at all.
        """
        url = self.api + "/is-connected"
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"Accept": "application/json"}),
                timeout=8,
            ) as resp:
                return "ready" if resp.status < 500 else "error"
        except urllib.error.HTTPError as e:
            # A 401 means Postiz is up and simply wants a key, which is exactly
            # the state a fresh install is in.
            return "ready" if e.code < 500 else "error"
        except (urllib.error.URLError, TimeoutError, OSError):
            return ""

    def is_connected(self) -> bool:
        """True when the URL is a Postiz and the key is accepted."""
        try:
            got = self._request("GET", "/is-connected")
        except AuthRequired:
            # A rejected key is exactly the "not connected" this answers.
            return False
        return bool(isinstance(got, dict) and got.get("connected"))

    def account(self) -> dict:
        """Which workspace these credentials act on."""
        got = self._request("GET", "/me")
        return got if isinstance(got, dict) else {}

    def integrations(self) -> list[dict]:
        """Every connected channel, normalised for the renderer.

        Unknown identifiers are kept rather than dropped: Postiz supports more
        platforms than Clips Kitty publishes to, and a channel that exists but
        cannot take a vertical video should be visible in the account list
        with a reason, not silently missing.
        """
        got = self._request("GET", "/integrations")
        rows = got if isinstance(got, list) else (got.get("integrations") or [])
        out: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            identifier = str(row.get("identifier") or "").strip()
            out.append(
                {
                    "id": str(row.get("id") or ""),
                    "name": str(row.get("name") or row.get("profile") or ""),
                    "identifier": identifier,
                    "platform": IDENTIFIER_PLATFORMS.get(identifier, ""),
                    "profile": str(row.get("profile") or ""),
                    "picture": str(row.get("picture") or ""),
                    "disabled": bool(row.get("disabled")),
                    "customer": (row.get("customer") or {}).get("name", "")
                    if isinstance(row.get("customer"), dict)
                    else "",
                }
            )
        return out

    def connected_platforms(self) -> list[str]:
        found = {
            row["platform"]
            for row in self.integrations()
            if row["platform"] and not row["disabled"]
        }
        return sorted(found)

    def connect_url(self) -> str:
        """The Postiz page for adding a channel.

        Postiz owns the OAuth exchange for every platform, so Clips Kitty
        links out rather than holding app secrets for nine providers.
        """
        return self.root.rstrip("/") + "/"

    # ---- media and posts -------------------------------------------------

    def upload(self, video: Path, *, max_bytes: int = MAX_UPLOAD_BYTES) -> dict:
        """Put the clip in Postiz's media library and return {id, path}."""
        video = Path(video)
        if not video.exists():
            raise PostizError("That clip file is gone. Re-render it and try again.")
        if video.stat().st_size > max_bytes:
            with tempfile.TemporaryDirectory(prefix="clips-kitty-postiz-") as folder:
                compressed = Path(folder) / "clip.mp4"
                _compress_for_upload(video, compressed, max_bytes)
                return self._upload_file(compressed)
        return self._upload_file(video)

    def _upload_file(self, video: Path) -> dict:
        got = self._request(
            "POST",
            "/upload",
            files=[("file", video)],
            fields=[("adjust", "false")],
            timeout=UPLOAD_TIMEOUT,
        )
        if not isinstance(got, dict):
            raise PostizError("Postiz accepted the clip but the reply was not readable.")
        media_id = str(got.get("id") or "")
        if not media_id:
            raise PostizError("Postiz accepted the clip but returned no media id.")
        return {"id": media_id, "path": str(got.get("path") or "")}

    def create_post(self, body: dict) -> list[dict]:
        got = self._request("POST", "/posts", json_body=body, timeout=UPLOAD_TIMEOUT)
        if isinstance(got, list):
            return [row for row in got if isinstance(row, dict)]
        if isinstance(got, dict) and isinstance(got.get("posts"), list):
            return [row for row in got["posts"] if isinstance(row, dict)]
        return []

    def list_posts(self, start: str, end: str) -> list[dict]:
        got = self._request("GET", "/posts", params={"startDate": start, "endDate": end})
        if isinstance(got, dict):
            rows = got.get("posts")
        else:
            rows = got
        return [row for row in (rows or []) if isinstance(row, dict)]

    def delete_post(self, post_id: str) -> None:
        try:
            self._request("DELETE", f"/posts/{_safe_id(post_id)}")
        except NotConnected:
            # 404 means already gone, which is the outcome the caller wanted.
            return


def _flag(overrides: dict, name: str, default: bool) -> bool:
    """A required boolean, taken from the caller only when actually given."""
    value = overrides.get(name)
    return default if value is None else bool(value)


def _text(value: object) -> str:
    return str(value or "").strip()


def build_settings(platform: str, *, identifier: str = "", title: str = "",
                   overrides: dict | None = None) -> dict:
    """The per-destination settings object Postiz validates.

    Each platform requires its own keys and a wrong or missing one is rejected
    before anything is published, so every default here is the platform's own
    documented default rather than a guess. Overrides win whenever the publish
    dialog actually sent a value.
    """
    mine = overrides or {}
    kind = identifier or PREFERRED_IDENTIFIER.get(platform, platform)

    if platform == "youtube":
        # A title is mandatory and has to be 2-100 characters.
        raw = _text(mine.get("title")) or _text(title) or "Clip"
        if len(raw) < 2:
            raw = f"{raw} clip"
        tags = []
        for tag in mine.get("tags") or []:
            value = _text(tag).lstrip("#")
            if value:
                tags.append({"value": value[:60], "label": value[:60]})
        return {
            "__type": "youtube",
            "title": raw[:100],
            "type": _text(mine.get("privacy")).lower() or "public",
            "selfDeclaredMadeForKids": "no",
            "made_with_ai": False,
            "tags": tags,
        }

    if platform == "tiktok":
        return {
            "__type": "tiktok",
            "title": (_text(mine.get("title")) or _text(title))[:90],
            # DIRECT_POST publishes; UPLOAD only drops the file in the creator's
            # TikTok inbox and waits for them to finish it by hand.
            "content_posting_method": _text(mine.get("content_posting_method")) or "DIRECT_POST",
            "privacy_level": _text(mine.get("privacy_level")) or "PUBLIC_TO_EVERYONE",
            "duet": _flag(mine, "duet", True),
            "stitch": _flag(mine, "stitch", True),
            "comment": _flag(mine, "comment", True),
            "autoAddMusic": "no",
            "brand_content_toggle": _flag(mine, "brand_content_toggle", False),
            "brand_organic_toggle": _flag(mine, "brand_organic_toggle", False),
            "video_made_with_ai": _flag(mine, "video_made_with_ai", False),
        }

    if platform == "instagram":
        return {
            "__type": kind if kind in ("instagram", "instagram-standalone") else "instagram",
            # A video published as a "post" becomes a Reel.
            "post_type": _text(mine.get("post_type")) or "post",
            "is_trial_reel": False,
            "collaborators": [],
        }

    if platform == "facebook":
        settings = {
            "__type": "facebook",
            "post_type": _text(mine.get("post_type")) or "post",
        }
        if _text(mine.get("title")):
            settings["title"] = _text(mine["title"])[:200]
        if _text(mine.get("url")):
            settings["url"] = _text(mine["url"])
        return settings

    if platform == "x":
        return {
            "__type": "x",
            "who_can_reply_post": _text(mine.get("who_can_reply_post")) or "everyone",
            "community": "",
        }

    if platform == "linkedin":
        return {
            "__type": kind if kind == "linkedin-page" else "linkedin",
            "post_as_images_carousel": False,
        }

    if platform == "pinterest":
        board = _text(mine.get("board"))
        if not board:
            raise PostizError(
                "Pinterest needs a board. Pick one under the Pinterest options in "
                "the publish dialog."
            )
        return {"__type": "pinterest", "board": board}

    # threads and bluesky need nothing but the type.
    return {"__type": kind or platform}


def build_post(
    *,
    media: dict,
    text: str,
    accounts: dict[str, dict],
    title: str = "",
    scheduled_for: str = "",
    overrides: dict[str, dict] | None = None,
    group: str = "",
    draft: bool = False,
) -> dict:
    """The create-post body: one request, one child per destination.

    `accounts` maps a platform to the integration chosen for it, so an
    instance with two YouTube channels publishes to the one the creator
    picked instead of whichever Prisma returned first.
    """
    from datetime import datetime, timedelta
    from datetime import timezone as tz

    children: list[dict] = []
    for platform, account in accounts.items():
        if platform not in VIDEO_PLATFORMS or not account.get("id"):
            continue
        settings = build_settings(
            platform,
            identifier=str(account.get("identifier") or ""),
            title=title,
            overrides=(overrides or {}).get(platform) or {},
        )
        child: dict = {
            "integration": {"id": account["id"]},
            "value": [
                {
                    "content": text,
                    "image": [{"id": media["id"], "path": media.get("path") or ""}],
                }
            ],
            "settings": settings,
        }
        if group:
            child["group"] = group
        children.append(child)

    if not children:
        raise PostizError("None of the platforms you picked have a connected account.")

    when = (scheduled_for or "").strip()
    if draft:
        # Staged in Postiz and never delivered: the creator promotes it there,
        # which is where the calendar and the per-platform preview already are.
        soon = (datetime.now(tz.utc) + timedelta(minutes=1)).isoformat()
        return {"type": "draft", "date": soon, "shortLink": False, "tags": [], "posts": children}
    if when:
        return {
            "type": "schedule",
            "date": when,
            "shortLink": False,
            "tags": [],
            "posts": children,
        }
    # "now" ignores the date, but Postiz validates that one was sent.
    soon = (datetime.now(tz.utc) + timedelta(minutes=1)).isoformat()
    return {"type": "now", "date": soon, "shortLink": False, "tags": [], "posts": children}


STATE_MAP = {
    "QUEUE": "queued",
    "PUBLISHED": "published",
    "ERROR": "failed",
    # A draft is not a scheduled post: something stopped before delivery and
    # the creator has to look at it. Reporting it as "queued" would leave a
    # clip that never publishes sitting in a queue forever.
    "DRAFT": "failed",
}


class PostizPublisher:
    """Upload one clip, fan it out to the chosen platforms."""

    name = "postiz"

    def __init__(self, client: PostizClient, accounts: dict[str, dict] | None = None):
        self.client = client
        self._accounts = accounts

    def accounts(self) -> dict[str, dict]:
        """The integration used per platform.

        An explicit choice from Settings wins. Otherwise the first enabled
        channel for the platform is used, preferring the identifier that
        matches the platform's own name over a variant (instagram over
        instagram-standalone) so a creator with both connected gets the one
        Clips Kitty recommends.
        """
        if self._accounts is not None:
            return self._accounts
        chosen: dict[str, dict] = {}
        for row in self.client.integrations():
            platform = row["platform"]
            if not platform or row["disabled"]:
                continue
            best = chosen.get(platform)
            if best is None or (
                row["identifier"] == PREFERRED_IDENTIFIER.get(platform)
                and best["identifier"] != PREFERRED_IDENTIFIER.get(platform)
            ):
                chosen[platform] = row
        self._accounts = chosen
        return chosen

    def missing_for(self, platforms: list[str]) -> list[str]:
        accounts = self.accounts()
        return [p for p in platforms if p not in accounts]

    def start(
        self,
        video: Path,
        *,
        platforms: list[str],
        title: str,
        text: str,
        scheduled_for: str = "",
        overrides: dict[str, dict] | None = None,
        on_media=None,
        group: str = "",
        draft: bool = False,
    ) -> FanOutResult:
        """Upload the clip once, then create a post per destination.

        Nothing is reported as published here. Postiz answers with a post id
        per destination and delivers later, so every outcome starts at
        "queued" and `check` promotes it — the rule that a clip is never said
        to be published before the platform confirmed it.
        """
        from uuid import uuid4

        # The group id is ours, and Postiz echoes it inside the post. Without
        # one, a refresh (or a withdrawal) could not find the fan-out it came
        # from.
        group = group or uuid4().hex
        accounts = {
            p: self.accounts()[p] for p in platforms if p in self.accounts()
        }
        missing = [p for p in platforms if p not in accounts]
        if not accounts:
            raise NotConnected(
                "None of those platforms are connected in Postiz yet: "
                + ", ".join(PLATFORM_LABELS.get(p, p) for p in missing)
                + "."
            )
        if missing:
            raise NotConnected(
                "Not connected in Postiz: "
                + ", ".join(PLATFORM_LABELS.get(p, p) for p in missing)
                + ". Connect them in Postiz first."
            )

        # Validate every destination's settings BEFORE the upload: a missing
        # Pinterest board should not cost a 200 MB transfer first.
        for platform, account in accounts.items():
            build_settings(
                platform,
                identifier=str(account.get("identifier") or ""),
                title=title,
                overrides=(overrides or {}).get(platform) or {},
            )

        media = self.client.upload(video)
        if on_media is not None:
            on_media(media["id"])

        body = build_post(
            media=media,
            text=text,
            accounts=accounts,
            title=title,
            scheduled_for=scheduled_for,
            overrides=overrides,
            group=group,
            draft=draft,
        )
        created = self.client.create_post(body)
        by_integration = {
            str(row.get("integration") or ""): str(row.get("postId") or "")
            for row in created
        }
        outcomes: list[PlatformOutcome] = []
        for platform, account in accounts.items():
            post_id = by_integration.get(str(account["id"]), "")
            if post_id:
                outcomes.append(PlatformOutcome(platform, state="queued", post_id=post_id))
            else:
                outcomes.append(
                    PlatformOutcome(
                        platform,
                        state="failed",
                        error="Postiz did not return a post id for this platform.",
                    )
                )
        return FanOutResult(group, outcomes)

    def check(self, wanted: list[tuple[str, str]], *, start: str, end: str) -> FanOutResult:
        """What became of some posts, by asking Postiz for the window they sit in.

        `wanted` is (platform, post_id) pairs. The list endpoint has no
        single-post lookup, so this reads the range that covers them and
        matches ids — one request per refresh rather than one per post.
        """
        if not wanted:
            return FanOutResult("", [])
        rows = self.client.list_posts(start, end)
        found = {str(row.get("id") or ""): row for row in rows}
        outcomes: list[PlatformOutcome] = []
        for platform, post_id in wanted:
            row = found.get(post_id)
            if row is None:
                # Outside the window, or gone. Leave it alone rather than
                # inventing a state: the next refresh, or the creator, decides.
                continue
            state = STATE_MAP.get(str(row.get("state") or "").upper(), "")
            if not state:
                continue
            error = ""
            if state == "failed":
                error = _text(row.get("error")) or (
                    "Postiz reported an error publishing this post. Open Postiz "
                    "for the platform's own message."
                )
            outcomes.append(
                PlatformOutcome(
                    platform,
                    state=state,
                    post_id=post_id,
                    post_url=_text(row.get("releaseURL")) if state == "published" else "",
                    error=error[:300],
                )
            )
        return FanOutResult("", outcomes)
