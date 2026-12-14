from __future__ import annotations

import html
import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.shotcut_mcp_server import main
from shotcut_mcp import __version__
from shotcut_mcp.errors import ToolError
from shotcut_mcp.server import LATEST_PROTOCOL_VERSION, SERVER_NAME
from shotcut_mcp.tools import TOOLS


class InstallationGuideTests(unittest.TestCase):
    root = Path(__file__).resolve().parents[1]
    guide = (root / "docs/installation.md").read_text(encoding="utf-8")
    site = (root / "docs/index.html").read_text(encoding="utf-8")

    def test_codex_plugin_install_includes_both_manifests_and_the_server(self) -> None:
        commands = (
            "codex plugin marketplace add matrodrigs/shotcut-mcp "
            "--sparse .claude-plugin --sparse .codex-plugin "
            "--sparse scripts --sparse shotcut_mcp\n"
            "codex plugin add shotcut-mcp@matrodrigs"
        )
        self.assertIn(f'<code id="codex-plugin-command">{commands}</code>', self.site)
        self.assertIn(f"```bash\n{commands}\n```", self.guide)

    def test_first_edit_is_available_without_the_sample_project(self) -> None:
        plugin = json.loads((self.root / ".codex-plugin/plugin.json").read_bytes())
        prompts = plugin["interface"]["defaultPrompt"]
        (prompt,) = [text for text in prompts if "Hello, Shotcut" in text]
        self.assertNotIn("teaser.mlt", prompt)
        self.assertIn(f"<blockquote>{prompt}</blockquote>", self.site)
        self.assertIn(prompt, (self.root / "README.md").read_text(encoding="utf-8"))

    def test_manual_checks_show_the_paths_needed_to_register_other_clients(
        self,
    ) -> None:
        section = self.guide.partition("### Check a source checkout\n")[2]
        blocks = re.findall(r"```(?:powershell|bash)\n(.*?)\n```", section, re.S)
        for block in blocks[:2]:
            self.assertLess(block.index("--check-client"), block.index("Command = "))
            self.assertIn("Argument = ", block)
        self.assertGreaterEqual(len(blocks), 2)
        for source in (
            self.guide,
            self.site,
            (self.root / "README.md").read_text(encoding="utf-8"),
        ):
            self.assertIn("#check-a-source-checkout", source)

    def test_fresh_installs_skip_demo_media_and_history(self) -> None:
        checkout = self.guide.partition("## Source checkout\n")[2].partition("\n## ")[0]
        blocks = re.findall(
            r'<code id="\w+-install-command">(.*?)</code>', self.site, re.S
        )
        self.assertEqual(len(blocks), 2)
        for block in [checkout, *blocks]:
            self.assertEqual(
                re.findall(r"^[ \t]*(git .+)$", block, re.M),
                [
                    "git clone --depth 1 --filter=blob:none --sparse "
                    "https://github.com/matrodrigs/shotcut-mcp.git",
                    "git -C shotcut-mcp sparse-checkout set scripts shotcut_mcp",
                ],
            )

    def test_copyable_registration_commands_verify_the_exact_client_launch(
        self,
    ) -> None:
        blocks = [
            block
            for block in re.findall(
                r"```(?:powershell|bash)\n(.*?)\n```", self.guide, re.S
            )
            if " mcp add " in block
        ]
        self.assertEqual(len(blocks), 4)
        for platform in ("windows", "unix"):
            match = re.search(
                rf'<code id="{platform}-install-command">(.*?)</code>', self.site, re.S
            )
            self.assertIsNotNone(match)
            blocks.append(html.unescape(match.group(1)))
        for block in blocks:
            with self.subTest(block=block):
                launch = next(
                    line.split(" shotcut -- ")[1]
                    for line in block.splitlines()
                    if " mcp add " in line
                )
                self.assertIn("sys.executable", block)
                self.assertNotIn("/absolute/path", block)
                self.assertNotIn("path\\to", block)
                self.assertLess(
                    block.index(" --human --check\n"),
                    block.index(f" --human --check-client -- {launch}\n"),
                )
                self.assertLess(
                    block.index(" --check-client "), block.index(" mcp add ")
                )


