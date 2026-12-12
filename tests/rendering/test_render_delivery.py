from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.errors import ToolError
from shotcut_mcp.infrastructure.storage import OutputTransaction, RenderInputSnapshot
from shotcut_mcp.platform import Executables
from shotcut_mcp.protocol import schema_errors
from shotcut_mcp.rendering import render, render_jobs, render_worker
from shotcut_mcp.server import handle_request
from tests.media.preview_fixture import write_preview_project
from tests.rendering.render_fixture import start_with_python_renderer, synthetic_ffprobe


class RenderDeliveryTests(unittest.TestCase):
    def test_missing_melt_stops_render_before_snapshot_or_job_creation(self) -> None:
        project = self.root / "timeline.mlt"
        write_preview_project(project)
        before = set(self.root.iterdir())
        with (
            patch.object(render_jobs, "JOB_DIR", self.root / "jobs"),
            patch(
                "shotcut_mcp.platform.discover_executables",
                return_value=Executables(None, None, None, None),
            ),
            self.assertRaises(ToolError) as caught,
        ):
            render.start_render(
                {
                    "project_path": str(project),
                    "output_path": str(self.root / "new.mp4"),
                }
            )
        self.assertEqual(caught.exception.code, "executable_not_found")
        self.assertEqual(
            caught.exception.details["environment_variable"], "SHOTCUT_MELT_PATH"
        )
        self.assertEqual(set(self.root.iterdir()), before)

    def test_validate_project_checks_proposed_exports_without_creating_job_or_output(
        self,
    ) -> None:
        project = self.root / "timeline.mlt"
        revision = write_preview_project(project)
        destination = self.root / "new directory" / "trial.mp4"
        initial = {path: path.read_bytes() for path in self.root.iterdir()}
        request = {"jsonrpc": "2.0", "id": 1}
        catalog = handle_request({**request, "method": "tools/list"})["result"]["tools"]
        schema = next(
            t["outputSchema"] for t in catalog if t["name"] == "validate_project"
        )
        cases = [
            ({}, None),
            (
                {"consumer_properties": {"vcodec": "missingcodec"}},
                "render_encoder_unavailable",
            ),
            ({"consumer_properties": {"height": 95}}, "invalid_render_dimensions"),
            (
                {"consumer_properties": {"vn": True, "an": True}},
                "render_streams_disabled",
            ),
            (
                {"output_path": str(destination.with_suffix(".mov"))},
                "render_container_mismatch",
            ),
            ({"output_path": str(self.output)}, "output_exists"),
        ]
        with (
            patch.object(render_jobs, "JOB_DIR", self.root / "jobs"),
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True, "return_code": 0, "diagnostic": None},
            ),
            patch(
                "shotcut_mcp.project.list_services",
                return_value={"services": ["color", "mix", "frei0r.cairoblend"]},
            ),
            patch.object(
                render,
                "discover_executables",
                return_value=Executables(None, None, None, Path("ffmpeg")),
            ),
            patch(
                "shotcut_mcp.platform.run_capture",
                return_value=subprocess.CompletedProcess(
                    [], 0, " V....D libx264 H.264\n A..... aac AAC\n", ""
                ),
            ),
            patch.object(render, "start_render_supervisor") as launch,
        ):
            for overrides, error in cases:
                with self.subTest(settings=overrides):
                    arguments = {
                        "path": str(project),
                        "detail": "summary",
                        "export": {
                            "output_path": str(destination),
                            "in_frame": 4,
                            "out_frame": 18,
                            **overrides,
                        },
                    }
                    reply = handle_request(
                        {
                            **request,
                            "method": "tools/call",
                            "params": {
                                "name": "validate_project",
                                "arguments": arguments,
                            },
                        }
                    )
                    self.assertIn("result", reply)
                    result = reply["result"]["structuredContent"]
                    self.assertEqual(schema_errors(result, schema), [])
                    self.assertEqual(result["revision"], revision)
                    self.assertTrue(result["valid"])
                    advice = result["export"]
                    self.assertEqual(advice["ok"], error is None, advice)
                    summary = reply["result"]["content"][0]["text"]
                    self.assertIn("ready=", summary)
                    self.assertIn("export.ok=" + str(error is None).lower(), summary)
                    if error is not None:
                        self.assertEqual(advice["error_code"], error)
                    else:
                        self.assertEqual(advice["duration_frames"], 15)
                        self.assertEqual(advice["duration_seconds"], 0.5)
                        self.assertEqual(advice["output_path"], str(destination))
                        self.assertFalse(advice["output_exists"])
                        self.assertTrue(advice["audio"] and advice["video"])
            launch.assert_not_called()
        self.assertEqual(
            {path: path.read_bytes() for path in self.root.iterdir()}, initial
        )

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.output = self.root / "video.mp4"
        self.output.write_bytes(b"existing")
        self.script = self.root / "renderer.py"
        self.script.write_text(
            "from pathlib import Path\nimport sys\n"
            "target = Path(next(a[9:] for a in sys.argv if a.startswith('avformat:')))\n"
            "target.write_bytes(b'rendered')\n"
        )

    def _prepare_job(self, **properties: str) -> str:
        store = patch.object(render_jobs, "JOB_DIR", self.root / "jobs")
        store.start()
        self.addCleanup(store.stop)
        source = self.script.read_bytes()
        job_id = "b" * 32
        snapshot = RenderInputSnapshot.create(
            self.script, job_id, source, hashlib.sha256(source).hexdigest()
        )
        output = OutputTransaction.prepare(self.output, overwrite=True)
        render_jobs.write_job(
            {
                "job_id": job_id,
                "status": "running",
                "project_path": str(self.script),
                "project_revision": snapshot.revision,
                "render_project_path": str(snapshot.path),
                "editable_project_path": str(snapshot.path),
                "output_path": str(output.target),
                "temporary_output_path": str(output.temporary),
                "output_transaction": output.serialize(),
                "log_path": str(render_jobs.log_path(job_id)),
                "consumer_properties": properties,
                "melt_path": sys.executable,
                "started_at": time.time(),
                "total_frames": 100,
                "frame_rate": 30,
                "overwrite": True,
            }
        )
        render_jobs.release_gate(job_id)
        return job_id

    def test_silent_success_without_the_requested_streams_or_duration_preserves_target(
        self,
    ) -> None:
        for streams, duration in [
            (("video",), 100 / 30),
            (("audio",), 100 / 30),
            (("video", "audio"), 0.1),
        ]:
            with (
                self.subTest(streams=streams, duration=duration),
                synthetic_ffprobe(streams=streams, duration=duration),
            ):
                job_id = self._prepare_job()
                self.assertEqual(render_worker.run_worker(job_id), 1)
                status = render.render_status(job_id)
                self.assertEqual(status["status"], "failed")
                self.assertFalse(status["delivery_complete"])
                self.assertEqual(self.output.read_bytes(), b"existing")

    def test_empty_output_is_not_published(self) -> None:
        self.script.write_text(self.script.read_text().replace("b'rendered'", "b''"))
        job_id = self._prepare_job()
        with synthetic_ffprobe():
            self.assertEqual(render_worker.run_worker(job_id), 1)
        self.assertEqual(self.output.read_bytes(), b"existing")

    def test_audio_only_render_allows_disabled_video_and_detects_reused_destination(
        self,
    ) -> None:
        job_id = self._prepare_job(vn="1")
        with synthetic_ffprobe(streams=("audio",)):
            self.assertEqual(render_worker.run_worker(job_id), 0)
        with patch.object(
            render, "media_matches", wraps=render_jobs.media_matches
        ) as verify:
            self.assertTrue(render.render_status(job_id)["delivery_complete"])
            verify.assert_called_once()
            replacement = self.root / "other.mp4"
            replacement.write_bytes(b"new data")
            replacement.replace(self.output)
            status = render.render_status(job_id)
            self.assertEqual(verify.call_count, 2)
        self.assertEqual(status["status"], "completed")
        self.assertFalse(status["delivery_complete"])
        self.assertIn("different file", status["status_note"])
        self.assertEqual(
            status["delivery_action"], "verify_paths_or_export_to_new_destination"
        )
        self.assertEqual(status["artifacts"], [])

    def test_destination_replaced_while_reading_the_snapshot_blocks_delivery(
        self,
    ) -> None:
        job_id = self._prepare_job()
        with synthetic_ffprobe():
            self.assertEqual(render_worker.run_worker(job_id), 0)

        def read_snapshot(path: Path) -> str:
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            replacement = self.root / "replacement.mp4"
            replacement.write_bytes(b"new data")
            replacement.replace(self.output)
            return digest

        with patch(
            "shotcut_mcp.infrastructure.storage.file_revision",
            side_effect=read_snapshot,
        ):
            status = render.render_status(job_id)
        self.assertFalse(status["delivery_complete"])
        self.assertIn("different file", status["status_note"])
        self.assertEqual(status["artifacts"], [])

    def test_post_commit_metadata_failure_is_reconciled_without_losing_snapshot(
        self,
    ) -> None:
        job_id = self._prepare_job()

        def save(metadata: render_jobs.RenderJob) -> None:
            if metadata.get("status") == "completed":
                raise PermissionError("transient metadata contention")
            render_jobs.write_job(metadata)

        with (
            synthetic_ffprobe(),
            patch.object(render_worker, "write_job", side_effect=save),
        ):
            render_worker.run_worker(job_id)
        self.assertEqual(self.output.read_bytes(), b"rendered")
        with patch.object(render, "process_is_alive", return_value=False):
            status = render.render_status(job_id)
        self.assertEqual(status["status"], "completed")
        self.assertTrue(status["delivery_complete"])
        self.assertEqual(
            Path(status["editable_project_path"]).read_bytes(), self.script.read_bytes()
        )

    def test_interruption_before_promotion_preserves_the_target_and_both_candidates(
        self,
    ) -> None:
        job_id = self._prepare_job()
        with (
            synthetic_ffprobe(),
            patch.object(OutputTransaction, "commit", side_effect=SystemExit(9)),
            self.assertRaises(SystemExit),
        ):
            render_worker.run_worker(job_id)
        with patch.object(render, "process_is_alive", return_value=False):
            status = render.render_status(job_id)
        self.assertEqual(status["status"], "promotion_failed")
        self.assertFalse(status["delivery_complete"])
        self.assertEqual(self.output.read_bytes(), b"existing")
        self.assertEqual(
            Path(status["temporary_output_path"]).read_bytes(), b"rendered"
        )
        self.assertEqual(
            Path(status["editable_project_path"]).read_bytes(), self.script.read_bytes()
        )

    def test_status_rejects_incomplete_metadata_with_a_structured_error(self) -> None:
        with patch.object(render_jobs, "JOB_DIR", self.root / "jobs"):
            job_id = "c" * 32
            for fields in (
                {},
                {"output_path": str(self.output)},
                {"status": "unknown"},
            ):
                render_jobs.write_job(
                    {"job_id": job_id, "status": "completed", **fields}
                )
                with self.assertRaises(ToolError) as caught:
                    render.render_status(job_id)
                self.assertEqual(caught.exception.code, "invalid_render_metadata")

    def test_real_pipe_reports_small_flushed_progress_before_eof(self) -> None:
        gate = self.root / "release"
        self.script.write_text(
            "from pathlib import Path\nimport time\n"
            "print('frame=40 percentage=40', flush=True)\n"
            "deadline = time.monotonic() + 12\n"
            f"while not Path({str(gate)!r}).exists() and time.monotonic() < deadline:\n"
            "    time.sleep(0.02)\n" + self.script.read_text()
        )
        job_id = str(
            start_with_python_renderer(self.script, self.output, overwrite=True)[
                "job_id"
            ]
        )
        process = render.RUNNING_JOBS[job_id]
        try:
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                status = render.render_status(job_id)
                if status["progress_samples"] or status["status"] != "running":
                    break
                time.sleep(0.05)
            self.assertEqual(status["status"], "running", status)
            self.assertEqual(status["progress_percent"], 40)
            self.assertEqual(status["current_frame"], 40)
        finally:
            gate.touch()
            process.wait(timeout=15)
