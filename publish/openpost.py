"""OpenPost: a self-hosted publishing backend that runs natively on Windows.

OpenPost (https://github.com/getopenpost/openpost, AGPL-3.0) is the backend
Clips Kitty uses when nobody wants to install Docker. Its release ships a
single executable — ``openpost-server-windows-amd64.exe`` — that contains the
web app, the HTTP API, the background worker and SQLite. Started from a folder
with an ``.env`` beside it, it serves ``http://localhost:8080`` and publishes to
the connected social accounts. No WSL, no virtual machine, no container
runtime: the same reason Clips Kitty itself is a Windows app.

That is the whole difference from :mod:`publish.postiz`. Postiz needs
PostgreSQL, Redis and Temporal, and Temporal does not run on Windows outside a
container; OpenPost is one process.

The API surface used here is OpenPost's HTTP API v1 (``/api/v1``):

* ``GET    /ready``                                 — is the server up, is the database ok
* ``GET    /workspaces``                            — which workspace the token may use
* ``GET    /accounts?workspace_id=``                — the connected social accounts
* ``POST   /media/upload-session``                  — begin a streaming upload
* ``PUT    /media/upload-session/{id}/content``     — the bytes
* ``POST   /media/upload-session/{id}/complete``    — finish, get a media id
* ``POST   /publications``                          — create the post and its per-account renditions
* ``POST   /publications/{id}/publish-now``         — deliver it (or ``/schedule``)
* ``GET    /publications/{id}``                     — per-destination status and url
* ``POST   /publications/{id}/cancel``              — withdraw
* ``POST   /publications/{id}/retry-failed``        — retry only the destinations that failed

Four things the caller has to know, all of which differ from the Postiz client:

* **The API lives under ``/api/v1``** and the token is a real Bearer token
  (``Authorization: Bearer op_cli_...``). A token is created once in OpenPost
  under *Settings -> Personal -> Developer* and is bound to a workspace.
* **A post is a Publication, a destination is a Rendition.** One publication
  covers every chosen platform in a single request, and each rendition carries
  its own status, external id, url and error. That means a refresh is one
  request per publication instead of one per platform.
* **Writes are protected by revisions.** Publishing, cancelling or retrying
  sends ``expected_revision`` read from the current publication; a stale value
  is answered with 409 rather than a lost update. The client re-reads and
  retries with the fresh revision.
* **A queued publication is not a published post.** ``publish-now`` queues
  work and answers with a job id. Only a rendition whose status is
  ``published`` is reported as published, which is the rule the rest of the
  publishing layer is built on.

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
from publish.multipart import encode as _encode_multipart  # noqa: F401  (parity with postiz)

TIMEOUT = 30
UPLOAD_TIMEOUT = 1800

# OpenPost caps a single media upload; the number is per instance and can be
# raised by its operator, so an over-size clip is compressed rather than
# refused. Above this we shrink to fit before the upload starts.
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

API_SUFFIX = "/api/v1"
LOCAL_URL = "http://localhost:8080"

PLATFORM_LABELS = {
    "youtube": "YouTube",
    "instagram": "Instagram",
    "tiktok": "TikTok",
    "x": "X",
    "facebook": "Facebook",
    "threads": "Threads",
    "linkedin": "LinkedIn",
    "bluesky": "Bluesky",
    "pinterest": "Pinterest",
    "mastodon": "Mastodon",
    "telegram": "Telegram",
    "discord": "Discord",
    "reddit": "Reddit",
    "peertube": "PeerTube",
    "pixelfed": "Pixelfed",
    "lemmy": "Lemmy",
    "piefed": "PieFed",
}

# The platforms Clips Kitty offers in the picker. OpenPost supports more; these
# are the ones a short clip is published to.
VIDEO_PLATFORMS = (
    "youtube",
    "tiktok",
    "instagram",
    "facebook",
    "x",
    "threads",
    "linkedin",
    "bluesky",
)


class OpenPostError(PublishError):
    """An OpenPost failure that is not one of the shared classes."""


def _detail(payload, body: str) -> str:
    """OpenPost answers errors as RFC 7807 problem+json.

    ``detail`` carries the sentence a person can act on, and ``errors`` carries
    per-field failures. Both are flattened into one readable line, because the
    caller shows this in a table cell.
    """
    if isinstance(payload, dict):
        parts: list[str] = []
        for key in ("detail", "title", "message", "error"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
        rows = payload.get("errors")
        if isinstance(rows, list):
            for row in rows[:3]:
                if not isinstance(row, dict):
                    continue
                where = str(row.get("location") or "").strip()
                message = str(row.get("message") or "").strip()
                if message:
                    parts.append(f"{where}: {message}" if where else message)
        if parts:
            return "; ".join(parts)[:500]
    return (body or "").strip()[:500]


def _classify(status: int, payload, body: str) -> PublishError:
    detail = _detail(payload, body)
    lowered = detail.lower()

    if status == 401:
        return AuthRequired(
            "OpenPost did not accept that API token. Create a new one in "
            "OpenPost under Settings -> Personal -> Developer, then paste it "
            "into Settings -> Publishing.",
            detail=detail,
        )
    if status == 403:
        return AuthRequired(
            "That token works, but it cannot reach this workspace. Check the "
            "token was created for this workspace and has the api:write scope.",
            detail=detail,
        )
    if status == 404:
        return NotConnected(
            "OpenPost does not know that post or account any more. Reload "
            "Settings -> Publishing and check the account is still connected.",
            detail=detail,
        )
    # A post with no rendition cannot be queued; OpenPost answers 503 for it.
    # Reporting a retryable server error there would hide the real fix, which
    # is connecting an account.
    if "no destinations" in lowered or "has no destination" in lowered:
        return NotConnected(
            "OpenPost has no connected account for that platform, so there was "
            "nothing to publish to. Connect the account in OpenPost first.",
            detail=detail,
        )
    if status == 409:
        err = OpenPostError(
            "OpenPost rejected this because the post changed since it was "
            "read. It will be re-read and retried.",
            detail=detail,
        )
        err.retryable = True
        return err
    if status == 429:
        return RateLimited(
            "OpenPost asked us to slow down. This clip stays queued and is "
            "retried automatically.",
            detail=detail,
        )
    if status == 413:
        return OpenPostError(
            "OpenPost refused the clip as too large. Raise its upload limit, "
            "or shorten the clip.",
            detail=detail,
        )
    if status == 422:
        return OpenPostError(
            f"OpenPost could not accept that request. {detail}",
            detail=detail,
        )
    if status >= 500:
        err = OpenPostError(
            "OpenPost had a server error. It will be retried.",
            detail=detail,
        )
        err.retryable = True
        return err
    if "quota" in lowered or "plan" in lowered:
        return QuotaExceeded(f"OpenPost refused the post. {detail}", detail=detail)
    return OpenPostError(f"OpenPost rejected the request. {detail}", detail=detail)


def _problem_message(body: str) -> str:
    """A one-line message from a response body that may not be JSON.

    When the binary is not running at all, the socket error is the useful
    thing; when a proxy answers instead, the HTML is not. Keep it short.
    """
    text = (body or "").strip()
    if not text:
        return ""
    if text.startswith("<"):
        return "The server answered with a web page instead of the OpenPost API."
    return text[:300]


def normalize_base_url(value: str) -> str:
    """The instance root, from whatever a person pasted.

    Accepts ``http://localhost:8080``, the API root
    ``http://localhost:8080/api/v1``, and a public origin behind a proxy.
    Returns the scheme, host and any path prefix, because OpenPost may be
    mounted under one.
    """
    text = (value or "").strip()
    if not text:
        raise OpenPostError("Enter the address of your OpenPost instance.")
    if "://" not in text:
        text = "http://" + text
    parsed = urllib.parse.urlsplit(text)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise OpenPostError(
            "That does not look like a web address. It should look like "
            "http://localhost:8080"
        )
    if parsed.username or parsed.password:
        raise OpenPostError("Leave the username and password out of the address.")
    if parsed.query or parsed.fragment:
        raise OpenPostError("Leave anything after the address out — just the host and port.")

    path = parsed.path.rstrip("/")
    if path.endswith(API_SUFFIX):
        path = path[: -len(API_SUFFIX)]
    return f"{parsed.scheme}://{parsed.netloc}{path}"


def api_base(root: str) -> str:
    """The API root under an instance root."""
    return root.rstrip("/") + API_SUFFIX


def _human_bytes(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size // (1024 * 1024)} MB"
    return f"{max(1, size // 1024)} KB"


def _shrink_for_upload(video: Path, output: Path, max_bytes: int) -> None:
    """Encode the whole clip under `max_bytes`, with headroom for audio.

    The same approach the Postiz client uses, and for the same reason: Clips
    Kitty already ships FFmpeg, and re-encoding locally is cheaper than telling
    the creator to shorten a clip the pipeline just made.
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
                "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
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
        raise OpenPostError(failure) from e
    raise OpenPostError(failure)


