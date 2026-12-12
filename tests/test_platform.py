from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from unittest.mock import patch

from shotcut_mcp import (
    MLT_VERSION,
    MLT_VERSION_FAMILY,
    SHOTCUT_VERSION,
    TESTED_RUNTIME_STACKS,
    platform,
)
from shotcut_mcp.errors import RequestCancelled, ToolError
from shotcut_mcp.infrastructure import processes
from shotcut_mcp.protocol import cancellation_requested, request_cancellation


class RuntimeStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.paths = [
            Path(directory.name) / name
            for name in ("shotcut", "melt", "ffprobe", "ffmpeg")
        ]
        for path in self.paths:
            path.touch()
        discover = patch.object(
            platform,
            "discover_executables",
            return_value=platform.Executables(*self.paths),
        )
        discover.start()
        self.addCleanup(discover.stop)

    def test_simultaneous_status_requests_share_parallel_probes(self) -> None:
        probes = threading.Barrier(5, timeout=3)

        def capture(command, *, timeout):
            probes.wait()
            return subprocess.CompletedProcess(command, 0, Path(command[0]).name, "")

        with (
            patch.object(platform, "run_capture", side_effect=capture) as run,
            ThreadPoolExecutor(max_workers=3) as clients,
        ):
            requests = [clients.submit(platform.status) for _ in range(3)]
            results = [request.result() for request in requests]
            self.assertEqual(platform.status(), results[0])
            self.assertEqual(run.call_count, 5)
            for result in results:
                self.assertTrue(result["ready"])
                for path in self.paths:
                    self.assertEqual(result[path.name]["version"], path.name)

    def test_status_retries_only_failed_or_replaced_executables(self) -> None:
        def capture(command, *, timeout):
            if Path(command[0]).name == "ffprobe":
                raise ToolError("probe failed")
            if command[1] == "-query":
                return subprocess.CompletedProcess(command, 1, "", "broken repository")
            return subprocess.CompletedProcess(command, 0, "version", "")

        with patch.object(platform, "run_capture", side_effect=capture):
            result = platform.status()
        self.assertFalse(result["ready"])
        self.assertEqual(result["ffprobe"]["version_error"], "probe failed")
        self.assertIn("broken repository", result["melt"]["repository_error"])
        self.paths[0].write_bytes(b"new runtime")
        with patch.object(
            platform,
            "run_capture",
            return_value=subprocess.CompletedProcess([], 0, "updated", ""),
        ) as run:
            recovered = platform.status()
        self.assertTrue(recovered["ready"])
        self.assertEqual(recovered["shotcut"]["version"], "updated")
        self.assertEqual(recovered["ffmpeg"]["version"], "version")
        self.assertEqual(run.call_count, 3)

    def test_overlapping_checks_share_a_failed_probe_but_the_next_one_retries(
        self,
    ) -> None:
        started = threading.Event()
        waiting = threading.Event()
        caller = threading.current_thread()

        def capture(command, *, timeout):
            if Path(command[0]).name == "ffprobe" and not started.is_set():
                started.set()
                self.assertTrue(waiting.wait(3))
                raise ToolError("probe failed")
            return subprocess.CompletedProcess(command, 0, "version", "")

        def cancelled():
            if threading.current_thread() is caller:
                waiting.set()
            return False

        with (
            patch.object(platform, "run_capture", side_effect=capture) as run,
            patch.object(platform, "cancellation_requested", side_effect=cancelled),
            ThreadPoolExecutor(max_workers=1) as client,
        ):
            first = client.submit(platform.status)
            self.assertTrue(started.wait(3))
            second = platform.status()
            self.assertEqual(first.result(), second)
            self.assertFalse(second["ready"])
            self.assertIsNot(first.result()["ffprobe"], second["ffprobe"])
            self.assertEqual(run.call_count, 5)
            self.assertTrue(platform.status()["ready"])
            self.assertEqual(run.call_count, 6)

    def test_version_probes_observe_the_request_cancellation_event(self) -> None:
        cancellation = threading.Event()

        def capture(command, *, timeout):
            if command[1] == "-query":
                cancellation.set()
            else:
                self.assertTrue(cancellation.wait(3))
                if cancellation_requested():
                    raise RequestCancelled("cancelled probe")
            return subprocess.CompletedProcess(command, 0, "version", "")

        with (
            patch.object(platform, "run_capture", side_effect=capture),
            request_cancellation(cancellation),
            self.assertRaisesRegex(RequestCancelled, "cancelled probe"),
        ):
            platform.status()
        with patch.object(
            platform,
            "run_capture",
            return_value=subprocess.CompletedProcess([], 0, "ok", ""),
        ) as run:
            self.assertTrue(platform.status()["ready"])
        self.assertEqual(run.call_count, 4)

    def test_cancelling_a_waiter_does_not_interrupt_the_active_status(self) -> None:
        started = threading.Event()
        release = threading.Event()
        cancellation = threading.Event()

        def capture(command, *, timeout):
            started.set()
            self.assertTrue(release.wait(5))
            return subprocess.CompletedProcess(command, 0, "version", "")

        with (
            patch.object(platform, "run_capture", side_effect=capture) as run,
            ThreadPoolExecutor(max_workers=1) as client,
        ):
            active = client.submit(platform.status)
            try:
                self.assertTrue(started.wait(3))
                cancellation.set()
                with (
                    request_cancellation(cancellation),
                    self.assertRaises(RequestCancelled),
                ):
                    platform.status()
            finally:
                release.set()
            self.assertTrue(active.result()["ready"])
            self.assertEqual(run.call_count, 5)

    def test_cancelled_status_stops_waiting_for_another_melt_warmup(self) -> None:
        warming = threading.Event()
        probing = threading.Event()
        release = threading.Event()
        cancellation = threading.Event()

        def capture(command, *, timeout):
            if command[1] == "-query":
                warming.set()
                self.assertTrue(release.wait(5))
            else:
                probing.set()
            return subprocess.CompletedProcess(command, 0, "version", "")

        def status():
            with request_cancellation(cancellation):
                return platform.status()

        with (
            patch.object(platform, "run_capture", side_effect=capture) as run,
            ThreadPoolExecutor(max_workers=2) as clients,
        ):
            active = clients.submit(platform.ensure_melt_ready, self.paths[1])
            try:
                self.assertTrue(warming.wait(3))
                waiter = clients.submit(status)
                self.assertTrue(probing.wait(3))
                cancellation.set()
                with self.assertRaises(RequestCancelled):
                    waiter.result(timeout=2)
            finally:
                release.set()
            active.result()
            self.assertTrue(platform.status()["ready"])
            self.assertEqual(run.call_count, 5)

    def test_cancelled_status_does_not_report_success_after_probes_finish(self) -> None:
        cancellation = threading.Event()
        ready = threading.Event()

        def capture(command, *, timeout):
            if command[1] == "-query":
                ready.set()
            else:
                self.assertTrue(ready.wait(3))
                cancellation.set()
            return subprocess.CompletedProcess(command, 0, "version", "")

        with (
            patch.object(platform, "run_capture", side_effect=capture),
            request_cancellation(cancellation),
            self.assertRaises(RequestCancelled),
        ):
            platform.status()


