"""The OpenPost routes, mounted by the same code as the Postiz ones.

The point of these tests is not that a second set of routes exists — it is
that the *same* routes work when the backend behind them changes, so the panel,
the publish button and the retry button behave identically for a creator on
Windows without Docker.
"""

from pathlib import Path

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.state import StateDB
from server import openpost_api
from server import openpost_service as service
from tests.mock_openpost import FakeOpenPost


@pytest.fixture
def instance():
    server = FakeOpenPost().start()
    yield server
    server.stop()


def _client(tmp_path: Path, instance) -> TestClient:
    db_path = tmp_path / "state.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    app = FastAPI()
    openpost_api.install(app, config={}, db=lambda: StateDB(db_path), data_dir=data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")
    c.db_path = db_path
    c.data_dir = data_dir
    c.instance = instance
    return c


@pytest.fixture
def client(tmp_path, instance):
    return _client(tmp_path, instance)


def _configure(client, *, enabled: bool = True) -> None:
    d = StateDB(client.db_path)
    service.save_settings(
        d, {"enabled": enabled, "base_url": client.instance.url, "workspace_id": "ws-1"}
    )
    service.save_key(client.data_dir, client.instance.token)
    d.close()


def _a_clip(client, tmp_path: Path, name: str = "c.mp4", start: float = 0.0) -> int:
    d = StateDB(client.db_path)
    d.upsert_video("v1", title="s")
    f = tmp_path / name
    f.write_bytes(b"\x00" * 4096)
    clip_id = d.add_clip("v1", start, start + 30, 80, "a hook", path=str(f))
    d.close()
    assert clip_id
    return clip_id


# ---- off/setup -------------------------------------------------------------


def test_a_switched_off_backend_answers_without_leaking_anything(client):
    body = client.get("/openpost/status").json()
    assert body["enabled"] is False
    assert body["has_key"] is False
    assert body["backend"] == "openpost"


def test_publishing_while_off_is_a_404(client, tmp_path):
    clip_id = _a_clip(client, tmp_path)
    r = client.post(f"/openpost/clips/{clip_id}/publish", json={"platforms": ["youtube"]})
    assert r.status_code == 404


def test_the_routes_do_not_exist_under_the_postiz_prefix(client):
    assert client.get("/postiz/status").status_code == 404


# ---- the token -------------------------------------------------------------


def test_saving_a_token_proves_it_against_the_instance(client):
    r = client.put(
        "/openpost/key",
        json={"api_key": client.instance.token, "base_url": client.instance.url},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["has_key"] is True
    assert body["key_tail"] == client.instance.token[-4:]


def test_a_token_that_does_not_work_is_refused_with_the_reason(client):
    r = client.put(
        "/openpost/key",
        json={"api_key": "op_cli_wrong", "base_url": client.instance.url},
    )
    assert r.status_code == 400
    assert "key" in r.json()["detail"].lower()


def test_the_connection_test_reports_accounts(client):
    _configure(client)
    body = client.post("/openpost/test").json()
    assert body["reachable"] is True
    assert body["authorised"] is True
    assert body["accounts"] == 2
    assert set(body["platforms"]) == {"youtube", "tiktok"}


def test_connections_lists_what_can_be_published_to(client):
    _configure(client)
    body = client.get("/openpost/connections").json()
    assert body["publishable"] == ["tiktok", "youtube"]
    assert body["connect_url"].startswith("http://127.0.0.1:")
    assert {c["platform"] for c in body["connections"]} == {"youtube", "tiktok"}


def test_choosing_one_account_per_platform(client):
    _configure(client)
    r = client.post("/openpost/accounts", json={"accounts": {"youtube": "acc-youtube"}})
    assert r.status_code == 200
    assert r.json()["chosen"]["youtube"] == "acc-youtube"


# ---- publishing ------------------------------------------------------------


def test_publishing_a_clip_reports_queued_until_the_platform_confirms(client, tmp_path):
    _configure(client)
    client.instance.publish_delay_reads = 0
    clip_id = _a_clip(client, tmp_path)
    r = client.post(
        f"/openpost/clips/{clip_id}/publish",
        json={"platforms": ["youtube", "tiktok"], "title": "A clip", "description": "hello"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    states = {row["platform"]: row["state"] for row in body["platforms"]}
    assert states == {"youtube": "queued", "tiktok": "queued"}
    # One upload for the whole fan-out.
    assert len(client.instance.uploads) == 1

    # A refresh asks the instance and promotes the rows once it has published.
    first = client.post("/openpost/refresh").json()
    assert first["checked"] >= 1
    history = client.get("/openpost/history").json()["posts"]
    assert {row["state"] for row in history} == {"published"}
    assert all(row["post_url"].startswith("https://example.test/") for row in history)


def test_publishing_to_a_platform_with_no_account_fails_honestly(client, tmp_path):
    _configure(client)
    client.instance.publish_delay_reads = 0
    clip_id = _a_clip(client, tmp_path)
    r = client.post(
        f"/openpost/clips/{clip_id}/publish",
        json={"platforms": ["youtube", "pinterest"], "title": "A clip", "description": "x"},
    )
    assert r.status_code == 400
    assert "Pinterest" in r.json()["detail"]


def test_a_clip_with_no_file_is_refused_before_any_upload(client, tmp_path):
    _configure(client)
    d = StateDB(client.db_path)
    d.upsert_video("v1", title="s")
    clip_id = d.add_clip("v1", 0, 20, 80, "hook", path="")
    d.close()
    r = client.post(f"/openpost/clips/{clip_id}/publish", json={"platforms": ["youtube"]})
    assert r.status_code == 400
    assert client.instance.uploads == {}


def test_a_draft_is_left_in_openpost_and_not_called_queued(client, tmp_path):
    _configure(client)
    client.instance.publish_delay_reads = 0
    clip_id = _a_clip(client, tmp_path)
    r = client.post(
        f"/openpost/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "t", "description": "x", "draft": True},
    )
    assert r.status_code == 200
    # Nothing is recorded as sent: a draft has not been queued anywhere.
    assert r.json()["platforms"] == []
    assert client.instance.publications
    assert all(p["status"] == "draft" for p in client.instance.publications.values())


def test_a_batch_spacing_itself_over_days_schedules_each_clip(client, tmp_path):
    _configure(client)
    first = _a_clip(client, tmp_path, "a.mp4", 0.0)
    second = _a_clip(client, tmp_path, "b.mp4", 40.0)
    plan = client.post(
        "/openpost/batch/plan",
        json={"clip_ids": [first, second], "platforms": ["youtube"], "per_day": 2},
    )
    assert plan.status_code == 200
    r = client.post(
        "/openpost/batch",
        json={"clip_ids": [first, second], "platforms": ["youtube"], "per_day": 2},
    )
    assert r.status_code == 200
    assert len(r.json()["started"]) == 2
    scheduled = list(client.instance.publications.values())
    assert all(row["status"] == "scheduled" for row in scheduled)
    assert all(row["scheduled_at"] for row in scheduled)


# ---- withdrawing -----------------------------------------------------------


def test_a_scheduled_post_can_be_withdrawn_before_it_goes_out(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    published = client.post(
        f"/openpost/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "t", "description": "x"},
    ).json()
    post_id = published["platforms"][0]["post_id"]
    r = client.delete(f"/openpost/posts/{post_id}")
    assert r.status_code == 200
    assert client.instance.publications[post_id]["status"] == "failed"


# ---- the binary ------------------------------------------------------------


def test_the_backend_reports_the_folder_and_the_missing_binary(client):
    body = client.get("/openpost/backend/status").json()
    assert body["installed"] is False
    assert body["running"] is False
    assert body["runtime"] == "binary"
    assert body["port"] == 8080


def test_the_setup_route_writes_the_env_without_starting(client):
    body = client.post("/openpost/backend/setup", json={"port": 8093}).json()
    assert body["ok"] is True
    assert body["port"] == 8093
    assert (client.data_dir / "publishing" / "openpost" / ".env").exists()


def test_the_install_job_starts_idle_and_reports_the_folder(client):
    body = client.get("/openpost/backend/install-status").json()
    assert body["state"] == "idle"
    assert body["installed"] is False
    assert body["folder"].endswith(("publishing/openpost", "publishing\openpost"))


def test_starting_without_the_binary_says_so(client):
    body = client.post("/openpost/backend/start", json={"port": 8093, "wait": False}).json()
    assert body["job"]["state"] in ("running", "failed")
