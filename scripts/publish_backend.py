"""Start, stop and inspect the local publishing backend from a terminal.

Two backends, one command:

    openpost  a native Windows binary (no Docker, no WSL) — the default
    postiz    a Postiz stack in Docker, or an instance you already run

    python scripts/publish_backend.py status                       # openpost
    python scripts/publish_backend.py install                      # download the binary
    python scripts/publish_backend.py start --port 8080
    python scripts/publish_backend.py stop
    python scripts/publish_backend.py backup
    python scripts/publish_backend.py logs --tail 100
    python scripts/publish_backend.py s --backend postiz status    # the Docker path

The work is done by the same modules the Settings panel calls
(server/openpost_backend.py and server/publishing_backend.py), so there is one
implementation of "write the env file, start it, back it up" and the two
cannot drift. Nothing here installs Docker: that one step needs an
administrator, so it is reported rather than attempted.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import paths as core_paths  # noqa: E402
from server import openpost_backend, publishing_backend  # noqa: E402


def data_dir() -> Path:
    """Where Clips Kitty keeps its data, resolved the way the app does."""
    try:
        from main import BUNDLED_CONFIG, load_config

        config = load_config(BUNDLED_CONFIG)
    except Exception:
        config = {}
    resolved = core_paths.resolve_data_dir(config)
    resolved.mkdir(parents=True, exist_ok=True)
    return resolved


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage Clips Kitty's self-hosted publishing backend."
    )
    parser.add_argument(
        "action",
        choices=[
            "status",
            "install",
            "setup",
            "start",
            "stop",
            "restart",
            "logs",
            "backup",
            "check",
        ],
    )
    parser.add_argument(
        "--backend",
        choices=["openpost", "postiz"],
        default="openpost",
        help="openpost runs a native binary (default); postiz runs the Docker stack.",
    )
    parser.add_argument("--port", type=int, default=0, help="Port to listen on.")
    parser.add_argument("--tail", type=int, default=120, help="Lines of log to show.")
    return parser


def _openpost(action: str, folder: Path, args) -> int:
    backend = openpost_backend

    if action == "status":
        info = backend.status(folder)
        print(f"data folder: {folder}")
        print(f"folder:      {info['folder']}")
        print(f"installed:   {info['installed']}" + (f" ({info['version']})" if info["version"] else ""))
        print(f"address:     {info['url']}")
        print(f"running:     {info['running']}" + (f" (ready: {info.get('ready')})" if info["running"] else ""))
        print(f"sign-ups:    {'open' if info['signups_open'] else 'closed'}")
        print(f"database:    {info['database_mb']} MB   media: {info['media_mb']} MB")
        return 0

    if action == "install":
        print("downloading the OpenPost server binary (about 490 MB)...")

        def progress(done: int, total: int) -> None:
            if total:
                print(f"\r  {done * 100 // total}% ({done // (1024 * 1024)} MB)", end="", flush=True)

        out = backend.download(folder, on_progress=progress)
        print()
        if not out.get("ok"):
            print(f"failed: {out.get('error')}")
            return 1
        print(f"installed {out['version']} -> {out['path']}")
        return 0

    if action == "check":
        info = backend.status(folder)
        ready = backend.wait_until_ready(folder, timeout=15) if info["running"] else {"ready": False}
        print(json.dumps({"status": info, "ready": ready}, indent=2))
        return 0 if ready.get("ready") else 1

    if action == "setup":
        written = backend.write_stack(folder, port=args.port)
        print(f"wrote {written['env']} for {written['url']}")
        return 0

    if action == "start":
        if not backend.status(folder)["installed"]:
            print("not installed yet. Run: python scripts/publish_backend.py install")
            return 1
        out = backend.start(folder, port=args.port or None)
        if not out.get("ok"):
            print(f"failed: {out.get('error')}")
            if out.get("log"):
                print(out["log"])
            return 1
        print(f"running at {out['url']} (pid {out['pid']})")
        return 0

    if action == "stop":
        out = backend.stop(folder)
        print("stopped" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if action == "restart":
        out = backend.restart(folder, port=args.port or None)
        print(f"running at {out['url']}" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if action == "logs":
        out = backend.logs(folder, tail=args.tail)
        print(out.get("logs") or "(no log yet)")
        return 0

    if action == "backup":
        out = backend.backup(folder)
        if not out.get("ok"):
            print(out.get("error", "nothing to back up"))
            return 1
        print(f"backed up to {out['path']} ({out['size'] // 1024} KB)")
        return 0

    return 2


def _postiz(action: str, folder: Path, args) -> int:
    backend = publishing_backend

    if action == "status":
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

    if action == "install":
        print("The Postiz stack needs Docker Desktop, which is installed by hand:")
        print("  winget install -e --id Docker.DockerDesktop")
        return 1

    if action == "check":
        info = backend.status(folder)
        ready = (
            backend.wait_until_ready(folder, timeout=15)
            if info["configured"]
            else {"ready": False}
        )
        print(json.dumps({"status": info, "ready": ready}, indent=2))
        return 0 if ready.get("ready") else 1

    if action == "setup":
        written = backend.write_stack(folder, port=args.port)
        print(f"wrote {written['dir']} for {written['url']}")
        info = backend.detect()
        print(info["install_hint"] or "Docker is ready.")
        return 0 if not info["install_hint"] else 1

    if action == "start":
        print("starting; the first run pulls images and can take several minutes")
        out = backend.start(folder, port=args.port)
        if not out.get("ok"):
            print(f"failed: {out.get('error')}")
            return 1
        print(f"running at {out['url']}")
        ready = backend.wait_until_ready(folder)
        print("ready" if ready.get("ready") else f"not answering yet: {ready.get('error')}")
        return 0 if ready.get("ready") else 1

    if action == "stop":
        out = backend.stop(folder)
        print("stopped" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if action == "restart":
        out = backend.restart(folder)
        print(f"running at {out['url']}" if out.get("ok") else f"failed: {out.get('error')}")
        return 0 if out.get("ok") else 1

    if action == "logs":
        out = backend.logs(folder, tail=args.tail)
        print(out["logs"] if out.get("ok") else out.get("error", ""))
        return 0 if out.get("ok") else 1

    if action == "backup":
        out = backend.backup(folder)
        if not out.get("ok"):
            print(out.get("error", "nothing to back up"))
            return 1
        print(f"backed up to {out['folder']}")
        if out.get("note"):
            print(out["note"])
        return 0

    return 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    folder = data_dir()
    if args.backend == "postiz":
        return _postiz(args.action, folder, args)
    return _openpost(args.action, folder, args)


if __name__ == "__main__":
    raise SystemExit(main())