class MeltCacheTests(unittest.TestCase):
    @staticmethod
    def installed_version(path: Path, _args: list[str]) -> str:
        return {
            "shotcut": f"Shotcut {SHOTCUT_VERSION}",
            "melt": f"melt {MLT_VERSION}",
            "ffprobe": "ffprobe 8",
            "ffmpeg": "ffmpeg 8",
        }[path.name]

    def test_successful_runtime_queries_are_reused_and_invalidated(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "melt"
            executable.write_bytes(b"runtime")
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, executable, None, None),
                ),
                patch("shotcut_mcp.platform.ensure_melt_ready"),
                patch(
                    "shotcut_mcp.platform.run_capture",
                    return_value=subprocess.CompletedProcess([], 0, "melt 7.41.0", ""),
                ) as run,
            ):

                def query():
                    self.assertEqual(
                        platform.version_line(executable, ["--version"]), "melt 7.41.0"
                    )
                    self.assertTrue(
                        platform.describe_service("link", "rnnoise")["available"]
                    )

                query()
                query()
                self.assertEqual(run.call_count, 2)
                executable.write_bytes(b"updated runtime")
                query()
                self.assertEqual(run.call_count, 4)
                with patch.dict(os.environ, {"MLT_REPOSITORY_DENY": "changed"}):
                    query()
                self.assertEqual(run.call_count, 6)

    def test_runtime_query_cache_expires_and_does_not_share_mutable_results(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "melt"
            executable.touch()
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, executable, None, None),
                ),
                patch("shotcut_mcp.platform.ensure_melt_ready"),
                patch("shotcut_mcp.platform.time.monotonic", return_value=10) as clock,
                patch(
                    "shotcut_mcp.platform.run_capture",
                    return_value=subprocess.CompletedProcess(
                        [], 0, "service metadata", ""
                    ),
                ) as run,
            ):
                first = platform.describe_service("link", "rnnoise")
                first["available"] = False
                self.assertTrue(
                    platform.describe_service("link", "rnnoise")["available"]
                )
                self.assertEqual(run.call_count, 1)
                clock.return_value = 71
                platform.describe_service("link", "rnnoise")
                self.assertEqual(run.call_count, 2)

    def test_missing_services_and_failed_versions_are_retried(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "melt"
            executable.touch()
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, executable, None, None),
                ),
                patch("shotcut_mcp.platform.ensure_melt_ready"),
                patch(
                    "shotcut_mcp.platform.run_capture",
                    side_effect=[
                        subprocess.CompletedProcess(
                            [], 0, "No metadata for rnnoise", ""
                        ),
                        subprocess.CompletedProcess([], 0, "rnnoise metadata", ""),
                        subprocess.CompletedProcess([], 1, "", "failed"),
                        subprocess.CompletedProcess([], 0, "melt 7.41.0", ""),
                    ],
                ),
            ):
                self.assertFalse(
                    platform.describe_service("link", "rnnoise")["available"]
                )
                self.assertTrue(
                    platform.describe_service("link", "rnnoise")["available"]
                )
                with self.assertRaisesRegex(ToolError, "failed"):
                    platform.version_line(executable, ["--version"])
                self.assertEqual(
                    platform.version_line(executable, ["--version"]), "melt 7.41.0"
                )

    def setUp(self) -> None:
        platform._MELT_READY_CACHE.clear()
        platform._SERVICE_CACHE.clear()

    def test_repository_environment_is_part_of_readiness_cache_identity(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            melt = Path(directory) / "melt"
            melt.write_bytes(b"executable")
            completed = subprocess.CompletedProcess([], 0, "consumers", "")
            with patch(
                "shotcut_mcp.platform.run_capture", return_value=completed
            ) as run:
                with patch.dict(os.environ, {"MLT_REPOSITORY_DENY": "first"}):
                    platform.ensure_melt_ready(melt)
                with patch.dict(os.environ, {"MLT_REPOSITORY_DENY": "second"}):
                    platform.ensure_melt_ready(melt)

            self.assertEqual(run.call_count, 2)

    def test_failed_service_query_is_not_cached_as_an_empty_catalog(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            melt = Path(directory) / "melt"
            melt.write_bytes(b"executable")
            failed = subprocess.CompletedProcess([], 2, "", "repository failure")
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, melt, None, None),
                ),
                patch("shotcut_mcp.platform.ensure_melt_ready"),
                patch("shotcut_mcp.platform.run_capture", return_value=failed),
                self.assertRaisesRegex(ToolError, "repository failure"),
            ):
                platform.list_services("filter")

    def test_doctor_checks_rnnoise_independently_from_repository_preflight(
        self,
    ) -> None:
        executables = platform.Executables(
            Path("shotcut"), Path("melt"), Path("ffprobe"), Path("ffmpeg")
        )
        unavailable = {"available": False, "metadata": "# No metadata"}
        with (
            patch(
                "shotcut_mcp.platform.discover_executables", return_value=executables
            ),
            patch("shotcut_mcp.platform.ensure_melt_ready"),
            patch("shotcut_mcp.platform.version_line", self.installed_version),
            patch("shotcut_mcp.platform.describe_service", return_value=unavailable),
        ):
            result = platform.compatibility_doctor()

        self.assertTrue(result["checks"]["repository"]["passed"])
        self.assertFalse(result["checks"]["rnnoise"]["passed"])
        self.assertFalse(result["compatible"])
        self.assertEqual(
            result["checks"]["shotcut"]["expected"],
            ", ".join(shotcut for shotcut, _ in TESTED_RUNTIME_STACKS),
        )
        self.assertEqual(
            result["checks"]["mlt"]["expected"],
            ", ".join(mlt for _, mlt in TESTED_RUNTIME_STACKS),
        )
        self.assertEqual(
            result["validated_stack"],
            {"shotcut": SHOTCUT_VERSION, "mlt": MLT_VERSION_FAMILY},
        )

    def test_doctor_reports_quality_analyzers_without_changing_compatibility(
        self,
    ) -> None:
        executables = platform.Executables(
            Path("shotcut"), Path("melt"), Path("ffprobe"), Path("ffmpeg")
        )
        analyzers = {
            "silence": {
                "filter": "silencedetect",
                "stream_type": "audio",
                "available": True,
            },
            "freeze": {
                "filter": "freezedetect",
                "stream_type": "video",
                "available": False,
            },
        }
        with (
            patch(
                "shotcut_mcp.platform.discover_executables", return_value=executables
            ),
            patch("shotcut_mcp.platform.ensure_melt_ready"),
            patch("shotcut_mcp.platform.version_line", self.installed_version),
            patch(
                "shotcut_mcp.platform.describe_service",
                return_value={"available": True, "metadata": "available"},
            ),
            patch(
                "shotcut_mcp.platform.quality_analyzer_capabilities",
                return_value=analyzers,
                create=True,
            ),
        ):
            result = platform.compatibility_doctor()

        self.assertTrue(result["compatible"])
        self.assertEqual(result["quality_analyzers"], analyzers)
        self.assertFalse(result["quality_analyzers"]["freeze"]["available"])

    def test_media_contact_sheet_reports_when_no_candidate_has_a_frame(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "audio-only.mp3"
            output = root / "candidates.png"
            media.write_bytes(b"audio")
            failed = subprocess.CompletedProcess([], 1, "", "no video stream")
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, None, None, Path("ffmpeg")),
                ),
                patch(
                    "shotcut_mcp.platform.require_executable",
                    return_value=Path("ffmpeg"),
                ),
                patch("shotcut_mcp.platform.run_capture", return_value=failed),
                self.assertRaises(ToolError) as caught,
            ):
                platform.render_media_contact_sheet(
                    [("candidate-1", media)], output, overwrite=False
                )

            self.assertEqual(caught.exception.code, "no_visual_frame")
            self.assertEqual(caught.exception.recommended_tool, "probe_media")
            self.assertEqual(caught.exception.details["candidate_count"], 1)
            self.assertEqual(
                caught.exception.details["skipped"][0]["candidate_id"], "candidate-1"
            )
            self.assertFalse(output.exists())

    def test_encoder_query_failure_recommends_compatibility_diagnostics(self) -> None:
        failed = subprocess.CompletedProcess([], 1, "", "encoder query failed")
        platform._ENCODER_CACHE.clear()
        with tempfile.TemporaryDirectory() as directory:
            ffmpeg = Path(directory) / "ffmpeg"
            ffmpeg.write_bytes(b"executable")
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, None, None, ffmpeg),
                ),
                patch("shotcut_mcp.platform.require_executable", return_value=ffmpeg),
                patch("shotcut_mcp.platform.run_capture", return_value=failed),
                self.assertRaises(ToolError) as caught,
            ):
                platform.detect_hardware_encoders(refresh=True)

        self.assertEqual(caught.exception.code, "ffmpeg_capability_query_failed")
        self.assertEqual(
            caught.exception.recommended_action, "run_compatibility_diagnostics"
        )
        self.assertEqual(caught.exception.recommended_tool, "shotcut_doctor")
        self.assertEqual(caught.exception.details["query"], "encoders")


class PathPolicyTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows extended paths")
    def test_new_path_in_allowed_root_survives_transient_extended_spelling(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            target = root / "backups" / "project"
            resolve = Path.resolve

            def resolve_during_creation(path: Path) -> Path:
                if path == target and not target.parent.exists():
                    target.parent.mkdir()
                    return Path("\\\\?\\" + str(target))
                return resolve(path)

            with (
                patch.dict(os.environ, {"SHOTCUT_MCP_ALLOWED_ROOTS": str(root)}),
                patch.object(Path, "resolve", resolve_during_creation),
            ):
                self.assertEqual(platform.expand_path(str(target)), target)

    def test_configured_allowed_roots_block_paths_outside_them(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            allowed = Path(directory) / "allowed"
            outside = Path(directory) / "outside.mlt"
            allowed.mkdir()
            with (
                patch.dict(
                    os.environ, {"SHOTCUT_MCP_ALLOWED_ROOTS": str(allowed)}, clear=False
                ),
                self.assertRaisesRegex(ToolError, "allowed roots") as caught,
            ):
                platform.expand_path(str(outside))

            self.assertEqual(caught.exception.code, "path_policy_denied")
            self.assertEqual(caught.exception.recommended_tool, "shotcut_doctor")
            self.assertEqual(caught.exception.details["path"], str(outside.resolve()))

    def test_direct_data_paths_apply_network_policy_before_resolution(self) -> None:
        with (
            patch.dict(os.environ, {"SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES": "0"}),
            patch.object(Path, "resolve", return_value=Path("unused")) as resolve,
            self.assertRaises(ToolError) as caught,
        ):
            platform.expand_path("//media.invalid/share/clip.mp4")
        self.assertEqual(caught.exception.code, "network_resource_policy_denied")
        resolve.assert_not_called()

    def test_project_network_resources_are_blocked_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "remote.mlt"
            project_path.write_text(
                '<mlt><producer><property name="resource">'
                "https://example.invalid/video.mp4"
                "</property></producer></mlt>",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {}, clear=False),
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, None, None, None),
                ),
            ):
                os.environ.pop("SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES", None)
                with self.assertRaisesRegex(ToolError, "network resources"):
                    platform.validate_project_file(project_path)

                with patch("shotcut_mcp.platform.subprocess.Popen") as launch:
                    with self.assertRaises(ToolError) as caught:
                        platform.open_in_shotcut(project_path)
                    self.assertEqual(
                        caught.exception.code, "network_resource_policy_denied"
                    )
                    launch.assert_not_called()

    def test_preview_rejects_unreadable_xml_before_launching_melt(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / "unfinished.mlt"
            project.write_text("<mlt>", encoding="utf-8")
            with (
                patch(
                    "shotcut_mcp.platform.discover_executables",
                    return_value=platform.Executables(None, None, None, None),
                ),
                self.assertRaises(ToolError) as caught,
            ):
                platform.render_preview(project, project.with_suffix(".png"), 0, False)
            self.assertEqual(caught.exception.code, "invalid_project_xml")

    def test_remote_file_uris_cannot_bypass_network_policy(self) -> None:
        from shotcut_mcp.infrastructure.path_policy import (
            enforce_project_resource_policy,
            project_network_resources,
        )

        remote = (
            r"/\server/share/a.mp4",
            r"\/server/share/a.mp4",
            "file://localhost/%5Cserver/share/a.mp4",
            "//server/share/a.mp4",
            "file://server/share/a.mp4",
            "file:////server/share/a.mp4",
            "FILE://server/share/a.mp4",
            "file:%2F%2Fserver/share/a.mp4",
            "file://localhost//server/share/a.mp4",
        )
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(
                os.environ,
                {
                    "SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES": "0",
                    "SHOTCUT_MCP_ALLOWED_ROOTS": "",
                },
            ),
        ):
            path = Path(directory) / "project.mlt"
            for value in remote:
                with self.subTest(resource=value):
                    path.write_text(
                        '<mlt><producer><property name="resource">'
                        + value
                        + "</property></producer></mlt>"
                    )
                    self.assertEqual(project_network_resources(path), [value])
                    with self.assertRaisesRegex(ToolError, "network resources"):
                        enforce_project_resource_policy(path)
            for value in (
                "file:///tmp/local%20video.mp4",
                "file://localhost/tmp/local.mp4",
                "file:///C:/Media/local.mp4",
            ):
                with self.subTest(local=value):
                    path.write_text(
                        '<mlt><producer><property name="resource">'
                        + value
                        + "</property></producer></mlt>"
                    )
                    self.assertEqual(project_network_resources(path), [])
                    enforce_project_resource_policy(path)