# OpenPost ids are UUIDs, slugs and op_cli_ token prefixes. Anything else is a
# caller bug, and the check keeps an id from walking the request off its route.
_ID_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _safe_id(value: str) -> str:
    value = (value or "").strip()
    if not _ID_SHAPE.fullmatch(value):
        raise OpenPostError("That does not look like an OpenPost id.")
    return urllib.parse.quote(value, safe="")


class OpenPostClient:
    """Everything Clips Kitty needs from one OpenPost instance.

    The token lives here and is never returned by any method, the same rule the
    other provider clients follow.
    """

    def __init__(self, base_url: str, api_key: str = "", *, workspace_id: str = ""):
        self.root = normalize_base_url(base_url)
        self.api = api_base(self.root)
        self._key = (api_key or "").strip()
        self.workspace_id = (workspace_id or "").strip()

    # ---- transport -------------------------------------------------------

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        raw_body: bytes | None = None,
        content_type: str = "",
        timeout: int = TIMEOUT,
        idempotency_key: str = "",
        auth: bool = True,
    ):
        if auth and not self._key:
            raise NotConnected(
                "No OpenPost API token is set. Add one under Settings -> Publishing."
            )
        url = self.api + path
        if params:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v not in (None, "")}
            )
        headers = {"Accept": "application/json"}
        data = None
        if auth:
            headers["Authorization"] = f"Bearer {self._key}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if raw_body is not None:
            data = raw_body
            if content_type:
                headers["Content-Type"] = content_type
        elif json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
                if not body.strip():
                    return resp.status, None
                try:
                    return resp.status, json.loads(body)
                except ValueError:
                    return resp.status, body
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            payload = None
            try:
                payload = json.loads(body)
            except ValueError:
                payload = None
            raise _classify(e.code, payload, body) from None
        except urllib.error.URLError as e:
            reason = getattr(e, "reason", e)
            text = str(reason)
            if "refused" in text.lower() or "actively refused" in text.lower():
                raise NotConnected(
                    "OpenPost is not running at "
                    f"{self.root}. Start it from Settings -> Publishing, or "
                    "start it yourself and reload.",
                    detail=text[:300],
                ) from None
            raise OpenPostError(
                f"Could not reach OpenPost at {self.root}. {_problem_message(text)}",
                detail=text[:300],
            ) from None
        except TimeoutError:
            err = OpenPostError("OpenPost did not answer in time. It will be retried.")
            err.retryable = True
            raise err from None

    # ---- discovery -------------------------------------------------------

    def ready(self) -> dict:
        """The readiness document. Works without a token, by design."""
        status, payload = self._request("GET", "/ready", auth=False)
        if isinstance(payload, dict):
            return payload
        return {"status": str(payload or ""), "database": ""}

    def probe(self) -> dict:
        """Is this an OpenPost, and does the token reach its workspaces?

        Returns ``{"ready": bool, "database": str, "workspaces": [...]}`` and
        never raises for the expected states (server down, token wrong) —
        Settings needs to show those, not a traceback. ``GET /auth/me`` is
        deliberately not used: it answers only to a browser session, so an API
        token would look broken.
        """
        result: dict = {"ready": False, "database": "", "workspaces": []}
        try:
            doc = self.ready()
        except PublishError:
            return result
        result["ready"] = str(doc.get("status") or "") == "ready"
        result["database"] = str(doc.get("database") or "")
        try:
            result["workspaces"] = self.workspaces()
        except PublishError as e:
            result["token_error"] = str(e)[:300]
        return result

    def workspaces(self) -> list[dict]:
        status, payload = self._request("GET", "/workspaces")
        rows = payload if isinstance(payload, list) else []
        return [
            {"id": str(w.get("id") or ""), "name": str(w.get("name") or "")}
            for w in rows
            if isinstance(w, dict) and w.get("id")
        ]

    def resolve_workspace(self) -> str:
        """The workspace id to use: the configured one, else the only one.

        A token may reach several workspaces. Guessing which one holds the
        social accounts would publish to the wrong place, so an ambiguous
        answer is refused and Settings asks for a choice.
        """
        if self.workspace_id:
            return self.workspace_id
        rows = self.workspaces()
        if len(rows) == 1:
            return rows[0]["id"]
        if not rows:
            raise NotConnected(
                "That OpenPost token cannot list any workspace. Create the token "
                "for the workspace your accounts are connected to."
            )
        raise OpenPostError(
            "That token can reach more than one OpenPost workspace. Choose one "
            "under Settings -> Publishing."
        )

    def accounts(self, workspace_id: str = "") -> list[dict]:
        """The connected social accounts, normalized to our own shape."""
        ws = workspace_id or self.resolve_workspace()
        status, payload = self._request("GET", "/accounts", params={"workspace_id": ws})
        rows = payload if isinstance(payload, list) else []
        accounts: list[dict] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("is_active") is False:
                continue
            platform = str(row.get("platform") or "").strip().lower()
            account_id = str(row.get("id") or "").strip()
            if not platform or not account_id:
                continue
            accounts.append(
                {
                    "id": account_id,
                    "platform": platform,
                    "username": str(
                        row.get("account_username") or row.get("alias") or ""
                    ),
                    "name": str(row.get("alias") or row.get("account_username") or ""),
                    "avatar": str(row.get("account_avatar_url") or ""),
                    "kind": str(row.get("account_kind") or ""),
                }
            )
        return accounts

    def providers(self, workspace_id: str = "") -> list[dict]:
        """Which platforms this instance can connect, and whether setup is done.

        Used by Settings to explain "connect YouTube first" instead of showing
        a raw 422 when a platform has no provider app configured.
        """
        ws = workspace_id or self.resolve_workspace()
        status, payload = self._request(
            "GET", "/accounts/providers", params={"workspace_id": ws}
        )
        rows = payload if isinstance(payload, list) else []
        return [row for row in rows if isinstance(row, dict)]

    # ---- media -----------------------------------------------------------

    def upload(self, video: Path, *, max_bytes: int = MAX_UPLOAD_BYTES) -> dict:
        """Put the clip in OpenPost's media library, once per fan-out.

        Three steps, because the server streams the bytes to disk instead of
        buffering a 200 MB multipart body: create a session, PUT the content,
        complete it. The returned ``id`` is what a rendition points at.
        """
        source = Path(video)
        upload_path = source
        temp: tempfile.TemporaryDirectory | None = None
        if max_bytes and source.stat().st_size > max_bytes:
            temp = tempfile.TemporaryDirectory(prefix="ck-openpost-")
            upload_path = Path(temp.name) / "clip.mp4"
            _shrink_for_upload(source, upload_path, max_bytes)

        try:
            size = upload_path.stat().st_size
            status, session = self._request(
                "POST",
                "/media/upload-session",
                json_body={
                    "workspace_id": self.resolve_workspace(),
                    "filename": upload_path.name,
                    "mime_type": "video/mp4",
                    "size": size,
                    "asset_kind": "library",
                    "retention_class": "temporary",
                },
            )
            if not isinstance(session, dict):
                raise OpenPostError("OpenPost did not return an upload session.")
            media_id = str(session.get("media_id") or session.get("id") or "")
            upload = session.get("upload") if isinstance(session.get("upload"), dict) else {}
            if not media_id:
                raise OpenPostError("OpenPost did not return a media id.")
            if session.get("deduped"):
                # The same bytes are already in the library; nothing to send.
                return {"id": media_id, "url": str(session.get("url") or "")}

            target = str(upload.get("url") or f"/media/upload-session/{media_id}/content")
            headers = upload.get("headers") if isinstance(upload.get("headers"), dict) else {}
            content_type = str(headers.get("Content-Type") or "video/mp4")
            with open(upload_path, "rb") as handle:
                http_req = urllib.request.Request(
                    self.root + target if target.startswith("/") else target,
                    data=handle.read(),
                    method=str(upload.get("method") or "PUT").upper(),
                    headers={
                        "Authorization": f"Bearer {self._key}",
                        "Content-Type": content_type,
                    },
                )
                try:
                    with urllib.request.urlopen(http_req, timeout=UPLOAD_TIMEOUT) as resp:
                        resp.read()
                except urllib.error.HTTPError as e:
                    body = e.read().decode("utf-8", "replace")
                    payload = None
                    try:
                        payload = json.loads(body)
                    except ValueError:
                        payload = None
                    raise _classify(e.code, payload, body) from None

            status, done = self._request(
                "POST",
                f"/media/upload-session/{_safe_id(media_id)}/complete",
                json_body={"workspace_id": self.resolve_workspace()},
            )
            row = done if isinstance(done, dict) else {}
            return {
                "id": str(row.get("id") or media_id),
                "url": str(row.get("url") or ""),
                "mime_type": str(row.get("mime_type") or "video/mp4"),
                "size": int(row.get("size") or size),
            }
        finally:
            if temp is not None:
                temp.cleanup()

    # ---- publications ----------------------------------------------------

    def create_publication(self, body: dict, *, idempotency_key: str = "") -> dict:
        status, payload = self._request(
            "POST", "/publications", json_body=body, idempotency_key=idempotency_key
        )
        if not isinstance(payload, dict) or not payload.get("id"):
            raise OpenPostError("OpenPost did not return the created post.")
        return payload

    def publication(self, publication_id: str) -> dict:
        status, payload = self._request(
            "GET",
            f"/publications/{_safe_id(publication_id)}",
            params={"workspace_id": self.resolve_workspace()},
        )
        return payload if isinstance(payload, dict) else {}

    def list_publications(self, *, limit: int = 50, status: str = "") -> list[dict]:
        _, payload = self._request(
            "GET",
            "/publications",
            params={
                "workspace_id": self.resolve_workspace(),
                "limit": limit,
                "status": status,
            },
        )
        rows = payload if isinstance(payload, list) else []
        return [row for row in rows if isinstance(row, dict)]

    def _revision(self, publication_id: str) -> int:
        row = self.publication(publication_id)
        try:
            return int(row.get("revision") or 0)
        except (TypeError, ValueError):
            raise OpenPostError("OpenPost did not report the post's revision.") from None

    def publish_now(self, publication_id: str, *, revision: int | None = None,
                    idempotency_key: str = "") -> dict:
        """Deliver it now. Queues the work; nothing is published yet."""
        rev = self._revision(publication_id) if revision is None else int(revision)
        _, payload = self._request(
            "POST",
            f"/publications/{_safe_id(publication_id)}/publish-now",
            json_body={"expected_revision": rev},
            idempotency_key=idempotency_key,
        )
        return payload if isinstance(payload, dict) else {}

    def schedule(self, publication_id: str, *, revision: int | None = None) -> dict:
        """Queue it for the ``scheduled_at`` on the publication."""
        rev = self._revision(publication_id) if revision is None else int(revision)
        _, payload = self._request(
            "POST",
            f"/publications/{_safe_id(publication_id)}/schedule",
            json_body={"expected_revision": rev},
        )
        return payload if isinstance(payload, dict) else {}

    def cancel(self, publication_id: str, *, revision: int | None = None) -> dict:
        rev = self._revision(publication_id) if revision is None else int(revision)
        _, payload = self._request(
            "POST",
            f"/publications/{_safe_id(publication_id)}/cancel",
            json_body={"expected_revision": rev},
        )
        return payload if isinstance(payload, dict) else {}

    def retry_failed(self, publication_id: str) -> dict:
        _, payload = self._request(
            "POST", f"/publications/{_safe_id(publication_id)}/retry-failed", json_body={}
        )
        return payload if isinstance(payload, dict) else {}

    def delete(self, publication_id: str) -> None:
        self._request(
            "DELETE",
            f"/publications/{_safe_id(publication_id)}",
            params={"workspace_id": self.resolve_workspace()},
        )

    # ---- the route contract ---------------------------------------------
    # server/postiz_api.py mounts one set of routes over either backend, so the
    # client it talks to has to answer the same four calls a Postiz client does.
    # These are thin, honest aliases, not a second implementation.

    def is_connected(self) -> bool:
        """Does the token reach this instance? Used by the connection test."""
        try:
            doc = self.probe()
        except PublishError:
            return False
        return bool(doc.get("ready")) and not doc.get("token_error")

    def integrations(self) -> list[dict]:
        """Connected accounts, in the shape the publishing panel renders.

        The names are Postiz's (`identifier`, `profile`, `picture`); the values
        are OpenPost's. Mapping here keeps the renderer and the routes free of
        "which backend is this" branching.
        """
        rows = []
        for account in self.accounts():
            rows.append(
                {
                    "id": account["id"],
                    "name": account["name"] or account["username"] or account["platform"],
                    "identifier": account["platform"],
                    "platform": account["platform"],
                    "profile": account["username"],
                    "picture": account["avatar"],
                    "disabled": False,
                    "customer": account.get("kind", ""),
                }
            )
        return rows

    def connect_url(self) -> str:
        """Where a creator connects an account: OpenPost's own UI."""
        return self.root.rstrip("/") + "/"

    def delete_post(self, post_id: str) -> None:
        """Withdraw a queued publication."""
        self.cancel(post_id, revision=self._revision(post_id))

    def job(self, job_id: str) -> dict:
        _, payload = self._request("GET", f"/jobs/{_safe_id(job_id)}")
        return payload if isinstance(payload, dict) else {}


