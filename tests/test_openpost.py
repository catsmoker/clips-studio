"""Tests for the Docker-free publishing backend.

Three layers, because a failure in any one of them looks the same to the
creator (the clip never appears):

* the provider client against a fake OpenPost (:mod:`tests.mock_openpost`);
* the service module, which owns settings, the token and the account map;
* the routes, which are the exact ones the Postiz backend is mounted on, so
  they must behave identically for both.
"""

from pathlib import Path

import pytest

from publish.errors import AuthRequired, NotConnected, PublishError
from publish.openpost import (
    MAX_UPLOAD_BYTES,
    OpenPostClient,
    OpenPostPublisher,
    api_base,
    build_publication,
    normalize_base_url,
)
from tests.mock_openpost import FakeOpenPost

# ---- addressing ------------------------------------------------------------


def test_the_instance_root_is_found_in_whatever_was_pasted():
    assert normalize_base_url("http://localhost:8080") == "http://localhost:8080"
    assert normalize_base_url("http://localhost:8080/") == "http://localhost:8080"
    assert (
        normalize_base_url("http://localhost:8080/api/v1") == "http://localhost:8080"
    )
    # A reverse proxy may mount it under a prefix; the prefix is kept.
    assert normalize_base_url("https://post.example.com/clips") == (
        "https://post.example.com/clips"
    )
    assert api_base("http://localhost:8080") == "http://localhost:8080/api/v1"


def test_a_bare_host_gets_a_scheme_and_a_bad_one_is_refused():
    assert normalize_base_url("localhost:8080") == "http://localhost:8080"
    with pytest.raises(PublishError):
        normalize_base_url("")
    with pytest.raises(PublishError):
        normalize_base_url("ftp://example.com")
    with pytest.raises(PublishError):
        normalize_base_url("http://user:pw@localhost:8080")


# ---- the client ------------------------------------------------------------


def test_readiness_needs_no_token():
    with FakeOpenPost() as fake:
        client = OpenPostClient(fake.url, "")
        assert client.ready()["status"] == "ready"


def test_a_wrong_token_is_reported_not_raised_by_probe():
    with FakeOpenPost() as fake:
        doc = OpenPostClient(fake.url, "op_cli_wrong").probe()
        assert doc["ready"] is True
        assert doc["workspaces"] == []
        assert doc["token_error"]


def test_an_unreachable_server_reads_as_not_ready():
    # Port 9 is the discard port: nothing listens, connections are refused.
    doc = OpenPostClient("http://127.0.0.1:9", "op_cli_test").probe()
    assert doc == {"ready": False, "database": "", "workspaces": []}


def test_a_request_without_a_token_says_so_before_any_network_call():
    with FakeOpenPost() as fake:
        client = OpenPostClient(fake.url, "")
        with pytest.raises(NotConnected):
            client.accounts()


