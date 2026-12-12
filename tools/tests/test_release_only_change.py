"""Offline tests for tools/release_only_change.py: skip the suite only for a pure release bump."""

from pathlib import Path
import os
import subprocess
import sys
import tempfile
import unittest

HELPER = Path(__file__).resolve().parents[1] / "release_only_change.py"
sys.path.insert(0, str(HELPER.parent))
import release_only_change as roc  # noqa: E402

CHANGELOG = """diff --git a/CHANGELOG.md b/CHANGELOG.md
index 1111111..2222222 100644
--- a/CHANGELOG.md
+++ b/CHANGELOG.md
@@ -8,0 +9,3 @@
+## [0.3.277] - 2026-12-12
+
+- A thing.
"""
FRAGMENT_GONE = """diff --git a/changelog.d/agy-repeated-answer.md b/changelog.d/agy-repeated-answer.md
deleted file mode 100644
index 3333333..0000000
--- a/changelog.d/agy-repeated-answer.md
+++ /dev/null
@@ -1,3 +0,0 @@
-### Fixed
-
-- x
"""
PYPROJECT = """diff --git a/pyproject.toml b/pyproject.toml
index 4444444..5555555 100644
--- a/pyproject.toml
+++ b/pyproject.toml
@@ -7 +7 @@ name = "gomoveshift-video"
-version = "0.3.276"
+version = "0.3.277"
"""
INIT = """diff --git a/gomoveshift/__init__.py b/gomoveshift/__init__.py
index 6666666..7777777 100644
--- a/gomoveshift/__init__.py
+++ b/gomoveshift/__init__.py
@@ -10 +10 @@ Automated driving video processing with:
-__version__ = "0.3.276"
+__version__ = "0.3.277"
"""
RELEASE = CHANGELOG + FRAGMENT_GONE + PYPROJECT + INIT


def code_file(path):
    return (
        f"diff --git a/{path} b/{path}\nnew file mode 100644\nindex 0000000..8888888\n"
        f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1 @@\n+x = 1\n"
    )


class ReleaseOnlyTests(unittest.TestCase):
    def test_the_1004_shaped_release_is_release_only(self):
        self.assertTrue(roc.release_only(RELEASE))

    def test_each_part_alone_is_release_only(self):
        for part in (CHANGELOG, FRAGMENT_GONE, PYPROJECT, INIT):
            self.assertTrue(roc.release_only(part), part)

    def test_empty_change_runs_the_suite(self):
        self.assertFalse(roc.release_only(""))

    def test_a_code_file_runs_the_suite(self):
        self.assertFalse(roc.release_only(RELEASE + code_file("gomoveshift/new.py")))

    def test_a_new_file_under_tools_runs_the_suite(self):
        self.assertFalse(roc.release_only(RELEASE + code_file("tools/new.py")))

    def test_a_workflow_file_runs_the_suite(self):
        self.assertFalse(roc.release_only(RELEASE + code_file(".github/workflows/ci.yml")))

    def test_a_dependency_line_in_pyproject_runs_the_suite(self):
        extra = PYPROJECT.replace(
            '+version = "0.3.277"\n', '+version = "0.3.277"\n-  "numpy==1.0",\n+  "numpy==2.0",\n'
        )
        self.assertFalse(roc.release_only(extra))

    def test_pyproject_bump_that_also_edits_another_hunk_runs_the_suite(self):
        extra = PYPROJECT + '@@ -20 +20 @@\n-addopts = "-n auto"\n+addopts = ""\n'
        self.assertFalse(roc.release_only(extra))

    def test_an_extra_line_in_init_runs_the_suite(self):
        extra = INIT + "@@ -30,0 +31 @@\n+import os\n"
        self.assertFalse(roc.release_only(extra))

    def test_a_non_version_line_in_init_runs_the_suite(self):
        self.assertFalse(roc.release_only(INIT.replace("__version__", "PHONE_MAX")))

    def test_a_version_line_only_added_or_only_removed_runs_the_suite(self):
        self.assertFalse(roc.release_only(PYPROJECT.replace('-version = "0.3.276"\n', "")))
        self.assertFalse(roc.release_only(INIT.replace('+__version__ = "0.3.277"\n', "")))

    def test_a_version_file_deleted_or_mode_changed_runs_the_suite(self):
        gone = PYPROJECT.replace("index 4444444..5555555 100644", "deleted file mode 100644")
        self.assertFalse(roc.release_only(gone))
        mode = INIT.replace("index 6666666..7777777 100644", "old mode 100644\nnew mode 100755")
        self.assertFalse(roc.release_only(mode))

    def test_a_rename_or_binary_runs_the_suite(self):
        rename = (
            "diff --git a/x.md b/CHANGELOG.md\nsimilarity index 90%\n"
            "rename from x.md\nrename to CHANGELOG.md\n"
        )
        self.assertFalse(roc.release_only(rename))
        binary = "diff --git a/changelog.d/a.png b/changelog.d/a.png\nBinary files differ\n"
        self.assertFalse(roc.release_only(binary))

    def test_lookalike_paths_run_the_suite(self):
        paths = (
            "docs/CHANGELOG.md", "changelog.d2/a.md", "changelog.d/../x.py", "a/pyproject.toml",
            "changelog.d/conftest.py", "changelog.d/x.md.py", "changelog.d/",
        )  # fmt: skip
        for path in paths:
            self.assertFalse(roc.release_only(code_file(path)), path)

    def test_crlf_in_the_version_line_runs_the_suite(self):
        self.assertFalse(roc.release_only(PYPROJECT.replace('0.3.277"', '0.3.277"\r')))

    def test_garbage_runs_the_suite(self):
        for text in ("hello\n", "@@ -1 +1 @@\n-a\n+b\n", "diff --git a/CHANGELOG.md\n"):
            self.assertFalse(roc.release_only(text), text)


class MainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "out.txt"
        self.git("init", "--initial-branch=main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.write("CHANGELOG.md", "a\n")
        self.write("pyproject.toml", '[project]\nname = "x"\nversion = "1.0.0"\n')
        self.write("gomoveshift/a.py", "x = 1\n")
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

    def suite(self, base=None):
        base = self.base if base is None else base
        env = {**os.environ, "GITHUB_OUTPUT": str(self.out)}
        self.out.write_text("")
        subprocess.run(
            [sys.executable, "-I", str(HELPER), "--base", base],
            cwd=self.root,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        return self.out.read_text().strip()

    def test_a_version_and_changelog_commit_skips(self):
        self.write("CHANGELOG.md", "a\nb\n")
        self.write("pyproject.toml", '[project]\nname = "x"\nversion = "1.0.1"\n')
        self.commit()
        self.assertEqual(self.suite(), "suite=skip")

    def test_a_code_commit_runs(self):
        self.write("gomoveshift/a.py", "x = 2\n")
        self.commit()
        self.assertEqual(self.suite(), "suite=run")

    def test_an_unknown_missing_or_all_zero_base_runs(self):
        self.write("CHANGELOG.md", "a\nb\n")
        self.commit()
        self.assertEqual(self.suite(base="1" * 40), "suite=run")
        self.assertEqual(self.suite(base="0" * 40), "suite=run")
        self.assertEqual(self.suite(base=""), "suite=run")


if __name__ == "__main__":
    unittest.main()
