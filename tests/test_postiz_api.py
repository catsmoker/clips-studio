"""The Postiz HTTP routes, over a real database and a real (fake) instance."""

from pathlib import Path

import pytest

pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.state import StateDB
from server import postiz_api, publishing_backend
from server import postiz_service as service
from tests.mock_postiz import MockPostiz


@pytest.fixture
def instance():
    server = MockPostiz().start()
    yield server
    server.stop()


@pytest.fixture
def client(tmp_path: Path, instance):
    db_path = tmp_path / "state.db"
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    app = FastAPI()
    postiz_api.install(app, config={}, db=lambda: StateDB(db_path), data_dir=data_dir)
    c = TestClient(app, base_url="http://127.0.0.1")
    c.db_path = db_path
    c.data_dir = data_dir
    c.instance = instance
    return c


def _configure(client, *, enabled: bool = True) -> None:
    d = StateDB(client.db_path)
    service.save_settings(d, {"enabled": enabled, "base_url": client.instance.url})
    service.save_key(client.data_dir, client.instance.api_key)
    d.close()


def _a_clip(client, tmp_path: Path, name: str = "c.mp4", start: float = 0.0) -> int:
    """One rendered clip row. `start` varies so two calls are two clips."""
    d = StateDB(client.db_path)
    d.upsert_video("v1", title="s")
    f = tmp_path / name
    f.write_bytes(b"\x00" * 4096)
    clip_id = d.add_clip("v1", start, start + 30, 80, "a hook", path=str(f))
    d.close()
    assert clip_id, "the database refused a second, distinct clip"
    return clip_id


# ---- the off/setup boundary ------------------------------------------------


def test_off_looks_absent_but_setup_still_answers(client):
    body = client.get("/postiz/status").json()
    assert body["enabled"] is False
    assert body["base_url"]
    # Publishing 404s when off...
    assert client.get("/postiz/connections").status_code == 404
    assert client.post("/postiz/batch", json={"clip_ids": [1]}).status_code == 404
    # ...but the routes that turn it on keep answering, because they must.
    assert client.get("/postiz/backend/status").status_code == 200
    assert client.post("/postiz/test").status_code == 200


def test_the_key_is_never_returned(client):
    _configure(client)
    text = client.get("/postiz/status").text
    assert client.instance.api_key not in text
    assert "api_key" not in text
    assert client.get("/postiz/status").json()["key_tail"].endswith("key")


# ---- connecting ------------------------------------------------------------


def test_a_good_key_and_address_are_accepted_and_report_accounts(client):
    got = client.put(
        "/postiz/key",
        json={"api_key": client.instance.api_key, "base_url": client.instance.url},
    )
    assert got.status_code == 200
    body = got.json()
    assert body["has_key"] is True
    assert body["accounts"] == 3
    assert body["platforms"] == ["instagram", "tiktok", "youtube"]
    assert client.instance.api_key not in got.text


def test_a_key_that_fails_validation_is_discarded(client):
    got = client.put(
        "/postiz/key",
        json={"api_key": "definitely-wrong", "base_url": client.instance.url},
    )
    assert got.status_code == 400
    assert service.has_key(client.data_dir) is False


def test_an_unreachable_address_is_reported_in_words(client, tmp_path):
    got = client.put(
        "/postiz/key", json={"api_key": "k" * 20, "base_url": "http://127.0.0.1:9"}
    )
    assert got.status_code == 400
    assert "Postiz" in got.json()["detail"]


def test_a_pasted_api_address_is_normalised(client):
    got = client.patch(
        "/postiz/settings",
        json={"base_url": client.instance.url + "/api/public/v1/"},
    )
    assert got.status_code == 200
    assert got.json()["base_url"] == client.instance.url


def test_the_start_screen_asks_for_the_two_things_it_needs(client):
    got = client.post("/postiz/backend/setup", json={"port": 4007})
    assert got.status_code == 200
    body = got.json()
    assert body["ok"] is True
    assert body["url"] == "http://localhost:4007"
    # Docker is not assumed to exist: the panel is told what to do instead.
    assert "docker" in body


