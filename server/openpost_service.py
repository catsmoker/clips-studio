"""Publishing through a locally-run OpenPost, with no Docker anywhere.

This is the Windows-native sibling of :mod:`server.postiz_service`. It stores
its own settings and token, but the queue, the retry backoff, the schedule
maths, the history and the "was this clip already sent" guard are the *same*
code — they are imported from ``postiz_service`` and handed an OpenPost
publisher. One implementation of "a clip becomes rows that end in published or
failed" is the point; a second copy would drift the first time either changed.

What is genuinely different, and therefore lives here:

* the address (``http://localhost:8080`` by default, and a workspace id);
* the credential — a bearer API token with a workspace scope, not a bare key;
* accounts are ``/accounts`` rows with a uuid, not Postiz integrations;
* readiness comes from ``GET /ready`` plus the workspace list.

Nothing in this module is required for the rest of the app to run: with no
token and no server, every call answers "not connected" and the UI says so.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from core import secrets
from server import postiz_service as queue

SETTINGS_KEY = "openpost"
KEY_SECRET = "openpost_token"

# Where the bundled binary listens. 8080 is OpenPost's own default; the stack
# manager can move it and this is then overridden by the saved setting.
DEFAULT_BASE_URL = "http://localhost:8080"

DEFAULTS = {
    "enabled": False,
    "base_url": DEFAULT_BASE_URL,
    # Which workspace the token is bound to. Empty means "the only one the
    # token can see", and an ambiguous answer is an error rather than a guess.
    "workspace_id": "",
    "workspace_name": "",
    # platform -> account id, from the account picker. Empty means "the first
    # active account for that platform".
    "accounts": {},
    "platforms": [],
    "common_description": "",
    "max_upload_mb": 512,
    "last_seen_at": "",
    "last_seen_name": "",
    # "local" when Clips Kitty starts the bundled binary, "remote" when the
    # creator points at an instance they already run.
    "mode": "local",
}


def load_settings(db) -> dict:
    try:
        stored = json.loads(db.get_flag(SETTINGS_KEY, "") or "{}")
    except (ValueError, TypeError):
        stored = {}
    merged = {**DEFAULTS, **(stored if isinstance(stored, dict) else {})}
    if not isinstance(merged.get("accounts"), dict):
        merged["accounts"] = {}
    if not isinstance(merged.get("platforms"), list):
        merged["platforms"] = []
    return merged


def save_settings(db, patch: dict) -> dict:
    current = load_settings(db)
    for key, value in (patch or {}).items():
        if key in DEFAULTS and value is not None:
            current[key] = value
    db.set_flag(SETTINGS_KEY, json.dumps(current))
    return current


def is_enabled(db, data_dir: Path | None = None) -> bool:
    """Enabled means "switched on and holding a token".

    The routes call this without a data directory to ask the cheaper question,
    which is why the key check is skipped when none is given.
    """
    if not load_settings(db).get("enabled"):
        return False
    return has_key(data_dir) if data_dir is not None else True


# ---- the API token ---------------------------------------------------------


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


# ---- client and publisher --------------------------------------------------


def make_client(data_dir: Path, base_url: str = "", workspace_id: str = ""):
    from publish.openpost import OpenPostClient

    return OpenPostClient(
        base_url or DEFAULT_BASE_URL,
        load_key(Path(data_dir)),
        workspace_id=workspace_id,
    )


def client_from_settings(db, data_dir: Path):
    settings = load_settings(db)
    return make_client(
        data_dir,
        settings.get("base_url") or DEFAULT_BASE_URL,
        str(settings.get("workspace_id") or ""),
    )


def max_upload_bytes(db) -> int:
    try:
        mb = int(load_settings(db).get("max_upload_mb") or 512)
    except (TypeError, ValueError):
        mb = 512
    return max(16, min(4096, mb)) * 1024 * 1024


def resolve_accounts(db, client) -> dict:
    """The OpenPost account used per platform, honouring the creator's choice.

    A saved id is only used while it still exists and is still active: a
    disconnected account would otherwise fail every publish with an unknown-id
    error instead of falling back to the account that is actually there.
    """
    saved = load_settings(db).get("accounts") or {}
    live: dict[str, list[dict]] = {}
    for row in client.accounts():
        live.setdefault(row["platform"], []).append(row)

    chosen: dict[str, dict] = {}
    for platform, rows in live.items():
        wanted = str(saved.get(platform) or "")
        match = next((r for r in rows if r["id"] == wanted), None) if wanted else None
        chosen[platform] = match or rows[0]
    return chosen


def make_publisher(db, data_dir: Path):
    from publish.openpost import OpenPostPublisher

    client = client_from_settings(db, data_dir)
    return OpenPostPublisher(client, resolve_accounts(db, client))


# ---- status ----------------------------------------------------------------


def instance_name(root: str) -> str:
    """A short label for "which instance am I pointed at" in the panel."""
    try:
        from urllib.parse import urlsplit

        host = urlsplit(root).netloc or root
    except ValueError:
        host = root
    return host or DEFAULT_BASE_URL


def health(db, data_dir: Path, *, probe: bool = False) -> dict:
    """Is the server there, does it accept the token, which accounts exist.

    Same shape as `postiz_service.health` because the same route and the same
    panel render it. Without `probe` it answers from saved settings only, so a
    five-second poll cannot hammer a laptop running a 490 MB server.
    """
    settings = load_settings(db)
    base_url = settings.get("base_url") or DEFAULT_BASE_URL
    out = {
        "reachable": False,
        "authorised": False,
        "base_url": base_url,
        "accounts": 0,
        "platforms": [],
        "last_seen_at": settings.get("last_seen_at") or "",
        "last_seen_name": settings.get("last_seen_name") or "",
        "error": "",
    }
    if not probe:
        return out
    if not has_key(data_dir):
        out["error"] = "No API token yet."
        return out
    try:
        client = client_from_settings(db, data_dir)
        doc = client.probe()
        out["reachable"] = bool(doc.get("ready"))
        if not out["reachable"]:
            out["error"] = "OpenPost is running but does not report ready yet."
            return out
        if doc.get("token_error"):
            out["error"] = str(doc["token_error"])[:300]
            return out
        rows = client.integrations()
        out["authorised"] = True
        out["accounts"] = len(rows)
        out["platforms"] = sorted(
            {r["platform"] for r in rows if r["platform"] and not r["disabled"]}
        )
        out["last_seen_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        out["last_seen_name"] = instance_name(base_url)
        out["workspaces"] = doc.get("workspaces", [])
        save_settings(
            db,
            {
                "last_seen_at": out["last_seen_at"],
                "last_seen_name": out["last_seen_name"],
            },
        )
    except Exception as e:
        out["error"] = getattr(e, "message", "") or str(e)[:300]
    return out


def status_payload(db, data_dir: Path) -> dict:
    """What the renderer is allowed to know. The token is never in it."""
    settings = load_settings(db)
    base_url = settings.get("base_url") or DEFAULT_BASE_URL
    return {
        "enabled": bool(settings.get("enabled")),
        "has_key": has_key(data_dir),
        "key_tail": key_tail(data_dir),
        "base_url": base_url,
        "instance": instance_name(base_url),
        "accounts": settings.get("accounts") or {},
        "platforms": settings.get("platforms") or [],
        "common_description": settings.get("common_description") or "",
        "max_upload_mb": int(settings.get("max_upload_mb") or 512),
        "last_seen_at": settings.get("last_seen_at") or "",
        "last_seen_name": settings.get("last_seen_name") or "",
        "storage": secrets.backend_name(),
        # OpenPost-specific, and ignored by a Postiz panel.
        "workspace_id": settings.get("workspace_id") or "",
        "workspace_name": settings.get("workspace_name") or "",
        "mode": settings.get("mode") or "local",
        "backend": "openpost",
    }


# ---- publishing ------------------------------------------------------------


def publish_clips(db, data_dir: Path, **kwargs) -> dict:
    """The shared publish loop, with OpenPost as the thing that sends.

    Same signature and same return shape as ``postiz_service.publish_clips``,
    because the routes and the worker treat backends alike.
    """
    publisher = make_publisher(db, data_dir)
    kwargs.pop("publisher", None)
    return queue.publish_clips(
        db, data_dir, publisher=publisher, provider="openpost", **kwargs
    )


def refresh_in_flight(db, data_dir: Path, *, limit: int = 60) -> dict:
    try:
        publisher = make_publisher(db, data_dir)
    except Exception:
        return {"checked": 0, "updated": 0, "still_waiting": 0, "failed": 1}
    return queue.refresh_in_flight(db, data_dir, limit=limit, publisher=publisher)


def refresh_clip(db, data_dir: Path, clip_id: int) -> dict:
    return queue.refresh_clip(db, data_dir, clip_id, publisher=make_publisher(db, data_dir))


def retry_failed(db, data_dir: Path, *, clip_ids=None, platforms=None, once: bool = True) -> dict:
    return queue.retry_failed(
        db,
        data_dir,
        clip_ids=clip_ids,
        platforms=platforms,
        once=once,
        publisher=make_publisher(db, data_dir),
        provider="openpost",
    )


def auto_retry(db, data_dir: Path, *, limit: int = 20) -> dict:
    return queue.auto_retry(
        db, data_dir, limit=limit, publisher=make_publisher(db, data_dir),
        provider="openpost",
    )


def drafts(db, data_dir: Path, *, limit: int = 25) -> list[dict]:
    """Publications sitting in OpenPost as drafts, for the "finish it there" list."""
    client = client_from_settings(db, data_dir)
    rows = client.list_publications(limit=limit, status="draft")
    return [
        {
            "id": str(row.get("id") or ""),
            "title": str(row.get("title") or ""),
            "created_at": str(row.get("created_at") or ""),
            "status": str(row.get("status") or ""),
        }
        for row in rows
    ]


def withdraw(db, data_dir: Path, post_id: str) -> dict:
    """Stop a queued publication. Published posts are the platform's to remove."""
    from publish.openpost import OpenPostPublisher

    publisher = OpenPostPublisher(client_from_settings(db, data_dir))
    publisher.withdraw(post_id)
    return {"withdrawn": post_id}


# ---- the facade the routes use --------------------------------------------
# Shared publishing machinery, taken from the module that already implements
# it. Re-exported rather than reimplemented so both backends walk through the
# same queue, the same backoff and the same "already sent" guard.
already_sent = queue.already_sent
record_outcomes = queue.record_outcomes
schedule_times = queue.schedule_times
first_slot_at = queue.first_slot_at
upcoming = queue.upcoming
history = queue.history
pending_posts = queue.pending_posts
in_flight = queue.in_flight
committed_times = queue.committed_times
reconcile_sending = queue.reconcile_sending
backoff_seconds = queue.backoff_seconds

PROVIDER_NAME = "openpost"

from publish.openpost import PLATFORM_LABELS, VIDEO_PLATFORMS, normalize_base_url  # noqa: E402,F401
