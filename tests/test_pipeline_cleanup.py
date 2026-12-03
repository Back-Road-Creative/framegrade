"""Tests for deterministic pipeline paths and auto-cleanup."""

import os
from pathlib import Path

import pytest

from gomoveshift.pipeline.cleanup import (
    CleanupPlan,
    PipelineCleanup,
    purge_day_intermediates,
)
from gomoveshift.pipeline.orchestrator import _PipelinePaths


class TestPipelinePaths:
    """Pipeline paths must resolve deterministically from output_base."""

    def test_resolve_creates_consistent_paths(self):
        """All paths should derive from output_base + project_name.

        When output is on drvfs (/mnt/), stages_dir redirects to ext4 for
        I/O performance. State file stays on drvfs for persistence.
        """
        paths = _PipelinePaths.resolve(Path("/mnt/d/output"), "testproject_3840p")

        assert paths.output_base == Path("/mnt/d/output")
        assert paths.project_dir == Path("/mnt/d/output/testproject_3840p")
        # stages_dir redirects to ext4 when output is on drvfs
        assert not str(paths.stages_dir).startswith("/mnt/")
        assert "testproject_3840p" in str(paths.stages_dir)
        # state_file stays on drvfs for persistence across /tmp wipes
        assert str(paths.state_file).startswith("/mnt/")

    def test_staging_dir_from_env(self, monkeypatch):
        """Staging dir should respect GMS_STAGING_DIR env var."""
        monkeypatch.setenv("GMS_STAGING_DIR", "/custom/staging")
        paths = _PipelinePaths.resolve(Path("/data/output"), "test")
        assert paths.staging_dir == Path("/custom/staging")

    def test_staging_dir_default(self, monkeypatch, tmp_path):
        """Staging dir defaults to ``<data home>/input``."""
        monkeypatch.delenv("GMS_STAGING_DIR", raising=False)
        monkeypatch.setenv("GMS_DATA_HOME", str(tmp_path))
        paths = _PipelinePaths.resolve(Path("/data/output"), "test")
        assert paths.staging_dir == tmp_path / "input"
        monkeypatch.setenv("GMS_STAGING_DIR", str(tmp_path / "elsewhere"))
        paths = _PipelinePaths.resolve(Path("/data/output"), "test")
        assert paths.staging_dir == tmp_path / "elsewhere"


class TestCleanupDefaults:
    """Cleanup module defaults must match pipeline defaults."""

    def test_output_base_matches_pipeline(self, monkeypatch, tmp_path):
        """Cleanup output_base default is ``<data home>/output`` (GMS_OUTPUT_DIR overrides)."""
        monkeypatch.delenv("GMS_OUTPUT_DIR", raising=False)
        monkeypatch.setenv("GMS_DATA_HOME", str(tmp_path))
        cleanup = PipelineCleanup()
        assert cleanup.output_base == tmp_path / "output"
        monkeypatch.setenv("GMS_OUTPUT_DIR", str(tmp_path / "elsewhere"))
        assert PipelineCleanup().output_base == tmp_path / "elsewhere"

    def test_staging_dir_matches_pipeline(self, monkeypatch, tmp_path):
        """Cleanup staging_dir default is ``<data home>/input`` (GMS_STAGING_DIR overrides)."""
        monkeypatch.delenv("GMS_STAGING_DIR", raising=False)
        monkeypatch.setenv("GMS_DATA_HOME", str(tmp_path))
        cleanup = PipelineCleanup()
        assert cleanup.staging_dir == tmp_path / "input"
        monkeypatch.setenv("GMS_STAGING_DIR", str(tmp_path / "elsewhere"))
        assert PipelineCleanup().staging_dir == tmp_path / "elsewhere"

    def test_env_override_respected(self, monkeypatch):
        """Both output_base and staging_dir should respect env vars."""
        monkeypatch.setenv("GMS_OUTPUT_DIR", "/custom/output")
        monkeypatch.setenv("GMS_STAGING_DIR", "/custom/staging")
        cleanup = PipelineCleanup()
        assert cleanup.output_base == Path("/custom/output")
        assert cleanup.staging_dir == Path("/custom/staging")


