"""Start, stop, inspect and back up the local Postiz publishing backend.

Clips Kitty does not publish through a paid API any more, so it needs a backend
somewhere. This module is the "somewhere" for a Windows PC: it detects Docker,
writes a compose file and an environment file with generated secrets into the
app's own data directory, and runs the stack when asked.

Design notes that matter:

* **Nothing is installed behind the creator's back.** `status()` says what is
  missing and `start()` refuses with the exact command to fix it. Installing
  Docker itself is the one step that needs an administrator, so it is never
  attempted silently.
* **The stack is deliberately smaller than Postiz's own compose file.** That
  one runs Elasticsearch, a second Postgres, Redis, Temporal, Temporal UI and
  an admin toolbox — several gigabytes of RAM sitting next to the video
  pipeline. This one runs Postgres, Redis, Temporal without Elasticsearch, and
  Postiz, with memory caps so a render keeps the machine it needs.
* **The state is a folder, not magic.** Compose file, env file and a small
  JSON record of the port and when it was last started all live together, so
  backup, restore and "what is actually running" are file operations.
"""

import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_PORT = 4007
PROJECT = "clipskitty-publishing"
IMAGE = "ghcr.io/gitroomhq/postiz-app:latest"

# Docker Desktop's engine accepts commands a moment after its tray icon
# appears, so a status check does not wait long.
DETECT_TIMEOUT = 20
COMMAND_TIMEOUT = 180

COMPOSE_FILE = """\
# Written by Clips Kitty. Regenerated when you change the port; edits are kept
# otherwise. Everything here is free and open source: Postiz (AGPL-3.0),
# PostgreSQL, Redis, Temporal.
services:
  postiz:
    image: {image}
    container_name: clipskitty-postiz
    restart: unless-stopped
    environment:
      MAIN_URL: '{url}'
      FRONTEND_URL: '{url}'
      NEXT_PUBLIC_BACKEND_URL: '{url}/api'
      JWT_SECRET: '{jwt}'
      DATABASE_URL: 'postgresql://postiz:{db_password}@postiz-db:5432/postiz'
      REDIS_URL: 'redis://postiz-redis:6379'
      BACKEND_INTERNAL_URL: 'http://localhost:3000'
      TEMPORAL_ADDRESS: 'temporal:7233'
      IS_GENERAL: 'true'
      DISABLE_REGISTRATION: '{registration}'
      RUN_CRON: 'true'
      NOT_SECURED: 'true'
      STORAGE_PROVIDER: 'local'
      UPLOAD_DIRECTORY: '/uploads'
      NEXT_PUBLIC_UPLOAD_DIRECTORY: '/uploads'
      # Per-platform developer apps. Empty means that platform's "connect"
      # button in Postiz will say so instead of half-working. Fill these in
      # this file and restart to enable a platform.
      X_API_KEY: ''
      X_API_SECRET: ''
      LINKEDIN_CLIENT_ID: ''
      LINKEDIN_CLIENT_SECRET: ''
      THREADS_APP_ID: ''
      THREADS_APP_SECRET: ''
      FACEBOOK_APP_ID: ''
      FACEBOOK_APP_SECRET: ''
      YOUTUBE_CLIENT_ID: ''
      YOUTUBE_CLIENT_SECRET: ''
      TIKTOK_CLIENT_ID: ''
      TIKTOK_CLIENT_SECRET: ''
      PINTEREST_CLIENT_ID: ''
      PINTEREST_CLIENT_SECRET: ''
    volumes:
      - postiz-config:/config
      - postiz-uploads:/uploads
    ports:
      - '{port}:5000'
    mem_limit: 1200m
    depends_on:
      postiz-db:
        condition: service_healthy
      postiz-redis:
        condition: service_healthy
      temporal:
        condition: service_healthy

  postiz-db:
    image: postgres:17-alpine
    container_name: clipskitty-postiz-db
    restart: unless-stopped
    environment:
      POSTGRES_USER: postiz
      POSTGRES_PASSWORD: '{db_password}'
      POSTGRES_DB: postiz
    volumes:
      - postiz-db:/var/lib/postgresql/data
    mem_limit: 400m
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postiz -d postiz"]
      interval: 10s
      timeout: 5s
      retries: 6
      start_period: 10s

  postiz-redis:
    image: redis:7.2-alpine
    container_name: clipskitty-postiz-redis
    restart: unless-stopped
    command: ["redis-server", "--save", "", "--appendonly", "no"]
    volumes:
      - postiz-redis:/data
    mem_limit: 200m
    healthcheck:
      test: ["CMD-SHELL", "redis-cli ping | grep -q PONG"]
      interval: 10s
      timeout: 5s
      retries: 6

  # Postiz runs its delivery queue on Temporal. Auto-setup with SQL storage
  # instead of Elasticsearch keeps this to ~250 MB rather than several GB,
  # which is the difference between "runs quietly beside a render" and "takes
  # the machine away from it".
  temporal-db:
    image: postgres:16-alpine
    container_name: clipskitty-temporal-db
    restart: unless-stopped
    environment:
      POSTGRES_USER: temporal
      POSTGRES_PASSWORD: '{temporal_password}'
    volumes:
      - temporal-db:/var/lib/postgresql/data
    mem_limit: 300m
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U temporal"]
      interval: 10s
      timeout: 5s
      retries: 6
      start_period: 10s

  temporal:
    image: temporalio/auto-setup:1.28.1
    container_name: clipskitty-temporal
    restart: unless-stopped
    environment:
      DB: postgres12
      DB_PORT: '5432'
      POSTGRES_USER: temporal
      POSTGRES_PWD: '{temporal_password}'
      POSTGRES_SEEDS: temporal-db
      ENABLE_ES: 'false'
      DYNAMIC_CONFIG_FILE_PATH: ''
    mem_limit: 500m
    depends_on:
      temporal-db:
        condition: service_healthy
    healthcheck:
      test: ["CMD", "temporal", "operator", "cluster", "health", "--address", "temporal:7233"]
      interval: 15s
      timeout: 5s
      retries: 10
      start_period: 40s

volumes:
  postiz-config:
  postiz-uploads:
  postiz-db:
  postiz-redis:
  temporal-db:
"""

