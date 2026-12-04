"""``health publish``: one operator command approves an auditing drive, claims its Waypost slot and
launches Phase D, and the hourly tick closes the claim. A temp sqlite store and a fake launcher;
nothing here uploads or starts a job."""

from __future__ import annotations

import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from seo_manager.core.profile import Cadence, RegionCadence
from seo_manager.scheduling.store import ScheduleStore

from gomoveshift import run_origin
from gomoveshift.health import publish

ET = timezone(timedelta(hours=-4))
NOW = datetime(2026, 10, 20, 20, 0, tzinfo=ET)  # Tue evening: the next free slot is Fri 10-23
CAD = Cadence(regions={"usa": RegionCadence(dow=(4, 1), time=time(9, 0))}, lead_hours=72)


class Rig:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.store = ScheduleStore(tmp_path / "schedule.sqlite3", CAD.tz, CAD.regions)
        self.store.init()
        self.stages, self.out, self.jobs = tmp_path / "st", tmp_path / "out", tmp_path / "jobs"
        py = tmp_path / ".venv" / "bin" / "python"
        py.parent.mkdir(parents=True)
        py.write_text("")
        self.launches: list = []
        self.launch_ok = True
        self.conflict = None  # what ``conflict_fn`` says: a live drive on this drive's own dirs
        self.manifest_row = None  # the drive's drive_backlog.yaml row; None = not found

    def audit(self, project="day-a", status="auditing", recipe=True, lfs=1):
        out = self.out / project
        self.store.register_ready(
            project, "usa", 1, output_dir=str(out), status=status, mirror_sha="abc1234",
            lf_mode="full_drive", ingest_mode="gopro",
        )  # fmt: skip
        if recipe:
            stages = self.stages / project / project / "_stages"
            stages.mkdir(parents=True)
            (self.out / "_sources" / project).mkdir(parents=True)  # the drive's source subset
            (self.tmp / "gpx").mkdir(exist_ok=True)
            (self.tmp / "gpx" / "a.gpx").write_text("<gpx/>")
            argv = [
                "/old/py", "-m", "gomoveshift", "drive", str(self.out / "_sources" / project),
                "--region", "usa", "--publish", "mon", "--lf-day", "mon", "--ingest-mode",
                "gopro", "--lf-mode", "full_drive", "--output-dir", str(out), "--skip-upload",
                "--no-youtube-upload", "--no-review", "--force", "--no-tmux",
                "--day-gpx", str(self.tmp / "gpx" / "a.gpx"), "--camera-utc-offset-hours", "-4",
            ]  # fmt: skip
            body = {"argv": argv, "cwd": "/old", "env": {"GMS_INTERMEDIATE_DIR": str(self.stages / project)}}  # fmt: skip
            (stages / "resume.json").write_text(json.dumps(body))
            plan = {"regular_lfs": [{"index": i} for i in range(1, lfs + 1)]}
            (stages / "drive_plan.json").write_text(json.dumps(plan))
        return out

    def launcher(self, argv, cwd, env):
        self.launches.append((argv, cwd, env))
        return self.launch_ok, "" if self.launch_ok else "runner: boom"

    def run(self, project="day-a", *, dry_run=False):
        return publish.run_publish(
            project=project, region="usa", store=self.store, cadence=CAD, stages_root=self.stages,
            code_root=self.tmp, jobs_dir=self.jobs, now=NOW, dry_run=dry_run,
            conflict_fn=lambda jobs, recipe_path, recipe: self.conflict, launcher=self.launcher,
            manifest_row_fn=lambda row: self.manifest_row,
        )  # fmt: skip

    def snapshot(self):
        drives = [(d.project, d.status, d.claim_id) for d in self.store.all_drives()]
        return drives, [(b.project, b.slot_at) for b in self.store.bookings()]


