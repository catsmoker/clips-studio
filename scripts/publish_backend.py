"""Start, stop and inspect the local publishing backend from a terminal.

The same code the Settings card uses (server/publishing_backend.py), so there
is one implementation of "write the compose file, start it, back it up" and the
two cannot drift.

    python scripts/publish_backend.py status
    python scripts/publish_backend.py start --port 4007
    python scripts/publish_backend.py stop
    python scripts/publish_backend.py backup
    python scripts/publish_backend.py logs --tail 100

Nothing here installs Docker: that one step needs an administrator, so it is
reported rather than attempted.
"""

import argparse
import json
import sys

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import paths as core_paths  # noqa: E402
from server import publishing_backend as backend  # noqa: E402


def data_dir() -> Path:
    """Where Clips Kitty keeps its data, resolved the way the app does."""
    try:
        from main import BUNDLED_CONFIG, load_config

        config = load_config(BUNDLED_CONFIG)
    except Exception:  # noqa: BLE001 - a checkout without the app still works
        config = {}
    resolved = core_paths.resolve_data_dir(config)
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage Clips Kitty's self-hosted publishing backend.")
    parser.add_argument(
        "action",
        choices=["status", "setup", "start", "stop", "restart", "logs", "backup", "check"],
    )
    parser.add_argument("--port", type=int, default=0, help="Port for the local Postiz (default 4007).")
    parser.add_argument("--tail", type=int, default=120, help="Lines of log to show.")
    args = parser.parse_args(argv)

    folder = data_dir()

    if args.action == "status":
        info = backend.status(folder)
        print(f"data folder: {folder}")
        print(f"configured:  {info['configured']} ({info['dir']})")
        print(f"address:     {info['url']}")
        print(f"docker:      {info.get('docker')}  engine running: {info.get('engine_running')}")
        print(f"running:     {info['running']}")
        for row in info["containers"]:
            print(f"  {row['name']:<28} {row['state']:<12} {row['status']}")
        if info.get("install_hint") and not info["running"]:
            print(f"\n{info['install_hint']}")
        return 0

    if args.action == "check":
        info = backend.status(folder)
        ready = backend.wait_until_ready(folder, timeout=15) if info["configured"] else {"ready": False}
        print(json.dumps({"status": info, "ready": ready}, indent=2))
        return 0 if ready.get("ready") else 1

    if args.action == "setup":
        written = backend.write_stack(folder, port=args.port)
        print(f"wrote {written['dir']} for {written['url']}")
        info = backend.detect()
        print(info["install_hint"] or "Docker is ready.")
        return 0

    if args.action == "start":
        print("starting; the first run pulls images and can take several minutes")
        out = backend.start(folder, port=args.port)
        if not out.get("ok"):
            print(f"failed: {out.get('error')}")
            return 1
        print(f"running at {out['url']}")
        ready = backend.wait_until_ready(folder)
        print("ready" if ready.get("ready") else f"not answering yet: {ready.get('error')}")
        return 0 if ready.get("ready") else 1

    if args.action == "stop":
        out = backend.stop(folder)
        print("stopped" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if args.action == "restart":
        out = backend.restart(folder)
        print(f"running at {out['url']}" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if args.action == "logs":
        out = backend.logs(folder, tail=args.tail)
        print(out["logs"] if out.get("ok") else out.get("error", ""))
        return 0 if out.get("ok") else 1

    if args.action == "backup":
        out = backend.backup(folder)
        if not out.get("ok"):
            print(out.get("error", "nothing to back up"))
            return 1
        print(f"backed up to {out['folder']}")
        if out.get("note"):
            print(out["note"])
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
