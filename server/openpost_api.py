"""Mount the publishing routes for OpenPost, the Docker-free backend.

There is deliberately almost nothing here. `server/postiz_api.py` was written
against a service module rather than against Postiz, so the same routes —
status, settings, token, connection test, account picker, publish, schedule,
history, refresh, retry, withdraw, and the backend lifecycle — serve OpenPost
with the OpenPost service and the OpenPost binary manager behind them.

Keeping one copy of those routes is the point: a guard, a validation or a
"was this already sent" fix cannot be applied to one backend and forgotten on
the other, and the renderer talks to both through the same JSON shapes.

The only addition is the one thing a native binary needs that a Docker stack
does not: downloading it. That is a background job with its own status route,
because 490 MB does not belong in a request.
"""

import threading
from datetime import datetime, timezone

from server import openpost_backend, openpost_service, postiz_api

# One download at a time, and its progress survives a reload of the panel.
_install: dict = {"state": "idle", "done": 0, "total": 0, "error": "", "version": ""}
_lock = threading.Lock()


def install(app, *, config, db, data_dir, publish_worker=None,
            prefix: str = "/openpost", label: str = "OpenPost") -> None:
    from pathlib import Path

    postiz_api.install(
        app,
        config=config,
        db=db,
        data_dir=data_dir,
        publish_worker=publish_worker,
        service=openpost_service,
        backend=openpost_backend,
        prefix=prefix,
        label=label,
    )
    data_path = Path(data_dir)

    @app.post(f"{prefix}/backend/install")
    def backend_install():
        """Fetch the server binary, in the background, with visible progress."""
        with _lock:
            if _install.get("state") == "running":
                return dict(_install)
            _install.update(
                {
                    "state": "running",
                    "done": 0,
                    "total": 0,
                    "error": "",
                    "version": "",
                    "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
            )

        def progress(done: int, total: int) -> None:
            with _lock:
                _install["done"] = done
                _install["total"] = total

        def run() -> None:
            out = openpost_backend.download(data_path, on_progress=progress)
            with _lock:
                _install["state"] = "done" if out.get("ok") else "failed"
                _install["error"] = "" if out.get("ok") else str(out.get("error", ""))
                _install["version"] = str(out.get("version") or "")

        threading.Thread(target=run, name="openpost-install", daemon=True).start()
        return dict(_install)

    @app.get(f"{prefix}/backend/install-status")
    def backend_install_status():
        with _lock:
            # The install job's own fields win over the folder's, so `state`
            # and progress always describe the download in flight.
            return {**openpost_backend.status(data_path), **_install}
