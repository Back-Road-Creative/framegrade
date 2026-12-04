"""Offline contract tests using actual temporary Git histories."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


HELPER = Path(__file__).resolve().parents[1] / "check_cleanliness_ci.py"


class CleanlinessCITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "--initial-branch=test")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.write("src/app.py", "public source\n")
        self.write("tools/check_public_tree.py", "trusted guard\n")
        self.write("tools/public-tree-policy.json", "{}\n")
        self.write(".github/workflows/cleanup.yml", "trusted workflow\n")
        self.write(".gitignore", "__pycache__/\n")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            text=True,
        ).stdout

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "--allow-empty", "-m", "test: candidate")

    def inspect(self, base=None, head=None):
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(HELPER),
                "inspect",
                "--root",
                str(self.root),
                "--base-sha",
                base or self.base,
                "--head-sha",
                head or self.git("rev-parse", "HEAD").strip(),
            ],
            capture_output=True,
            text=True,
            cwd=self.root,
            env=dict(os.environ, PYTHONPATH=str(self.root)),
        )

    def test_ordinary_product_changes_need_no_approval(self):
        self.write("src/app.py", "updated public source\n")
        self.commit()
        result = self.inspect()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "false")

    def test_additions_modifications_and_deletions_of_enforcement_are_protected(self):
        names = [
            ".github/workflows/new.yml",
            ".github/actions/local/action.yml",
            "tools/check_public_tree.py",
            "tools/public-tree-policy.json",
            "tools/tests/test_check_public_tree.py",
            "tools/check_cleanliness_ci.py",
            "tools/tests/test_check_cleanliness_ci.py",
            "tools/dependency.py",
            ".gitignore",
            "nested/.gitignore",
        ]
        for name in names:
            with self.subTest(path=name):
                self.git("reset", "--hard", self.base)
                self.write(name, "changed enforcement\n")
                self.commit()
                result = self.inspect()
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "true")
                previous = self.git("rev-parse", "HEAD").strip()
                self.git("rm", "--", name)
                self.commit()
                result = self.inspect(base=previous)
                self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "true")

    def test_a_candidate_behind_an_enforcement_change_needs_no_approval(self):
        fork = self.base
        self.git("checkout", "--quiet", "-b", "base-moves")
        self.write("tools/public-tree-policy.json", '{"moved": true}\n')
        self.commit()
        moved_base = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "--quiet", "-b", "candidate", fork)
        self.write("src/app.py", "changed product source\n")
        self.commit()
        result = self.inspect(base=moved_base)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "false")
        self.git("merge", "--quiet", "--no-edit", "base-moves")
        result = self.inspect(base=moved_base)
        self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "false")

    def test_a_candidate_behind_the_base_that_changes_enforcement_is_still_protected(self):
        fork = self.base
        self.git("checkout", "--quiet", "-b", "base-moves")
        self.write("src/other.py", "product moved on\n")
        self.commit()
        moved_base = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "--quiet", "-b", "candidate", fork)
        self.write("ci/new-helper.sh", "echo\n")
        self.commit()
        result = self.inspect(base=moved_base)
        self.assertEqual(json.loads(result.stdout)["maintenance_changed"], "true")

    def test_renaming_enforcement_to_unprotected_path_is_detected(self):
        self.git("mv", "tools/check_public_tree.py", "src/old_guard.py")
        self.commit()
        self.assertEqual(json.loads(self.inspect().stdout)["maintenance_changed"], "true")

    def test_product_ci_helpers_require_maintenance(self):
        for name in ("ci/secret-scan.sh", "ci/install-cpu.sh", "ci/cpu_pins.py"):
            with self.subTest(path=name):
                self.git("reset", "--hard", self.base)
                self.write(name, "changed product quality helper\n")
                self.commit()
                self.assertEqual(json.loads(self.inspect().stdout)["maintenance_changed"], "true")

    def test_invalid_missing_or_mismatched_sha_fails_closed(self):
        for head in ("HEAD", "--help", "0" * 40):
            with self.subTest(head=head):
                self.assertNotEqual(self.inspect(head=head).returncode, 0)
        old = self.base
        self.write("src/app.py", "new head\n")
        self.commit()
        self.assertNotEqual(self.inspect(head=old).returncode, 0)

    def test_candidate_code_is_never_executed(self):
        marker = self.root / "EXECUTED"
        poison = f"from pathlib import Path\nPath({str(marker)!r}).write_text('bad')\n"
        self.write("tools/check_cleanliness_ci.py", poison)
        self.write("sitecustomize.py", poison)
        self.write("json.py", poison)
        self.commit()
        result = self.inspect()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())

    def test_aggregate_accepts_only_complete_success_states(self):
        for changed, inspection, approval, expected in (
            ("false", "success", "skipped", 0),
            ("true", "success", "success", 0),
            ("", "success", "skipped", 1),
            ("false", "skipped", "skipped", 1),
            ("false", "failure", "skipped", 1),
            ("false", "cancelled", "skipped", 1),
            ("true", "success", "skipped", 1),
            ("true", "success", "cancelled", 1),
            ("true", "success", "failure", 1),
            ("false", "success", "success", 1),
        ):
            with self.subTest(changed=changed, inspection=inspection, approval=approval):
                env = dict(
                    os.environ,
                    ALREADY_APPROVED="",
                    APPROVED_RUN="",
                    MAINTENANCE_CHANGED=changed,
                    INSPECTION_RESULT=inspection,
                    APPROVAL_RESULT=approval,
                    EXPECTED_SHA=self.base,
                    INSPECTED_SHA=self.base,
                )
                result = subprocess.run(
                    [sys.executable, "-I", str(HELPER), "aggregate"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_aggregate_rejects_missing_or_wrong_candidate_identity(self):
        for inspected in ("", "0" * 40):
            env = dict(
                os.environ,
                MAINTENANCE_CHANGED="false",
                INSPECTION_RESULT="success",
                APPROVAL_RESULT="skipped",
                EXPECTED_SHA=self.base,
                INSPECTED_SHA=inspected,
            )
            result = subprocess.run(
                [sys.executable, "-I", str(HELPER), "aggregate"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)

    def prior(self, runs, head=None, run_id="900"):
        path = self.root.parent / f"{self.root.name}-runs.json"
        path.write_text(json.dumps(runs))
        self.addCleanup(path.unlink, missing_ok=True)
        return subprocess.run(
            [
                sys.executable,
                "-I",
                str(HELPER),
                "prior-approval",
                "--runs",
                str(path),
                "--head-sha",
                head or self.base,
                "--run-id",
                run_id,
            ],
            capture_output=True,
            text=True,
        )

    def approved_run(self, run_id=800, **changes):
        run = {
            "id": run_id,
            "event": "pull_request_target",
            "path": ".github/workflows/public-tree-required.yml",
            "head_sha": self.base,
            "jobs": [
                {
                    "name": "Inspect candidate as data",
                    "conclusion": "success",
                    "head_sha": self.base,
                },
                {
                    "name": "Approve enforcement maintenance",
                    "conclusion": "success",
                    "head_sha": self.base,
                },
            ],
            "approvals": [
                {"state": "approved", "environments": [{"name": "product-cleanliness-maintenance"}]}
            ],
        }
        run.update(changes)
        return run

    def test_an_approved_head_is_not_asked_for_again(self):
        # Marking #677 ready re-ran the workflow on the same head and it waited
        # on a second approval (2026-11-30).
        result = self.prior([self.approved_run()])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout), {"already_approved": "true", "approved_run": "800"}
        )

    def test_only_a_reviewed_approval_of_the_same_head_counts(self):
        other = "1" * 40
        no_review: list[dict] = []
        rejected = [
            {"state": "rejected", "environments": [{"name": "product-cleanliness-maintenance"}]}
        ]
        wrong_env = [{"state": "approved", "environments": [{"name": "production"}]}]
        waiting_job = [
            {"name": "Approve enforcement maintenance", "conclusion": None, "head_sha": self.base}
        ]
        for label, run in (
            ("new push", self.approved_run(head_sha=other)),
            ("pr-defined workflow", self.approved_run(event="pull_request")),
            ("other workflow", self.approved_run(path=".github/workflows/ci.yml")),
            ("no review", self.approved_run(approvals=no_review)),
            ("rejected", self.approved_run(approvals=rejected)),
            ("other environment", self.approved_run(approvals=wrong_env)),
            ("job not passed", self.approved_run(jobs=waiting_job)),
            ("this run", self.approved_run(run_id=900)),
            ("bad id", self.approved_run(run_id="12; rm")),
            ("not a run", "800"),
        ):
            with self.subTest(case=label):
                result = self.prior([run])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["already_approved"], "false")

    def test_unreadable_run_history_asks_again(self):
        path = self.root.parent / f"{self.root.name}-broken.json"
        path.write_text("{not json")
        self.addCleanup(path.unlink)
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                str(HELPER),
                "prior-approval",
                "--runs",
                str(path),
                "--head-sha",
                self.base,
                "--run-id",
                "900",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["already_approved"], "false")
        self.assertNotEqual(self.prior([], head="HEAD").returncode, 0)

    def test_aggregate_takes_a_skipped_approval_only_with_an_earlier_one(self):
        for already, run, expected in (
            ("true", "800", 0),
            ("", "800", 1),
            ("false", "800", 1),
            ("true", "", 1),
            ("true", "x", 1),
        ):
            with self.subTest(already=already, run=run):
                env = dict(
                    os.environ,
                    MAINTENANCE_CHANGED="true",
                    INSPECTION_RESULT="success",
                    APPROVAL_RESULT="skipped",
                    ALREADY_APPROVED=already,
                    APPROVED_RUN=run,
                    EXPECTED_SHA=self.base,
                    INSPECTED_SHA=self.base,
                )
                result = subprocess.run(
                    [sys.executable, "-I", str(HELPER), "aggregate"],
                    env=env,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_workflow_skips_the_approval_job_only_after_an_earlier_approval(self):
        workflow = (
            Path(__file__).resolve().parents[2] / ".github/workflows/public-tree-required.yml"
        ).read_text()
        self.assertIn("needs.inspect.outputs.already_approved != 'true'", workflow)
        self.assertIn("prior-approval", workflow)
        self.assertIn("ALREADY_APPROVED: ${{ needs.inspect.outputs.already_approved }}", workflow)
        self.assertIn("actions: read", workflow)

    def test_workflow_runs_only_on_a_new_or_changed_head(self):
        workflow = (
            Path(__file__).resolve().parents[2] / ".github/workflows/public-tree-required.yml"
        ).read_text()
        types = [
            line.split(":", 1)[1].strip()
            for line in workflow.splitlines()
            if line.strip().startswith("types:")
        ]
        self.assertEqual(types, ["[opened, synchronize, reopened]"])
        self.assertNotIn("ready_for_review", workflow)
        self.assertNotIn("edited", workflow)
        self.assertIn("cancel-in-progress: true", workflow)


if __name__ == "__main__":
    unittest.main()
