"""The Postiz client and publisher, against a real (fake) HTTP server.

No network: tests/mock_postiz.py answers on a loopback port, so the client's
URL building, its plain-key Authorization header, the multipart upload and the
create-post body are all exercised for real.
"""

from pathlib import Path

import pytest

from publish.base import FanOutResult
from publish.errors import AuthRequired, NotConnected, PublishError, RateLimited
from publish.postiz import (
    MAX_UPLOAD_BYTES,
    VIDEO_PLATFORMS,
    PostizClient,
    PostizPublisher,
    api_base,
    build_post,
    build_settings,
    normalize_base_url,
)
from tests.mock_postiz import MockPostiz


@pytest.fixture
def server():
    instance = MockPostiz().start()
    yield instance
    instance.stop()


@pytest.fixture
def clip(tmp_path: Path) -> Path:
    """A file with a .mp4 name: the client only ever reads its bytes."""
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"0" * 2048)
    return path


# ---- addresses -------------------------------------------------------------


@pytest.mark.parametrize(
    "given",
    [
        "http://localhost:4007",
        "http://localhost:4007/",
        "http://localhost:4007/api/public/v1",
        "http://localhost:4007/api/public/v1/",
        "localhost:4007",
    ],
)
def test_one_root_from_every_way_of_writing_it(given):
    root = normalize_base_url(given)
    assert root == "http://localhost:4007"
    assert api_base(root) == "http://localhost:4007/api/public/v1"


def test_a_pasted_api_url_does_not_double_the_path():
    """The classic mistake, and the reason normalization exists."""
    root = normalize_base_url("https://postiz.example.com/api/public/v1")
    assert api_base(root) == "https://postiz.example.com/api/public/v1"


@pytest.mark.parametrize("bad", ["", "   ", "ftp://host", "http://", "http://u:p@host", "http://h/x?y=1"])
def test_a_bad_address_is_refused_in_words(bad):
    with pytest.raises(PublishError) as err:
        normalize_base_url(bad)
    assert err.value.message


# ---- the client ------------------------------------------------------------


def test_the_key_is_sent_as_the_header_value_not_a_bearer(server):
    """Postiz reads the raw value; "Bearer x" is a key that fails."""
    PostizClient(server.url, "test-api-key").integrations()
    assert server.requests[-1]["authorization"] == "test-api-key"


def test_no_key_is_not_connected(server):
    with pytest.raises(NotConnected):
        PostizClient(server.url, "").integrations()


def test_a_wrong_key_is_an_auth_failure_the_user_can_act_on(server):
    with pytest.raises(AuthRequired) as err:
        PostizClient(server.url, "nope").integrations()
    assert "Settings" in err.value.message


def test_connected_reads_the_flag(server):
    assert PostizClient(server.url, "test-api-key").is_connected() is True
    assert PostizClient(server.url, "wrong").is_connected() is False


def test_probe_answers_before_there_is_a_key(server):
    """The setup screen watches a container come up before a key exists."""
    assert PostizClient(server.url).probe() == "ready"
    assert PostizClient("http://127.0.0.1:9").probe() == ""


def test_integrations_carry_the_platform_clips_kitty_uses(server):
    rows = PostizClient(server.url, "test-api-key").integrations()
    assert [r["platform"] for r in rows] == ["youtube", "instagram", "tiktok"]
    assert rows[0]["name"] == "My Channel"


def test_an_unreachable_instance_says_so_without_a_traceback():
    client = PostizClient("http://127.0.0.1:9", "key")
    with pytest.raises(PublishError) as err:
        client.integrations()
    assert "running" in err.value.message.lower()


def test_a_server_error_is_retryable(server):
    server.fail_next = (503, {"message": "temporal is down"})
    with pytest.raises(PublishError) as err:
        PostizClient(server.url, "test-api-key").create_post({"posts": [{}]})
    assert err.value.retryable is True


def test_a_rate_limit_is_retryable_and_named(server):
    server.fail_next = (429, {"message": "slow down"})
    with pytest.raises(RateLimited):
        PostizClient(server.url, "test-api-key").create_post({"posts": [{}]})


def test_an_oversized_clip_is_reported_before_it_is_sent(server, clip, monkeypatch):
    monkeypatch.setattr("publish.postiz.MAX_UPLOAD_BYTES", 10)
    # A tiny budget makes the re-encode path run, and with no FFmpeg output it
    # must fail with a sentence rather than a subprocess error.
    client = PostizClient(server.url, "test-api-key")
    with pytest.raises(PublishError):
        client.upload(clip, max_bytes=10)


def test_upload_sends_multipart_and_returns_media(server, clip):
    media = PostizClient(server.url, "test-api-key").upload(clip)
    assert media["id"].startswith("media-")
    assert server.requests[-1]["content_type"].startswith("multipart/form-data")


# ---- settings per platform -------------------------------------------------


def test_youtube_settings_meet_the_documented_requirements():
    got = build_settings("youtube", title="A clip")
    assert got["__type"] == "youtube"
    assert 2 <= len(got["title"]) <= 100
    assert got["type"] == "public"


def test_a_one_letter_youtube_title_is_padded_rather_than_rejected():
    assert len(build_settings("youtube", title="A")["title"]) >= 2


def test_tiktok_carries_every_required_flag():
    got = build_settings("tiktok")
    for key in (
        "privacy_level",
        "duet",
        "stitch",
        "comment",
        "autoAddMusic",
        "brand_content_toggle",
        "brand_organic_toggle",
        "content_posting_method",
    ):
        assert key in got
    # DIRECT_POST publishes; UPLOAD only parks the file in the creator's inbox.
    assert got["content_posting_method"] == "DIRECT_POST"