class ExecutableDiscoveryTests(unittest.TestCase):
    def test_macos_discovers_the_shotcut_bundle_and_sibling_tools(self) -> None:
        def first_candidate(candidates: list[Path | None]) -> Path | None:
            return next((candidate for candidate in candidates if candidate), None)

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(processes.os, "name", "posix"),
            patch("shotcut_mcp.infrastructure.processes.Path", PurePosixPath),
            patch(
                "shotcut_mcp.infrastructure.processes.sys_platform",
                return_value="darwin",
            ),
            patch("shotcut_mcp.infrastructure.processes._which", return_value=None),
            patch(
                "shotcut_mcp.infrastructure.processes._first_existing",
                side_effect=first_candidate,
            ),
        ):
            executables = processes.discover_executables()

        bundle = PurePosixPath("/Applications/Shotcut.app/Contents/MacOS")
        self.assertEqual(executables.shotcut, bundle / "shotcut")
        self.assertEqual(executables.melt, bundle / "melt")
        self.assertEqual(executables.ffprobe, bundle / "ffprobe")
        self.assertEqual(executables.ffmpeg, bundle / "ffmpeg")


class ProcessCancellationTests(unittest.TestCase):
    def test_run_capture_terminates_when_mcp_request_is_cancelled(self) -> None:
        cancellation = threading.Event()
        timer = threading.Timer(0.1, cancellation.set)
        started = time.monotonic()
        timer.start()
        try:
            with (
                request_cancellation(cancellation),
                self.assertRaises(RequestCancelled),
            ):
                platform.run_capture(
                    [os.sys.executable, "-c", "import time; time.sleep(20)"],
                    timeout=30,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 3)


if __name__ == "__main__":
    unittest.main()
