from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.infrastructure.storage import RenderInputSnapshot, file_signature
from shotcut_mcp.protocol import schema_errors
from shotcut_mcp.rendering import render_jobs
from shotcut_mcp.server import handle_request
from tests.media.preview_fixture import write_preview_project


class ResultSchemaTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.request = {"jsonrpc": "2.0", "id": 1}
        catalog = handle_request({**self.request, "method": "tools/list"})
        self.schemas = {
            tool["name"]: tool["outputSchema"] for tool in catalog["result"]["tools"]
        }

    def call(
        self, name: str, *, error: bool = False, **arguments: object
    ) -> dict[str, object]:
        response = handle_request(
            {
                **self.request,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        result = response["result"]
        self.assertEqual(result["isError"], error)
        payload = result["structuredContent"]
        self.assertEqual(schema_errors(payload, self.schemas[name]), [])
        return payload

    def test_edit_proposals_require_a_revision_even_if_conflicts_omit_it(self) -> None:
        project = self.root / "edit.mlt"
        revision = write_preview_project(project)
        with patch("shotcut_mcp.media.silence.timeline_silences", return_value=[]):
            for name, args in (
                ("plan_silence_cuts", {"expected_revision": revision}),
                ("diagnose_missing_media", {"search_roots": [str(self.root)]}),
            ):
                with self.subTest(name=name):
                    proposal = self.call(name, project_path=str(project), **args)
                    self.assertEqual(proposal["expected_revision"], revision)
                    proposal["expected_revision"] = None
                    self.assertTrue(schema_errors(proposal, self.schemas[name]))
        conflict = self.call(
            "plan_silence_cuts",
            error=True,
            project_path=str(project),
            expected_revision="0" * 64,
        )
        self.assertEqual(conflict["current_revision"], revision)

    def test_historical_render_can_lack_paths_and_range_without_delivery(self) -> None:
        job_id = "a" * 32
        with patch.object(render_jobs, "JOB_DIR", self.root / "jobs"):
            render_jobs.write_job(
                {
                    "job_id": job_id,
                    "status": "completed",
                    "output_path": str(self.root / "export.mp4"),
                    "log_path": str(self.root / "render.log"),
                }
            )
            for name in ("render_status", "cancel_render"):
                with self.subTest(name=name):
                    status = self.call(name, job_id=job_id)
                    self.assertFalse(status["delivery_complete"])
                    self.assertEqual(status["artifacts"], [])
                    for key in (
                        "project_path",
                        "editable_project_path",
                        "in_frame",
                        "out_frame",
                        "range_duration_frames",
                    ):
                        self.assertNotIn(key, status)
                    if name == "render_status":
                        invalid = {**status, "delivery_complete": True}
                        self.assertTrue(schema_errors(invalid, self.schemas[name]))

    def test_render_summary_keeps_progress_and_only_verified_delivery_links(
        self,
    ) -> None:
        job_id = "b" * 32
        project = self.root / "edit.mlt"
        revision = write_preview_project(project)
        snapshot = RenderInputSnapshot.create(
            project, job_id, project.read_bytes(), revision
        )
        output = self.root / "export.mp4"
        log = self.root / "render.log"
        log.write_text("progress: 20", encoding="utf-8")
        job = {
            "job_id": job_id,
            "status": "running",
            "worker_pid": os.getpid(),
            "project_path": str(project),
            "project_revision": revision,
            "render_project_path": str(snapshot.path),
            "editable_project_path": str(snapshot.path),
            "output_path": str(output),
            "log_path": str(log),
            "progress_samples": [
                {"at": 1, "percent": 10, "frame": 10},
                {"at": 6, "percent": 20, "frame": 20},
            ],
            "extension": "retained",
        }
        schema = self.schemas["render_status"]

        def poll() -> dict:
            params = {
                "name": "render_status",
                "arguments": {"job_id": job_id, "detail": "summary"},
            }
            reply = handle_request(
                {**self.request, "method": "tools/call", "params": params}
            )
            self.assertIn("result", reply)
            result = reply["result"]
            self.assertFalse(result["isError"])
            data = result["structuredContent"]
            self.assertEqual(schema_errors(data, schema), [])
            self.assertLessEqual(data.keys(), schema["properties"].keys())
            self.assertEqual(data["detail"], "summary")
            self.assertIsNone(data["log_tail"])
            links = [
                item["uri"]
                for item in result["content"]
                if item["type"] == "resource_link"
            ]
            self.assertEqual(links, [item["uri"] for item in data["artifacts"]])
            return data

        with patch.object(render_jobs, "JOB_DIR", self.root / "jobs"):
            render_jobs.write_job(job)
            full = self.call("render_status", job_id=job_id)
            self.assertEqual(full["extension"], "retained")
            self.assertEqual(full["log_tail"], "progress: 20")
            running = poll()
            self.assertEqual(running["progress_percent"], 20)
            self.assertEqual(running["eta_seconds"], 40)
            output.write_bytes(b"rendered")
            job.update(
                status="completed",
                editable_project_verified=True,
                media_signature=file_signature(output),
            )
            render_jobs.write_job(job)
            complete = poll()
            self.assertTrue(complete["delivery_complete"])
            self.assertEqual(len(complete["artifacts"]), 2)
            for key in ("output_exists", "editable_project_exists"):
                self.assertTrue(schema_errors({**complete, key: False}, schema))
            for artifact in complete["artifacts"]:
                self.assertTrue(
                    schema_errors(
                        {**complete, "artifacts": [artifact, artifact]}, schema
                    )
                )
            output.write_bytes(b"replacement")
            replaced = poll()
            self.assertFalse(replaced["delivery_complete"])
            self.assertEqual(replaced["artifacts"], [])
            self.assertEqual(
                replaced["delivery_action"], "verify_paths_or_export_to_new_destination"
            )
