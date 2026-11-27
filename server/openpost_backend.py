"""Install, start, stop and back up OpenPost as a native Windows binary.

This is the Docker-free half of the publishing backend. OpenPost's release
ships one executable that contains the web app, the API, the background worker
and SQLite, and it runs on Windows x86_64 with nothing else installed — no
WSL, no container runtime, no database server. That is the whole reason it is
here: a creator on Windows 11 can publish clips without installing anything
else, which the Postiz stack cannot offer.

Design notes, all of which are the same rules `publishing_backend.py` follows:

* **Nothing is installed behind the creator's back.** The download is an
  explicit button, the file lands in the app's own data directory, and the
  panel says which version is present and how big it is.
* **The state is a folder, not magic.** The executable, the ``.env``, the
  SQLite database, the media directory, the log and a small JSON record all
  live together under ``<data>/publishing/openpost``, so "what is running",
  "back this up" and "move it to another PC" are file operations.
* **The two secrets are generated once and never regenerated.** OpenPost
  encrypts saved provider credentials with ``OPENPOST_ENCRYPTION_KEY``; losing
  it makes every connected account unreadable, so an existing ``.env`` is
  never overwritten.
"""

import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

RELEASES = "https://api.github.com/repos/getopenpost/openpost/releases/latest"
ASSET = "openpost-server-windows-amd64.exe"

# OpenPost's own default. The panel can move it when 8080 is taken.
DEFAULT_PORT = 8080

# The first run of a 490 MB release binary has to unpack itself on some
# filesystems; the readiness wait is generous on purpose.
READY_TIMEOUT = 120
DOWNLOAD_TIMEOUT = 900

SECRETS = ("OPENPOST_JWT_SECRET", "OPENPOST_ENCRYPTION_KEY")


def stack_dir(data_dir) -> Path:
    return Path(data_dir) / "publishing" / "openpost"


def _paths(data_dir) -> dict:
    root = stack_dir(data_dir)
    return {
        "root": root,
        "exe": root / "openpost-server.exe",
        "env": root / ".env",
        "db": root / "data" / "db",
        "media": root / "data" / "media",
        "log": root / "server.log",
        "state": root / "state.json",
        "backups": root / "backups",
    }


def load_state(data_dir) -> dict:
    path = _paths(data_dir)["state"]
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(data_dir, patch: dict) -> dict:
    state = load_state(data_dir)
    state.update(patch or {})
    path = _paths(data_dir)["state"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), "utf-8")
    return state


def _stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- the binary ------------------------------------------------------------


def _github_latest() -> dict:
    req = urllib.request.Request(
        RELEASES,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "clips-kitty"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    asset = next(
        (a for a in payload.get("assets", []) if a.get("name") == ASSET),
        None,
    )
    return {
        "tag": str(payload.get("tag_name") or ""),
        "url": str((asset or {}).get("browser_download_url") or ""),
        "size": int((asset or {}).get("size") or 0),
        "published_at": str(payload.get("published_at") or ""),
    }


def download(data_dir, *, version: str = "", on_progress=None) -> dict:
    """Fetch the server binary into the stack folder.

    Downloaded to a ``.part`` file and renamed only when complete, so an
    interrupted download can never be started as if it were the real thing.
    """
    paths = _paths(data_dir)
    paths["root"].mkdir(parents=True, exist_ok=True)
    try:
        info = _github_latest()
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        return {"ok": False, "error": f"Could not reach GitHub for the release: {e}"}
    url = info["url"]
    if not url:
        return {
            "ok": False,
            "error": "That release does not include a Windows server binary.",
        }
    if version and not info["tag"].endswith(version):
        url = url.replace(info["tag"], f"v{version.lstrip('v')}")

    part = paths["exe"].with_suffix(".exe.part")
    try:
        with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT) as resp, open(part, "wb") as out:
            total = int(resp.headers.get("Content-Length") or info["size"] or 0)
            done = 0
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if on_progress is not None:
                    on_progress(done, total)
        if part.stat().st_size < 1024 * 1024:
            raise ValueError("the download was too small to be the server")
        if paths["exe"].exists():
            paths["exe"].unlink()
        part.replace(paths["exe"])
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        part.unlink(missing_ok=True)
        return {"ok": False, "error": f"Download failed: {e}"}

    save_state(
        data_dir,
        {
            "version": info["tag"],
            "installed_at": _stamp(),
            "size": paths["exe"].stat().st_size,
        },
    )
    return {"ok": True, "version": info["tag"], "path": str(paths["exe"])}