class TestCleanupPlanStagingFiles:
    """Cleanup must include FINAL copies in staging, not just source copies."""

    def test_plan_includes_final_staging_copy(self, tmp_path):
        """FINAL.mp4 copies in staging dir should be marked for cleanup."""
        # Set up project dir with completed pipeline
        project_dir = tmp_path / "output" / "testproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        # Create final video
        final = project_dir / "testproject_FINAL.mp4"
        final.write_bytes(b"x" * 1000)

        # Create pipeline state showing completion
        import json

        state = {
            "stages_completed": ["csv_generation"],
            "source_video": "/data/input/TestProject.mp4",
        }
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))

        # Create staging copies (both source and FINAL)
        staging_dir = tmp_path / "staging"
        staging_dir.mkdir()
        (staging_dir / "TestProject.mp4").write_bytes(b"x" * 2000)  # source copy
        (staging_dir / "testproject_FINAL.mp4").write_bytes(b"x" * 1000)  # FINAL copy

        # D: drive copy (for verification gate)
        d_dir = tmp_path / "d_output" / "testproject"
        d_dir.mkdir(parents=True)
        (d_dir / "testproject_FINAL.mp4").write_bytes(b"x" * 1000)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=staging_dir,
            d_drive_base=tmp_path / "d_output",
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0)

        cleanup_paths = [f["path"] for f in plan.files]
        # Both source and FINAL staging copies should be in plan
        assert str(staging_dir / "TestProject.mp4") in cleanup_paths
        assert str(staging_dir / "testproject_FINAL.mp4") in cleanup_paths

    def test_plan_includes_color_analysis_artifacts(self, tmp_path):
        """Color analysis JSON files in staging should be cleaned."""
        project_dir = tmp_path / "output" / "testproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        final = project_dir / "testproject_FINAL.mp4"
        final.write_bytes(b"x" * 1000)

        import json

        state = {
            "stages_completed": ["csv_generation"],
            "source_video": "/data/input/TestProject.mp4",
        }
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))

        staging_dir = tmp_path / "staging"
        staging_dir.mkdir()
        (staging_dir / "TestProject_color_analysis.json").write_text('{"luma": 0.5}')

        d_dir = tmp_path / "d_output" / "testproject"
        d_dir.mkdir(parents=True)
        (d_dir / "testproject_FINAL.mp4").write_bytes(b"x" * 1000)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=staging_dir,
            d_drive_base=tmp_path / "d_output",
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0)

        cleanup_paths = [f["path"] for f in plan.files]
        assert any("color_analysis" in p for p in cleanup_paths)


class TestCleanupSafetyGates:
    """Cleanup must NOT delete files when safety gates fail."""

    def test_no_cleanup_if_pipeline_incomplete(self, tmp_path):
        """Incomplete pipeline should not trigger staging cleanup."""
        project_dir = tmp_path / "output" / "testproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        import json

        state = {"stages_completed": ["detect_properties", "stop_removal"]}
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))

        staging_dir = tmp_path / "staging"
        staging_dir.mkdir()
        (staging_dir / "TestProject.mp4").write_bytes(b"x" * 1000)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=staging_dir,
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0)

        assert len(plan.files) == 0
        assert any("not complete" in s["reason"] for s in plan.skipped)


class TestCleanupFinalIntegrityGate:
    """``_stages/`` intermediates must NOT be deleted when ``_FINAL.mp4``
    is truncated-but-nonzero.

    The old gate was ``final.exists() and final.stat().st_size > 0`` only — a
    corrupt FINAL that still has bytes triggered intermediate deletion,
    destroying the only economical re-encode path. The fix ffprobe-validates
    the final first.
    """

    def _completed_project(self, tmp_path):
        """A project whose pipeline is complete with a nonzero FINAL + stages."""
        import json

        project_dir = tmp_path / "output" / "testproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        final = project_dir / "testproject_FINAL.mp4"
        final.write_bytes(b"x" * 1000)  # nonzero but (per fake probe) corrupt

        state = {
            "stages_completed": ["csv_generation"],
            "source_video": "/data/input/TestProject.mp4",
        }
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))

        # Populated intermediates that the bug would delete.
        (stages_dir / "_no_stops.mp4").write_bytes(b"x" * 5000)
        (stages_dir / "_color.mp4").write_bytes(b"x" * 4000)
        (stages_dir / "_analysis.json").write_text("{}")
        return project_dir, stages_dir, final

    def test_corrupt_final_skips_intermediate_deletion(self, tmp_path):
        """Truncated-but-nonzero FINAL → intermediates land in plan.skipped."""
        project_dir, stages_dir, _ = self._completed_project(tmp_path)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        def bad_probe(_path):
            return _FakeProbeResult(valid=False, duration=None, reason="no moov atom")

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0, ffprobe_fn=bad_probe)

        # No intermediate may appear in the deletion list.
        intermediate_deletes = [f["path"] for f in plan.files if str(stages_dir) in f["path"]]
        assert not intermediate_deletes, (
            f"Corrupt FINAL must not delete intermediates: {intermediate_deletes}"
        )
        # And the stages dir must be recorded as skipped with a probe reason.
        assert any(str(stages_dir) in s["path"] and "FINAL" in s["reason"] for s in plan.skipped)

    def test_valid_final_still_deletes_intermediates(self, tmp_path):
        """Happy path: a valid FINAL still lets intermediates be reclaimed."""
        project_dir, stages_dir, _ = self._completed_project(tmp_path)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0, ffprobe_fn=_ok_probe)

        intermediate_deletes = [f["path"] for f in plan.files if str(stages_dir) in f["path"]]
        # The two .mp4 + one .json intermediate (state.json kept) are deletable.
        assert any("_no_stops.mp4" in p for p in intermediate_deletes)
        assert any("_color.mp4" in p for p in intermediate_deletes)
        assert any("_analysis.json" in p for p in intermediate_deletes)
        # pipeline_state.json is never deleted.
        assert not any("pipeline_state.json" in p for p in intermediate_deletes)


