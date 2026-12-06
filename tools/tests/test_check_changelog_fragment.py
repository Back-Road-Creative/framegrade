"""Offline tests for tools/check_changelog_fragment.py on real temporary Git histories."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "check_changelog_fragment.py"
sys.path.insert(0, str(HELPER.parent))
import check_changelog_fragment as ccf  # noqa: E402


class ChangelogFragmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.write("gomoveshift/a.py", "x = 1\n")
        self.write("changelog.d/README.md", "how\n")
        self.write("tests/test_a.py", "pass\n")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()

    def git(self, *args):
        return subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True, text=True
        ).stdout

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "c")

    def run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, "-I", str(HELPER), "--base", self.base, *extra],
            cwd=self.root,
            capture_output=True,
            text=True,
        )

    def test_package_change_without_fragment_fails(self):
        self.write("gomoveshift/a.py", "x = 2\n")
        self.commit()
        out = self.run_cli()
        self.assertEqual(out.returncode, 1)
        self.assertIn("gomoveshift/a.py", out.stdout)

    def test_package_change_with_fragment_passes(self):
        self.write("gomoveshift/a.py", "x = 2\n")
        self.write("changelog.d/thing.md", "### Fixed\n\n- y\n")
        self.commit()
        self.assertEqual(self.run_cli().returncode, 0)

    def test_readme_edit_is_not_a_fragment(self):
        self.write("gomoveshift/a.py", "x = 2\n")
        self.write("changelog.d/README.md", "changed\n")
        self.commit()
        self.assertEqual(self.run_cli().returncode, 1)

    def test_tests_only_change_needs_no_fragment(self):
        self.write("tests/test_a.py", "assert True\n")
        self.commit()
        self.assertEqual(self.run_cli().returncode, 0)

    def test_release_branch_is_exempt(self):
        self.git("rm", "-q", "gomoveshift/a.py")
        self.commit()
        self.assertEqual(self.run_cli("--head-ref", "release/v1.2.3").returncode, 0)

    def test_deleting_a_fragment_does_not_count(self):
        self.write("changelog.d/old.md", "### Fixed\n\n- y\n")
        self.commit()
        self.base = self.git("rev-parse", "HEAD").strip()
        self.git("rm", "-q", "changelog.d/old.md")
        self.write("gomoveshift/a.py", "x = 3\n")
        self.commit()
        self.assertEqual(self.run_cli().returncode, 1)

    def test_unknown_base_exits_2(self):
        self.base = "0" * 40
        self.assertEqual(self.run_cli().returncode, 2)

    def test_problem_is_pure(self):
        self.assertIsNone(ccf.problem([("M", "docs/x.md")]))
        self.assertIsNotNone(ccf.problem([("M", "gomoveshift/x.py")]))


if __name__ == "__main__":
    unittest.main()