def test_backend_status_reports_what_is_missing_without_a_stack(client):
    body = client.get("/postiz/backend/status").json()
    assert body["configured"] is False
    assert "docker" in body
    assert body["job"] == {} or body["job"].get("state") in ("running", "done", "failed")


# ---- accounts --------------------------------------------------------------


def test_connections_list_channels_and_the_chosen_one(client):
    _configure(client)
    got = client.get("/postiz/connections")
    assert got.status_code == 200
    body = got.json()
    assert {c["platform"] for c in body["connections"]} == {"youtube", "instagram", "tiktok"}
    assert body["chosen"]["youtube"] == "int-yt"
    assert body["connect_url"].startswith(client.instance.url)


def test_a_channel_can_be_chosen_when_there_are_two(client):
    _configure(client)
    client.instance.integrations.append(
        {
            "id": "int-yt2",
            "name": "Second Channel",
            "identifier": "youtube",
            "disabled": False,
        }
    )
    got = client.post("/postiz/accounts", json={"accounts": {"youtube": "int-yt2"}})
    assert got.status_code == 200
    assert got.json()["chosen"]["youtube"] == "int-yt2"
    # And it is what a publish would use.
    assert client.get("/postiz/connections").json()["chosen"]["youtube"] == "int-yt2"


def test_choosing_a_channel_that_is_not_connected_is_refused(client):
    _configure(client)
    got = client.post("/postiz/accounts", json={"accounts": {"youtube": "nope"}})
    assert got.status_code == 400


# ---- publishing ------------------------------------------------------------


def test_publishing_one_clip_records_every_destination(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    got = client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube", "tiktok"], "title": "Hello", "description": "Body"},
    )
    assert got.status_code == 200, got.text
    body = got.json()
    assert body["done"] is False
    states = {row["platform"]: row["state"] for row in body["platforms"]}
    assert states == {"youtube": "queued", "tiktok": "queued"}

    # One request, two children, one upload.
    body_sent = client.instance.created()[-1]
    assert len(body_sent["posts"]) == 2
    assert sum(1 for r in client.instance.requests if r["path"].endswith("/upload")) == 1


def test_a_batch_reports_each_clip_and_honours_exclusions(client, tmp_path):
    _configure(client)
    first = _a_clip(client, tmp_path, "a.mp4", 0)
    second = _a_clip(client, tmp_path, "b.mp4", 100)
    got = client.post(
        "/postiz/batch",
        json={
            "clip_ids": [first, second],
            "platforms": ["youtube", "tiktok"],
            "exclude": {str(second): ["tiktok"]},
        },
    )
    assert got.status_code == 200, got.text
    assert len(got.json()["started"]) == 2
    last = client.instance.created()[-1]
    assert len(last["posts"]) == 1  # the second clip went to YouTube only


def test_history_lists_what_was_already_sent_so_it_is_not_sent_twice(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "Hello"},
    )
    got = client.post("/postiz/batch/history", json={"clip_ids": [clip_id]})
    assert got.status_code == 200
    assert got.json()["sent"] == {str(clip_id): ["youtube"]}


def test_a_background_batch_leaves_already_sent_clips_alone(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "Hello"},
    )
    got = client.post(
        "/postiz/batch",
        json={"clip_ids": [clip_id], "platforms": ["youtube"], "skip_already_sent": True},
    )
    assert got.status_code == 200
    assert got.json()["started"] == []
    assert got.json()["skipped"][0]["reason"] == "already sent"