class TestCleanupStateReadVisibility:
    """Corrupt state files must be visible via a WARNING log.

    A bare ``except Exception: return None`` would mask unreadable state
    files: the project would be skipped with no signal that a corrupt JSON
    file was the cause. The reader degrades gracefully (returns None, so
    the caller treats the project as incomplete) and emits a WARNING
    naming the file and the exception so triage has a breadcrumb.
    """

    def test_corrupt_state_logs_warning(self, tmp_path, caplog):
        project_dir = tmp_path / "output" / "broken"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)
        state_file = stages_dir / "pipeline_state.json"
        state_file.write_text("{not valid json")

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        import logging

        with caplog.at_level(logging.WARNING, logger="gomoveshift.pipeline.cleanup"):
            result = cleanup._load_pipeline_state(project_dir)

        assert result is None
        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert warnings, "expected at least one WARNING log on corrupt state"
        message = warnings[-1].getMessage()
        assert str(state_file) in message
        assert "JSONDecodeError" in message or "json" in message.lower()

    def test_missing_state_does_not_warn(self, tmp_path, caplog):
        """Absent state file is the normal in-progress case — no WARNING."""
        project_dir = tmp_path / "output" / "fresh"
        (project_dir / "_stages").mkdir(parents=True)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        import logging

        with caplog.at_level(logging.WARNING, logger="gomoveshift.pipeline.cleanup"):
            result = cleanup._load_pipeline_state(project_dir)

        assert result is None
        assert not [r for r in caplog.records if r.levelno == logging.WARNING]


