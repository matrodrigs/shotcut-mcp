from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.errors import RequestCancelled
from shotcut_mcp.infrastructure.processes import (
    Executables,
    creation_flags,
    discover_executables,
    process_is_alive,
    run_capture,
)
from shotcut_mcp.protocol import request_cancellation


class ExecutableDiscoveryTests(unittest.TestCase):
    def test_configured_and_sibling_tools_do_not_need_a_path_scan(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            suffix = ".exe" if os.name == "nt" else ""
            shotcut, melt, probe, ffmpeg = [
                root / f"{name}{suffix}"
                for name in ("shotcut", "melt", "ffprobe", "ffmpeg")
            ]
            override = root / f"alternate{suffix}"
            for path in (shotcut, melt, probe, ffmpeg, override):
                path.touch()
            with (
                patch.dict(
                    os.environ,
                    SHOTCUT_PATH=str(shotcut),
                    SHOTCUT_FFMPEG_PATH=str(override),
                    clear=True,
                ),
                patch(
                    "shutil.which", side_effect=AssertionError("Unexpected PATH scan")
                ),
            ):
                self.assertEqual(
                    discover_executables(), Executables(shotcut, melt, probe, override)
                )
                override.unlink()
                self.assertEqual(
                    discover_executables(), Executables(shotcut, melt, probe, ffmpeg)
                )

    def test_missing_siblings_fall_back_to_tools_on_path(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            shotcut = root / "editor"
            shotcut.touch()
            tools = {
                name: str(root / f"system-{name}")
                for name in ("shotcut.melt", "ffprobe", "ffmpeg")
            }
            for path in tools.values():
                Path(path).touch()
            with (
                patch.dict(os.environ, SHOTCUT_PATH=str(shotcut), clear=True),
                patch("shutil.which", side_effect=tools.get),
            ):
                self.assertEqual(
                    discover_executables(),
                    Executables(
                        shotcut,
                        root / "system-shotcut.melt",
                        root / "system-ffprobe",
                        root / "system-ffmpeg",
                    ),
                )


class ProcessObservationTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows process tree")
    def test_cancellation_stops_the_command_and_its_child(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            ready = Path(directory) / "pids.json"
            script = """import json, os, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(10)"])
ready = pathlib.Path(sys.argv[1])
pending = ready.with_suffix(".tmp")
pending.write_text(json.dumps([os.getpid(), child.pid]))
pending.rename(ready)
child.wait()
"""
            event = threading.Event()

            def cancel_when_ready() -> None:
                deadline = time.monotonic() + 5
                while not ready.exists() and time.monotonic() < deadline:
                    time.sleep(0.01)
                event.set()

            watcher = threading.Thread(target=cancel_when_ready)
            watcher.start()
            try:
                with request_cancellation(event), self.assertRaises(RequestCancelled):
                    run_capture([sys.executable, "-c", script, str(ready)], timeout=8)
                for pid in json.loads(ready.read_text()):
                    self.assertFalse(
                        process_is_alive(pid), f"Process {pid} outlived cancellation"
                    )
            finally:
                watcher.join(timeout=6)

    def test_liveness_checks_do_not_signal_or_terminate_a_running_process(self) -> None:
        with subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import sys; print('ready', flush=True); print(sys.stdin.readline().strip(), flush=True)",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creation_flags(),
            start_new_session=os.name != "nt",
        ) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), "ready")
                for _ in range(3):
                    self.assertTrue(process_is_alive(process.pid))
                    self.assertIsNone(process.poll())
                stdout, stderr = process.communicate("still alive\n", timeout=5)
                self.assertEqual(stdout.strip(), "still alive", stderr)
                self.assertEqual(process.returncode, 0)
                self.assertFalse(process_is_alive(process.pid))
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)

    @unittest.skipIf(os.name == "nt", "POSIX permission semantics")
    def test_access_denied_does_not_prove_a_process_is_dead(self) -> None:
        with patch(
            "shotcut_mcp.infrastructure.processes.os.kill", side_effect=PermissionError
        ):
            self.assertTrue(process_is_alive(123))

    def test_nonpositive_pids_are_not_processes(self) -> None:
        self.assertFalse(process_is_alive(0))
        self.assertFalse(process_is_alive(-1))