def test_planning_publishes_nothing_and_names_the_times(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    before = len([r for r in client.instance.requests if r["path"].endswith("/upload")])
    got = client.post(
        "/postiz/batch/plan",
        json={"clip_ids": [clip_id], "platforms": ["youtube"], "per_day": 1},
    )
    assert got.status_code == 200
    body = got.json()
    assert body["provider"] == "postiz"
    assert body["items"][0]["publish_at"]
    after = len([r for r in client.instance.requests if r["path"].endswith("/upload")])
    assert after == before  # nothing was uploaded


def test_planning_warns_about_a_platform_with_no_channel(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    got = client.post(
        "/postiz/batch/plan", json={"clip_ids": [clip_id], "platforms": ["pinterest"]}
    )
    assert any("pinterest" in w for w in got.json()["warnings"])


def test_a_draft_is_staged_and_not_recorded(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    got = client.post(
        "/postiz/drafts",
        json={"clip_ids": [clip_id], "platforms": ["youtube"]},
    )
    assert got.status_code == 200
    assert got.json()["started"][0]["draft"] is True
    assert client.instance.created()[-1]["type"] == "draft"
    assert client.get("/postiz/history").json()["posts"] == []


def test_refresh_moves_a_post_to_published_with_its_link(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    published = client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "Hello"},
    ).json()
    for post_id in client.instance.posts:
        client.instance.publish(post_id, "https://youtu.be/xyz")

    got = client.post("/postiz/refresh")
    assert got.status_code == 200
    assert got.json()["updated"] == 1

    rows = {r["platform"]: r for r in published["platforms"]}
    assert rows["youtube"]["state"] == "queued"  # before the refresh

    after = client.post(f"/postiz/refresh/{published['request_id']}").json()
    by_platform = {r["platform"]: r for r in after["platforms"]}
    assert by_platform["youtube"]["state"] == "published"
    assert by_platform["youtube"]["post_url"] == "https://youtu.be/xyz"
    assert after["done"] is True


def test_a_failed_platform_can_be_retried_on_its_own(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube", "tiktok"], "title": "Hello"},
    )
    # YouTube delivers, TikTok fails.
    posts = list(client.instance.posts.items())
    yt = next(p for p in posts if p[1]["integration"]["id"] == "int-yt")
    tt = next(p for p in posts if p[1]["integration"]["id"] == "int-tt")
    client.instance.publish(yt[0], "https://youtu.be/one")
    client.instance.fail(tt[0], "Rate limited")
    client.post("/postiz/refresh")

    got = client.post("/postiz/retry", json={"clip_ids": [clip_id]})
    assert got.status_code == 200
    body = got.json()
    assert body["retried"] == 1
    # The retry carried only TikTok: YouTube was not sent a second time.
    last = client.instance.created()[-1]
    assert [c["integration"]["id"] for c in last["posts"]] == ["int-tt"]


def test_a_scheduled_post_can_be_withdrawn_before_it_goes_out(client, tmp_path):
    _configure(client)
    clip_id = _a_clip(client, tmp_path)
    body = client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "Hello"},
    ).json()
    post_id = next(r["post_id"] for r in body["platforms"] if r["post_id"])
    got = client.delete(f"/postiz/posts/{post_id}")
    assert got.status_code == 200
    assert post_id not in client.instance.posts
    states = {r["platform"]: r["state"] for r in client.get("/postiz/history").json()["posts"]}
    assert states == {"youtube": "failed"}


def test_a_clip_with_no_file_is_refused_before_any_upload(client, tmp_path):
    _configure(client)
    d = StateDB(client.db_path)
    d.upsert_video("v2", title="s")
    clip_id = d.add_clip("v2", 0, 5, 40, "hook", path=str(tmp_path / "missing.mp4"))
    d.close()
    before = len(client.instance.requests)
    got = client.post(
        f"/postiz/clips/{clip_id}/publish",
        json={"platforms": ["youtube"], "title": "Hello"},
    )
    assert got.status_code == 400
    assert len(client.instance.requests) == before


# ---- the local backend -----------------------------------------------------


def test_backup_refuses_politely_before_the_stack_exists(client):
    got = client.post("/postiz/backend/backup")
    assert got.status_code == 200
    assert got.json()["ok"] is False


def test_the_stack_is_written_with_generated_secrets(client):
    publishing_backend.write_stack(client.data_dir, port=4111)
    compose = (client.data_dir / "publishing" / "docker-compose.yml").read_text(encoding="utf-8")
    env = (client.data_dir / "publishing" / "stack.env").read_text(encoding="utf-8")
    assert "4111:5000" in compose
    assert "JWT_SECRET" in env and "DB_PASSWORD" in env
    # Regenerating must not rotate the secrets: every connected account would
    # be signed out and the database unreachable.
    before = env
    publishing_backend.write_stack(client.data_dir, port=4112)
    assert (client.data_dir / "publishing" / "stack.env").read_text(encoding="utf-8") == before
