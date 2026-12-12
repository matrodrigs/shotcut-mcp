from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.errors import ToolError
from shotcut_mcp.platform import summarize_media
from shotcut_mcp.project import create_project, edit_project
from shotcut_mcp.rendering import render_jobs
from shotcut_mcp.rendering.render import (
    cancel_render,
    export_preflight,
    render_status,
    start_render,
)


@unittest.skipUnless(
    os.environ.get("SHOTCUT_MCP_INTEGRATION") == "1", "real Shotcut integration"
)
class RenderVerificationIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for setting in (
            patch.dict(
                os.environ,
                {
                    "TMP": str(self.root),
                    "TEMP": str(self.root),
                    "TMPDIR": str(self.root),
                },
            ),
            patch.object(
                render_jobs,
                "JOB_DIR",
                self.root / render_jobs.JOB_DIR.parent.name / "jobs",
            ),
        ):
            setting.start()
            self.addCleanup(setting.stop)
        self.project = self.root / "colors.mlt"
        state = create_project(
            {"project_path": str(self.project), "width": 96, "height": 96}
        )
        edit_project(
            {
                "project_path": str(self.project),
                "expected_revision": state["revision"],
                "operations": [
                    {
                        "op": "add_generator",
                        "track": "V1",
                        "generator": "color",
                        "color": "#ff0000",
                        "duration_frames": 20,
                    }
                ],
            }
        )

    def _render(self, output: Path, **settings: object) -> str:
        job = start_render(
            {
                "project_path": str(self.project),
                "output_path": str(output),
                "overwrite": True,
                **settings,
            }
        )
        job_id = job["job_id"]
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if render_status(job_id)["status"] in render_jobs.TERMINAL_STATUSES:
                return job_id
            time.sleep(0.05)
        cancel_render(job_id)
        self.fail("Timed out waiting for export verification.")

    def test_melt_ignoring_an_unknown_codec_cannot_replace_an_existing_video(
        self,
    ) -> None:
        output = self.root / "original.mp4"
        output.write_bytes(b"original")
        for prop in ("vcodec", "acodec"):
            with self.subTest(prop=prop):
                settings = {"consumer_properties": {prop: "missingcodec"}}
                with self.assertRaises(ToolError) as error:
                    export_preflight(
                        self.project,
                        {"output_path": str(output), "overwrite": True, **settings},
                        duration_frames=20,
                        markers=[],
                        fps=30,
                    )
                self.assertEqual(error.exception.code, "render_encoder_unavailable")
                job_id = self._render(output, **settings)
                status = render_status(job_id)
                self.assertEqual(status["status"], "failed", status)
                self.assertFalse(status["delivery_complete"])
                self.assertEqual(output.read_bytes(), b"original")
                self.assertFalse(Path(status["temporary_output_path"]).exists())

    def test_reexport_invalidates_the_previous_delivery_and_audio_only_succeeds(
        self,
    ) -> None:
        output = self.root / "result.mp4"
        first = self._render(output, in_frame=0, out_frame=9)
        self.assertTrue(render_status(first)["delivery_complete"])
        second = self._render(output, in_frame=11, out_frame=13)
        self.assertTrue(render_status(second)["delivery_complete"])
        self.assertFalse(render_status(first)["delivery_complete"])
        audio = self.root / "audio.flac"
        audio_job = self._render(audio, preset="audio-flac")
        status = render_status(audio_job)
        self.assertTrue(status["delivery_complete"], status)
        self.assertEqual(
            [stream["type"] for stream in summarize_media(audio)["streams"]], ["audio"]
        )