def test_happy_path_approves_claims_and_launches_phase_d(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    res = rig.run()
    assert res["action"] == "launched", res
    d = rig.store.drive("day-a")
    assert d.status == "claimed" and d.claim_id == res["claim_id"]
    assert [b.slot_at.date().isoformat() for b in rig.store.bookings()] == ["2026-10-23"]
    argv, cwd, env = rig.launches[0]
    assert argv[argv.index("--name") + 1] == "gms-publish-day-a"
    drive = argv[argv.index("--") + 1 :]
    assert drive[0] == str(tmp_path / ".venv" / "bin" / "python")
    assert drive[1:4] == ["-m", "gomoveshift", "drive"]
    assert drive[drive.index("--lf-publish-date") + 1] == "2026-10-23"
    assert drive[drive.index("--phase") + 1] == "D"
    for flag in ("--youtube-upload", "--force", "--no-tmux", "--day-gpx", "--camera-utc-offset-hours"):  # fmt: skip
        assert drive.count(flag) == 1
    assert "--skip-upload" not in drive and "--no-youtube-upload" not in drive
    assert drive[drive.index("--publish") + 1] == drive[drive.index("--lf-day") + 1] == "fri"
    assert drive[drive.index("--output-dir") + 1] == str(rig.out / "day-a")
    assert env["GMS_INTERMEDIATE_DIR"] == str(rig.stages / "day-a")
    assert env[run_origin.LAUNCHED_BY_ENV] in run_origin.LAUNCHERS


def test_oldest_ready_drive_is_someone_elses_and_is_refused_untouched(tmp_path):
    rig = Rig(tmp_path)
    rig.audit("older", status="ready", recipe=False)
    rig.audit("day-a")
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "older" in res["reason"]
    assert rig.snapshot() == before and not rig.launches


def test_race_claim_of_another_drive_is_undone(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    rig.audit("racer", status="auditing", recipe=False)
    rig.audit("day-a")
    real = publish.claim_or_reason

    def claim_other(store, *a, **kw):  # a drive that became ready first wins the claim
        store.set_status("racer", "ready")
        store.set_status("day-a", "auditing")
        return real(store, *a, **kw)

    monkeypatch.setattr(publish, "claim_or_reason", claim_other)
    res = rig.run()
    assert res["action"] == "refused" and "racer" in res["reason"]
    assert {d.project: d.status for d in rig.store.all_drives()} == {"racer": "ready", "day-a": "auditing"}  # fmt: skip
    assert rig.store.bookings() == [] and not rig.launches


@pytest.mark.parametrize("status", ["ready", "claimed", "complete"])
def test_only_an_auditing_drive_can_be_published(tmp_path, status):
    rig = Rig(tmp_path)
    rig.audit(status="ready")
    if status != "ready":
        rig.store.claim_drive("day-a", [datetime(2026, 10, 23, 9, tzinfo=ET)], "c1", now=NOW)
        if status != "claimed":
            rig.store.finish_claim("c1", ok=status == "complete")
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and status in res["reason"]
    assert rig.snapshot() == before and not rig.launches


def test_unknown_project_and_missing_recipe_are_refused_before_any_write(tmp_path):
    rig = Rig(tmp_path)
    assert "not in the schedule store" in rig.run("ghost")["reason"]
    rig.audit(recipe=False)
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "resume.json" in res["reason"]
    assert rig.snapshot() == before


def test_dry_run_reports_the_steps_and_changes_nothing(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    before = rig.snapshot()
    res = rig.run(dry_run=True)
    assert res["action"] == "would_publish" and len(res["steps"]) == 4
    assert rig.snapshot() == before and not rig.launches


def test_launch_failure_puts_the_drive_back_to_auditing(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    rig.launch_ok = False
    res = rig.run()
    assert res["action"] == "refused" and "launch failed" in res["reason"]
    assert rig.store.drive("day-a").status == "auditing" and rig.store.bookings() == []


def test_a_live_drive_on_its_own_dirs_refuses_before_any_write(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    rig.conflict = "a drive on the same stages dir is running (pid 7)"
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and res["reason"] == rig.conflict and rig.snapshot() == before


# -- reconcile (the hourly tick) ------------------------------------------------------------


def _job(rig, project, state, code, created):
    d = rig.jobs / f"{project}-{state}-{created}"
    d.mkdir(parents=True)
    (d / "job.json").write_text(json.dumps({
        "schema": "job/1", "run_id": d.name, "name": f"gms-publish-{project}",
        "created_at": created, "result": {"state": state, "exit_code": code},
    }))  # fmt: skip


def _published(rig, project):
    out = rig.out / project
    out.mkdir(parents=True, exist_ok=True)
    (out / "youtube_uploads.json").write_text(json.dumps({"lf1": {"video_id": "abc"}}))


def _claimed(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    assert rig.run()["action"] == "launched"
    return rig, rig.store.drive("day-a").claimed_at.timestamp() + 5


def test_reconcile_completes_a_claim_whose_job_uploaded(tmp_path):
    rig, t = _claimed(tmp_path)
    _job(rig, "day-a", "succeeded", 0, t)
    _published(rig, "day-a")
    assert publish.reconcile_publishes(rig.store, rig.jobs) == [{"project": "day-a", "status": "complete"}]  # fmt: skip
    assert rig.store.drive("day-a").status == "complete" and len(rig.store.bookings()) == 1
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []  # idempotent


def test_reconcile_fails_and_releases_when_the_job_failed(tmp_path):
    rig, t = _claimed(tmp_path)
    _job(rig, "day-a", "failed", 1, t)
    assert publish.reconcile_publishes(rig.store, rig.jobs) == [{"project": "day-a", "status": "failed"}]  # fmt: skip
    assert rig.store.drive("day-a").status == "failed" and rig.store.bookings() == []


def test_reconcile_waits_for_a_running_job_and_ignores_a_stale_one(tmp_path):
    rig, t = _claimed(tmp_path)
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []  # no job record yet
    _job(rig, "day-a", "failed", 1, t - 3600)  # an older attempt, before this claim
    _job(rig, "day-a", "running", None, t)
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []
    assert rig.store.drive("day-a").status == "claimed"


def test_reconcile_leaves_a_claim_with_no_publish_job_alone(tmp_path):
    rig = Rig(tmp_path)
    rig.audit(status="ready")
    rig.store.claim_drive("day-a", [datetime(2026, 10, 23, 9, tzinfo=ET)], "c1", now=NOW)
    _job(rig, "other", "failed", 1, NOW.timestamp())
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []


# -- CLI wiring -------------------------------------------------------------------------------


def test_cli_parses_and_refuses_with_exit_2_when_the_store_is_absent(tmp_path, capsys, monkeypatch):
    from types import SimpleNamespace

    from gomoveshift.cli.handlers import health
    from gomoveshift.cli.parser import _build_parser
    from gomoveshift.pipeline import seo_slots

    args = _build_parser().parse_args(
        ["health", "publish", "day-a", "--region", "usa", "--stages-root", str(tmp_path),
         "--data-root", str(tmp_path), "--dry-run"]
    )  # fmt: skip
    assert (args.project, args.dry_run, args.lead_hours) == ("day-a", True, None)
    config = SimpleNamespace(seo=SimpleNamespace(storage_path=str(tmp_path / "seo")))
    monkeypatch.setattr(seo_slots, "waypost_cadence", lambda cfg: CAD)
    assert health.cmd_health(args, config) == 2
    assert "does not exist" in capsys.readouterr().out


# -- a ready drive already uploaded outside a claim (Beaufort, 2026-11-05) ----------------------


def _uploaded_outside_a_claim(rig, project="beaufort"):
    """A ``ready`` row whose upload pass ran outside any claim: the receipt sits one level down
    (the run dir) and Waypost booked the video under that run dir's name, not the drive's."""
    out = rig.audit(project, status="ready", recipe=False)
    (out / "src").mkdir(parents=True)
    at = "2026-10-27T20:00:00+00:00"
    (out / "src" / "youtube_uploads.json").write_text(json.dumps({"1": {"video_id": "XIT4", "publish_at": at}}))  # fmt: skip
    rig.store.book("src", 1, "usa", datetime.fromisoformat(at), video_id="XIT4", booked_at=NOW)


def test_publish_retires_an_older_ready_drive_that_is_already_uploaded(tmp_path):
    rig = Rig(tmp_path)
    _uploaded_outside_a_claim(rig)
    rig.audit("day-a")
    res = rig.run()
    assert res["action"] == "launched", res
    assert rig.store.drive("beaufort").status == "complete"
    assert rig.store.drive("day-a").status == "claimed"
    assert {b.project: b.video_id for b in rig.store.bookings()}["beaufort"] == "XIT4"
    assert "src" not in {b.project for b in rig.store.bookings()}  # the stray booking is adopted


def test_publish_dry_run_names_the_retirement_and_changes_nothing(tmp_path):
    rig = Rig(tmp_path)
    _uploaded_outside_a_claim(rig)
    rig.audit("day-a")
    before = rig.snapshot()
    res = rig.run(dry_run=True)
    assert res["action"] == "would_publish", res
    assert any(s.startswith("retire: beaufort") for s in res["steps"])
    assert rig.snapshot() == before


def test_reconcile_retires_a_ready_drive_that_is_already_uploaded(tmp_path):
    rig = Rig(tmp_path)
    _uploaded_outside_a_claim(rig)
    assert publish.reconcile_publishes(rig.store, rig.jobs) == [{"project": "beaufort", "status": "complete"}]  # fmt: skip
    assert rig.store.drive("beaufort").status == "complete"
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []  # idempotent


def test_a_receipt_without_publish_at_is_left_ready(tmp_path):
    rig = Rig(tmp_path)
    rig.audit("older", status="ready", recipe=False)
    _published(rig, "older")  # video id but no publish_at: Waypost cannot book it
    assert publish.reconcile_publishes(rig.store, rig.jobs) == []
    assert rig.store.drive("older").status == "ready"


def test_a_checkpoint_the_current_code_re_runs_is_refused_before_any_write(tmp_path):
    """Kenmare, 2026-11-05: phase_bc_day_first went 3 -> 4 after the audit, so Phase D refused
    its prerequisite after the claim was booked. The publish now refuses first: re-audit it."""
    from gomoveshift.pipeline.orchestrator_fingerprint import PHASE_CODE_VERSIONS

    rig = Rig(tmp_path)
    rig.audit()
    stale = {"phase_a": PHASE_CODE_VERSIONS["phase_a"], "phase_bc_day_first": PHASE_CODE_VERSIONS["phase_bc_day_first"] - 1}  # fmt: skip
    state = rig.stages / "day-a" / "day-a" / "_stages" / "pipeline_state.json"
    state.write_text(json.dumps({"phases_completed": ["phase_a", "phase_bc_day_first"], "phase_code_versions": stale}))  # fmt: skip
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "phase_bc_day_first" in res["reason"], res
    assert "re-audit" in res["reason"]
    assert rig.snapshot() == before and not rig.launches


def _failed_publish(rig):
    rig.audit(status="ready")
    rig.store.claim_drive("day-a", [datetime(2026, 10, 23, 9, tzinfo=ET)], "c1", now=NOW)
    rig.store.finish_claim("c1", ok=False)
    assert rig.store.drive("day-a").status == "failed" and rig.store.bookings() == []


def test_a_failed_publish_with_no_upload_is_reopened_and_launched(tmp_path):
    # A Phase D job that died before uploading leaves the drive failed; its audit still holds,
    # so the next ``health publish`` reopens it (auditing) and claims a slot again.
    rig = Rig(tmp_path)
    _failed_publish(rig)
    res = rig.run()
    assert res["action"] == "launched", res
    assert res["steps"][0].startswith("reopen: day-a failed -> auditing")
    assert rig.store.drive("day-a").status == "claimed" and len(rig.launches) == 1


def test_reopening_a_failed_drive_is_dry_run_safe(tmp_path):
    rig = Rig(tmp_path)
    _failed_publish(rig)
    before = rig.snapshot()
    res = rig.run(dry_run=True)
    assert res["action"] == "would_publish" and res["steps"][0].startswith("reopen:")
    assert rig.snapshot() == before and not rig.launches


def test_a_failed_drive_with_an_upload_receipt_is_still_refused(tmp_path):
    rig = Rig(tmp_path)
    _failed_publish(rig)
    _published(rig, "day-a")
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "upload receipt" in res["reason"]
    assert rig.snapshot() == before and not rig.launches


def test_a_drive_that_rendered_two_long_forms_books_both(tmp_path):
    """US-64, 2026-11-06: ``health backlog`` registers every launch as one LF, but the drive
    rendered two. Publishing on the store's count would book LF1 only while Phase D dates LF2 a
    week later with no booking. The publish now counts the render's LFs and books the series."""
    rig = Rig(tmp_path)
    rig.audit(lfs=2)
    assert rig.store.drive("day-a").lf_count == 1
    res = rig.run()
    assert res["action"] == "launched", res
    assert rig.store.drive("day-a").lf_count == 2
    assert [b.slot_at.date().isoformat() for b in rig.store.bookings()] == ["2026-10-23", "2026-10-30"]  # fmt: skip
    drive = rig.launches[0][0]
    assert drive[drive.index("--lf-publish-date") + 1] == "2026-10-23"
    assert any("2 long-forms" in s for s in res["steps"]), res["steps"]


def test_a_corrected_long_form_count_is_dry_run_safe(tmp_path):
    rig = Rig(tmp_path)
    rig.audit(lfs=2)
    before = rig.snapshot()
    res = rig.run(dry_run=True)
    assert res["action"] == "would_publish" and any("2 long-forms" in s for s in res["steps"])
    assert rig.snapshot() == before and rig.store.drive("day-a").lf_count == 1
    assert not rig.launches


def test_a_launch_failure_keeps_the_corrected_count(tmp_path):
    rig = Rig(tmp_path)
    rig.audit(lfs=2)
    rig.launch_ok = False
    res = rig.run()
    assert res["action"] == "refused"
    d = rig.store.drive("day-a")
    assert (d.status, d.lf_count) == ("auditing", 2) and rig.store.bookings() == []


@pytest.mark.parametrize("plan", [None, "{not json", json.dumps({"regular_lfs": []})])
def test_a_render_with_no_readable_long_form_plan_is_refused_before_any_write(tmp_path, plan):
    rig = Rig(tmp_path)
    rig.audit()
    path = rig.stages / "day-a" / "day-a" / "_stages" / "drive_plan.json"
    path.unlink()
    if plan is not None:
        path.write_text(plan)
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "drive_plan.json" in res["reason"], res
    assert rig.snapshot() == before and not rig.launches


# -- an ``auditing`` drive already uploaded (ace-basin, 2026-11-20): published, never retired -----


def _receipt(rig, project, *, publish_at="2026-10-27T20:00:00+00:00", video_id="XIT4"):
    out = rig.out / project
    (out / "src").mkdir(parents=True, exist_ok=True)
    body = {"1": {"video_id": video_id, **({"publish_at": publish_at} if publish_at else {})}}
    (out / "src" / "youtube_uploads.json").write_text(json.dumps(body))
    return out


def test_retire_uploaded_closes_an_auditing_drive_that_holds_an_upload_receipt(tmp_path):
    rig = Rig(tmp_path)
    rig.audit("ace-basin", status="auditing", recipe=False)
    _receipt(rig, "ace-basin")
    assert publish.retire_uploaded(rig.store, now=NOW) == [{"project": "ace-basin", "status": "complete"}]  # fmt: skip
    assert rig.store.drive("ace-basin").status == "complete"
    assert publish.retire_uploaded(rig.store, now=NOW) == []  # idempotent


def test_retire_uploaded_never_retires_an_auditing_drive_without_a_usable_receipt(tmp_path):
    rig = Rig(tmp_path)
    rig.audit("no-receipt", status="auditing", recipe=False)
    rig.audit("no-date", status="auditing", recipe=False)
    _receipt(rig, "no-date", publish_at=None)  # a video id Waypost cannot book
    assert publish.retire_uploaded(rig.store, now=NOW) == []
    assert rig.store.drive("no-receipt").status == "auditing"
    assert rig.store.drive("no-date").status == "auditing"


def test_reconcile_publishes_also_retires_an_auditing_drive_that_was_uploaded(tmp_path):
    rig = Rig(tmp_path)
    rig.audit("ace-basin", status="auditing", recipe=False)
    _receipt(rig, "ace-basin")
    assert publish.reconcile_publishes(rig.store, rig.jobs) == [{"project": "ace-basin", "status": "complete"}]  # fmt: skip


def test_a_replace_plan_refuses_a_render_with_a_different_long_form_count(tmp_path):
    rig = Rig(tmp_path)
    out = rig.audit(lfs=2)  # the re-render split into 2 long-forms; the plan covers 3
    plan = {"kept": {"1": {"video_id": "a"}}, "replace": {"2": {"video_id": "b"}, "3": {"video_id": "c"}}}  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    (out / "replace_plan.json").write_text(json.dumps(plan))
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused", res
    assert "replace plan" in res["reason"] and "2" in res["reason"] and "3" in res["reason"]
    assert rig.store.drive("day-a").lf_count == 1 and rig.store.drive("day-a").status == "auditing"
    assert rig.snapshot() == before and not rig.launches


def test_a_replace_plan_with_a_matching_count_still_publishes(tmp_path):
    rig = Rig(tmp_path)
    out = rig.audit(lfs=2)
    plan = {"kept": {"1": {"video_id": "a"}}, "replace": {"2": {"video_id": "b"}}}
    out.mkdir(parents=True, exist_ok=True)
    (out / "replace_plan.json").write_text(json.dumps(plan))
    assert rig.run()["action"] == "launched"


# 2026-11-26: a pinned release the venv lacks must not publish on the old code either: Phase D
# runs the service venv and keeps the staging sync's install deferred, like a render does.
def _publish(rig, installed):
    (rig.tmp / "pyproject.toml").write_text('[project]\nname = "x"\nversion = "0.3.167"\n')
    return publish.run_publish(
        project="day-a", region="usa", store=rig.store, cadence=CAD, stages_root=rig.stages,
        code_root=rig.tmp, jobs_dir=rig.jobs, now=NOW, dry_run=False,
        launcher=rig.launcher,
        installed_version=lambda python: installed,
    )  # fmt: skip


def test_publish_waits_while_the_pinned_version_is_not_installed(tmp_path):
    rig = Rig(tmp_path)
    rig.audit()
    before = rig.snapshot()
    res = _publish(rig, "0.3.163")
    assert res["action"] == "refused", res
    assert res["reason"] == "install pending: checkout pins 0.3.167, venv has 0.3.163"
    assert not rig.launches and rig.snapshot() == before


@pytest.mark.parametrize("installed", ["0.3.167", None])
def test_publish_launches_on_an_equal_or_unknown_version(tmp_path, installed):
    rig = Rig(tmp_path)
    rig.audit()
    assert _publish(rig, installed)["action"] == "launched"


# Old Head to Courtmacsherry, 2026-11-27: 0.3.185 moved phase_bc_day_first's code version, so
# every hourly publish refused its passed audit as stale and told an operator to run
# ``health heal`` -- which only re-audits a drive that has a ``drive_failed`` row, and Old Head
# had none. The refusal now files that row itself, so the next heal re-audits the drive.
def _stale(rig):
    from gomoveshift.pipeline.orchestrator_fingerprint import PHASE_CODE_VERSIONS

    rig.audit()
    stale = {"phase_a": PHASE_CODE_VERSIONS["phase_a"], "phase_bc_day_first": PHASE_CODE_VERSIONS["phase_bc_day_first"] - 1}  # fmt: skip
    state = rig.stages / "day-a" / "day-a" / "_stages" / "pipeline_state.json"
    state.write_text(json.dumps({"phases_completed": ["phase_a", "phase_bc_day_first"], "phase_code_versions": stale}))  # fmt: skip
    return state.parent / "resume.json"


def _run_with_incidents(rig, incidents, *, dry_run=False):
    return publish.run_publish(
        project="day-a", region="usa", store=rig.store, cadence=CAD, stages_root=rig.stages,
        code_root=rig.tmp, jobs_dir=rig.jobs, now=NOW, dry_run=dry_run,
        conflict_fn=lambda jobs, recipe_path, recipe: None, launcher=rig.launcher,
        manifest_row_fn=lambda row: None, incidents_dir=incidents,
    )  # fmt: skip


def _rows(incidents):
    return [json.loads(p.read_text()) for p in sorted(incidents.glob("*.json"))]


def test_a_stale_checkpoint_refusal_files_the_row_health_heal_re_audits(tmp_path):
    rig = Rig(tmp_path)
    recipe = _stale(rig)
    incidents = tmp_path / "incidents"
    incidents.mkdir()
    before = rig.snapshot()
    res = _run_with_incidents(rig, incidents)
    assert res["action"] == "refused" and "re-audit" in res["reason"], res
    assert res["heal_registered"] == "drive_failed:day-a:recipe"
    assert "drive_failed:day-a:recipe" in res["reason"]
    rows = _rows(incidents)
    assert [(r["kind"], r["key"], r["drive"]) for r in rows] == [("drive_failed", "drive_failed:day-a:recipe", "day-a")]  # fmt: skip
    assert Path(rows[0]["resume_recipe"]) == recipe.resolve()
    assert "stale" in rows[0]["error"] and not rows[0].get("resolved_at")
    assert rig.snapshot() == before and not rig.launches  # still refused before any store write


def test_a_second_stale_refusal_keeps_the_one_row_and_its_history(tmp_path):
    rig = Rig(tmp_path)
    _stale(rig)
    incidents = tmp_path / "incidents"
    incidents.mkdir()
    _run_with_incidents(rig, incidents)
    row = _rows(incidents)[0]
    row["resume_attempts"] = [{"action": "launched"}]
    (incidents / next(p.name for p in incidents.glob("*.json"))).write_text(json.dumps(row))
    _run_with_incidents(rig, incidents)
    rows = _rows(incidents)
    assert len(rows) == 1 and rows[0]["resume_attempts"] == [{"action": "launched"}]


def test_a_dry_run_stale_refusal_files_nothing(tmp_path):
    rig = Rig(tmp_path)
    _stale(rig)
    incidents = tmp_path / "incidents"
    incidents.mkdir()
    res = _run_with_incidents(rig, incidents, dry_run=True)
    assert res["action"] == "refused" and "heal_registered" not in res
    assert _rows(incidents) == []


def test_a_caller_with_no_incidents_dir_still_only_refuses(tmp_path):
    rig = Rig(tmp_path)
    _stale(rig)
    res = rig.run()
    assert res["action"] == "refused" and "heal_registered" not in res


def test_an_operator_hold_refuses_the_publish_before_any_write(tmp_path):
    # 2026-12-03, Galley Head: two long-forms landed on YouTube with no receipt (#752); the hourly
    # tick's publish retry would upload them again once the re-audit passed. The operator's
    # ``no-auto-resume`` hold, which health heal already honours, now refuses the publish too.
    rig = Rig(tmp_path)
    _failed_publish(rig)
    (rig.stages / "day-a" / "day-a" / "_stages" / "no-auto-resume").write_text("receipts first\n")
    before = rig.snapshot()
    res = rig.run()
    assert res["action"] == "refused" and "no-auto-resume" in res["reason"], res
    assert rig.snapshot() == before and not rig.launches
    assert rig.store.drive("day-a").status == "failed"
