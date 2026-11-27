"""HTTP routes for publishing through a self-hosted Postiz.

Mirrors server/uploadpost_api.py: same route shapes, same rules, same
`clip_publishes` table underneath, so the renderer talks to whichever provider
is switched on without caring which it is. Installed with one call from
create_app().

The rules that hold everywhere here:

* A switched-off feature 404s and /postiz/status says only `{"enabled": false}`.
  Off should read as absent. Setup routes (status, key, backend) always answer,
  because they are what turns it on.
* **The API key never leaves the backend.** The UI gets `has_key` and four
  characters. Errors go through redact().
* Nothing is reported as published before Postiz says the platform confirmed
  it: a created post is "queued" until a refresh reads PUBLISHED.
"""

import threading
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from publish.errors import PublishError
from server import postiz_service, publishing_backend
from server.feedback import redact


class KeyIn(BaseModel):
    api_key: str = ""
    # The address and the key are set together in practice: a key without an
    # address is a key for an instance nobody told us about.
    base_url: str = ""


class SettingsIn(BaseModel):
    enabled: bool | None = None
    base_url: str | None = None
    platforms: list[str] | None = None
    common_description: str | None = None
    max_upload_mb: int | None = None
    accounts: dict[str, str] | None = None


class BatchIn(BaseModel):
    clip_ids: list[int] = []
    platforms: list[str] = []
    overrides: dict[str, dict] = {}
    # Hours between posts. 24 is one a day, which is the usual shape for
    # spreading a video's clips across a month.
    every_hours: float = 0
    start_at: str = ""
    # Added to every clip in the run, on top of whatever tags each clip
    # already carries. The "#" is optional; duplicates are dropped.
    hashtags: list[str] = []
    # Clip id -> platforms to hold it back from.
    exclude: dict[str, list[str]] = {}
    # A daily budget, which is the shape posting limits actually take.
    # per_day 0 keeps the flat every_hours behaviour.
    per_day: int = 0
    gap_hours: float = 1
    skip_already_sent: bool = False


class BatchHistoryIn(BaseModel):
    clip_ids: list[int]


class PublishIn(BaseModel):
    platforms: list[str] = []
    title: str = ""
    description: str = ""
    tags: list[str] = []
    overrides: dict[str, dict] = {}
    scheduled_date: str = ""
    draft: bool = False


class RetryIn(BaseModel):
    clip_ids: list[int] | None = None
    platforms: list[str] | None = None


class BackendStartIn(BaseModel):
    port: int = 0
    wait: bool = True


class RegistrationIn(BaseModel):
    open: bool = True