# OpenPost's own vocabulary (apps/server/internal/models/models.go): a rendition
# is draft -> ready -> scheduled -> publishing -> published | failed. Only the
# last two are final, and only `published` is ever reported as published.
STATE_MAP = {
    "DRAFT": "failed",
    "READY": "queued",
    "SCHEDULED": "queued",
    "PUBLISHING": "processing",
    "PUBLISHED": "published",
    "FAILED": "failed",
}


def build_publication(
    *,
    workspace_id: str,
    media_id: str,
    accounts: dict[str, dict],
    title: str,
    text: str,
    scheduled_for: str = "",
) -> dict:
    """The POST /publications body for one clip and its destinations.

    `social_account_ids` selects the destinations and `renditions` gives each
    one its own body and media, so a platform that wants a shorter caption can
    have one later without a second upload. Both are sent: the server derives
    missing renditions from the account list, and sending them explicitly is
    what makes the per-destination text possible at all.
    """
    if not accounts:
        raise NotConnected("No OpenPost account was selected for that platform.")

    renditions = [
        {
            "social_account_id": str(account["id"]),
            "title": title[:300],
            "body": text,
            "media": [{"media_id": media_id, "role": "attachment"}],
        }
        for account in accounts.values()
    ]
    body: dict = {
        "workspace_id": workspace_id,
        "title": title[:300] or "Clips Kitty clip",
        "content_profile": "short_video",
        "creation_preset": "short_video",
        "source_text": text,
        "media": [{"media_id": media_id, "role": "attachment"}],
        "social_account_ids": [str(account["id"]) for account in accounts.values()],
        "renditions": renditions,
    }
    if scheduled_for:
        body["scheduled_at"] = scheduled_for
    return body


