from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.contracts.result_schemas import OUTPUT_SCHEMAS
from shotcut_mcp.project import plan_project_edit
from shotcut_mcp.protocol import schema_errors
from shotcut_mcp.server import ProtocolSession, handle_request, serve
from shotcut_mcp.tools import HANDLERS, TOOLS
from tests.media.preview_fixture import preview_runtime, write_preview_project


def request(method, **params):
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


class CatalogBudgetTests(unittest.TestCase):
    def test_smaller_plan_reuses_the_original_review_or_omits_it_entirely(self):
        limits = {
            "SHOTCUT_MCP_MAX_INLINE_IMAGE_BYTES": "1048576",
            "SHOTCUT_MCP_MAX_MESSAGE_BYTES": "4194304",
        }
        schema = next(
            tool["outputSchema"]
            for tool in TOOLS
            if tool["name"] == "plan_project_edit"
        )
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, limits):
            project = Path(directory).resolve() / "edit.mlt"
            arguments = {
                "project_path": str(project),
                "expected_revision": write_preview_project(project),
                "operations": [{"op": "set_notes", "notes": "n" * 5000}],
                "review": {"frame": 0},
            }
            call = request("tools/call", name="plan_project_edit", arguments=arguments)
            with (
                preview_runtime(),
                patch(
                    "shotcut_mcp.project.validate_project_file",
                    return_value={"valid": True, "return_code": 0, "diagnostic": None},
                ),
            ):
                plan = plan_project_edit(arguments)
            preview = Path(plan["review"]["path"])
            original = preview.read_bytes()
            for budget in (4096, 768):
                with (
                    self.subTest(budget=budget),
                    patch.dict(HANDLERS, {"plan_project_edit": lambda _: plan}),
                    patch.object(
                        Path,
                        "open",
                        side_effect=[io.BytesIO(original), io.BytesIO(b"later")],
                    ),
                ):
                    response = handle_request(call, max_response_bytes=budget)
                    self.assertLessEqual(len(json.dumps(response).encode()) + 1, budget)
                    result = response["result"]
                    summary = result["structuredContent"]
                    self.assertEqual(schema_errors(summary, schema), [])
                    self.assertTrue(summary["result_truncated"])
                    self.assertNotIn("project", summary)
                    attachments = result["content"][1:]
                    if budget == 4096:
                        self.assertEqual(summary["review"], plan["review"])
                        self.assertEqual(
                            base64.b64decode(attachments[0]["data"]), original
                        )
                        self.assertEqual(attachments[1]["uri"], preview.as_uri())
                    else:
                        self.assertNotIn("review", summary)
                        self.assertEqual(attachments, [])

    def test_complete_catalog_fits_paginated_stdio(self):
        for version in ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                session = ProtocolSession(protocol_version=version)
                expected = handle_request(request("tools/list"), session)["result"][
                    "tools"
                ]
                init = request("initialize", protocolVersion=version)
                received = []
                params = {}
                with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "24000"}):
                    while len(received) < len(expected):
                        stream = io.BytesIO()
                        calls = [init, request("tools/list", **params)]
                        serve(
                            io.BytesIO(
                                b"".join(
                                    json.dumps(item).encode() + b"\n" for item in calls
                                )
                            ),
                            stream,
                        )
                        lines = stream.getvalue().splitlines()
                        self.assertEqual(len(lines), 2)
                        self.assertTrue(all(len(line) + 1 <= 24000 for line in lines))
                        page = json.loads(lines[1])
                        self.assertIn("result", page)
                        self.assertTrue(page["result"]["tools"])
                        received.extend(page["result"]["tools"])
                        if "nextCursor" not in page["result"]:
                            break
                        params = {"cursor": page["result"]["nextCursor"]}
                self.assertEqual(received, expected)
                names = [tool["name"] for tool in received]
                self.assertCountEqual(names, HANDLERS.keys())
                self.assertCountEqual(names, OUTPUT_SCHEMAS.keys())

    def test_small_budget_negotiates_concise_instructions_and_reports_catalog_limit(
        self,
    ):
        session = ProtocolSession(enforce_lifecycle=True)
        with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}):
            result = handle_request(
                request("initialize", protocolVersion="2025-11-25"), session
            )
            self.assertLessEqual(len(json.dumps(result).encode()) + 1, 1024)
            self.assertIn("expected_revision", result["result"]["instructions"])
            failure = handle_request(request("tools/list"), session)
            self.assertGreater(failure["error"]["data"]["minimum_bytes"], 1024)
            self.assertIn("SHOTCUT_MCP_MAX_MESSAGE_BYTES", failure["error"]["message"])

    def test_many_validation_errors_keep_recovery_data_at_one_kib(self):
        with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}):
            output = io.BytesIO()
            calls = [
                request("initialize", protocolVersion="2025-11-25"),
                request(
                    "tools/call",
                    name="inspect_project",
                    arguments={str(n): 1 for n in range(40)},
                ),
            ]
            serve(
                io.BytesIO(
                    b"".join(json.dumps(call).encode() + b"\n" for call in calls)
                ),
                output,
            )
            lines = output.getvalue().splitlines()
            self.assertLessEqual(len(lines[-1]) + 1, 1024)
            error = json.loads(lines[-1])["error"]
            self.assertEqual(error["code"], -32602)
            data = error["data"]
            self.assertEqual(data["details"]["validation_error_count"], 41)
            self.assertTrue(data["validationErrors"])
            self.assertEqual(
                data["validationErrors"], data["details"]["validation_errors"]
            )

    def test_creation_budget_rejects_combined_initial_work_before_execution(self):
        arguments = {
            "project_path": "too-many.mlt",
            "tracks": [{"kind": "audio"}] * 250,
            "clips": [{"path": "clip.mov"}] * 251,
        }
        error = handle_request(
            request("tools/call", name="create_project", arguments=arguments)
        )["error"]
        self.assertEqual(error["code"], -32602)
        self.assertIn("500", error["data"]["validationErrors"][0])

    def test_invalid_cursor_and_arguments_are_actionable(self):
        for message in (
            request("tools/list", cursor="bogus"),
            request("tools/call", name="inspect_project", arguments=[]),
        ):
            error = handle_request(message)["error"]
            self.assertEqual(error["code"], -32602)
            self.assertTrue(error["data"]["recoverable"])
        error = handle_request(
            request(
                "tools/call",
                name="inspect_project",
                arguments={str(n): False for n in range(200)},
            )
        )["error"]["data"]
        self.assertLessEqual(len(error["validationErrors"]), 32)
        self.assertEqual(error["details"]["validation_error_count"], 201)
