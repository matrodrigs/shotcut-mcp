from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from scripts import check_ci

ROOT = Path(__file__).resolve().parents[1]


class CiChecksTests(unittest.TestCase):
    def test_all_reports_failed_checks_and_stops_at_the_failure(self) -> None:
        for stage in ("quality", "test"):
            with (
                self.subTest(stage=stage),
                patch.object(check_ci, "run_quality_checks") as quality,
                patch.object(check_ci, "run_test_checks") as test,
                redirect_stderr(io.StringIO()) as errors,
            ):
                failed = quality if stage == "quality" else test
                failed.side_effect = subprocess.CalledProcessError(7, [stage])
                self.assertEqual(check_ci.main(["all"]), 7)
                self.assertIn(stage, errors.getvalue())
                if stage == "quality":
                    test.assert_not_called()

    def test_test_runner_isolates_its_render_state_from_other_runs(self) -> None:
        roots = []

        def check_command(command, *, env=None):
            if "unittest" in command:
                temp = subprocess.check_output(
                    [
                        sys.executable,
                        "-c",
                        "import tempfile; print(tempfile.gettempdir())",
                    ],
                    env=env,
                    text=True,
                )
                root = Path(temp.strip()).resolve()
                self.assertNotEqual(root, Path(tempfile.gettempdir()).resolve())
                self.assertTrue(root.is_dir())
                roots.append(root)
                if len(roots) == 1:
                    check_ci.run_test_checks()
                    self.assertTrue(root.is_dir())

        with patch.object(check_ci, "_run", side_effect=check_command):
            check_ci.run_test_checks()

        self.assertEqual(len(set(roots)), 2)
        self.assertFalse(any(root.exists() for root in roots))

    @unittest.skipUnless(
        (ROOT / ".git").exists() and shutil.which("git"), "Git checkout required"
    )
    def test_python_and_hooks_use_lf_in_git_and_the_checkout(self) -> None:
        listing = subprocess.check_output(
            ["git", "ls-files", "--eol", "-z", "--", "*.py", ".githooks/*"],
            cwd=ROOT,
            env=os.environ.copy(),
        )
        paths = set()
        for row in listing.rstrip(b"\0").split(b"\0"):
            metadata, path = row.split(b"\t", 1)
            paths.add(path)
            with self.subTest(path=path):
                index, worktree, *attributes = metadata.split()
                self.assertIn(index, (b"i/none", b"i/lf"))
                self.assertIn(worktree, (b"w/none", b"w/lf"))
                self.assertEqual(attributes, [b"attr/text", b"eol=lf"])
        self.assertIn(b".githooks/pre-push", paths)
        self.assertIn(b"shotcut_mcp/project.py", paths)

    def test_nested_suites_have_importable_names_and_packages(self) -> None:
        for test in (ROOT / "tests").rglob("test*.py"):
            module = test.relative_to(ROOT).with_suffix("")
            with self.subTest(module=module):
                self.assertTrue(all(part.isidentifier() for part in module.parts))
                for parent in module.parents:
                    if parent.parts:
                        self.assertTrue(
                            (ROOT / parent / "__init__.py").is_file(), parent
                        )
