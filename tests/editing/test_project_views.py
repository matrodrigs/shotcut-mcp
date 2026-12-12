from __future__ import annotations

import copy
import io
import json
import os
import re
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.errors import RequestCancelled, ToolError
from shotcut_mcp.infrastructure.storage import managed_preview_path
from shotcut_mcp.media.silence import plan_silence_cuts
from shotcut_mcp.project import (
    ProjectDocument,
    create_project,
    edit_project,
    plan_project_edit,
)
from shotcut_mcp.protocol import request_cancellation, schema_errors
from shotcut_mcp.server import ProtocolSession, handle_request, serve, write_message
from shotcut_mcp.tools import TOOLS
from tests.media.preview_fixture import preview_runtime


class ProjectViewTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.path = self.root / "timeline.mlt"

    def test_snapshot_leaves_file_status_unknown_for_restricted_media(self) -> None:
        self.make_project()
        document = ProjectDocument.load(self.path)
        with tempfile.TemporaryDirectory() as directory:
            media = Path(directory) / "source.mp4"
            media.touch()
            producer = document.root.find("producer")
            resource = producer.find("property[@name='resource']")
            resource.text = str(media)
            with patch.dict(os.environ, {"SHOTCUT_MCP_ALLOWED_ROOTS": str(self.root)}):
                references = document.snapshot()["resources"]
            entry = next(item for item in references if item["resource"] == str(media))
            self.assertIsNone(entry["exists"])
            self.assertIsNone(entry["resolved_path"])

    def make_project(self, count: int = 8) -> str:
        document = ProjectDocument.new(
            self.path,
            width=64,
            height=64,
            fps_num=30,
            fps_den=1,
            title="Original notes",
        )
        document.add_generator(
            {
                "track": "V1",
                "generator": "color",
                "color": "#ff0000",
                "duration_frames": 10,
            }
        )
        playlist = document.tracks()[0].playlist
        entry = playlist.find("entry")
        for _ in range(count - 1):
            playlist.append(copy.deepcopy(entry))
        document.update_main_duration()
        self.path.write_bytes(document.to_bytes())
        return ProjectDocument.load(self.path).revision

    def call(
        self,
        name: str,
        arguments: dict[str, object],
        version: str = "2025-11-25",
        request_id: object = 1,
    ) -> dict:
        return handle_request(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            ProtocolSession(protocol_version=version),
        )

    def test_summary_writes_keep_the_saved_revision_and_item_bindings(self) -> None:
        settings = {"project_path": str(self.path), "detail": "summary"}
        operation = {
            "op": "add_generator",
            "track": "V1",
            "generator": "color",
            "color": "#ff0000",
            "duration_frames": 20,
            "as": "intro",
        }
        with patch(
            "shotcut_mcp.project.validate_project_file",
            return_value={"valid": True, "return_code": 0, "diagnostic": None},
        ):
            created = self.call("create_project", settings)["result"]
            revision = created["structuredContent"]["revision"]
            edit = dict(settings, expected_revision=revision, operations=[operation])
            edited = self.call("edit_project", edit)["result"]
            conflict = self.call("edit_project", edit)["result"]

        for name, result, flag in (
            ("create_project", created, "created"),
            ("edit_project", edited, "edited"),
        ):
            data = result["structuredContent"]
            self.assertTrue(data[flag])
            self.assertTrue(data["validation"]["valid"])
            self.assertEqual(data["detail"], "summary")
            self.assertNotIn("project", data)
            self.assertNotIn("result_truncated", data)
            self.assertIn("operation_results", data)
            schema = next(
                tool["outputSchema"] for tool in TOOLS if tool["name"] == name
            )
            self.assertEqual(schema_errors(data, schema), [])
        saved = edited["structuredContent"]
        self.assertEqual(saved["previous_revision"], revision)
        self.assertTrue(Path(saved["backup_path"]).is_file())
        self.assertTrue(conflict["isError"])
        reopened = ProjectDocument.load(self.path).snapshot()
        self.assertEqual(saved["revision"], reopened["revision"])
        self.assertEqual(
            saved["item_bindings"]["intro"],
            reopened["tracks"][0]["items"][0]["item_ref"],
        )

    def test_creation_stops_between_sources_without_saving_a_partial_project(
        self,
    ) -> None:
        event = threading.Event()
        source = self.root / "preview.mp4"
        source.touch()

        def probe(_source):
            event.set()
            return {"format": {"duration": "1"}, "streams": []}

        with (
            request_cancellation(event),
            patch(
                "shotcut_mcp.editing.project_document.probe_media_raw",
                side_effect=probe,
            ),
            self.assertRaises(RequestCancelled),
        ):
            create_project(
                {
                    "project_path": str(self.path),
                    "clips": [
                        {"path": str(source)},
                        {"path": str(self.root / "unreadable.mp4")},
                    ],
                }
            )
        self.assertFalse(self.path.exists())

    def test_creation_warns_about_temporary_media_in_a_valid_receipt(self) -> None:
        source = managed_preview_path(self.path, "review.mp4")
        source.write_bytes(b"media")
        with (
            patch(
                "shotcut_mcp.editing.project_document.probe_media_raw",
                return_value={"format": {"duration": "1"}, "streams": []},
            ),
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True, "return_code": 0, "diagnostic": None},
            ),
        ):
            response = self.call(
                "create_project",
                {"project_path": str(self.path), "clips": [{"path": str(source)}]},
            )
        result = response["result"]["structuredContent"]
        self.assertTrue(result["operation_results"][0]["warnings"])
        schema = next(t["outputSchema"] for t in TOOLS if t["name"] == "create_project")
        self.assertEqual(schema_errors(result, schema), [])

    def test_srt_import_partial_update_and_ripple_preserve_settings(self) -> None:
        revision = self.make_project(12)
        source = self.root / "captions.srt"
        source.write_text(
            "1\n00:00:00,000 --> 00:00:00,900\nUm\n\n2\n00:00:02,000 --> 00:00:03,500\nDois\n",
            encoding="utf-8-sig",
        )
        sub = {"op": "set_subtitle_track", "name": "French"}
        with patch(
            "shotcut_mcp.project.validate_project_file", return_value={"valid": True}
        ):
            for operations in (
                [
                    dict(
                        sub,
                        srt_path=str(source),
                        language="fra",
                        burn_in=True,
                        style={"size": 37},
                    ),
                    {
                        "op": "add_marker",
                        "start_frame": 90,
                        "end_frame": 105,
                        "text": "Next",
                    },
                ],
                [
                    dict(sub, updates=[{"index": 1, "text": "Voilà\nDeux"}]),
                    {
                        "op": "remove_range",
                        "position_frame": 30,
                        "duration_frames": 30,
                        "ripple_subtitles": True,
                        "ripple_markers": True,
                    },
                ],
            ):
                response = self.call(
                    "edit_project",
                    {
                        "project_path": str(self.path),
                        "expected_revision": revision,
                        "operations": operations,
                    },
                )
                self.assertFalse(response["result"].get("isError"), response)
                revision = ProjectDocument.load(self.path).revision
            snapshot = ProjectDocument.load(self.path).snapshot()
            self.assertIn(
                "00:00:01,000 --> 00:00:02,500\nVoilà\nDeux",
                snapshot["subtitles"][0]["srt"],
            )
            self.assertEqual(snapshot["markers"][0]["start_frame"], 60)
            xml = self.path.read_text(encoding="utf8")
            self.assertIn('name="lang">fra', xml)
            self.assertIn('name="size">37', xml)
            for invalid in (
                {"updates": [{"index": 1, "start_ms": 100}]},
                {"items": [{"start_ms": 0, "end_ms": 1000, "text": "  \nMessage"}]},
                {"updates": [{"index": 1, "text": "Message\n\t"}]},
                {"updates": [{"index": 1, "text": "x"}, {"index": 1, "text": "y"}]},
                {"updates": [{"index": 55, "text": "x"}]},
                {"srt_path": str(source)},
                {"srt_path": str(self.path)},
            ):
                source.write_bytes(b"bad srt")
                response = self.call(
                    "edit_project",
                    {
                        "project_path": str(self.path),
                        "expected_revision": revision,
                        "operations": [dict(sub, **invalid)],
                    },
                )
                self.assertTrue(response["result"]["isError"])
                self.assertEqual(ProjectDocument.load(self.path).revision, revision)

    def test_malformed_srt_never_combines_cues_or_replaces_a_project(self) -> None:
        revision = self.make_project()
        source = self.root / "captions.srt"
        arguments = {
            "project_path": str(self.path),
            "expected_revision": revision,
            "operations": [
                {"op": "set_subtitle_track", "name": "English", "srt_path": str(source)}
            ],
        }
        with patch(
            "shotcut_mcp.project.validate_project_file", return_value={"valid": True}
        ):
            for data in (
                b"1\n00:00:00,000 --> 00:00:01,000\nOne\n2\n00:00:01,000 --> 00:00:02,000\nTwo",
                b"1\n00:00:00,000 --> 00:00:01,000\n\xff",
                b" " * (2 * 1024 * 1024 + 1),
            ):
                source.write_bytes(data)
                response = self.call("edit_project", arguments)
                self.assertTrue(response["result"]["isError"])
                self.assertEqual(ProjectDocument.load(self.path).revision, revision)

    def test_silence_plan_isolates_voice_and_shifts_annotations_once(self) -> None:
        self.make_project(count=12)
        doc = ProjectDocument.load(self.path)
        doc.add_track({"name": "Voice", "kind": "audio"})
        doc.add_generator(
            {
                "track": "Voice",
                "generator": "color",
                "duration_frames": 90,
                "color": "#ffffff",
            }
        )
        self.path.write_bytes(doc.to_bytes())
        original = ProjectDocument.load(self.path)

        def analyze(path, first, last, _args):
            self.assertEqual(last, 89)
            tracks = {
                t.name: t.properties() for t in ProjectDocument.load(path).tracks()
            }
            self.assertEqual(tracks["V1"]["hide"], "2")
            self.assertNotIn(tracks["Voice"]["hide"], ("2", "3"))
            return [(0.5, 1.5)]

        with (
            patch("shotcut_mcp.media.silence.timeline_silences", side_effect=analyze),
            patch("shotcut_mcp.media.silence.preview_edit_operations", return_value={}),
        ):
            result = plan_silence_cuts(
                {
                    "project_path": str(self.path),
                    "expected_revision": original.revision,
                    "analysis_track": "Voice",
                    "margin_seconds": 0,
                    "ripple_subtitles": True,
                }
            )
        self.assertEqual(result["remaining_frames"], 90)
        self.assertEqual(len(result["operations"]), 1)
        self.assertTrue(result["operations"][0]["ripple_subtitles"])
        self.assertEqual(len(result["affected_tracks"]), 2)
        self.assertEqual(ProjectDocument.load(self.path).revision, original.revision)

    def test_compact_plan_shows_timing_without_xml_or_snapshot(self) -> None:
        revision = self.make_project(4)
        with patch(
            "shotcut_mcp.project.validate_project_file",
            return_value={"valid": True, "return_code": 0, "diagnostic": None},
        ):
            response = self.call(
                "plan_project_edit",
                {
                    "project_path": str(self.path),
                    "expected_revision": revision,
                    "detail": "summary",
                    "operations": [
                        {
                            "op": "remove_range",
                            "position_frame": 10,
                            "duration_frames": 10,
                        }
                    ],
                },
            )
        result = response["result"]["structuredContent"]
        self.assertNotIn("project", result)
        self.assertNotIn("unified_diff", result)
        self.assertIn("40 to 30 frames", response["result"]["content"][0]["text"])
        summary = result["changes"]
        self.assertEqual((summary["before_frames"], summary["after_frames"]), (40, 30))
        self.assertEqual(summary["tracks"][0]["removed"], 1)
        self.assertEqual(summary["tracks"][0]["shifted"], 2)
        self.assertEqual(ProjectDocument.load(self.path).revision, revision)
        schema = next(
            item["outputSchema"]
            for item in TOOLS
            if item["name"] == "plan_project_edit"
        )
        self.assertEqual(schema_errors(result, schema), [])

    def test_large_plan_and_validation_survive_transport_limits(self) -> None:
        revision = self.make_project(500)
        for name, arguments in (
            ("validate_project", {"path": str(self.path)}),
            (
                "plan_project_edit",
                {
                    "project_path": str(self.path),
                    "expected_revision": revision,
                    "operations": [{"op": "set_notes", "notes": "New"}],
                    "max_diff_lines": 0,
                },
            ),
        ):
            for version in ("2025-11-25", "2025-03-26"):
                with (
                    self.subTest(name=name, version=version),
                    patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "24000"}),
                    patch(
                        "shotcut_mcp.project.validate_project_file",
                        return_value={
                            "valid": True,
                            "return_code": 0,
                            "diagnostic": None,
                        },
                    ),
                    patch(
                        "shotcut_mcp.project.list_services",
                        return_value={"services": ["color", "qtblend", "mix"]},
                    ),
                ):
                    output = io.BytesIO()
                    requests = [
                        {
                            "jsonrpc": "2.0",
                            "method": "initialize",
                            "id": 1,
                            "params": {"protocolVersion": version},
                        },
                        {
                            "jsonrpc": "2.0",
                            "method": "tools/call",
                            "id": 2,
                            "params": {"name": name, "arguments": arguments},
                        },
                    ]
                    serve(
                        io.BytesIO(
                            b"".join(
                                (json.dumps(req) + "\n").encode() for req in requests
                            )
                        ),
                        output,
                    )
                    result = json.loads(output.getvalue().splitlines()[-1])["result"]
                    payload = result.get("structuredContent") or json.loads(
                        result["content"][0]["text"]
                    )
                    self.assertTrue(payload["result_truncated"])
                    self.assertNotIn("project", payload)
                    self.assertEqual(
                        payload.get("base_revision", payload.get("revision")), revision
                    )
                    self.assertIn(
                        "checks" if name == "validate_project" else "changes", payload
                    )
                    schema = next(
                        item["outputSchema"] for item in TOOLS if item["name"] == name
                    )
                    self.assertEqual(schema_errors(payload, schema), [])

    def test_comparison_frame_must_exist_before_and_after_the_edit(self) -> None:
        revision = self.make_project(count=2)
        target = managed_preview_path(self.path, "plan.png")
        target.write_bytes(b"previous comparison")
        for frame, operation in (
            (20, dict(op="duplicate_item", track="V1", item_index=0)),
            (10, dict(op="remove_range", position_frame=0, duration_frames=10)),
        ):
            with (
                self.subTest(frame=frame),
                preview_runtime(),
                patch(
                    "shotcut_mcp.project.validate_project_file",
                    return_value={"valid": True},
                ),
                self.assertRaisesRegex(
                    ToolError, "comparison frame must exist in both timelines"
                ),
            ):
                plan_project_edit(
                    {
                        "project_path": str(self.path),
                        "expected_revision": revision,
                        "operations": [operation],
                        "review": {"frame": frame},
                    }
                )
            self.assertEqual(target.read_bytes(), b"previous comparison")
            self.assertEqual(ProjectDocument.load(self.path).revision, revision)

    def test_planned_review_preserves_previous_artifact_on_failure(self) -> None:
        revision = self.make_project()
        target = managed_preview_path(self.path, "plan.mp4")
        target.write_bytes(b"previous review")
        arguments = {
            "project_path": str(self.path),
            "expected_revision": revision,
            "operations": [{"op": "set_notes", "notes": "changed"}],
            "review": {"in_frame": 0, "out_frame": 3},
        }

        def racing_review(_args, *, staged_output):
            staged_output.write_bytes(b"new review")
            self.path.write_bytes(self.path.read_bytes() + b" ")
            return {"created": True}

        with (
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": False},
            ),
            self.assertRaises(ToolError) as rejected,
        ):
            plan_project_edit(arguments)
        self.assertEqual(rejected.exception.code, "project_validation_failed")
        self.assertEqual(target.read_bytes(), b"previous review")
        with (
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True},
            ),
            patch("shotcut_mcp.project.render_review_clip", side_effect=racing_review),
            self.assertRaises(ToolError) as conflict,
        ):
            plan_project_edit(arguments)
        self.assertEqual(conflict.exception.code, "project_revision_conflict")
        self.assertEqual(target.read_bytes(), b"previous review")

    def test_silence_plan_distinguishes_fully_silent_range_from_audible_last_frame(
        self,
    ) -> None:
        revision = self.make_project(count=12)
        arguments = {
            "project_path": str(self.path),
            "expected_revision": revision,
            "margin_seconds": 0,
        }
        for end, length in ((4.0, 0), (119 / 30, 119)):
            with (
                self.subTest(end=end),
                patch(
                    "shotcut_mcp.media.silence.timeline_silences",
                    return_value=[(0.0, end)],
                ),
                patch(
                    "shotcut_mcp.media.silence.preview_edit_operations",
                    return_value={"review": {"created": True}},
                ),
            ):
                result = plan_silence_cuts(arguments)
                self.assertEqual(
                    sum(cut["duration_frames"] for cut in result["cuts"]), length
                )
                self.assertEqual(bool(result["review"]), bool(length))

    def test_pages_preserve_item_identity_and_reject_changed_revision(self) -> None:
        revision = self.make_project()
        expected = ProjectDocument.load(self.path).snapshot()["tracks"][0]["items"]
        gathered = []
        offset = 0
        while True:
            result = self.call(
                "inspect_project",
                {
                    "path": str(self.path),
                    "limit": 3,
                    "offset": offset,
                    "expected_revision": revision,
                },
            )["result"]
            self.assertFalse(result["isError"])
            payload = result["structuredContent"]
            schema = next(
                tool["outputSchema"]
                for tool in TOOLS
                if tool["name"] == "inspect_project"
            )
            self.assertEqual(schema_errors(payload, schema), [])
            gathered.extend(
                item for track in payload["tracks"] for item in track["items"]
            )
            offset = payload["pagination"]["next_offset"]
            if offset is None:
                break
        self.assertEqual(gathered, expected)
        self.path.write_bytes(
            self.path.read_bytes().replace(b"Original notes", b"Changed notes")
        )
        result = self.call(
            "inspect_project",
            {"path": str(self.path), "offset": 3, "expected_revision": revision},
        )["result"]
        self.assertTrue(result["isError"])
        self.assertEqual(
            result["structuredContent"]["error_code"], "project_revision_conflict"
        )

    def test_summary_and_frame_filter_keep_original_indexes(self) -> None:
        self.make_project()
        result = self.call(
            "inspect_project",
            {
                "path": str(self.path),
                "detail": "summary",
                "track": "V1",
                "in_frame": 19,
                "out_frame": 30,
            },
        )["result"]["structuredContent"]
        self.assertIsNone(result["notes"])
        self.assertEqual(result["tracks"][0]["properties"], {})
        self.assertEqual(
            [item["item_index"] for item in result["tracks"][0]["items"]], [1, 2, 3]
        )
        self.assertEqual(
            ProjectDocument.load(self.path).snapshot()["notes"], "Original notes"
        )
        invalid = self.call(
            "inspect_project", {"path": str(self.path), "in_frame": 30, "out_frame": 19}
        )
        self.assertTrue(invalid["result"]["isError"])

    def test_large_inspection_fits_default_transport_budget(self) -> None:
        self.make_project(20_000)
        response = self.call("inspect_project", {"path": str(self.path)})
        output = io.BytesIO()
        write_message(response, output)
        wire = json.loads(output.getvalue())
        self.assertNotIn("error", wire)
        payload = wire["result"]["structuredContent"]
        self.assertEqual(sum(len(track["items"]) for track in payload["tracks"]), 100)
        self.assertEqual(payload["pagination"]["totals"]["items"], 20_000)
        self.assertEqual(payload["pagination"]["next_offset"], 100)

    def test_committed_edit_receipt_survives_small_message_budget(self) -> None:
        for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                revision = self.make_project(500)
                requests = [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": version},
                    },
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "edit_project",
                            "arguments": {
                                "project_path": str(self.path),
                                "expected_revision": revision,
                                "operations": [
                                    {"op": "set_notes", "notes": "Committed notes"}
                                ],
                            },
                        },
                    },
                ]
                output = io.BytesIO()
                with (
                    patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "65536"}),
                    patch(
                        "shotcut_mcp.project.validate_project_file",
                        return_value={
                            "valid": True,
                            "return_code": 0,
                            "diagnostic": "",
                        },
                    ),
                ):
                    serve(
                        io.BytesIO(
                            b"".join(
                                (json.dumps(request) + "\n").encode()
                                for request in requests
                            )
                        ),
                        output,
                    )
                responses = [
                    json.loads(line) for line in output.getvalue().splitlines()
                ]
                reply = next(response for response in responses if response["id"] == 2)
                self.assertNotIn("error", reply)
                result = reply["result"]
                self.assertFalse(result["isError"])
                payload = result.get("structuredContent") or json.loads(
                    result["content"][0]["text"]
                )
                self.assertTrue(payload["edited"])
                self.assertTrue(payload["result_truncated"])
                saved = ProjectDocument.load(self.path)
                self.assertEqual(payload["revision"], saved.revision)
                self.assertEqual(saved.snapshot()["notes"], "Committed notes")
                schema = next(
                    tool["outputSchema"]
                    for tool in TOOLS
                    if tool["name"] == "edit_project"
                )
                self.assertEqual(schema_errors(payload, schema), [])
                self.assertTrue(
                    all(
                        len(line) + 1 <= 65536
                        for line in output.getvalue().splitlines()
                    )
                )

    def test_long_request_id_cannot_hide_committed_success(self) -> None:
        for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            for id_length in (1, 650, 800):
                with self.subTest(version=version, id_length=id_length):
                    revision = self.make_project()
                    with (
                        patch.dict(
                            os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}
                        ),
                        patch(
                            "shotcut_mcp.project.validate_project_file",
                            return_value={
                                "valid": True,
                                "return_code": 0,
                                "diagnostic": "",
                            },
                        ),
                    ):
                        response = self.call(
                            "edit_project",
                            {
                                "project_path": str(self.path),
                                "expected_revision": revision,
                                "operations": [{"op": "set_notes", "notes": "Saved"}],
                            },
                            version,
                            "x" * id_length,
                        )
                        output = io.BytesIO()
                        write_message(response, output)
                    reply = json.loads(output.getvalue())
                    changed = ProjectDocument.load(self.path).revision != revision
                    if changed:
                        self.assertNotIn("error", reply)
                        self.assertFalse(reply["result"]["isError"])
                    else:
                        self.assertIn("error", reply)
                    self.assertLessEqual(len(output.getvalue()), 1024)

    def test_creation_and_restore_keep_receipts_when_validation_details_are_large(
        self,
    ) -> None:
        for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            with (
                self.subTest(version=version),
                patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "4096"}),
                patch(
                    "shotcut_mcp.project.validate_project_file",
                    return_value={
                        "valid": True,
                        "return_code": 0,
                        "diagnostic": "validation detail " * 1000,
                    },
                ),
            ):
                path = self.root / f"receipt-{version}.mlt"
                created = self.call(
                    "create_project",
                    {"project_path": str(path), "notes": "Original"},
                    version,
                )
                saved = ProjectDocument.load(path)
                edited = edit_project(
                    {
                        "project_path": str(path),
                        "expected_revision": saved.revision,
                        "operations": [{"op": "set_notes", "notes": "Changed"}],
                    }
                )
                restored = self.call(
                    "restore_project_backup",
                    {
                        "project_path": str(path),
                        "backup_path": edited["backup_path"],
                        "expected_revision": edited["revision"],
                    },
                    version,
                )
                self.assertEqual(
                    ProjectDocument.load(path).snapshot()["notes"], "Original"
                )
                for name, flag, response in (
                    ("create_project", "created", created),
                    ("restore_project_backup", "restored", restored),
                ):
                    output = io.BytesIO()
                    write_message(response, output)
                    wire = json.loads(output.getvalue())
                    self.assertNotIn("error", wire)
                    result = wire["result"]
                    self.assertFalse(result["isError"])
                    payload = result.get("structuredContent") or json.loads(
                        result["content"][0]["text"]
                    )
                    self.assertTrue(payload[flag])
                    self.assertTrue(payload["result_truncated"])
                    self.assertEqual(payload["revision"], saved.revision)
                    schema = next(
                        tool["outputSchema"] for tool in TOOLS if tool["name"] == name
                    )
                    self.assertEqual(schema_errors(payload, schema), [])
                    self.assertLessEqual(len(output.getvalue()), 4096)

    def test_legacy_batch_preserves_each_committed_edit_receipt(self) -> None:
        batch = []
        projects = {}
        for request_id in (2, 3):
            self.path = self.root / f"batch-{request_id}.mlt"
            revision = self.make_project(75)
            projects[request_id] = self.path
            batch.append(
                {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {
                        "name": "edit_project",
                        "arguments": {
                            "project_path": str(self.path),
                            "expected_revision": revision,
                            "operations": [{"op": "set_notes", "notes": "Batch saved"}],
                        },
                    },
                }
            )
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            batch,
        ]
        output = io.BytesIO()
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "65536"}),
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True, "return_code": 0, "diagnostic": ""},
            ),
        ):
            serve(
                io.BytesIO(
                    b"".join(
                        (json.dumps(message) + "\n").encode() for message in messages
                    )
                ),
                output,
            )

        replies = json.loads(output.getvalue().splitlines()[-1])
        self.assertIsInstance(replies, list)
        self.assertEqual({reply["id"] for reply in replies}, set(projects))
        for reply in replies:
            self.assertNotIn("error", reply)
            self.assertFalse(reply["result"]["isError"])
            payload = json.loads(reply["result"]["content"][0]["text"])
            self.assertTrue(payload["edited"])
            saved = ProjectDocument.load(projects[reply["id"]])
            self.assertEqual(saved.snapshot()["notes"], "Batch saved")
            self.assertEqual(payload["revision"], saved.revision)
        self.assertTrue(
            all(len(line) + 1 <= 65536 for line in output.getvalue().splitlines())
        )

    def test_legacy_batch_rejects_mutations_when_minimum_receipts_cannot_fit(
        self,
    ) -> None:
        paths = [self.root / f"new-{index}.mlt" for index in range(4)]
        batch = [
            {
                "jsonrpc": "2.0",
                "id": index + 2,
                "method": "tools/call",
                "params": {
                    "name": "create_project",
                    "arguments": {"project_path": str(path)},
                },
            }
            for index, path in enumerate(paths)
        ]
        self.assertLessEqual(len((json.dumps(batch) + "\n").encode()), 1024)
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            batch,
        ]
        output = io.BytesIO()
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}),
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True, "return_code": 0, "diagnostic": ""},
            ),
        ):
            serve(
                io.BytesIO(
                    b"".join(
                        (json.dumps(message) + "\n").encode() for message in messages
                    )
                ),
                output,
            )

        self.assertFalse(any(path.exists() for path in paths))
        result = json.loads(output.getvalue().splitlines()[-1])
        replies = result if isinstance(result, list) else [result]
        self.assertTrue(all("error" in reply for reply in replies))
        self.assertTrue(
            all(len(line) + 1 <= 1024 for line in output.getvalue().splitlines())
        )

    def test_legacy_notification_batch_does_not_reserve_response_budget(self) -> None:
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            [
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
                for _ in range(16)
            ],
        ]
        self.assertLessEqual(len((json.dumps(messages[-1]) + "\n").encode()), 1024)
        output = io.BytesIO()
        with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}):
            serve(
                io.BytesIO(
                    b"".join(
                        (json.dumps(message) + "\n").encode() for message in messages
                    )
                ),
                output,
            )
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual([reply["id"] for reply in replies], [1])

    def test_legacy_notifications_do_not_reduce_a_mutation_receipt_budget(self) -> None:
        batch = [
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {
                    "name": "create_project",
                    "arguments": {"project_path": str(self.path)},
                },
            },
            *[
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
                for _ in range(8)
            ],
        ]
        self.assertLessEqual(len((json.dumps(batch) + "\n").encode()), 1024)
        messages = [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            batch,
        ]
        output = io.BytesIO()
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}),
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True, "return_code": 0, "diagnostic": ""},
            ),
        ):
            serve(
                io.BytesIO(
                    b"".join(
                        (json.dumps(message) + "\n").encode() for message in messages
                    )
                ),
                output,
            )

        replies = json.loads(output.getvalue().splitlines()[-1])
        self.assertIsInstance(replies, list)
        self.assertEqual(len(replies), 1)
        self.assertEqual(replies[0]["id"], 2)
        self.assertNotIn("error", replies[0])
        payload = json.loads(replies[0]["result"]["content"][0]["text"])
        self.assertTrue(payload["created"])
        self.assertEqual(payload["revision"], ProjectDocument.load(self.path).revision)
        self.assertTrue(
            all(len(line) + 1 <= 1024 for line in output.getvalue().splitlines())
        )

    def test_every_named_edit_primitive_can_be_queried(self) -> None:
        payload = self.call("shotcut_capabilities", {})["result"]["structuredContent"]
        guidance = payload["feature_guidance"]["edit_primitives"]
        names = re.findall(r"\b[a-z]+(?:_[a-z]+)+\b", guidance)
        self.assertTrue(names)
        for name in names:
            with self.subTest(operation=name):
                reply = self.call("shotcut_capabilities", {"operation": name})
                self.assertNotIn("error", reply)
                self.assertFalse(reply["result"]["isError"])
                self.assertEqual(
                    reply["result"]["structuredContent"]["operations"][name]["example"][
                        "op"
                    ],
                    name,
                )


if __name__ == "__main__":
    unittest.main()
