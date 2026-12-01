"""An ``uploaded`` YouTube row whose video vanishes is noticed by the ledger itself.

Before: ``recheck_published_videos`` looked only at ``published`` rows, and a
resumed ``uploaded`` row skipped the post-insert lookup, so a video removed while
its row waited for the playlist step stayed ``uploaded`` forever and nothing said
so. Now the dispatcher's periodic recheck covers it: absent twice, the row goes
``missing_remote`` with an incident, is never re-uploaded, and ``publishing-status
--validate`` names it with when it was found. Fakes only, synthetic ids."""

from __future__ import annotations

import pytest

from gomoveshift.cli.handlers.pub_status import validate_restored_state
from gomoveshift.health.store import load_all
from gomoveshift.publishing import queue as q
from gomoveshift.publishing import youtube_adapter
from gomoveshift.publishing.youtube_adapter import recheck_published_videos

NOW = "2026-12-01T12:00:00+00:00"


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(youtube_adapter, "_sleep", lambda _s: None)


@pytest.fixture
def incidents(tmp_path, monkeypatch):
    out = tmp_path / "incidents"
    monkeypatch.setenv("GMS_HEALTH_INCIDENTS_DIR", str(out))
    return out


@pytest.fixture
def conn(tmp_path):
    c = q.open_queue_db(tmp_path / "seo")
    yield c
    c.close()


class _Svc:
    """``videos().list(part, id).execute()`` returning only the ids in ``live``."""

    def __init__(self, live=()):
        self.live, self.calls = set(live), []

    def videos(self):
        return self

    def list(self, part, id):  # noqa: A002
        self._ids = id.split(",")
        return self

    def execute(self):
        self.calls.append(self._ids)
        return {"items": [{"id": v} for v in self._ids if v in self.live]}


def _uploaded(conn, index, video_id, *, lease_until=None):
    did = q.enqueue(conn, "proj", index, "youtube", f"h{index}")
    q.transition(conn, did, "queued", "submitting")
    q.transition(conn, did, "submitting", "uploaded", platform_upload_id=video_id)
    if lease_until:
        conn.execute(
            "UPDATE deliveries SET lease_owner='w1', lease_expires_at=? WHERE id=?",
            (lease_until, did),
        )
        conn.commit()
    return did


def _row(conn, did):
    return conn.execute("SELECT * FROM deliveries WHERE id=?", (did,)).fetchone()


def test_uploaded_row_whose_video_vanished_goes_missing_remote_with_incident(conn, incidents):
    gone = _uploaded(conn, 0, "VIDGONE0029")
    svc = _Svc()
    assert recheck_published_videos(conn, svc, now=NOW) == 1
    assert svc.calls == [["VIDGONE0029"], ["VIDGONE0029"]]
    row = _row(conn, gone)
    assert row["status"] == q.STATUS_MISSING_REMOTE
    # The receipt of what vanished stays on the row; nothing re-uploads it.
    assert row["platform_upload_id"] == "VIDGONE0029"
    assert row["updated_at"] == NOW
    rows, _ = load_all(incidents)
    assert [r["kind"] for r in rows] == [youtube_adapter.MISSING_VIDEO_KIND]
    assert rows[0]["delivery_id"] == gone


def test_uploaded_row_whose_video_is_live_stays_uploaded_and_is_stamped(conn, incidents):
    did = _uploaded(conn, 0, "VIDLIVE0001")
    assert recheck_published_videos(conn, _Svc(live={"VIDLIVE0001"}), now=NOW) == 0
    row = _row(conn, did)
    assert row["status"] == "uploaded"
    assert row["remote_checked_at"] == NOW
    assert load_all(incidents)[0] == []


def test_uploaded_row_with_a_live_lease_is_not_looked_up(conn, incidents):
    did = _uploaded(conn, 0, "VIDGONE0001", lease_until="2026-12-01T12:05:00+00:00")
    svc = _Svc()
    assert recheck_published_videos(conn, svc, now=NOW) == 0
    assert svc.calls == []
    assert _row(conn, did)["status"] == "uploaded"
    # Once the lease has lapsed the worker is gone, so the row is checked.
    assert recheck_published_videos(conn, svc, now="2026-12-01T12:06:00+00:00") == 1
    assert _row(conn, did)["status"] == q.STATUS_MISSING_REMOTE


def test_validate_names_the_vanished_row_and_when_it_was_found(conn, incidents):
    gone = _uploaded(conn, 0, "VIDGONE0029")
    recheck_published_videos(conn, _Svc(), now=NOW)
    # A later touch of updated_at does not move the found time: the audit log decides.
    conn.execute("UPDATE deliveries SET updated_at='2026-12-02T00:00:00+00:00' WHERE id=?", (gone,))
    conn.commit()
    problems = [p for p in validate_restored_state(conn, None) if p.kind == "missing_remote"]
    assert [p.delivery_id for p in problems] == [gone]
    assert "VIDGONE0029" in problems[0].detail
    assert f"found missing {NOW}" in problems[0].detail
    assert "recover-terminal" in problems[0].detail


def test_validate_falls_back_to_updated_at_without_an_audit_row(conn):
    did = q.enqueue(conn, "proj", 3, "youtube", "h3")
    conn.execute(
        "UPDATE deliveries SET status='missing_remote', platform_upload_id='GONE1', "
        "updated_at='2026-11-30T08:00:00+00:00' WHERE id=?",
        (did,),
    )
    conn.execute(
        "INSERT INTO response_log (at, platform, state, cap, action, mode, reason) "
        "VALUES ('2026-11-30T09:00:00+00:00', 'youtube', 'x', 0, 'mark_missing_remote', "
        "'live', 'not json')"
    )
    conn.commit()
    (problem,) = [p for p in validate_restored_state(conn, None) if p.kind == "missing_remote"]
    assert "found missing 2026-11-30T08:00:00+00:00" in problem.detail