def test_an_explicit_false_is_not_turned_back_on():
    got = build_settings("tiktok", overrides={"duet": False, "comment": False})
    assert got["duet"] is False and got["comment"] is False


def test_instagram_uses_the_standalone_type_when_that_is_the_account():
    got = build_settings("instagram", identifier="instagram-standalone")
    assert got["__type"] == "instagram-standalone"
    assert got["post_type"] == "post"


def test_pinterest_without_a_board_fails_before_the_upload():
    with pytest.raises(PublishError) as err:
        build_settings("pinterest")
    assert "board" in err.value.message.lower()
    assert build_settings("pinterest", overrides={"board": "b"})["board"] == "b"


def test_platforms_without_settings_need_only_the_type():
    assert build_settings("threads") == {"__type": "threads"}
    assert build_settings("bluesky") == {"__type": "bluesky"}


# ---- the create body -------------------------------------------------------


def test_one_request_one_child_per_destination():
    body = build_post(
        media={"id": "m1", "path": "https://u/m1.mp4"},
        text="hello",
        accounts={
            "youtube": {"id": "int-yt", "identifier": "youtube"},
            "tiktok": {"id": "int-tt", "identifier": "tiktok"},
        },
        title="Title",
        scheduled_for="2030-01-01T10:00:00+00:00",
    )
    assert body["type"] == "schedule"
    assert body["date"] == "2030-01-01T10:00:00+00:00"
    assert len(body["posts"]) == 2
    assert body["posts"][0]["integration"]["id"] == "int-yt"
    assert body["posts"][0]["value"][0]["image"][0]["id"] == "m1"
    assert body["posts"][0]["settings"]["title"] == "Title"


def test_publishing_now_still_sends_a_date(server):
    """Postiz validates the date even for type "now", which its docs omit."""
    body = build_post(
        media={"id": "m1", "path": ""},
        text="x",
        accounts={"youtube": {"id": "int-yt", "identifier": "youtube"}},
        title="T",
    )
    assert body["type"] == "now"
    assert body["date"]


def test_no_connected_account_is_a_clear_error():
    with pytest.raises(NotConnected) as err:
        PostizPublisher(PostizClient("http://127.0.0.1:9", "k"), {}).start(
            Path("x.mp4"), platforms=["youtube"], title="t", text="b"
        )
    assert "youtube" in err.value.message.lower()


# ---- the publisher ---------------------------------------------------------


def test_start_queues_every_destination_and_reports_no_url_yet(server, clip):
    client = PostizClient(server.url, "test-api-key")
    result = PostizPublisher(client).start(
        clip,
        platforms=["youtube", "instagram"],
        title="A title",
        text="A caption",
        scheduled_for="2030-01-01T10:00:00+00:00",
    )
    assert isinstance(result, FanOutResult)
    assert {o.platform for o in result.outcomes} == {"youtube", "instagram"}
    assert all(o.state == "queued" for o in result.outcomes)
    # Nothing may be called published before the platform confirms it.
    assert all(o.post_url == "" for o in result.outcomes)
    assert all(o.post_id.startswith("post-") for o in result.outcomes)
    assert len(server.created()) == 1


def test_a_platform_without_a_channel_fails_the_whole_clip_up_front(server, clip):
    client = PostizClient(server.url, "test-api-key")
    with pytest.raises(NotConnected) as err:
        PostizPublisher(client).start(
            clip, platforms=["youtube", "pinterest"], title="t", text="b"
        )
    assert "Pinterest" in err.value.message
    # And nothing was uploaded: the check happens before the transfer.
    assert not any(r["path"].endswith("/upload") for r in server.requests)


def test_check_promotes_a_post_to_published_with_its_url(server, clip):
    client = PostizClient(server.url, "test-api-key")
    result = PostizPublisher(client).start(
        clip, platforms=["youtube"], title="t", text="b"
    )
    post_id = result.outcomes[0].post_id
    server.publish(post_id, "https://youtu.be/xyz")

    checked = PostizPublisher(client).check(
        [("youtube", post_id)], start="2020-01-01T00:00:00Z", end="2035-01-01T00:00:00Z"
    )
    assert [o.state for o in checked.outcomes] == ["published"]
    assert checked.outcomes[0].post_url == "https://youtu.be/xyz"


def test_check_reports_a_platform_error_in_the_platform_words(server, clip):
    client = PostizClient(server.url, "test-api-key")
    result = PostizPublisher(client).start(clip, platforms=["tiktok"], title="t", text="b")
    post_id = result.outcomes[0].post_id
    server.fail(post_id, "Account banned from posting")

    checked = PostizPublisher(client).check(
        [("tiktok", post_id)], start="2020-01-01T00:00:00Z", end="2035-01-01T00:00:00Z"
    )
    assert checked.outcomes[0].state == "failed"
    assert "banned" in checked.outcomes[0].error


def test_a_draft_is_staged_and_never_delivered(server, clip):
    client = PostizClient(server.url, "test-api-key")
    PostizPublisher(client).start(
        clip, platforms=["youtube"], title="t", text="b", draft=True
    )
    body = server.created()[-1]
    assert body["type"] == "draft"
    assert next(iter(server.posts.values()))["state"] == "DRAFT"


def test_an_empty_platform_list_raises_rather_than_sending_nothing(clip):
    with pytest.raises(NotConnected):
        PostizPublisher(
            PostizClient("http://127.0.0.1:9", "k"), {}
        ).start(clip, platforms=[], title="t", text="b")


def test_only_video_platforms_are_offered():
    assert set(VIDEO_PLATFORMS) == {
        "youtube",
        "instagram",
        "facebook",
        "tiktok",
        "x",
        "threads",
        "bluesky",
        "linkedin",
        "pinterest",
    }
    assert MAX_UPLOAD_BYTES > 0
