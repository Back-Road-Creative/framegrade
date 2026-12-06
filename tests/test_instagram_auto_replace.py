"""A failed Instagram reel gets ONE automatic replacement row (owner, 2026-12-05).

``replace_failed_instagram`` (called by ``dispatch-queue`` after the slot refill) queues one
new row for a recent ``failed_permanent`` Instagram row through
``queue.recover_terminal_delivery``, in the next free Instagram slot, once the recovery gates
pass. Never a shadow row, never a second automatic replacement in one chain (the bound: a
replacement that fails too is left to a person), never an old failure. Synthetic data only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from gomoveshift.publishing.queue import RecoveryRefusedError, enqueue, open_queue_db
from gomoveshift.publishing.queue_slot_refill import (
    AUTO_REPLACE_AUTHORIZED_BY,
    REPLACE_WINDOW,
    replace_failed_instagram,
)

NOW = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)
POOL = ["13:00", "16:00"]


def _grid(_row):
    return POOL, ZoneInfo("UTC")


def _pass(row, now):
    return {"status": row["status"], "container": "gone"}


class Env:
    def __init__(self, conn):
        self.conn = conn
        self._n = 0

    def add(
        self,
        *,
        status="failed_permanent",
        shadow=0,
        platform="instagram",
        slot=None,
        updated=None,
        recovers=None,
        by=None,
        project=None,
        index=1,
    ):
        self._n += 1
        plan_hash = "H" if recovers is None else f"H#recovers-{recovers}"
        rid = enqueue(
            self.conn,
            project or f"proj{self._n}",
            index,
            platform,
            plan_hash,
            sidecar_path=f"/nowhere/{self._n}.json",
            scheduled_at=(slot or NOW - timedelta(days=1)).isoformat(),
        )
        self.conn.execute(
            "UPDATE deliveries SET status=?, shadow=?, updated_at=?, recovers_delivery_id=?, "
            "recovery_authorized_by=? WHERE id=?",
            (status, shadow, (updated or NOW - timedelta(hours=2)).isoformat(), recovers, by, rid),
        )
        self.conn.commit()
        return rid

    def run(self, *, apply=True, gates=_pass, now=NOW):
        return replace_failed_instagram(
            self.conn, apply=apply, now=now, grid_for=_grid, gates=gates
        )

    def rows(self, **where):
        sql = "SELECT * FROM deliveries WHERE " + " AND ".join(f"{k}=?" for k in where)  # noqa: S608
        return self.conn.execute(sql, tuple(where.values())).fetchall()


@pytest.fixture
def env(tmp_path):
    conn = open_queue_db(tmp_path / "q")
    yield Env(conn)
    conn.close()


def test_failed_row_gets_exactly_one_queued_replacement_in_the_next_free_slot(env):
    failed = env.add(project="reel")
    env.run()
    env.run()  # a second pass adds nothing
    new = env.rows(recovers_delivery_id=failed)
    assert len(new) == 1
    row = new[0]
    assert (row["status"], row["platform"], row["shadow"]) == ("queued", "instagram", 0)
    assert (row["project_name"], row["short_index"]) == ("reel", 1)
    assert row["recovery_authorized_by"] == AUTO_REPLACE_AUTHORIZED_BY
    assert row["scheduled_at"] == datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc).isoformat()


def test_slot_skips_hours_other_instagram_rows_hold(env):
    env.add(project="a", status="queued", slot=datetime(2026, 12, 5, 16, 0, tzinfo=timezone.utc))
    failed = env.add(project="b")
    env.run()
    (row,) = env.rows(recovers_delivery_id=failed)
    assert row["scheduled_at"] == datetime(2026, 12, 6, 13, 0, tzinfo=timezone.utc).isoformat()


def test_two_failures_get_two_different_slots(env):
    a, b = env.add(project="a"), env.add(project="b")
    env.run()
    slots = {r["scheduled_at"] for r in env.rows(status="queued")}
    assert len(slots) == 2 and len(env.rows(recovers_delivery_id=a)) == 1
    assert len(env.rows(recovers_delivery_id=b)) == 1


def test_dry_run_writes_nothing(env):
    env.add()
    acts = env.run(apply=False)
    assert env.rows(status="queued") == [] and acts and acts[0].kind == "replaced"


def test_a_shadow_row_and_other_platforms_are_left_alone(env):
    env.add(shadow=1)
    env.add(platform="youtube")
    env.run()
    assert env.rows(status="queued") == []


def test_an_old_failure_is_left_to_a_person(env):
    env.add(updated=NOW - REPLACE_WINDOW - timedelta(hours=1))
    env.run()
    assert env.rows(status="queued") == []


def test_replacement_that_fails_too_is_never_replaced_again(env):
    first = env.add(project="reel")
    env.run()
    (second,) = env.rows(recovers_delivery_id=first)
    env.conn.execute("UPDATE deliveries SET status='failed_permanent' WHERE id=?", (second["id"],))
    env.conn.commit()
    acts = env.run()
    assert len(env.rows(recovers_delivery_id=second["id"])) == 0
    assert env.rows(status="queued") == []
    assert [a.kind for a in acts] == ["skipped"] and "already" in acts[0].reason


def test_a_person_recovered_row_that_fails_gets_one_automatic_replacement_then_stops(env):
    original = env.add(project="reel", updated=NOW - timedelta(days=30))
    manual = env.add(project="reel", recovers=original, by="JP 2026-12-01: retry")
    env.run()
    assert len(env.rows(recovers_delivery_id=manual)) == 1
    (auto,) = env.rows(recovers_delivery_id=manual)
    env.conn.execute("UPDATE deliveries SET status='failed_permanent' WHERE id=?", (auto["id"],))
    env.conn.commit()
    env.run()
    assert len(env.rows(recovers_delivery_id=auto["id"])) == 0


def test_a_row_already_recovered_is_not_replaced_again(env):
    failed = env.add(project="reel")
    env.add(project="reel", status="queued", recovers=failed, by="JP")
    env.run()
    assert len(env.rows(recovers_delivery_id=failed)) == 1


def test_a_refused_gate_queues_nothing_and_is_reported(env):
    env.add()

    def refuse(row, now):
        raise RecoveryRefusedError("remote duplicate found on the account")

    acts = env.run(gates=refuse)
    assert env.rows(status="queued") == []
    assert [a.kind for a in acts] == ["unrecoverable"] and "duplicate" in acts[0].reason
    assert acts[0].line().startswith("IG_REPLACE_REFUSED ")


def test_no_free_slot_queues_nothing(env):
    env.add()
    acts = replace_failed_instagram(
        env.conn, apply=True, now=NOW, grid_for=lambda row: None, gates=_pass
    )
    assert env.rows(status="queued") == [] and acts[0].kind == "skipped"


def test_dispatch_queue_wiring_runs_the_gate_with_the_recover_terminal_gates(
    env, capsys, monkeypatch
):
    """The drain's hook builds the real gate set once and prints one line per row."""
    from types import SimpleNamespace

    from gomoveshift.cli.handlers import dispatch_queue as dq
    from gomoveshift.cli.handlers import queue_recover as qr

    failed = env.add(updated=datetime.now(timezone.utc))
    seen = []
    monkeypatch.setattr(
        qr, "_build_real_deps", lambda conn, config, d, platform: ("deps", platform)
    )
    monkeypatch.setattr(qr, "_instagram_gates", lambda row, deps, now: seen.append(deps) or {})
    monkeypatch.setattr(
        "gomoveshift.publishing.queue_slot_refill.config_grid", lambda config: _grid
    )
    dq._run_instagram_replace(env.conn, SimpleNamespace(), None)
    assert seen == [("deps", "instagram")]
    assert f"IG_REPLACE {failed} -> " in capsys.readouterr().out
    assert len(env.rows(recovers_delivery_id=failed)) == 1


def test_dispatch_queue_wiring_is_never_fatal(env, capsys, monkeypatch):
    from types import SimpleNamespace

    from gomoveshift.cli.handlers import dispatch_queue as dq
    from gomoveshift.cli.handlers import queue_recover as qr

    env.add(updated=datetime.now(timezone.utc))

    def boom(*a):
        raise OSError("no credentials")

    monkeypatch.setattr(qr, "_build_real_deps", boom)
    dq._run_instagram_replace(env.conn, SimpleNamespace(), None)
    assert "IG_REPLACE skipped (OSError: no credentials)" in capsys.readouterr().out