class InstallationCheckTests(unittest.TestCase):
    def test_human_requires_a_check_and_keeps_mcp_stdout_clean(self) -> None:
        output = io.StringIO()
        with (
            patch("scripts.shotcut_mcp_server.serve_main") as server,
            redirect_stdout(output),
            redirect_stderr(io.StringIO()),
            self.assertRaises(SystemExit) as error,
        ):
            main(["--human"])
        self.assertEqual(error.exception.code, 2)
        self.assertEqual(output.getvalue(), "")
        server.assert_not_called()

    def human_check(self, *args: str, expected_code: int = 0) -> str:
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--human", *args])
        self.assertEqual(code, expected_code, output.getvalue())
        return output.getvalue()

    def test_human_runtime_check_preserves_nonblocking_warning(self) -> None:
        doctor = {
            "runtime_ready": True,
            "status": "untested",
            "checks": {
                "shotcut": {"detected": "Shotcut 27.1.0"},
                "mlt": {"detected": "melt.exe 7.41.0"},
            },
            "issues": [{"code": "untested_runtime", "severity": "warning"}],
        }
        with (
            patch("scripts.shotcut_mcp_server.status", return_value={}),
            patch(
                "scripts.shotcut_mcp_server.compatibility_doctor", return_value=doctor
            ),
        ):
            summary = self.human_check("--check")
        self.assertIn(f"Shotcut MCP {__version__}", summary)
        self.assertIn(f"Python {sys.version.split()[0]}", summary)
        self.assertIn("Shotcut 27.1.0", summary)
        self.assertIn("MLT 7.41.0", summary)
        self.assertIn("untested", summary.lower())
        self.assertNotIn("connected", summary.lower())

    def test_human_runtime_failure_gives_recovery_without_raw_errors(self) -> None:
        doctor = {
            "runtime_ready": False,
            "status": "failed",
            "issues": [{"code": "mlt_unavailable", "message": "private details"}],
        }
        with (
            patch("scripts.shotcut_mcp_server.status", return_value={}),
            patch(
                "scripts.shotcut_mcp_server.compatibility_doctor", return_value=doctor
            ),
        ):
            summary = self.human_check("--check", expected_code=1)
        self.assertIn("SHOTCUT_MELT_PATH", summary)
        self.assertNotIn("private details", summary)
        with patch(
            "scripts.shotcut_mcp_server.status", side_effect=ToolError("private path")
        ):
            summary = self.human_check("--check", expected_code=1)
        self.assertIn("without --human", summary)
        self.assertNotIn("private path", summary)

    def test_human_client_check_reports_connected_version_and_tool_count(self) -> None:
        server = Path(__file__).resolve().parents[1] / "scripts/shotcut_mcp_server.py"
        summary = self.human_check(
            "--check-client", "--", sys.executable, "-B", str(server)
        )
        self.assertIn(f"Shotcut MCP {__version__}", summary)
        self.assertIn(f"{len(TOOLS)} tools", summary)
        self.assertNotIn(str(server), summary)
        self.assertNotIn("ready to edit", summary.lower())

    def test_human_client_failure_keeps_child_output_private(self) -> None:
        summary = self.human_check(
            "--check-client",
            "--",
            sys.executable,
            "-c",
            "import sys; sys.stderr.write('private details'); sys.exit(17)",
            expected_code=1,
        )
        self.assertIn("initialize", summary)
        self.assertIn("without --human", summary)
        self.assertNotIn("private details", summary)

    def check_client(self, *command: str) -> dict[str, object]:
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["--check-client", "--", *command])
        result = json.loads(output.getvalue())
        self.assertEqual(code, 0 if result["connected"] else 1)
        return result

    def test_client_check_resolves_a_bare_interpreter_only_on_path(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, {"PATH": folder}),
        ):
            report = self.check_client(
                Path(sys.executable).name,
                "-B",
                str(
                    Path(__file__).resolve().parents[1]
                    / "scripts/shotcut_mcp_server.py"
                ),
            )
        self.assertFalse(report["connected"])
        self.assertEqual(report["stage"], "launch")
        self.assertIn("PATH", report["error"])
        self.assertIsNone(report["exit_code"])

    def test_client_check_reports_exit_code_and_bounded_diagnostics(self) -> None:
        report = self.check_client(
            sys.executable,
            "-B",
            "-c",
            "import sys; sys.stderr.write('x'*100000+'failed here'); sys.exit(17)",
        )
        self.assertFalse(report["connected"])
        self.assertEqual(report["exit_code"], 17)
        self.assertEqual(Path(report["executable"]), Path(sys.executable))
        self.assertTrue(report["stderr"].endswith("failed here"))
        self.assertLessEqual(len(report["stderr"]), 4096)
        self.assertEqual(Path(report["cwd"]), Path.cwd().resolve())

    def test_client_check_filters_credentials_and_control_characters(self) -> None:
        report = self.check_client(
            sys.executable,
            "-B",
            "-c",
            "import sys; sys.stderr.write('token=example123 \\x1b[31merror\\x1b[0m\\nAuthorization: Bearer secret-value'); sys.exit(1)",
        )
        self.assertIn("error", report["stderr"])
        for value in ("example123", "secret-value", "\x1b"):
            self.assertNotIn(value, report["stderr"])

    def test_client_check_counts_the_full_paginated_catalog(self) -> None:
        with patch.dict(os.environ, {"SHOTCUT_MCP_MAX_MESSAGE_BYTES": "24000"}):
            report = self.check_client(
                sys.executable,
                "-B",
                str(
                    Path(__file__).resolve().parents[1]
                    / "scripts/shotcut_mcp_server.py"
                ),
            )
        self.assertTrue(report["connected"], report)
        self.assertEqual(report["server_version"], __version__)
        self.assertEqual(report["tool_count"], len(TOOLS))
        self.assertEqual(report["exit_code"], 0)

    def test_client_check_rejects_failure_after_a_valid_catalog(self) -> None:
        report = self.check_client(
            sys.executable,
            "-B",
            "-c",
            "import sys; from shotcut_mcp.server import main; main(); "
            "print('shutdown failed', file=sys.stderr); sys.exit(17)",
        )
        self.assertFalse(report["connected"])
        self.assertEqual(report["stage"], "shutdown")
        self.assertEqual(report["exit_code"], 17)
        self.assertIn("shutdown failed", report["stderr"])

    def test_client_check_rejects_a_repeating_catalog_cursor(self) -> None:
        program = f"""
import sys, json
for line in sys.stdin:
    message=json.loads(line)
    if 'id' not in message: continue
    if message['method']=='initialize':
        result={{'protocolVersion':{LATEST_PROTOCOL_VERSION!r},'serverInfo':{{'name':{SERVER_NAME!r}}}}}
    else:
        result={{'tools':[{{'name':'inspect_project'}}],'nextCursor':'same'}}
    print(json.dumps({{'id':message['id'],'jsonrpc':'2.0','result':result}}),flush=True)
"""
        report = self.check_client(sys.executable, "-B", "-c", program)
        self.assertFalse(report["connected"])
        self.assertEqual(report["stage"], "tools/list")
        self.assertIn("cursor", report["error"].lower())

    def test_check_reports_interpreter_and_ready_runtime_without_starting_stdio(
        self,
    ) -> None:
        runtime = {"melt": {"path": "/tools/melt"}}
        doctor = {"runtime_ready": True, "status": "untested", "issues": []}
        output = io.StringIO()
        with (
            patch("scripts.shotcut_mcp_server.status", return_value=runtime),
            patch(
                "scripts.shotcut_mcp_server.compatibility_doctor", return_value=doctor
            ),
            patch("scripts.shotcut_mcp_server.serve_main") as server,
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--check"]), 0)

        report = json.loads(output.getvalue())
        self.assertEqual(report["python"]["executable"], sys.executable)
        self.assertEqual(report["python"]["version"], sys.version.split()[0])
        self.assertEqual(report["runtime"], runtime)
        self.assertEqual(report["doctor"], doctor)
        self.assertTrue(report["runtime_ready"])
        server.assert_not_called()

    def test_check_returns_failure_for_runtime_errors(self) -> None:
        doctor = {
            "runtime_ready": False,
            "status": "failed",
            "issues": [{"code": "mlt_unavailable"}],
        }
        output = io.StringIO()
        with (
            patch("scripts.shotcut_mcp_server.status", return_value={}),
            patch(
                "scripts.shotcut_mcp_server.compatibility_doctor", return_value=doctor
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--check"]), 1)

        report = json.loads(output.getvalue())
        self.assertFalse(report["runtime_ready"])
        self.assertEqual(report["doctor"]["issues"], doctor["issues"])

    def test_client_check_uses_the_configured_working_directory(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(__file__).resolve().parents[1]
            for cwd, expected in ((root, True), (Path(folder), False)):
                output = io.StringIO()
                with self.subTest(cwd=cwd), redirect_stdout(output):
                    status = main(
                        [
                            "--check-client",
                            "--cwd",
                            str(cwd),
                            "--",
                            sys.executable,
                            "-B",
                            "scripts/shotcut_mcp_server.py",
                        ]
                    )
                    result = json.loads(output.getvalue())
                    self.assertEqual(result["connected"], expected)
                    self.assertEqual(status, 0 if expected else 1)
                    if not expected:
                        self.assertEqual(result["stage"], "initialize")

    def test_default_entrypoint_preserves_stdio_server(self) -> None:
        with patch("scripts.shotcut_mcp_server.serve_main", return_value=0) as server:
            self.assertEqual(main([]), 0)
        server.assert_called_once_with()

    def test_check_preserves_interpreter_details_when_discovery_fails(self) -> None:
        output = io.StringIO()
        with (
            patch(
                "scripts.shotcut_mcp_server.status",
                side_effect=ToolError("Invalid root"),
            ),
            redirect_stdout(output),
        ):
            self.assertEqual(main(["--check"]), 1)

        report = json.loads(output.getvalue())
        self.assertEqual(report["python"]["executable"], sys.executable)
        self.assertEqual(report["error"], "Invalid root")
        self.assertFalse(report["runtime_ready"])


if __name__ == "__main__":
    unittest.main()
