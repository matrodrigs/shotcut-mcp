from __future__ import annotations

import io
import json
import os
import time
import unittest
from contextlib import redirect_stderr
from unittest.mock import Mock, patch

from shotcut_mcp.errors import ConflictError, RequestCancelled
from shotcut_mcp.protocol import cancellation_requested, schema_errors
from shotcut_mcp.server import ProtocolSession, handle_request, serve
from shotcut_mcp.tools import HANDLERS, TOOLS


def request(method: str, request_id: int = 1, **params: object) -> dict[str, object]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


class ErrorContractTests(unittest.TestCase):
    def test_malformed_messages_leave_the_stdio_session_usable(self) -> None:
        messages = [
            json.dumps(request("initialize", protocolVersion="2025-11-25")),
            "{",
            '{"id":' + "9" * 5000 + "?}",
            r'{"jsonrpc":"2.0","id":"\ud800","method":"ping"}',
            r'{"jsonrpc":"2.0","id":"\ud83d\udc4d","method":"ping"}',
            json.dumps(request("ping", 2)),
        ]
        output = io.BytesIO()
        with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "8192"}):
            serve(io.BytesIO(("\n".join(messages) + "\n").encode()), output)
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(replies), len(messages))
        for reply in replies[1:-2]:
            self.assertIsNone(reply["id"])
            self.assertEqual(reply["error"]["code"], -32700)
            self.assertEqual(reply["error"]["data"]["error_code"], "invalid_json")
        self.assertEqual(
            replies[-2], {"jsonrpc": "2.0", "id": "\U0001f44d", "result": {}}
        )
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 2, "result": {}})

    def test_nonfinite_numbers_never_reach_tools(self) -> None:
        call = request(
            "tools/call",
            2,
            name="analyze_media_quality",
            arguments={"path": "Infinity.mp4", "duration_seconds": "seconds"},
        )
        template = json.dumps(call)
        numbers = ["NaN", "Infinity", "-Infinity"]
        messages = [
            json.dumps(request("initialize", protocolVersion="2025-11-25")),
            '{"jsonrpc":"2.0","method":"notifications/initialized"}',
            '{"jsonrpc":"2.0","method":"notifications/cancelled","params":{"requestId":1e999}}',
            *(template.replace('"seconds"', value) for value in numbers),
            template.replace('"seconds"', "1e999"),
            json.dumps(dict(call, id=3)).replace('"seconds"', "1.25e1"),
        ]
        output = io.BytesIO()
        analyze = Mock(return_value={})
        with patch.dict(HANDLERS, {"analyze_media_quality": analyze}):
            serve(io.BytesIO(("\n".join(messages) + "\n").encode()), output)
        analyze.assert_called_once_with(
            {"path": "Infinity.mp4", "duration_seconds": 12.5}
        )
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(replies), 3 + len(numbers))
        for reply in replies[1 : 1 + len(numbers)]:
            self.assertIsNone(reply["id"])
            self.assertEqual(reply["error"]["code"], -32700)
        by_id = {reply["id"]: reply for reply in replies[-2:]}
        self.assertEqual(by_id[2]["error"]["code"], -32602)
        self.assertIn("result", by_id[3])

    def test_rpc_failures_explain_the_safe_next_action(self) -> None:
        for call, code, action in (
            (request("tools/list"), -32002, "initialize_session"),
            (request("invalid"), -32601, "check_method"),
            (
                request("tools/call", name="inspect_project"),
                -32602,
                "correct_arguments_and_retry",
            ),
            (request("tools/list"), -32603, "increase_message_limit"),
            ({"id": 1}, -32600, "correct_request_and_retry"),
        ):
            with self.subTest(code=code):
                reply = handle_request(
                    call,
                    ProtocolSession(enforce_lifecycle=code == -32002),
                    max_response_bytes=1024,
                )
                error = reply["error"]
                self.assertEqual(error["code"], code)
                data = error["data"]
                self.assertTrue(data["error_code"])
                self.assertTrue(data["recoverable"])
                self.assertEqual(data["recommended_action"], action)
                self.assertIn("recommended_tool", data)
                self.assertIsInstance(data["details"], dict)
                if code == -32603:
                    self.assertEqual(
                        data["details"]["minimum_bytes"], data["minimum_bytes"]
                    )

    def test_large_conflict_preserves_recovery_and_revisions_at_one_kib(self) -> None:
        call = request(
            "tools/call", name="inspect_project", arguments={"path": "test.mlt"}
        )
        schema = next(
            t["outputSchema"] for t in TOOLS if t["name"] == "inspect_project"
        )
        failure = ConflictError(
            "Project changed. " + "á" * 4000,
            expected_revision="a" * 64,
            current_revision="b" * 64,
            details={"diagnostic": "x" * 5000},
        )
        for version in ("2025-03-26", "2025-11-25"):
            with (
                self.subTest(version=version),
                patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "1024"}),
                patch.dict(HANDLERS, {"inspect_project": Mock(side_effect=failure)}),
            ):
                output = io.BytesIO()
                calls = [request("initialize", protocolVersion=version), call]
                serve(
                    io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in calls)),
                    output,
                )
                line = output.getvalue().splitlines()[-1]
                self.assertLessEqual(len(line) + 1, 1024)
                result = json.loads(line)["result"]
                self.assertTrue(result["isError"])
                data = result.get("structuredContent") or json.loads(
                    result["content"][0]["text"]
                )
                self.assertEqual(schema_errors(data, schema), [])
                self.assertEqual(data["error_code"], "project_revision_conflict")
                self.assertEqual(data["recommended_tool"], "inspect_project")
                self.assertEqual(data["current_revision"], "b" * 64)
                self.assertEqual(data["expected_revision"], "a" * 64)

    def test_unexpected_failure_does_not_echo_private_exception_text(self) -> None:
        secret = "private value in exception"
        diagnostics = io.StringIO()
        with (
            redirect_stderr(diagnostics),
            patch.dict(
                HANDLERS, {"shotcut_status": Mock(side_effect=RuntimeError(secret))}
            ),
        ):
            reply = handle_request(request("tools/call", name="shotcut_status"))
        self.assertNotIn(secret, json.dumps(reply) + diagnostics.getvalue())
        result = reply["result"]
        self.assertTrue(result["isError"])
        data = result["structuredContent"]
        self.assertFalse(data["recoverable"])
        self.assertEqual(data["error_code"], "internal_failure")
        self.assertEqual(data["recommended_action"], "report_issue")
        self.assertEqual(data["details"]["exception_type"], "RuntimeError")

    def test_queued_and_running_cancellations_share_recovery_data(self) -> None:
        def wait_for_cancel(_arguments: object) -> None:
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline and not cancellation_requested():
                time.sleep(0.005)
            raise RequestCancelled()

        messages = [
            request("initialize", protocolVersion="2025-11-25"),
            request("tools/call", 2, name="shotcut_status"),
            request("tools/call", 3, name="shotcut_status"),
            *(
                {
                    "jsonrpc": "2.0",
                    "method": "notifications/cancelled",
                    "params": {"requestId": n},
                }
                for n in (3, 2)
            ),
        ]
        output = io.BytesIO()
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_MAX_WORKERS": "1"}),
            patch.dict(HANDLERS, {"shotcut_status": wait_for_cancel}),
        ):
            serve(
                io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in messages)),
                output,
            )
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(replies), 3)
        for reply in replies[1:]:
            self.assertEqual(reply["error"]["code"], -32800)
            self.assertEqual(reply["error"]["data"]["error_code"], "request_cancelled")