class OpenPostPublisher:
    """Upload one clip, fan it out to the chosen platforms.

    One publication covers every destination, so a fan-out is a single upload
    and a single create request. Refreshing is one read per publication, and
    each rendition inside it says what happened on its own platform.
    """

    name = "openpost"

    def __init__(self, client: OpenPostClient, accounts: dict[str, dict] | None = None):
        self.client = client
        self._accounts = accounts

    def accounts(self) -> dict[str, dict]:
        """The account used per platform.

        An explicit choice from Settings wins; otherwise the first active
        account for the platform is used. Two accounts on one platform is a
        real setup (a personal and a brand channel), which is why the account
        map exists at all.
        """
        if self._accounts is not None:
            return self._accounts
        chosen: dict[str, dict] = {}
        for row in self.client.accounts():
            platform = row["platform"]
            chosen.setdefault(platform, row)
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
        """Upload once, create one publication, queue it for every destination.

        Nothing is reported as published here. OpenPost accepts the work and
        answers with a job; delivery happens in its worker, so every outcome
        starts at "queued" and `check` promotes it — a clip is never said to be
        published before the platform confirmed it.
        """
        from uuid import uuid4

        group = group or uuid4().hex
        available = self.accounts()
        missing = [p for p in platforms if p not in available]
        if missing:
            raise NotConnected(
                "Not connected in OpenPost: "
                + ", ".join(PLATFORM_LABELS.get(p, p) for p in missing)
                + ". Connect them in OpenPost first."
            )
        accounts = {p: available[p] for p in platforms}

        workspace_id = self.client.resolve_workspace()
        media = self.client.upload(video)
        if on_media is not None:
            on_media(media["id"])

        body = build_publication(
            workspace_id=workspace_id,
            media_id=media["id"],
            accounts=accounts,
            title=title,
            text=text,
            scheduled_for=scheduled_for,
        )
        publication = self.client.create_publication(body, idempotency_key=group)
        publication_id = str(publication["id"])

        if draft:
            # A draft is not queued, and must not look queued: the creator has
            # to open OpenPost and send it.
            return FanOutResult(
                publication_id,
                [
                    PlatformOutcome(
                        platform,
                        state="failed",
                        error=(
                            "Saved as a draft in OpenPost. Open OpenPost to send it, "
                            "or publish again with drafts turned off."
                        ),
                    )
                    for platform in accounts
                ],
            )

        try:
            if scheduled_for:
                self.client.schedule(publication_id)
            else:
                self.client.publish_now(publication_id)
        except OpenPostError as e:
            # The publication exists but was not queued. Report it against
            # every destination with the server's own words, rather than
            # leaving rows queued for something that will never run.
            return FanOutResult(
                publication_id,
                [
                    PlatformOutcome(platform, state="failed", error=str(e)[:300])
                    for platform in accounts
                ],
            )

        return FanOutResult(
            publication_id,
            [
                PlatformOutcome(platform, state="queued", post_id=publication_id)
                for platform in accounts
            ],
        )

    def check(self, wanted: list[tuple[str, str]], *, start: str = "", end: str = "") -> FanOutResult:
        """What became of some posts, one read per publication.

        `wanted` is (platform, publication id) pairs, because a fan-out is one
        publication. A publication that cannot be read is left alone rather
        than reported: the next refresh, or the creator, decides.
        """
        if not wanted:
            return FanOutResult("", [])

        by_publication: dict[str, list[str]] = {}
        for platform, publication_id in wanted:
            if publication_id:
                by_publication.setdefault(publication_id, []).append(platform)

        outcomes: list[PlatformOutcome] = []
        for publication_id, platforms in by_publication.items():
            try:
                row = self.client.publication(publication_id)
            except PublishError:
                continue
            if not row:
                continue
            renditions = row.get("renditions") or []
            by_platform: dict[str, dict] = {}
            for rendition in renditions:
                if not isinstance(rendition, dict):
                    continue
                platform = str(rendition.get("platform") or "")
                if platform and platform not in by_platform:
                    by_platform[platform] = rendition
            for platform in platforms:
                rendition = by_platform.get(platform)
                if rendition is None:
                    continue
                state = STATE_MAP.get(str(rendition.get("status") or "").upper(), "")
                if not state:
                    continue
                error = ""
                if state == "failed":
                    error = str(rendition.get("error_message") or "").strip() or (
                        "OpenPost reported an error publishing this post. "
                        "Open OpenPost for the platform's own message."
                    )
                outcomes.append(
                    PlatformOutcome(
                        platform,
                        state=state,
                        post_id=publication_id,
                        post_url=(
                            str(rendition.get("external_url") or "")
                            if state == "published"
                            else ""
                        ),
                        error=error[:300],
                    )
                )
        return FanOutResult("", outcomes)

    def retry_failed(self, publication_id: str) -> dict:
        """Ask OpenPost to retry only the destinations that failed."""
        return self.client.retry_failed(publication_id)

    def withdraw(self, publication_id: str) -> None:
        """Cancel a queued publication. A published post is not deleted here.

        Removing a post from a social network is the platform's own decision
        and its own call; Clips Kitty only stops work that has not run.
        """
        try:
            self.client.cancel(publication_id)
        except PublishError:
            self.client.delete(publication_id)

