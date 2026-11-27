"""Mount the publishing routes for OpenPost, the Docker-free backend.

There is deliberately almost nothing here. `server/postiz_api.py` was written
against a service module rather than against Postiz, so the same 26 routes —
status, settings, token, connection test, account picker, publish, schedule,
history, refresh, retry, withdraw, and the backend lifecycle — serve OpenPost
with the OpenPost service and the OpenPost binary manager behind them.

Keeping one copy of those routes is the point: a guard, a validation or a
"was this already sent" fix cannot be applied to one backend and forgotten on
the other, and the renderer talks to both through the same JSON shapes.
"""

from server import openpost_backend, openpost_service, postiz_api


def install(app, *, config, db, data_dir, publish_worker=None,
            prefix: str = "/openpost", label: str = "OpenPost") -> None:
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