class TestCleanupDriveStateRecognition:
    """Cleanup must recognize drive-orchestrator state files.

    The drive orchestrator writes ``phases_completed`` (with phase names like
    ``phase_a``, ``phase_d``) to the same ``_stages/pipeline_state.json`` path
    that the cleanup handler reads. Before the fix the cleanup handler only
    looked for ``csv_generation`` in ``stages_completed`` — so drive-pipeline
    projects were never recognized as complete and their intermediates piled
    up indefinitely. Both keys are legitimate, distinct logical buckets; the
    fix is to accept either as a completion signal, not to rename one into
    the other.
    """

    def _write_drive_state(self, state_path: Path, phases_completed: list[str]) -> None:
        """Mirror what :class:`DrivePipelineOrchestrator._save_state` writes.

        Not calling the orchestrator directly (that would pull the whole
        drive-pipeline import graph and require a full fixture tree). The
        state-write path is a single-line JSON dump through
        ``save_drive_state``; by constructing an equivalent dict we exercise
        the same cleanup-read surface that the orchestrator writes against.
        """
        import json

        state = {
            "phases_completed": phases_completed,
            "source_dir": "/data/source/TestDrive",
            "region": "usa",
            "publish_day": "wed",
        }
        state_path.write_text(json.dumps(state))

    def test_cleanup_recognizes_drive_pipeline_as_complete(self, tmp_path):
        """Drive state with ``phase_d`` in ``phases_completed`` must be complete."""
        project_dir = tmp_path / "output" / "driveproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        # Drive orchestrator writes phases_completed, not stages_completed.
        self._write_drive_state(
            stages_dir / "pipeline_state.json",
            phases_completed=["phase_a", "phase_bc_day_first", "phase_d"],
        )

        # Final deliverable exists (so the _FINAL.mp4 gate passes).
        final = project_dir / "driveproject_FINAL.mp4"
        final.write_bytes(b"x" * 1000)

        staging_dir = tmp_path / "staging"
        staging_dir.mkdir()

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=staging_dir,
        )

        projects = cleanup.discover_projects()
        # The bug: cleanup reads ``stages_completed`` (main-pipeline key), so
        # drive projects are always skipped as "not complete". This assertion
        # fails before the fix.
        assert cleanup._is_pipeline_complete(cleanup._load_pipeline_state(project_dir)), (
            "Cleanup must recognize drive-pipeline completion via phases_completed."
        )

        plan = cleanup.plan_cleanup(projects, min_age_days=0)
        not_complete_skips = [s for s in plan.skipped if "not complete" in s["reason"]]
        assert not not_complete_skips, (
            f"Drive project incorrectly skipped as incomplete: {not_complete_skips}"
        )

    def test_cleanup_skips_drive_pipeline_without_terminal_phase(self, tmp_path):
        """Drive state missing ``phase_d`` must still be treated as incomplete."""
        project_dir = tmp_path / "output" / "driveproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        # Partial drive run — phase_d never ran.
        self._write_drive_state(
            stages_dir / "pipeline_state.json",
            phases_completed=["phase_a", "phase_bc_day_first"],
        )

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        assert not cleanup._is_pipeline_complete(cleanup._load_pipeline_state(project_dir)), (
            "Drive state without phase_d must not be treated as complete."
        )

    def test_cleanup_recognizes_main_pipeline_as_complete(self, tmp_path):
        """Regression: main pipeline completion path must still work.

        The main video pipeline writes ``stages_completed`` with
        ``csv_generation`` as its terminal marker. The fix must keep reading
        that key, not replace it.
        """
        import json

        project_dir = tmp_path / "output" / "mainproject"
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)

        state = {
            "stages_completed": [
                "detect_properties",
                "stop_removal",
                "csv_generation",
            ],
            "source_video": "/data/input/MainProject.mp4",
        }
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
        )

        assert cleanup._is_pipeline_complete(cleanup._load_pipeline_state(project_dir)), (
            "Main-pipeline stages_completed path must remain recognized."
        )