def install(app, *, config, db, data_dir, publish_worker=None,
            service=postiz_service, backend=publishing_backend,
            prefix: str = "/postiz", label: str = "Postiz") -> None:
    """Mount one backend's publishing routes.

    The same 26 routes serve both backends: Postiz (Docker or remote) and
    OpenPost (a native Windows binary). Everything provider-specific is behind
    `service` and `backend`, so a fix to a route, a guard or a validation is a
    fix for both, and the two cannot drift into different behaviour for the
    same button.
    """
    data_path = Path(data_dir)

    def _guard(d):
        if not service.is_enabled(d):
            raise HTTPException(404, f"{label} publishing is not enabled")

    def _fail(e: Exception) -> HTTPException:
        message = e.message if isinstance(e, PublishError) else str(e)
        return HTTPException(400, redact(message)[:500])

    def _client(d):
        if not service.has_key(data_path):
            raise HTTPException(
                400, f"No {label} API key is set. Add one under Settings -> Publishing."
            )
        return service.client_from_settings(d, data_path)

    # ---- status and settings --------------------------------------------

    @app.get(f"{prefix}/status")
    def postiz_status():
        d = db()
        try:
            return service.status_payload(d, data_path)
        finally:
            d.close()

    @app.patch(f"{prefix}/settings")
    def postiz_settings(body: SettingsIn):
        d = db()
        try:
            patch = {k: v for k, v in body.model_dump().items() if v is not None}
            if "base_url" in patch:

                normalize_base_url = service.normalize_base_url

                try:
                    patch["base_url"] = normalize_base_url(patch["base_url"])
                except PublishError as e:
                    raise _fail(e) from e
            if "accounts" in patch:
                saved = service.load_settings(d).get("accounts") or {}
                saved.update({k: str(v) for k, v in (patch["accounts"] or {}).items() if v})
                patch["accounts"] = saved
            if "max_upload_mb" in patch:
                patch["max_upload_mb"] = max(16, min(4096, int(patch["max_upload_mb"])))
            service.save_settings(d, patch)
            return service.status_payload(d, data_path)
        finally:
            d.close()

    # ---- the key and the address ---------------------------------------

    @app.put(f"{prefix}/key")
    def put_key(body: KeyIn):
        normalize_base_url = service.normalize_base_url

        key = (body.api_key or "").strip()
        if not key:
            raise HTTPException(
                400,
                "Paste the token from OpenPost -> Settings -> Personal -> Developer."
                if service.PROVIDER_NAME == "openpost"
                else "Paste the API key from Postiz -> Settings -> Developers.",
            )
        d = db()
        try:
            root = body.base_url or service.load_settings(d).get("base_url") or service.DEFAULT_BASE_URL
            try:
                root = normalize_base_url(root)
            except PublishError as e:
                raise _fail(e) from e
            service.save_settings(d, {"base_url": root})
            service.save_key(data_path, key)
            try:
                client = service.make_client(data_path, root)
                if not client.is_connected():
                    # A key that does not work is discarded rather than left
                    # making the panel claim a connection that is not there.
                    service.wipe_key(data_path)
                    raise HTTPException(
                        400,
                        f"{label} did not accept that key. Copy it again from "
                        + (
                            "OpenPost -> Settings -> Personal -> Developer."
                            if service.PROVIDER_NAME == "openpost"
                            else "Postiz -> Settings -> Developers."
                        ),
                    )
                rows = client.integrations()
            except PublishError as e:
                service.wipe_key(data_path)
                raise _fail(e) from e
            return {
                **service.status_payload(d, data_path),
                "accounts": len(rows),
                "platforms": sorted(
                    {r["platform"] for r in rows if r["platform"] and not r["disabled"]}
                ),
            }
        finally:
            d.close()

    @app.delete(f"{prefix}/key")
    def delete_key():
        removed = service.wipe_key(data_path)
        d = db()
        try:
            return {"removed": removed, **service.status_payload(d, data_path)}
        finally:
            d.close()

    @app.post(f"{prefix}/test")
    def test_connection():
        """Open the address, prove the key, and list what can be published to."""
        d = db()
        try:
            result = service.health(d, data_path, probe=True)
            if result.get("authorised"):
                client = service.client_from_settings(d, data_path)
                try:
                    result["connections"] = client.integrations()
                except PublishError as e:
                    result["error"] = e.message
            return result
        finally:
            d.close()

    # ---- connected accounts --------------------------------------------

    @app.get(f"{prefix}/connections")
    def connections():
        d = db()
        try:
            _guard(d)
            client = _client(d)
            try:
                rows = client.integrations()
            except PublishError as e:
                raise _fail(e) from e
            chosen = service.resolve_accounts(d, client)
            return {
                "connections": rows,
                "chosen": {platform: row["id"] for platform, row in chosen.items()},
                "publishable": sorted(chosen),
                "connect_url": client.connect_url(),
            }
        finally:
            d.close()

    @app.post(f"{prefix}/accounts")
    def choose_accounts(body: SettingsIn):
        """Point a platform at one specific channel.

        Meaningful when an instance has two YouTube channels or both a personal
        and a company LinkedIn page: without it, "YouTube" is whichever channel
        Postiz listed first.
        """
        d = db()
        try:
            _guard(d)
            client = _client(d)
            rows = {r["id"]: r for r in client.integrations()}
            saved = service.load_settings(d).get("accounts") or {}
            for platform, integration_id in (body.accounts or {}).items():
                if not integration_id:
                    saved.pop(platform, None)
                    continue
                row = rows.get(integration_id)
                if row is None:
                    raise HTTPException(
                        400, f"That channel is not connected in {label}."
                    )
                saved[platform] = row["id"]
            service.save_settings(d, {"accounts": saved})
            chosen = service.resolve_accounts(d, client)
            return {"chosen": {platform: row["id"] for platform, row in chosen.items()}}
        finally:
            d.close()

    # ---- publishing ------------------------------------------------------

    @app.post(f"{prefix}/clips/{{clip_id}}/publish")
    def publish_clip(clip_id: int, body: PublishIn):
        from publish.uploadpost import validate_schedule

        d = db()
        try:
            _guard(d)
            clip = d.get_clip(clip_id)
            if clip is None:
                raise HTTPException(404, "no such clip")
            if not body.title.strip():
                raise HTTPException(400, "A title is required.")
            if not body.platforms:
                raise HTTPException(400, "Pick at least one platform.")
            if not (clip["path"] and Path(clip["path"]).exists()):
                raise HTTPException(
                    400, "This clip has no rendered file yet. Apply your edits first."
                )

            text = body.description
            standing = (service.load_settings(d).get("common_description") or "").strip()
            if standing:
                text = f"{text}\n\n{standing}".strip()
            if body.tags:
                text = f"{text}\n\n{' '.join('#' + t.lstrip('#') for t in body.tags)}".strip()

            try:
                when = "" if body.draft else validate_schedule(body.scheduled_date)
            except PublishError as e:
                raise _fail(e) from e

            publisher = service.make_publisher(d, data_path)
            try:
                result = publisher.start(
                    Path(clip["path"]),
                    platforms=body.platforms,
                    title=body.title.strip(),
                    text=text,
                    scheduled_for=when,
                    overrides=body.overrides,
                    draft=body.draft,
                )
            except PublishError as e:
                raise _fail(e) from e

            if not body.draft:
                service.record_outcomes(d, clip_id, clip, result, scheduled_for=when)
                service.save_settings(d, {"platforms": body.platforms})
            return {
                "clip_id": clip_id,
                "request_id": result.request_id,
                "draft": body.draft,
                "platforms": [dict(r) for r in d.clip_publishes(clip_id)],
                "done": body.draft,
            }
        finally:
            d.close()

    @app.post(f"{prefix}/batch/history")
    def batch_history(body: BatchHistoryIn):
        """Destinations already published or in progress, including re-renders."""
        VIDEO_PLATFORMS = service.VIDEO_PLATFORMS

        d = db()
        try:
            _guard(d)
            sent = {}
            for clip_id in dict.fromkeys(body.clip_ids):
                clip = d.get_clip(clip_id)
                if clip is not None:
                    sent[clip_id] = sorted(service.already_sent(d, clip, list(VIDEO_PLATFORMS)))
            return {"sent": sent}
        finally:
            d.close()

    @app.post(f"{prefix}/batch/plan")
    def plan_batch(body: BatchIn):
        """Work out what a batch WOULD do. Creates and publishes nothing.

        This is the half of batch publishing the assistant is allowed to call:
        an upload cannot be taken back, so a model may describe one but never
        start one.
        """
        from datetime import datetime, timedelta
        from datetime import timezone as tz

        d = db()
        try:
            _guard(d)
            clip_ids = list(body.clip_ids)
            if not clip_ids:
                raise HTTPException(400, "No clips were chosen.")
            platforms = body.platforms or ["youtube"]

            start = datetime.now(tz.utc) + timedelta(minutes=2)
            if body.start_at:
                try:
                    start = datetime.fromisoformat(body.start_at.replace("Z", "+00:00"))
                except ValueError as e:
                    raise HTTPException(400, "That start time could not be read.") from e

            items, warnings = [], []
            for index, clip_id in enumerate(clip_ids):
                clip = d.get_clip(clip_id)
                if clip is None:
                    warnings.append(f"Clip {clip_id} no longer exists.")
                    continue
                if not (clip["path"] and Path(clip["path"]).exists()):
                    warnings.append(f"Clip {clip_id} has not been rendered yet.")
                    continue
                at = start + timedelta(hours=body.every_hours * index)
                items.append(
                    {
                        "clip_id": clip_id,
                        "title": (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip(),
                        "publish_at": at.isoformat() if body.every_hours or body.start_at else "",
                    }
                )
            if body.per_day:
                slots = service.schedule_times(
                    d, len(items), per_day=body.per_day, gap_hours=body.gap_hours,
                    start_at=body.start_at,
                )
                for item, when in zip(items, slots, strict=False):
                    item["publish_at"] = when

            connected: list[str] = []
            try:
                client = _client(d)
                connected = list(service.resolve_accounts(d, client))
            except (HTTPException, PublishError):
                warnings.append("Could not check which accounts are connected.")
            if connected:
                for p in platforms:
                    if p not in connected:
                        warnings.append(f"{p} is not connected in Postiz yet and would be skipped.")

            return {
                "provider": service.PROVIDER_NAME,
                "platforms": platforms,
                "every_hours": body.every_hours,
                "per_day": body.per_day,
                "gap_hours": body.gap_hours,
                "hashtags": [h.lstrip("#").strip() for h in body.hashtags if h.strip()],
                "items": items,
                "warnings": warnings,
            }
        finally:
            d.close()

    @app.post(f"{prefix}/batch")
    def publish_batch(body: BatchIn):
        """Publish several clips, spaced out over time.

        The loop itself lives in the service module's publish_clips, because the
        worker needs the same behaviour when a job was queued with "publish
        when done" (server/jobs.py). Two copies would drift.
        """
        from publish.uploadpost import validate_schedule

        d = db()
        try:
            # The guard first: a switched-off feature reads as absent, whether
            # the request was the right shape or not.
            _guard(d)
            if not body.clip_ids:
                raise HTTPException(400, "No clips were chosen.")
            if not body.platforms:
                raise HTTPException(400, "Pick at least one platform.")
            if body.start_at:
                try:
                    validate_schedule(body.start_at)
                except PublishError as e:
                    raise _fail(e) from e
            try:
                return service.publish_clips(
                    d,
                    data_path,
                    clip_ids=body.clip_ids,
                    platforms=body.platforms,
                    hashtags=body.hashtags,
                    every_hours=body.every_hours,
                    start_at=body.start_at,
                    overrides=body.overrides,
                    exclude=body.exclude,
                    per_day=body.per_day,
                    gap_hours=body.gap_hours,
                    once=body.skip_already_sent,
                )
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.post(f"{prefix}/drafts")
    def create_drafts(body: BatchIn):
        """Several staged posts at once: the "review in Postiz" workflow."""
        d = db()
        try:
            _guard(d)
            if not body.clip_ids:
                raise HTTPException(400, "No clips were chosen.")
            if not body.platforms:
                raise HTTPException(400, "Pick at least one platform.")
            try:
                return service.publish_clips(
                    d,
                    data_path,
                    clip_ids=body.clip_ids,
                    platforms=body.platforms,
                    hashtags=body.hashtags,
                    overrides=body.overrides,
                    exclude=body.exclude,
                    draft=True,
                    remember=False,
                )
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.post(f"{prefix}/refresh")
    def refresh_all():
        """Catch up on every publish still in the air.

        A batch is accepted in one go and then delivered at Postiz's own pace,
        so without this the rows stay at "queued" and there is no way to tell a
        slow queue from a failure.
        """
        d = db()
        try:
            _guard(d)
            try:
                return service.refresh_in_flight(d, data_path)
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.get(f"{prefix}/schedule")
    def schedule():
        """Everything with a time on it, soonest first."""
        d = db()
        try:
            _guard(d)
            return {"posts": service.upcoming(d)}
        finally:
            d.close()

    @app.get(f"{prefix}/history")
    def history(limit: int = 50):
        """What Clips Kitty has sent, newest first, whatever the provider."""
        d = db()
        try:
            return {"posts": service.history(d, limit=max(1, min(200, limit)))}
        finally:
            d.close()

    @app.get(f"{prefix}/in-flight")
    def in_flight_count():
        """How much is still unfinished, without asking Postiz."""
        d = db()
        try:
            return {"request_ids": service.in_flight(d), "pending": len(service.pending_posts(d))}
        finally:
            d.close()

    @app.post(f"{prefix}/refresh/{{request_id}}")
    def refresh(request_id: str):
        d = db()
        try:
            _guard(d)
            rows = d.publishes_for_request(request_id)
            if not rows:
                raise HTTPException(404, "no such publish")
            clip_id = int(rows[0]["clip_id"])
            try:
                service.refresh_clip(d, data_path, clip_id)
            except PublishError as e:
                raise _fail(e) from e
            live = [
                dict(r)
                for r in d.clip_publishes(clip_id)
                if r["state"] in ("queued", "processing", "sending")
            ]
            return {
                "clip_id": clip_id,
                "request_id": request_id,
                "platforms": [dict(r) for r in d.clip_publishes(clip_id)],
                "done": not live,
            }
        finally:
            d.close()

    @app.post(f"{prefix}/retry")
    def retry(body: RetryIn):
        """Send the destinations that failed, and only those."""
        d = db()
        try:
            _guard(d)
            try:
                return service.retry_failed(
                    d, data_path, clip_ids=body.clip_ids, platforms=body.platforms
                )
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.delete(f"{prefix}/posts/{{post_id}}")
    def delete_post(post_id: str):
        """Withdraw a scheduled post that has not gone out yet."""
        d = db()
        try:
            _guard(d)
            client = _client(d)
            try:
                client.delete_post(post_id)
            except PublishError as e:
                raise _fail(e) from e
            row = d.conn.execute(
                "SELECT clip_id, platform FROM clip_publishes WHERE post_id = ?", (post_id,)
            ).fetchone()
            if row is not None:
                d.record_clip_publish(
                    int(row["clip_id"]),
                    row["platform"],
                    {"state": "failed", "error": "Withdrawn from Postiz before it went out."},
                )
            return {"deleted": True}
        finally:
            d.close()

    # ---- the local backend ----------------------------------------------

    # Starting a stack is a multi-minute pull the first time. The route answers
    # immediately with the job's state so the settings panel never sits on a
    # request it cannot cancel; the panel polls /postiz/backend/status.
    _jobs: dict[str, dict] = {}
    _lock = threading.Lock()

    def _start_job(port: int) -> dict:
        with _lock:
            job = _jobs.get("start")
            if job and job.get("state") == "running":
                return job
            _jobs["start"] = {
                "state": "running",
                "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "error": "",
                "result": {},
            }
            job = _jobs["start"]

        def run():
            result = backend.start(data_path, port=port)
            if result.get("ok") and result.get("url"):
                ready = backend.wait_until_ready(data_path, timeout=300)
                result["ready"] = ready.get("ready", False)
                result["ready_error"] = ready.get("error", "")
            with _lock:
                job["state"] = "done" if result.get("ok") else "failed"
                job["error"] = "" if result.get("ok") else result.get("error", "")
                job["result"] = result

        threading.Thread(target=run, name="postiz-start", daemon=True).start()
        return job

    @app.get(f"{prefix}/backend/status")
    def backend_status():
        with _lock:
            job = dict(_jobs.get("start") or {})
        return {"job": job, **backend.status(data_path), **backend.detect()}

    @app.post(f"{prefix}/backend/start")
    def backend_start(body: BackendStartIn):
        job = _start_job(body.port)
        return {"job": job, **backend.status(data_path), **backend.detect()}

    @app.post(f"{prefix}/backend/stop")
    def backend_stop():
        return backend.stop(data_path)

    @app.post(f"{prefix}/backend/setup")
    def backend_setup(body: BackendStartIn):
        """Write the compose and env files without starting anything.

        The guided setup calls this first so the creator can read the address
        they will point a browser at before several hundred megabytes of image
        start downloading.
        """
        try:
            written = backend.write_stack(data_path, port=body.port)
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        return {"ok": True, **written, **backend.detect()}

    @app.post(f"{prefix}/backend/registration")
    def backend_registration(body: RegistrationIn):
        return backend.set_registration(data_path, open=body.open)

    @app.post(f"{prefix}/backend/backup")
    def backend_backup():
        return backend.backup(data_path)

    @app.get(f"{prefix}/backend/logs")
    def backend_logs(tail: int = 200):
        return backend.logs(data_path, tail=max(20, min(2000, tail)))
