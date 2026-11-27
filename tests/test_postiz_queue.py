"""Durability: the queue survives a restart, and nothing is claimed twice.

These are the promises that matter when the machine is switched off in the
middle of a 37-clip schedule, so they are tested against the real database and
the real service functions rather than a stand-in.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.state import StateDB
from server import postiz_service as service
from tests.mock_postiz import MockPostiz


@pytest.fixture
def instance():
    server = MockPostiz().start()
    yield server
    server.stop()


@pytest.fixture
def env(tmp_path: Path, instance):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db_path = tmp_path / "state.db"
    db = StateDB(db_path)
    service.save_settings(db, {"enabled": True, "base_url": instance.url})
    service.save_key(data_dir, instance.api_key)

    def a_clip(start: float = 0.0, name: str = "c.mp4") -> int:
        db.upsert_video("v1", title="s")
        path = tmp_path / name
        path.write_bytes(b"\x00" * 1024)
        return db.add_clip("v1", start, start + 20, 80, "hook", path=str(path))

    db.a_clip = a_clip  # convenience for the tests below
    yield {"db": db, "db_path": db_path, "data_dir": data_dir, "instance": instance}
    db.conn.close()


# ---- the queue survives a restart -----------------------------------------


def test_a_scheduled_run_is_still_there_after_a_restart(env):
    clip = env["db"].a_clip()
    out = service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"], per_day=1
    )
    assert out["started"]

    # The app is closed and reopened: a brand new connection to the same file.
    fresh = StateDB(env["db_path"])
    try:
        rows = fresh.clip_publishes(clip)
        assert rows and rows[0]["state"] == "queued"
        assert rows[0]["scheduled_for"]
        assert rows[0]["post_id"]
        assert service.pending_posts(fresh), "the post was forgotten across a restart"
    finally:
        fresh.conn.close()


def test_the_plan_a_person_saw_is_the_schedule_that_was_sent(env):
    clip = env["db"].a_clip()
    slots = service.schedule_times(env["db"], 1, per_day=2, gap_hours=1)
    service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"], per_day=2
    )
    row = env["db"].clip_publishes(clip)[0]
    assert row["scheduled_for"] == slots[0]


def test_a_second_run_queues_behind_the_first(env):
    first = env["db"].a_clip(0, "a.mp4")
    second = env["db"].a_clip(100, "b.mp4")
    service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[first], platforms=["youtube"], per_day=1
    )
    taken = service.committed_times(env["db"])
    service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[second], platforms=["youtube"], per_day=1
    )
    new_slot = env["db"].clip_publishes(second)[0]["scheduled_for"]
    assert new_slot not in taken
    assert new_slot > taken[0]


# ---- the duplicate guard ---------------------------------------------------


def test_oncerefuses_to_send_a_clip_that_already_went(env):
    clip = env["db"].a_clip()
    service.publish_clips(env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"])
    before = len(env["instance"].created())
    out = service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"], once=True
    )
    assert out["started"] == []
    assert out["skipped"][0]["reason"] == "already sent"
    assert len(env["instance"].created()) == before


def test_a_rerender_does_not_become_a_second_post(env):
    """Applying edits deletes the clip row and inserts a new one, keeping the
    same seconds of the same video as its identity through
    (video_id, start_s, end_s), because clip_id is gone."""
    clip = env["db"].a_clip()
    service.publish_clips(env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"])
    row = env["db"].clip_publishes(clip)[0]

    # The re-render: remove the row, insert a new one for the same media.
    env["db"].conn.execute("DELETE FROM clips WHERE id = ?", (clip,))
    env["db"].conn.commit()
    rerendered = env["db"].add_clip(
        "v1", row["start_s"], row["end_s"], 80, "hook", path=str(env["data_dir"] / "new.mp4")
    )
    assert rerendered and rerendered != clip
    fresh = env["db"].get_clip(rerendered)
    assert service.already_sent(env["db"], fresh, ["youtube"]) == {"youtube"}


def test_a_failure_holds_nothing_back_from_a_retry(env):
    clip = env["db"].a_clip()
    service.publish_clips(env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube"])
    service.mark_failed(env["db"], clip, "youtube", "it broke", retryable=False)
    clip_row = env["db"].get_clip(clip)
    assert service.already_sent(env["db"], clip_row, ["youtube"]) == set()


# ---- failures, retries and backoff ----------------------------------------


def test_a_retryable_failure_gets_a_time_to_try_again(env):
    clip = env["db"].a_clip()
    service.mark_failed(env["db"], clip, "youtube", "Postiz asked us to slow down",
                        retryable=True, attempts=1)
    row = env["db"].clip_publishes(clip)[0]
    assert row["state"] == "failed"
    assert row["next_retry_at"]
    assert row["attempts"] == 1


def test_a_failure_only_the_creator_can_fix_is_not_retried(env):
    clip = env["db"].a_clip()
    service.mark_failed(env["db"], clip, "pinterest", "Pinterest needs a board.",
                        retryable=False)
    row = env["db"].clip_publishes(clip)[0]
    assert row["next_retry_at"] == ""


def test_the_backoff_grows_and_then_stops(env):
    assert service.backoff_seconds(0) < service.backoff_seconds(2)
    assert service.backoff_seconds(20) == service.RETRY_MAX_SECONDS
    clip = env["db"].a_clip()
    service.mark_failed(
        env["db"], clip, "youtube", "broken",
        retryable=True, attempts=service.RETRY_MAX_ATTEMPTS,
    )
    assert env["db"].clip_publishes(clip)[0]["next_retry_at"] == ""


def test_a_due_retry_is_picked_up_and_sent(env):
    clip = env["db"].a_clip()
    env["db"].record_clip_publish(
        clip, "youtube",
        {
            "provider": "postiz", "state": "failed", "error": "temporary",
            "attempts": 1,
            "next_retry_at": (
                datetime.now(timezone.utc) - timedelta(minutes=1)
            ).isoformat(timespec="seconds"),
        },
    )
    assert [r["clip_id"] for r in service.due_retries(env["db"])] == [clip]

    out = service.auto_retry(env["db"], env["data_dir"])
    assert out["retried"] == 1
    assert out["started"]
    row = env["db"].clip_publishes(clip)[0]
    assert row["state"] == "queued"
    assert row["post_id"]


def test_a_retry_that_is_not_due_yet_is_left_alone(env):
    clip = env["db"].a_clip()
    env["db"].record_clip_publish(
        clip, "youtube",
        {
            "state": "failed", "error": "later",
            "attempts": 1,
            "next_retry_at": (
                datetime.now(timezone.utc) + timedelta(hours=1)
            ).isoformat(timespec="seconds"),
        },
    )
    assert service.due_retries(env["db"]) == []
    assert service.auto_retry(env["db"], env["data_dir"])["retried"] == 0


# ---- crash recovery --------------------------------------------------------


def test_a_send_interrupted_by_a_crash_is_reported_not_guessed(env):
    """Never silently "published", and never silently re-sent either."""
    clip = env["db"].a_clip()
    env["db"].record_clip_publish(
        clip, "youtube",
        {"provider": "postiz", "state": "sending", "post_id": "", "error": "",
         "updated_at": (datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds")},
    )
    # record_clip_publish always stamps updated_at, so age it by hand.
    env["db"].conn.execute(
        "UPDATE clip_publishes SET updated_at = ? WHERE clip_id = ?",
        ((datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds"), clip),
    )
    env["db"].conn.commit()

    settled = service.reconcile_sending(env["db"], env["data_dir"])
    assert settled["failed"] == 1
    row = env["db"].clip_publishes(clip)[0]
    assert row["state"] == "failed"
    assert "Postiz" in row["error"]
    assert row["state"] != "published"


def test_a_fresh_send_in_progress_is_not_touched(env):
    clip = env["db"].a_clip()
    env["db"].record_clip_publish(clip, "youtube", {"state": "sending"})
    assert service.reconcile_sending(env["db"], env["data_dir"])["failed"] == 0
    assert env["db"].clip_publishes(clip)[0]["state"] == "sending"


# ---- scheduling ------------------------------------------------------------


def test_a_daily_budget_spreads_across_days(env):
    times = service.schedule_times(env["db"], 5, per_day=2, gap_hours=2)
    assert len(times) == 5
    days = {t[:10] for t in times}
    assert len(days) == 3


def test_no_budget_means_no_times(env):
    assert service.schedule_times(env["db"], 3, per_day=0) == []


def test_upcoming_lists_the_plan_soonest_first(env):
    clip = env["db"].a_clip()
    service.publish_clips(
        env["db"], env["data_dir"], clip_ids=[clip], platforms=["youtube", "tiktok"], per_day=1
    )
    rows = service.upcoming(env["db"])
    assert len(rows) == 2
    assert [r["scheduled_for"] for r in rows] == sorted(r["scheduled_for"] for r in rows)
    assert rows[0]["title"]


def test_captions_lead_with_the_hook_and_never_repeat_it(env):
    clip = env["db"].a_clip()
    row = env["db"].get_clip(clip)
    text = service.caption_for(row, standing="Follow for more", hashtags=["#clips"])
    assert text.count("hook") == 1
    assert "Follow for more" in text
    assert "#clips" in text


def test_the_old_fallback_caption_is_dropped(env):
    clip = env["db"].a_clip()
    env["db"].conn.execute(
        "UPDATE clips SET description = ? WHERE id = ?",
        ("Clip from: somebody else's video", clip),
    )
    env["db"].conn.commit()
    text = service.caption_for(env["db"].get_clip(clip))
    assert "Clip from:" not in text
