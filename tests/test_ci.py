from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CiChecksTests(unittest.TestCase):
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