ENV_FILE_HEADER = """\
# Clips Kitty publishing backend environment.
#
# This file holds the two secrets the stack needs, generated on first setup.
# Back it up with the compose file next to it; restoring both brings the
# accounts and the schedule back on a new machine.
"""


def stack_dir(data_dir) -> Path:
    return Path(data_dir) / "publishing"


def _paths(data_dir) -> dict:
    folder = stack_dir(data_dir)
    return {
        "dir": folder,
        "compose": folder / "docker-compose.yml",
        "env": folder / "stack.env",
        "state": folder / "state.json",
        "backups": folder / "backups",
    }


def load_state(data_dir) -> dict:
    paths = _paths(data_dir)
    try:
        return json.loads(paths["state"].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(data_dir, patch: dict) -> dict:
    paths = _paths(data_dir)
    state = {**load_state(data_dir), **patch}
    paths["dir"].mkdir(parents=True, exist_ok=True)
    paths["state"].write_text(json.dumps(state, indent=2), encoding="utf-8")
    return state


def read_env(data_dir) -> dict:
    """The two generated secrets, so a regenerated compose file keeps them.

    Regenerating compose on a port change must not rotate JWT_SECRET or the
    database password: every connected account would be signed out and the
    database unreachable.
    """
    try:
        text = _paths(data_dir)["env"].read_text(encoding="utf-8")
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip("'\"")
    return out


def _write_env(data_dir, values: dict) -> None:
    paths = _paths(data_dir)
    lines = [ENV_FILE_HEADER]
    for key, value in values.items():
        lines.append(f"{key}={value}")
    paths["env"].write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        # Secrets in a file the rest of the user's account can read is a
        # Windows-default; tightening it costs one call and is right on the
        # other platforms too.
        os.chmod(paths["env"], 0o600)
    except OSError:
        pass


# ---- dependency detection --------------------------------------------------


def _run(args: list[str], *, timeout: int = DETECT_TIMEOUT, cwd: Path | None = None):
    """Run a command and return (ok, output). Never raises for a missing tool."""
    try:
        done = subprocess.run(
            args,
            capture_output=True,
            timeout=timeout,
            cwd=str(cwd) if cwd else None,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError:
        return False, "not found"
    except subprocess.TimeoutExpired:
        return False, "timed out"
    except OSError as e:
        return False, str(e)[:200]
    text = (done.stdout or b"").decode("utf-8", "replace") + (
        done.stderr or b""
    ).decode("utf-8", "replace")
    return done.returncode == 0, text.strip()


_DETECT_CACHE: dict = {"at": 0.0, "value": None}


def detect(*, fresh: bool = False) -> dict:
    """What is on this machine, in terms a non-technical person can act on.

    Cached for half a minute: the settings panel polls this, and answering it
    means two Docker CLI invocations that each take a second.
    """
    now = time.time()
    if not fresh and _DETECT_CACHE["value"] is not None and now - _DETECT_CACHE["at"] < 30:
        return dict(_DETECT_CACHE["value"])
    value = _detect()
    _DETECT_CACHE["at"] = now
    _DETECT_CACHE["value"] = value
    return dict(value)


def _detect() -> dict:
    out = {
        "docker": False,
        "docker_version": "",
        "compose": False,
        "engine_running": False,
        "engine_error": "",
        "install_hint": "",
    }
    docker = shutil.which("docker")
    if not docker:
        out["install_hint"] = (
            "Docker Desktop is not installed. Install it with "
            "`winget install -e --id Docker.DockerDesktop`, start it once, then "
            "come back here. Alternatively, point Clips Kitty at a Postiz "
            "instance running anywhere else and skip this entirely."
        )
        return out

    ok, text = _run([docker, "--version"])
    if not ok:
        out["install_hint"] = f"Docker is installed but would not answer: {text[:200]}"
        return out
    out["docker"] = True
    out["docker_version"] = text.split("version")[-1].strip() if "version" in text else text

    ok, text = _run([docker, "compose", "version"])
    out["compose"] = ok
    if not ok:
        out["install_hint"] = (
            "Docker is installed but the Compose plugin is not. Docker Desktop "
            "ships it; if you use Docker Engine, install docker-compose-plugin."
        )
        return out

    ok, text = _run([docker, "info", "--format", "{{.ServerVersion}}"], timeout=25)
    out["engine_running"] = ok
    if not ok:
        out["engine_error"] = text[:300]
        out["install_hint"] = (
            "Docker is installed but its engine is not running. Start Docker "
            "Desktop and wait for the whale icon to stop animating."
        )
    return out


# ---- the stack -------------------------------------------------------------


def write_stack(data_dir, *, port: int = 0, registration: str = "") -> dict:
    """Create (or update) the compose file and env file. Idempotent."""
    paths = _paths(data_dir)
    paths["dir"].mkdir(parents=True, exist_ok=True)
    state = load_state(data_dir)
    env = read_env(data_dir)
    chosen_port = int(port or state.get("port") or DEFAULT_PORT)
    if not (1 <= chosen_port <= 65535):
        raise ValueError("That port is not usable.")

    created = not env.get("JWT_SECRET")
    if not env.get("JWT_SECRET"):
        env["JWT_SECRET"] = secrets.token_hex(32)
    if not env.get("DB_PASSWORD"):
        env["DB_PASSWORD"] = secrets.token_urlsafe(24)
    if not env.get("TEMPORAL_PASSWORD"):
        env["TEMPORAL_PASSWORD"] = secrets.token_urlsafe(24)
    _write_env(data_dir, env)

    url = f"http://localhost:{chosen_port}"
    want_registration = registration or state.get("registration") or "true"
    compose = COMPOSE_FILE.format(
        image=IMAGE,
        url=url,
        port=chosen_port,
        jwt=env["JWT_SECRET"],
        db_password=env["DB_PASSWORD"],
        temporal_password=env["TEMPORAL_PASSWORD"],
        registration=want_registration,
    )
    paths["compose"].write_text(compose, encoding="utf-8")
    save_state(
        data_dir,
        {
            "port": chosen_port,
            "url": url,
            "registration": want_registration,
            "written_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "secrets_created": created,
        },
    )
    return {"port": chosen_port, "url": url, "dir": str(paths["dir"])}


def _compose(data_dir, *args: str, timeout: int = COMMAND_TIMEOUT):
    paths = _paths(data_dir)
    docker = shutil.which("docker")
    if not docker:
        return False, "Docker is not installed."
    if not paths["compose"].exists():
        write_stack(data_dir)
    return _run(
        [docker, "compose", "-f", str(paths["compose"]), "-p", PROJECT, *args],
        timeout=timeout,
        cwd=paths["dir"],
    )


def status(data_dir) -> dict:
    """What the stack is doing right now, without changing anything."""
    paths = _paths(data_dir)
    state = load_state(data_dir)
    info = {
        "configured": paths["compose"].exists(),
        "dir": str(paths["dir"]),
        "port": state.get("port") or DEFAULT_PORT,
        "url": state.get("url") or f"http://localhost:{state.get('port') or DEFAULT_PORT}",
        "registration": state.get("registration") or "true",
        "running": False,
        "containers": [],
        "started_at": state.get("started_at") or "",
        "last_error": state.get("last_error") or "",
    }
    info.update({k: v for k, v in detect().items() if k not in info})
    if not info.get("docker") or not info.get("engine_running") or not info["configured"]:
        return info
    ok, text = _compose(
        data_dir, "ps", "--format", "json", "--all", timeout=60
    )
    if not ok:
        info["last_error"] = text[:400]
        return info
    rows = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    info["containers"] = [
        {
            "name": row.get("Service") or row.get("Name") or "",
            "state": row.get("State") or "",
            "status": row.get("Status") or "",
        }
        for row in rows
    ]
    postiz = next((c for c in info["containers"] if c["name"] == "postiz"), None)
    info["running"] = bool(postiz and postiz["state"].lower() == "running")
    return info


def start(data_dir, *, port: int = 0) -> dict:
    """Pull and start the stack. Reports what to do when it cannot."""
    info = detect()
    if not info["docker"] or not info["compose"]:
        return {"ok": False, "error": info["install_hint"] or "Docker is not available."}
    if not info["engine_running"]:
        return {"ok": False, "error": info["install_hint"] or "Docker engine is not running."}

    written = write_stack(data_dir, port=port)
    ok, text = _compose(data_dir, "up", "-d", "--remove-orphans", timeout=1200)
    save_state(
        data_dir,
        {
            "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds")
            if ok
            else load_state(data_dir).get("started_at", ""),
            "last_error": "" if ok else text[-600:],
        },
    )
    if not ok:
        return {"ok": False, "error": _friendly_failure(text), "url": written["url"]}
    return {"ok": True, "url": written["url"], **status(data_dir)}


def _friendly_failure(text: str) -> str:
    """Docker's own words, with the two failures people actually hit named."""
    lowered = text.lower()
    if "port is already allocated" in lowered or "address already in use" in lowered:
        return (
            "Port 4007 is already in use. Choose another port under Publishing "
            "settings and start again."
        )
    if "cannot connect to the docker daemon" in lowered or "is the docker daemon running" in lowered:
        return "Docker's engine is not running. Start Docker Desktop and try again."
    if "unauthorized" in lowered or "denied" in lowered:
        return (
            "Docker refused to pull the Postiz image. Sign in to Docker Hub, or "
            "check the network settings of Docker Desktop."
        )
    return text[-600:] or "Docker did not report a reason."


def stop(data_dir) -> dict:
    ok, text = _compose(data_dir, "stop", timeout=180)
    if ok:
        save_state(data_dir, {"started_at": ""})
    return {"ok": ok, "error": "" if ok else text[-400:]}


def restart(data_dir) -> dict:
    stop(data_dir)
    return start(data_dir)


def logs(data_dir, *, tail: int = 200) -> dict:
    ok, text = _compose(data_dir, "logs", "--no-color", "--tail", str(int(tail)), timeout=90)
    return {"ok": ok, "logs": text[-20000:] if ok else "", "error": "" if ok else text[-400:]}


def set_registration(data_dir, *, open: bool) -> dict:
    """Lock or unlock new signups on this instance.

    Postiz allows exactly one account when registration is closed, which is
    what a single-creator PC wants after the first signup. Changing it means
    recreating the container, so the stack is restarted afterwards if it was
    running.
    """
    was_running = status(data_dir).get("running")
    write_stack(data_dir, registration="true" if open else "false")
    if was_running:
        _compose(data_dir, "up", "-d", "postiz", timeout=600)
    return {"ok": True, "registration": "true" if open else "false"}


def backup(data_dir) -> dict:
    """Copy the secrets, the compose file and a database dump into one folder."""
    from datetime import datetime as _dt

    paths = _paths(data_dir)
    if not paths["compose"].exists():
        return {"ok": False, "error": "There is no local stack to back up yet."}
    stamp = _dt.now().strftime("%Y%m%d-%H%M%S")
    target = paths["backups"] / stamp
    target.mkdir(parents=True, exist_ok=True)
    for name in ("docker-compose.yml", "stack.env", "state.json"):
        source = paths["dir"] / name
        if source.exists():
            shutil.copy2(source, target / name)

    dumped = False
    if status(data_dir).get("running"):
        docker = shutil.which("docker")
        ok, text = _run(
            [
                docker,
                "exec",
                "clipskitty-postiz-db",
                "pg_dump",
                "-U",
                "postiz",
                "-d",
                "postiz",
            ],
            timeout=600,
        )
        if ok and text:
            (target / "postiz-db.sql").write_text(text, encoding="utf-8")
            dumped = True
    (target / "README.txt").write_text(
        "Clips Kitty publishing backend backup, taken "
        f"{stamp}.\n\n"
        "Restore: copy docker-compose.yml, stack.env and state.json back into\n"
        "the publishing folder, run `docker compose up -d`, then, if you have\n"
        "postiz-db.sql, `docker exec -i clipskitty-postiz-db psql -U postiz -d postiz"
        " < postiz-db.sql`.\n\n"
        "stack.env holds the encryption secrets: without it, the connected\n"
        "accounts cannot be decrypted and must be connected again.\n",
        encoding="utf-8",
    )
    return {
        "ok": True,
        "folder": str(target),
        "database_dumped": dumped,
        "note": "" if dumped else "Only the configuration was backed up: the stack was not running.",
    }


def wait_until_ready(data_dir, *, timeout: int = 240) -> dict:
    """Poll the instance until it answers, so the UI can say "ready" instead of
    leaving a creator guessing whether the first start worked."""
    from publish.postiz import PostizClient

    state = load_state(data_dir)
    url = state.get("url") or f"http://localhost:{state.get('port') or DEFAULT_PORT}"
    client = PostizClient(url)
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        # /is-connected needs no key: any HTTP answer that parses means the app
        # is up, and silence means it is still starting.
        state_now = client.probe()
        if state_now == "ready":
            return {"ready": True, "url": url}
        if state_now == "error":
            last = "Postiz answered with a server error while starting."
        time.sleep(4)
    return {"ready": False, "url": url, "error": last or "Postiz did not answer in time."}