def test_one_upload_serves_every_destination(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x" * 4096)
    with FakeOpenPost() as fake:
        client = OpenPostClient(fake.url, fake.token)
        publisher = OpenPostPublisher(client)
        result = publisher.start(
            clip, platforms=["youtube", "tiktok"], title="A clip", text="caption"
        )
        assert [o.platform for o in result.outcomes] == ["youtube", "tiktok"]
        assert all(o.state == "queued" for o in result.outcomes)
        # One upload, two destinations.
        assert len(fake.uploads) == 1
        assert next(iter(fake.uploads.values()))["bytes"] == 4096


def test_the_publication_carries_a_rendition_per_account():
    body = build_publication(
        workspace_id="ws-1",
        media_id="media-1",
        accounts={"youtube": {"id": "acc-y"}, "tiktok": {"id": "acc-t"}},
        title="A clip",
        text="caption",
    )
    assert body["social_account_ids"] == ["acc-y", "acc-t"]
    assert [r["social_account_id"] for r in body["renditions"]] == ["acc-y", "acc-t"]
    assert body["media"] == [{"media_id": "media-1", "role": "attachment"}]
    assert body["content_profile"] == "short_video"
    assert "scheduled_at" not in body


def test_a_scheduled_publication_carries_its_time():
    body = build_publication(
        workspace_id="ws-1",
        media_id="m",
        accounts={"youtube": {"id": "a"}},
        title="t",
        text="x",
        scheduled_for="2026-01-01T10:00:00Z",
    )
    assert body["scheduled_at"] == "2026-01-01T10:00:00Z"


def test_a_platform_that_is_not_connected_is_refused_before_the_upload(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    with FakeOpenPost() as fake:
        publisher = OpenPostPublisher(OpenPostClient(fake.url, fake.token))
        with pytest.raises(NotConnected) as err:
            publisher.start(clip, platforms=["youtube", "pinterest"], title="t", text="x")
        assert "Pinterest" in str(err.value)
        # The refusal happened before a 200 MB transfer.
        assert fake.uploads == {}


def test_a_publication_with_no_destination_is_not_a_server_error():
    """OpenPost answers 503 with "no destinations"; a retry would never fix it."""
    with FakeOpenPost() as fake:
        client = OpenPostClient(fake.url, fake.token)
        pub = client.create_publication(
            {
                "workspace_id": "ws-1",
                "title": "t",
                "content_profile": "short_video",
                "source_text": "x",
            }
        )
        with pytest.raises(NotConnected):
            client.publish_now(pub["id"])


def test_a_published_rendition_is_the_only_thing_reported_published(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    with FakeOpenPost() as fake:
        fake.publish_delay_reads = 1
        publisher = OpenPostPublisher(OpenPostClient(fake.url, fake.token))
        started = publisher.start(clip, platforms=["youtube"], title="t", text="x")
        first = publisher.check([("youtube", started.request_id)])
        assert [o.state for o in first.outcomes] == ["processing"]
        second = publisher.check([("youtube", started.request_id)])
        assert [o.state for o in second.outcomes] == ["published"]
        assert second.outcomes[0].post_url.startswith("https://example.test/")


def test_a_failed_rendition_keeps_its_own_error(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    with FakeOpenPost() as fake:
        publisher = OpenPostPublisher(OpenPostClient(fake.url, fake.token))
        started = publisher.start(clip, platforms=["youtube"], title="t", text="x")
        fake.publications[started.request_id]["renditions"][0]["status"] = "failed"
        fake.publications[started.request_id]["renditions"][0]["error_message"] = (
            "YouTube refused the upload: quota exceeded"
        )
        outcome = publisher.check([("youtube", started.request_id)]).outcomes[0]
        assert outcome.state == "failed"
        assert "quota" in outcome.error


def test_a_bad_token_is_an_auth_problem_not_a_generic_error():
    with FakeOpenPost() as fake:
        client = OpenPostClient(fake.url, "op_cli_wrong")
        with pytest.raises(AuthRequired):
            client.accounts()


def test_withdrawing_cancels_rather_than_deletes_a_published_post(tmp_path):
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"x")
    with FakeOpenPost() as fake:
        publisher = OpenPostPublisher(OpenPostClient(fake.url, fake.token))
        started = publisher.start(clip, platforms=["youtube"], title="t", text="x")
        publisher.withdraw(started.request_id)
        assert fake.publications[started.request_id]["status"] == "failed"


def test_the_upload_cap_is_a_sane_number():
    assert MAX_UPLOAD_BYTES >= 100 * 1024 * 1024


# ---- the service -----------------------------------------------------------


@pytest.fixture()
def state(tmp_path):
    from core.state import StateDB

    db = StateDB(tmp_path / "state.db")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    yield db, data_dir
    db.conn.close()


def test_settings_round_trip_and_defaults(state):
    from server import openpost_service as service

    db, _ = state
    assert service.load_settings(db)["base_url"] == "http://localhost:8080"
    service.save_settings(db, {"enabled": True, "workspace_id": "ws-1"})
    again = service.load_settings(db)
    assert again["enabled"] is True
    assert again["workspace_id"] == "ws-1"


def test_the_token_is_stored_once_and_masked(state):
    from server import openpost_service as service

    db, data_dir = state
    service.save_key(data_dir, "op_cli_abcdefgh")
    assert service.has_key(data_dir)
    assert service.key_tail(data_dir) == "efgh"
    payload = service.status_payload(db, data_dir)
    assert payload["has_key"] is True
    assert "op_cli_abcdefgh" not in str(payload)


def test_status_answers_without_touching_the_network(state):
    from server import openpost_service as service

    db, data_dir = state
    payload = service.status_payload(db, data_dir)
    assert payload["backend"] == "openpost"
    assert payload["enabled"] is False
    assert payload["mode"] == "local"
    assert payload["storage"]


def test_health_probes_the_instance_and_counts_accounts(state):
    from server import openpost_service as service

    db, data_dir = state
    with FakeOpenPost() as fake:
        service.save_settings(db, {"enabled": True, "base_url": fake.url, "workspace_id": "ws-1"})
        service.save_key(data_dir, fake.token)
        out = service.health(db, data_dir, probe=True)
        assert out["reachable"] is True
        assert out["authorised"] is True
        assert out["accounts"] == 2
        assert out["platforms"] == ["tiktok", "youtube"]
        assert out["last_seen_name"] == service.instance_name(fake.url)


def test_a_chosen_account_wins_over_the_first_one(state):
    from server import openpost_service as service

    db, data_dir = state
    with FakeOpenPost(
        accounts=[
            {"id": "a1", "platform": "youtube", "is_active": True},
            {"id": "a2", "platform": "youtube", "is_active": True},
        ]
    ) as fake:
        service.save_settings(db, {"base_url": fake.url, "workspace_id": "ws-1"})
        service.save_key(data_dir, fake.token)
        client = service.client_from_settings(db, data_dir)
        assert service.resolve_accounts(db, client)["youtube"]["id"] == "a1"
        service.save_settings(db, {"accounts": {"youtube": "a2"}})
        assert service.resolve_accounts(db, client)["youtube"]["id"] == "a2"


def test_a_stale_account_choice_falls_back_to_the_live_one(state):
    from server import openpost_service as service

    db, data_dir = state
    with FakeOpenPost(
        accounts=[{"id": "a1", "platform": "youtube", "is_active": True}]
    ) as fake:
        service.save_settings(
            db, {"base_url": fake.url, "workspace_id": "ws-1", "accounts": {"youtube": "gone"}}
        )
        service.save_key(data_dir, fake.token)
        client = service.client_from_settings(db, data_dir)
        assert service.resolve_accounts(db, client)["youtube"]["id"] == "a1"


# ---- the backend folder ----------------------------------------------------


def test_the_env_file_keeps_its_secrets_across_writes(tmp_path):
    from server import openpost_backend as backend

    first = backend.write_env(tmp_path, port=8090)
    second = backend.write_env(tmp_path, port=8091)
    assert first["OPENPOST_ENCRYPTION_KEY"] == second["OPENPOST_ENCRYPTION_KEY"]
    assert first["OPENPOST_JWT_SECRET"] == second["OPENPOST_JWT_SECRET"]
    # The address follows the port; the secrets do not change.
    assert second["OPENPOST_APP_URL"] == "http://localhost:8091"
    assert second["OPENPOST_MEDIA_URL"] == "http://localhost:8091/media"


def test_status_says_what_is_installed_and_where(tmp_path):
    from server import openpost_backend as backend

    out = backend.status(tmp_path)
    assert out["installed"] is False
    assert out["running"] is False
    assert out["port"] == 8080
    assert out["folder"].endswith("publishing\\openpost") or out["folder"].endswith(
        "publishing/openpost"
    )


def test_starting_without_a_binary_refuses_with_the_reason(tmp_path):
    from server import openpost_backend as backend

    out = backend.start(tmp_path)
    assert out["ok"] is False
    assert "not installed" in out["error"]


def test_setup_writes_the_env_without_starting_anything(tmp_path):
    from server import openpost_backend as backend

    out = backend.write_stack(tmp_path, port=8092)
    assert out["port"] == 8092
    assert out["url"] == "http://localhost:8092"
    assert (Path(tmp_path) / "publishing" / "openpost" / ".env").exists()


def test_signing_up_can_be_closed(tmp_path):
    from server import openpost_backend as backend

    backend.write_env(tmp_path)
    assert backend.status(tmp_path)["signups_open"] is True
    backend.set_registration(tmp_path, open=False)
    assert backend.status(tmp_path)["signups_open"] is False


def test_a_backup_contains_the_env_because_it_holds_the_keys(tmp_path):
    import zipfile

    from server import openpost_backend as backend

    backend.write_env(tmp_path)
    out = backend.backup(tmp_path)
    assert out["ok"] is True
    with zipfile.ZipFile(out["path"]) as bundle:
        names = bundle.namelist()
    assert ".env" in names


def test_a_download_failure_is_reported_not_raised(tmp_path, monkeypatch):
    from server import openpost_backend as backend

    def boom():
        raise OSError("no network")

    monkeypatch.setattr(backend, "_github_latest", boom)
    out = backend.download(tmp_path)
    assert out["ok"] is False
    assert "GitHub" in out["error"]