# ---- the environment file --------------------------------------------------


def _env_values(data_dir, *, port: int | None = None) -> dict:
    paths = _paths(data_dir)
    state = load_state(data_dir)
    use_port = int(port or state.get("port") or DEFAULT_PORT)
    root = f"http://localhost:{use_port}"
    return {
        "OPENPOST_APP_URL": root,
        "OPENPOST_PUBLIC_URL": root,
        "OPENPOST_MEDIA_URL": f"{root}/media",
        "OPENPOST_PORT": str(use_port),
        "OPENPOST_DATABASE_PATH": str(paths["db"] / "openpost.db").replace("\\", "/"),
        "OPENPOST_MEDIA_PATH": str(paths["media"]).replace("\\", "/"),
    }


def read_env(data_dir) -> dict:
    path = _paths(data_dir)["env"]
    values: dict[str, str] = {}
    try:
        for line in path.read_text("utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            values[key.strip()] = value.strip()
    except OSError:
        return {}
    return values


def write_env(data_dir, *, port: int | None = None) -> dict:
    """Create or update ``.env`` without ever regenerating the secrets.

    The encryption key protects every stored provider credential. Rewriting it
    would disconnect every account the next time the server starts, so an
    existing value is kept verbatim and only the addresses and paths are
    updated.
    """
    paths = _paths(data_dir)
    paths["root"].mkdir(parents=True, exist_ok=True)
    paths["db"].mkdir(parents=True, exist_ok=True)
    paths["media"].mkdir(parents=True, exist_ok=True)

    existing = read_env(data_dir)
    values = {**existing, **_env_values(data_dir, port=port)}
    for name in SECRETS:
        if not values.get(name):
            values[name] = _random_secret()
    if values.get("OPENPOST_DISABLE_REGISTRATIONS") not in ("true", "false"):
        # Open sign-up stays on until the first administrator exists; the
        # panel's "close sign-ups" switch flips this later.
        values["OPENPOST_DISABLE_REGISTRATIONS"] = "false"

    order = [
        "OPENPOST_APP_URL",
        "OPENPOST_PUBLIC_URL",
        "OPENPOST_MEDIA_URL",
        "OPENPOST_JWT_SECRET",
        "OPENPOST_ENCRYPTION_KEY",
        "OPENPOST_PORT",
        "OPENPOST_DATABASE_PATH",
        "OPENPOST_MEDIA_PATH",
        "OPENPOST_DISABLE_REGISTRATIONS",
    ]
    lines = ["# Written by Clips Kitty. Keep this file: the keys decrypt your accounts."]
    for key in order:
        if values.get(key) is not None:
            lines.append(f"{key}={values[key]}")
    for key, value in values.items():
        if key not in order:
            lines.append(f"{key}={value}")
    paths["env"].write_text("\n".join(lines) + "\n", "utf-8")
    try:
        os.chmod(paths["env"], 0o600)
    except OSError:
        pass
    return values


def _random_secret() -> str:
    import base64
    import secrets as _secrets

    return base64.b64encode(_secrets.token_bytes(32)).decode("ascii")


def set_registration(data_dir, *, open: bool) -> dict:
    """Open or close public sign-up on this instance."""
    paths = _paths(data_dir)
    values = read_env(data_dir)
    values["OPENPOST_DISABLE_REGISTRATIONS"] = "false" if open else "true"
    if not paths["env"].exists():
        return {"ok": False, "error": "Start OpenPost once before changing sign-up."}
    lines = [
        f"{key}={value}"
        for key, value in values.items()
        if not key.startswith("#")
    ]
    paths["env"].write_text("\n".join(lines) + "\n", "utf-8")
    state = load_state(data_dir)
    if state.get("pid"):
        return {
            "ok": True,
            "restart_required": True,
            "note": "Restart OpenPost for the change to take effect.",
        }
    return {"ok": True, "restart_required": False}


# ---- process control -------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {int(pid)}", "/NH"],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return str(int(pid)) in out
    try:
        os.kill(int(pid), 0)
    except OSError:
        return False
    return True


def wait_until_ready(data_dir, *, timeout: int = READY_TIMEOUT, port: int | None = None) -> dict:
    """Poll ``/api/v1/ready`` until the server answers or the wait runs out."""
    from publish.openpost import OpenPostClient

    state = load_state(data_dir)
    use_port = int(port or state.get("port") or DEFAULT_PORT)
    client = OpenPostClient(f"http://localhost:{use_port}")
    deadline = time.time() + max(5, timeout)
    last = ""
    while time.time() < deadline:
        if not _pid_alive(int(state.get("pid") or 0)) and state.get("pid"):
            return {"ready": False, "error": "OpenPost stopped while starting up."}
        try:
            doc = client.ready()
        except Exception as e:
            last = str(e)[:200]
            time.sleep(1.5)
            continue
        if str(doc.get("status") or "") == "ready":
            return {"ready": True, "database": doc.get("database", ""), "port": use_port}
        last = json.dumps(doc)[:200]
        time.sleep(1.5)
    return {"ready": False, "error": last or "OpenPost did not become ready in time."}


def detect(*, fresh: bool = False) -> dict:
    """What kind of backend this is. Named for parity with the Docker manager.

    There is nothing to detect: unlike Docker, a native binary has no daemon
    that can be missing. Whether *this* server is installed and running is
    answered by :func:`status`, which needs the data directory.
    """
    return {"runtime": "binary"}


def write_stack(data_dir, *, port: int = 0, registration: str = "") -> dict:
    """Write the environment file without starting anything.

    Named after its Postiz counterpart so the guided setup route works for
    both backends; here there is no compose file, just ``.env``.
    """
    values = write_env(data_dir, port=port or None)
    if registration in ("open", "closed"):
        set_registration(data_dir, open=registration == "open")
        values = read_env(data_dir)
    return {
        "env": str(_paths(data_dir)["env"]),
        "port": int(values.get("OPENPOST_PORT") or DEFAULT_PORT),
        "url": values.get("OPENPOST_APP_URL", ""),
    }


def start(data_dir, *, port: int | None = None) -> dict:
    """Start the binary from its own folder and wait until it answers."""
    paths = _paths(data_dir)
    state = load_state(data_dir)
    if not paths["exe"].exists():
        return {
            "ok": False,
            "error": "OpenPost is not installed yet. Download it from this panel first.",
        }
    if state.get("pid") and _pid_alive(int(state["pid"])):
        return {"ok": True, "already_running": True, "pid": int(state["pid"])}

    use_port = int(port or state.get("port") or DEFAULT_PORT)
    write_env(data_dir, port=use_port)
    save_state(data_dir, {"port": use_port})

    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    log = open(paths["log"], "ab")
    try:
        proc = subprocess.Popen(
            [str(paths["exe"])],
            cwd=str(paths["root"]),
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=creationflags,
            close_fds=True,
        )
    except OSError as e:
        log.close()
        return {"ok": False, "error": f"Could not start OpenPost: {e}"}
    finally:
        pass
    save_state(data_dir, {"pid": proc.pid, "port": use_port, "started_at": _stamp()})
    ready = wait_until_ready(data_dir, port=use_port)
    log.close()
    if not ready.get("ready"):
        return {
            "ok": False,
            "pid": proc.pid,
            "port": use_port,
            "error": ready.get("error")
            or "OpenPost started but did not report ready. Check the log.",
            "log": tail_log(data_dir, 40),
        }
    return {
        "ok": True,
        "pid": proc.pid,
        "port": use_port,
        "database": ready.get("database", ""),
        "url": f"http://localhost:{use_port}",
    }


def stop(data_dir) -> dict:
    state = load_state(data_dir)
    pid = int(state.get("pid") or 0)
    if not pid or not _pid_alive(pid):
        save_state(data_dir, {"pid": 0})
        return {"ok": True, "already_stopped": True}
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        try:
            os.kill(pid, 15)
        except OSError:
            pass
    for _ in range(20):
        if not _pid_alive(pid):
            break
        time.sleep(0.5)
    save_state(data_dir, {"pid": 0, "stopped_at": _stamp()})
    return {"ok": True, "pid": pid}


def restart(data_dir, *, port: int | None = None) -> dict:
    stop(data_dir)
    return start(data_dir, port=port)


def tail_log(data_dir, lines: int = 60) -> str:
    path = _paths(data_dir)["log"]
    try:
        text = path.read_text("utf-8", "replace")
    except OSError:
        return ""
    rows = [row for row in text.splitlines() if row.strip()]
    return "\n".join(rows[-max(1, int(lines)):])


def logs(data_dir, *, tail: int = 120) -> dict:
    """The tail of the server log, in the shape the routes and CLI expect."""
    return {"ok": True, "logs": tail_log(data_dir, tail)}


def status(data_dir) -> dict:
    """What is installed, what is running, and what the panel should say."""
    paths = _paths(data_dir)
    state = load_state(data_dir)
    pid = int(state.get("pid") or 0)
    running = _pid_alive(pid)
    env = read_env(data_dir)
    port = int(env.get("OPENPOST_PORT") or state.get("port") or DEFAULT_PORT)
    out = {
        "installed": paths["exe"].exists(),
        "running": running,
        "pid": pid if running else 0,
        "port": port,
        "url": f"http://localhost:{port}",
        "version": state.get("version", ""),
        "size": paths["exe"].stat().st_size if paths["exe"].exists() else 0,
        "folder": str(paths["root"]),
        "signups_open": env.get("OPENPOST_DISABLE_REGISTRATIONS", "false") != "true",
        "started_at": state.get("started_at", "") if running else "",
        "database_mb": 0,
        "media_mb": 0,
    }
    for key, folder in (("database_mb", paths["db"]), ("media_mb", paths["media"])):
        total = 0
        if folder.exists():
            for item in folder.rglob("*"):
                try:
                    if item.is_file():
                        total += item.stat().st_size
                except OSError:
                    continue
        out[key] = round(total / (1024 * 1024), 1)
    if running:
        try:
            out["ready"] = bool(wait_until_ready(data_dir, timeout=6, port=port).get("ready"))
        except Exception:
            out["ready"] = False
    return out


def backup(data_dir) -> dict:
    """Zip the database, the media folder and ``.env`` into one restore set.

    OpenPost's own docs are explicit that a backup missing ``.env`` is not a
    backup: the encryption key lives there and the accounts become unreadable
    without it.
    """
    paths = _paths(data_dir)
    if not paths["root"].exists():
        return {"ok": False, "error": "There is nothing to back up yet."}
    paths["backups"].mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = paths["backups"] / f"openpost-{stamp}.zip"
    wanted = [paths["env"], paths["db"], paths["media"], paths["state"]]
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as bundle:
            for item in wanted:
                if not item.exists():
                    continue
                if item.is_file():
                    bundle.write(item, item.name)
                    continue
                for path in item.rglob("*"):
                    if path.is_file():
                        bundle.write(path, str(path.relative_to(paths["root"])))
    except OSError as e:
        target.unlink(missing_ok=True)
        return {"ok": False, "error": f"Backup failed: {e}"}
    size = target.stat().st_size
    return {
        "ok": True,
        "path": str(target),
        "size": size,
        "name": target.name,
    }


def uninstall(data_dir) -> dict:
    """Stop the server and move the folder aside. Never deletes a database.

    Removing a working publishing setup is not undoable, so the folder is
    renamed to a timestamped sibling and the person is told where it went.
    """
    paths = _paths(data_dir)
    stop(data_dir)
    if not paths["root"].exists():
        return {"ok": True, "already_gone": True}
    target = paths["root"].with_name(
        f"openpost-removed-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    )
    try:
        shutil.move(str(paths["root"]), str(target))
    except OSError as e:
        return {"ok": False, "error": f"Could not move the folder aside: {e}"}
    return {"ok": True, "moved_to": str(target)}
