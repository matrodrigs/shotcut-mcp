from __future__ import annotations

import base64
import os
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp import platform
from shotcut_mcp.errors import ConflictError, RequestCancelled, ToolError
from shotcut_mcp.project import render_project_contact_sheet
from shotcut_mcp.protocol import schema_errors
from shotcut_mcp.server import (
    SUPPORTED_PROTOCOL_VERSIONS,
    ProtocolSession,
    handle_request,
)
from tests.media.preview_fixture import preview_runtime, write_preview_project


class PreviewWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.project = self.root / "project.mlt"
        self.revision = write_preview_project(self.project)
        self.settings = {
            "project_path": str(self.project),
            "expected_revision": self.revision,
        }

    def test_frame_bounds_preserve_outputs_and_valid_batch_entries(self) -> None:
        protected = self.root / "existing.png"
        protected.write_bytes(b"existing")
        first = self.root / "first.png"
        last = self.root / "last.png"
        with preview_runtime():
            for frame in (60, 500):
                with self.subTest(frame=frame), self.assertRaises(ToolError) as caught:
                    platform.render_preview(self.project, protected, frame, True)
                self.assertEqual(caught.exception.code, "preview_frame_out_of_range")
                with self.subTest(frame=frame), self.assertRaises(ToolError) as caught:
                    render_project_contact_sheet(
                        {
                            **self.settings,
                            "frames": [0, frame],
                            "output_path": str(protected),
                            "overwrite": True,
                        }
                    )
                self.assertEqual(caught.exception.code, "preview_frame_out_of_range")
            batch = platform.render_preview_batch(
                self.project,
                [(59, last), (60, protected), (0, first)],
                True,
                expected_revision=self.revision,
            )
        self.assertEqual(batch["revision"], self.revision)
        self.assertEqual(batch["created"], 2)
        self.assertEqual(
            [item["created"] for item in batch["results"]], [True, False, True]
        )
        self.assertIn("outside", batch["results"][1]["error"])
        self.assertEqual(protected.read_bytes(), b"existing")
        self.assertEqual(first.read_bytes(), b"0")
        self.assertEqual(last.read_bytes(), b"59")

    def test_explicit_even_cuts_and_markers_use_the_same_timeline(self) -> None:
        cases = [
            ({"frames": [59, 0, 59]}, [59, 0, 59]),
            ({"in_frame": 9, "out_frame": 49, "sample_count": 3}, [9, 29, 49]),
            ({"sampling": "cuts"}, [29, 30]),
            ({"sampling": "cuts", "sample_count": 1}, [30]),
            ({"sampling": "markers"}, [15, 16]),
            ({"sampling": "markers", "in_frame": 16}, [16]),
        ]
        with preview_runtime():
            for selection, expected in cases:
                with self.subTest(selection=selection):
                    result = render_project_contact_sheet(
                        {**self.settings, **selection}
                    )
                    self.assertEqual(
                        [item["frame"] for item in result["cells"]], expected
                    )
                    self.assertEqual(result["revision"], self.revision)
            for selection in (
                {"sampling": "markers", "in_frame": 17},
                {"frames": [0], "in_frame": 0},
                {"sampling": "cuts", "frames": [0]},
                {"in_frame": 12, "out_frame": 10},
                {"out_frame": 60},
            ):
                with self.subTest(selection=selection), self.assertRaises(ToolError):
                    render_project_contact_sheet({**self.settings, **selection})

    def test_stale_or_oversized_projects_stop_before_rendering(self) -> None:
        output = self.root / "preview.png"
        operations = (
            lambda: platform.render_preview(
                self.project, output, 0, False, expected_revision=self.revision
            ),
            lambda: platform.render_preview_batch(
                self.project, [(0, output)], expected_revision=self.revision
            ),
            lambda: render_project_contact_sheet({**self.settings, "frames": [0]}),
            lambda: render_project_contact_sheet(self.settings),
        )
        source = self.project.read_bytes()
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_MAX_PROJECT_BYTES": "1048576"}),
            patch("shotcut_mcp.platform.run_capture") as render,
        ):
            for size, code in [
                (1, "project_revision_conflict"),
                (1048576, "project_too_large"),
            ]:
                self.project.write_bytes(source + b" " * size)
                for index, operation in enumerate(operations):
                    with (
                        self.subTest(operation=index, size=size),
                        self.assertRaises(ToolError) as caught,
                    ):
                        operation()
                    self.assertEqual(caught.exception.code, code)
            render.assert_not_called()
        self.assertFalse(output.exists())
        self.assertFalse((self.root / ".shotcut-mcp").exists())

    def test_project_replaced_during_render_does_not_change_preview_input(self) -> None:
        source = self.project.read_bytes()
        first, second = self.root / "one.png", self.root / "two.png"

        def render(command, **_kwargs):
            self.project.write_bytes(source + b" ")
            path = Path(command[1])
            pattern = command[command.index("-consumer") + 1].removeprefix("avformat:")
            if "%06d" in pattern:
                path = Path(
                    ET.parse(path).findtext("producer/property[@name='resource']")
                )
                pattern %= 0
            self.assertEqual(path.parent, self.project.parent)
            self.assertEqual(path.read_bytes(), source)
            Path(pattern).write_bytes(b"preview")
            return subprocess.CompletedProcess(command, 0, "", "")

        with (
            preview_runtime(),
            patch("shotcut_mcp.platform.run_capture", side_effect=render),
        ):
            result = platform.render_preview(
                self.project, first, 0, False, expected_revision=self.revision
            )
            self.assertEqual(result["revision"], self.revision)
            with self.assertRaises(ConflictError):
                platform.render_preview_batch(
                    self.project, [(0, second)], expected_revision=self.revision
                )
            self.project.write_bytes(source)
            batch = platform.render_preview_batch(
                self.project, [(0, second)], expected_revision=self.revision
            )
            self.assertEqual(batch["revision"], self.revision)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(list(self.root.glob("*.mlt")), [self.project])

    def test_previews_do_not_invalidate_source_pages(self) -> None:
        for name in ("contact-sheet.png", "preview.png", "review.mp4"):
            (self.root / name).write_bytes(b"media")
        args = {"folder_path": str(self.root), "recursive": True, "limit": 2}
        first = platform.discover_media(args)
        with preview_runtime():
            preview = platform.render_preview(self.project, None, 0, False)
            render_project_contact_sheet(self.settings)
        second = platform.discover_media({**args, "cursor": first["next_cursor"]})
        self.assertEqual(second["total"], 3)
        self.assertEqual(second["revision"], first["revision"])
        self.assertEqual(second["items"][0]["relative_path"], "review.mp4")
        explicit = platform.discover_media(
            {"folder_path": str(Path(preview["path"]).parent)}
        )
        self.assertEqual(explicit["total"], 2)
        self.assertTrue(all(item["managed_preview"] for item in explicit["items"]))

    def test_source_sheet_preserves_valid_requests_and_protects_previous_output(
        self,
    ) -> None:
        source = self.root / "source.mp4"
        source.write_bytes(b"media")
        requests = [{"path": str(source), "time_seconds": at} for at in (1, 0, 1)]
        requests.insert(1, {"path": str(self.project)})
        with preview_runtime():
            result = platform.render_source_contact_sheet({"requests": requests})
            self.assertTrue(result["managed_output"])
            self.assertEqual(
                [item["request_index"] for item in result["cells"]], [0, 2, 3]
            )
            self.assertEqual(
                [item["time_seconds"] for item in result["cells"]], [1, 0, 1]
            )
            self.assertEqual(result["skipped"][0]["request_index"], 1)
            previous = Path(result["path"])
            previous.write_bytes(b"previous")
            for error in (
                ToolError("decoder timeout", code="process_timeout"),
                RequestCancelled(),
            ):
                with (
                    patch("shotcut_mcp.platform.run_capture", side_effect=error),
                    self.assertRaises(ToolError) as caught,
                ):
                    platform.render_source_contact_sheet({"requests": requests})
                self.assertEqual(
                    caught.exception.code,
                    "request_cancelled"
                    if isinstance(error, RequestCancelled)
                    else "no_visual_frame",
                )
                self.assertEqual(previous.read_bytes(), b"previous")
        self.assertFalse(list(previous.parent.glob("*.tmp*")))

    def test_source_sheet_bounds_and_authorization_precede_decoding(self) -> None:
        denied = self.root / "outside.png"
        denied.write_bytes(b"private")
        allowed = self.root / "allowed"
        allowed.mkdir()
        request = {"path": str(denied)}
        with (
            patch.dict(
                os.environ,
                {
                    "SHOTCUT_MCP_ALLOWED_ROOTS": str(allowed),
                    "SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES": "0",
                },
            ),
            patch("shotcut_mcp.platform.run_capture") as decode,
            patch("shotcut_mcp.media.analysis.run_capture") as probe,
        ):
            for requests in (
                [request],
                [{"path": "//example.invalid/media/clip.mp4"}],
                [{**request, "samples": 12}] * 6,
                [{**request, "samples": 2, "time_seconds": 0.0}],
                [{**request, "samples": 13}],
            ):
                with self.subTest(requests=requests), self.assertRaises(ToolError):
                    platform.render_source_contact_sheet({"requests": requests})
            decode.assert_not_called()
            probe.assert_not_called()
        self.assertEqual(list(allowed.iterdir()), [])

    def test_source_sheet_keeps_completed_frames_when_sampling_runs_out_of_time(
        self,
    ) -> None:
        source = self.root / "video.mp4"
        source.touch()
        with preview_runtime(), patch("shotcut_mcp.platform.time") as clock:
            clock.monotonic.return_value = 0.0

            def render(command, **_kwargs):
                Path(command[-1]).write_bytes(b"media")
                clock.monotonic.return_value = 170.0
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("shotcut_mcp.platform.run_capture", side_effect=render):
                result = platform.render_source_contact_sheet(
                    {
                        "requests": [
                            {"path": str(source), "time_seconds": at} for at in (0, 1)
                        ]
                    }
                )
        self.assertEqual([item["request_index"] for item in result["cells"]], [0])
        self.assertEqual([item["request_index"] for item in result["skipped"]], [1])
        self.assertIn("time budget", result["skipped"][0]["reason"])
        self.assertTrue(Path(result["path"]).is_file())

    def test_source_sheet_only_inlines_generated_media_across_mcp_versions(
        self,
    ) -> None:
        source = self.root / "input.png"
        source.write_bytes(b"private input")
        name = "render_source_contact_sheet"
        arguments = {"requests": [{"path": str(self.project)}, {"path": str(source)}]}
        request = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        limits = {
            "SHOTCUT_MCP_MAX_MESSAGE_BYTES": "4194304",
            "SHOTCUT_MCP_MAX_INLINE_IMAGE_BYTES": "1048576",
        }
        with preview_runtime(), patch.dict(os.environ, limits):
            for version in SUPPORTED_PROTOCOL_VERSIONS:
                with self.subTest(version=version):
                    session = ProtocolSession(protocol_version=version)
                    listing = handle_request(
                        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, session
                    )
                    tools = listing["result"]["tools"]
                    tool = next(item for item in tools if item["name"] == name)
                    result = handle_request(request, session)["result"]
                    self.assertFalse(result.get("isError"), result)
                    images = [
                        part for part in result["content"] if part["type"] == "image"
                    ]
                    self.assertEqual(len(images), 1)
                    self.assertEqual(images[0]["mimeType"], "image/png")
                    self.assertEqual(
                        set(images[0]["annotations"]["audience"]), {"user", "assistant"}
                    )
                    self.assertEqual(base64.b64decode(images[0]["data"]), b"media")
                    if version < "2025-06-18":
                        self.assertNotIn("structuredContent", result)
                        self.assertNotIn("outputSchema", tool)
                        continue
                    payload = result["structuredContent"]
                    self.assertEqual(schema_errors(payload, tool["outputSchema"]), [])
                    self.assertEqual(payload["skipped"][0]["request_index"], 0)
                    self.assertEqual(payload["cells"][0]["request_index"], 1)
                    self.assertTrue(payload["managed_output"])
            arguments["output_path"] = str(source)
            rejected = handle_request(request, ProtocolSession())
            self.assertEqual(rejected["error"]["code"], -32602)
            self.assertNotIn("result", rejected)
            self.assertEqual(source.read_bytes(), b"private input")