class TestPurgeDayIntermediates:
    """Per-day intermediate cleanup for the day-first drive pipeline.

    After ``run_day_pipeline`` emits final ``lf_XX.mp4`` and ``short_XX.mp4``
    files, the LF work files (``_segments.mp4``, ``_with_montage.mp4``,
    ``.lf_XX_work/``) and short pre-OST raw files (``short_XX_raw.mp4``) are
    dead weight — they can account for 13+ GB per day. ``purge_day_intermediates``
    removes them, but only per-LF/short where the final file exists with
    non-zero size. It never touches the master or the final deliverables.
    """

    def _make_day_dir(self, tmp_path: Path) -> Path:
        day_dir = tmp_path / "day_2026-02-21"
        (day_dir / "regular_lfs").mkdir(parents=True)
        (day_dir / "shorts").mkdir(parents=True)
        return day_dir

    def test_purges_lf_intermediates_when_final_exists(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"

        (lf_dir / "lf_02.mp4").write_bytes(b"x" * 100)  # final
        segments = lf_dir / "lf_02_segments.mp4"
        montage = lf_dir / "lf_02_with_montage.mp4"
        segments.write_bytes(b"x" * 5000)
        montage.write_bytes(b"x" * 4000)

        summary = purge_day_intermediates(day_dir)

        assert not segments.exists()
        assert not montage.exists()
        assert summary["files_deleted"] == 2
        assert summary["bytes_freed"] == 9000

    def test_purges_lf_work_dirs_when_final_exists(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"

        (lf_dir / "lf_03.mp4").write_bytes(b"x" * 100)
        work = lf_dir / ".lf_03_work"
        work.mkdir()
        (work / "scratch.mp4").write_bytes(b"x" * 2000)

        summary = purge_day_intermediates(day_dir)

        assert not work.exists()
        assert summary["dirs_deleted"] == 1

    def test_purges_short_raw_when_final_exists(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        shorts_dir = day_dir / "shorts"

        (shorts_dir / "short_01.mp4").write_bytes(b"x" * 50)  # final
        raw = shorts_dir / "short_01_raw.mp4"
        raw.write_bytes(b"x" * 1500)

        summary = purge_day_intermediates(day_dir)

        assert not raw.exists()
        assert summary["files_deleted"] == 1

    def test_purges_superlong_intermediates_when_final_exists(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        sl_dir = day_dir / "superlong"
        sl_dir.mkdir()

        (sl_dir / "sl_01.mp4").write_bytes(b"x" * 100)  # final — must survive
        segments = sl_dir / "sl_01_segments.mp4"
        segments.write_bytes(b"x" * 3000)
        work = sl_dir / ".sl_01_work"
        work.mkdir()
        (work / "scratch.mp4").write_bytes(b"x" * 1000)

        summary = purge_day_intermediates(day_dir)

        assert not segments.exists()
        assert not work.exists()
        assert (sl_dir / "sl_01.mp4").exists()
        assert summary["files_deleted"] == 1
        assert summary["dirs_deleted"] == 1
        assert summary["bytes_freed"] == 4000

    def test_keeps_intermediates_when_final_missing(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"
        shorts_dir = day_dir / "shorts"

        # No final lf_02.mp4 or short_01.mp4 produced — must not purge.
        segments = lf_dir / "lf_02_segments.mp4"
        montage = lf_dir / "lf_02_with_montage.mp4"
        short_raw = shorts_dir / "short_01_raw.mp4"
        segments.write_bytes(b"x" * 100)
        montage.write_bytes(b"x" * 100)
        short_raw.write_bytes(b"x" * 100)

        summary = purge_day_intermediates(day_dir)

        assert segments.exists()
        assert montage.exists()
        assert short_raw.exists()
        assert summary["files_deleted"] == 0
        assert summary["dirs_deleted"] == 0

    def test_keeps_intermediates_when_final_is_empty(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"

        # Final exists but is zero bytes (failed encode that left a stub).
        (lf_dir / "lf_02.mp4").write_bytes(b"")
        segments = lf_dir / "lf_02_segments.mp4"
        segments.write_bytes(b"x" * 500)

        summary = purge_day_intermediates(day_dir)

        assert segments.exists()
        assert summary["files_deleted"] == 0

    def test_preserves_master_and_finals(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"
        shorts_dir = day_dir / "shorts"

        master = day_dir / "day_2026-02-21_master.mp4"
        cache = day_dir / "day_2026-02-21_color_cache.json"
        master.write_bytes(b"x" * 10_000)
        cache.write_text("{}")
        (lf_dir / "lf_02.mp4").write_bytes(b"x" * 100)
        (lf_dir / "lf_02_segments.mp4").write_bytes(b"x" * 500)
        (shorts_dir / "short_01.mp4").write_bytes(b"x" * 100)
        (shorts_dir / "short_01_raw.mp4").write_bytes(b"x" * 500)

        purge_day_intermediates(day_dir)

        assert master.exists(), "day master must never be purged by this function"
        assert cache.exists(), "color cache must survive — needed for resume"
        assert (lf_dir / "lf_02.mp4").exists()
        assert (shorts_dir / "short_01.mp4").exists()

    def test_idempotent(self, tmp_path):
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"

        (lf_dir / "lf_02.mp4").write_bytes(b"x" * 100)
        (lf_dir / "lf_02_segments.mp4").write_bytes(b"x" * 500)

        first = purge_day_intermediates(day_dir)
        second = purge_day_intermediates(day_dir)

        assert first["files_deleted"] == 1
        assert second["files_deleted"] == 0
        assert second["bytes_freed"] == 0

    def test_missing_day_dir_is_noop(self, tmp_path):
        """Non-existent day_dir returns zero summary, does not raise."""
        summary = purge_day_intermediates(tmp_path / "does_not_exist")
        assert summary == {"files_deleted": 0, "dirs_deleted": 0, "bytes_freed": 0}

    def test_per_lf_granularity(self, tmp_path):
        """Per-LF gate: lf_02 purged (final exists), lf_03 preserved (no final)."""
        day_dir = self._make_day_dir(tmp_path)
        lf_dir = day_dir / "regular_lfs"

        # LF 02: final exists → intermediates should go
        (lf_dir / "lf_02.mp4").write_bytes(b"x" * 100)
        lf_02_segs = lf_dir / "lf_02_segments.mp4"
        lf_02_segs.write_bytes(b"x" * 500)

        # LF 03: no final → intermediates must stay
        lf_03_segs = lf_dir / "lf_03_segments.mp4"
        lf_03_work = lf_dir / ".lf_03_work"
        lf_03_segs.write_bytes(b"x" * 500)
        lf_03_work.mkdir()
        (lf_03_work / "scratch.mp4").write_bytes(b"x" * 200)

        purge_day_intermediates(day_dir)

        assert not lf_02_segs.exists()
        assert lf_03_segs.exists()
        assert lf_03_work.exists()


class _FakeProbeResult:
    """Mimics ``ffmpeg_runner.VideoValidation`` for tests."""

    def __init__(self, valid: bool, duration: float | None = 10.0, reason: str = ""):
        self.valid = valid
        self.duration = duration
        self.reason = reason


def _ok_probe(_path):
    return _FakeProbeResult(valid=True, duration=10.0)


class TestDDriveCopyVerificationTautology:
    """Live data-loss defect: without a distinct ``d_drive_base``, the D:
    drive verification gate compared ``project_dir`` against itself
    (``d_drive_base`` defaulted to ``output_base``) and always passed,
    queueing ``_FINAL.mp4`` for deletion though no separate D: copy exists.
    """

    def _completed_project_with_final(self, tmp_path, name="testproject"):
        import json

        project_dir = tmp_path / "output" / name
        stages_dir = project_dir / "_stages"
        stages_dir.mkdir(parents=True)
        final = project_dir / f"{name}_FINAL.mp4"
        final.write_bytes(b"x" * 1000)
        state = {
            "stages_completed": ["csv_generation"],
            "source_video": "/data/input/Test.mp4",
        }
        (stages_dir / "pipeline_state.json").write_text(json.dumps(state))
        return project_dir, final

    def test_no_d_drive_base_never_queues_final_for_deletion(self, tmp_path, monkeypatch):
        """Constructed exactly as ``cli/handlers/cleanup.py`` does: no
        ``d_drive_base`` is passed, so it and ``output_base`` both resolve
        via ``gms_output_dir()``. Must not queue the deliverable."""
        monkeypatch.setenv("GMS_OUTPUT_DIR", str(tmp_path / "output"))
        monkeypatch.setenv("GMS_STAGING_DIR", str(tmp_path / "staging"))
        _project_dir, final = self._completed_project_with_final(tmp_path)

        from gomoveshift.paths import gms_output_dir, gms_staging_dir

        cleanup = PipelineCleanup(
            output_base=gms_output_dir(),
            staging_dir=gms_staging_dir(),
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0, ffprobe_fn=_ok_probe)

        deleted_paths = [f["path"] for f in plan.files]
        assert str(final) not in deleted_paths, (
            "Deliverable must never be queued for deletion when no distinct "
            "D: drive location is configured — self-comparison is not verification."
        )

    def test_distinct_d_drive_with_matching_size_still_eligible(self, tmp_path):
        """A genuinely distinct D: copy with a matching size is still a valid gate pass."""
        _project_dir, final = self._completed_project_with_final(tmp_path)
        d_dir = tmp_path / "d_output" / "testproject"
        d_dir.mkdir(parents=True)
        (d_dir / "testproject_FINAL.mp4").write_bytes(b"x" * 1000)

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
            d_drive_base=tmp_path / "d_output",
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0, ffprobe_fn=_ok_probe)

        deleted_paths = [f["path"] for f in plan.files]
        assert str(final) in deleted_paths

    def test_distinct_d_drive_with_different_size_not_eligible(self, tmp_path):
        """A distinct D: copy whose size differs must not verify."""
        _project_dir, final = self._completed_project_with_final(tmp_path)
        d_dir = tmp_path / "d_output" / "testproject"
        d_dir.mkdir(parents=True)
        (d_dir / "testproject_FINAL.mp4").write_bytes(b"x" * 500)  # size mismatch

        cleanup = PipelineCleanup(
            output_base=tmp_path / "output",
            staging_dir=tmp_path / "staging",
            d_drive_base=tmp_path / "d_output",
        )

        projects = cleanup.discover_projects()
        plan = cleanup.plan_cleanup(projects, min_age_days=0, ffprobe_fn=_ok_probe)

        deleted_paths = [f["path"] for f in plan.files]
        assert str(final) not in deleted_paths


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
