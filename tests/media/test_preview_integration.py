from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path

from shotcut_mcp import platform
from shotcut_mcp.project import render_project_contact_sheet
from tests.media.preview_fixture import write_preview_project


@unittest.skipUnless(
    os.environ.get("SHOTCUT_MCP_INTEGRATION") == "1", "real Shotcut integration"
)
class PreviewIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        ffmpeg = platform.discover_executables().ffmpeg
        self.assertIsNotNone(ffmpeg)
        self.ffmpeg = str(ffmpeg)

    def _run_ffmpeg(self, *options: str) -> bytes:
        return subprocess.run(
            [self.ffmpeg, "-v", "error", "-nostdin", *options],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout

    def _pixels(self, image: str) -> bytes:
        return self._run_ffmpeg(
            "-i", image, "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"
        )

    def test_source_sheet_preserves_rotated_geometry_sample_times_and_failures(
        self,
    ) -> None:
        landscape = self.root / "landscape.mp4"
        portrait = self.root / "rotated video.mp4"
        still = self.root / "still.png"
        self._run_ffmpeg(
            "-f",
            "lavfi",
            "-i",
            "color=red:s=128x64:r=30:d=1",
            "-f",
            "lavfi",
            "-i",
            "color=blue:s=128x64:r=30:d=1",
            "-filter_complex",
            "[0:v][1:v]concat=n=2:v=1:a=0",
            "-c:v",
            "libx264",
            str(landscape),
        )
        self._run_ffmpeg(
            "-display_rotation:v:0",
            "90",
            "-i",
            str(landscape),
            "-c",
            "copy",
            str(portrait),
        )
        orientation = platform.summarize_media(portrait)["streams"][0]
        self.assertEqual(
            (orientation["display_width"], orientation["display_height"]), (64, 128)
        )
        self._run_ffmpeg("-i", str(landscape), "-frames:v", "1", str(still))
        requests = [
            {"path": str(portrait), "samples": 2},
            {"path": str(landscape), "time_seconds": 9},
            {"path": str(still), "samples": 2},
            {"path": str(landscape), "time_seconds": 1.25},
        ]
        result = platform.render_source_contact_sheet(
            {"requests": requests, "columns": 4, "cell_width": 64}
        )
        self.assertTrue(result["managed_output"])
        self.assertEqual(
            [(item["request_index"], item["time_seconds"]) for item in result["cells"]],
            [(0, 0.5), (0, 1.5), (2, 0.0), (3, 1.25)],
        )
        self.assertEqual([item["request_index"] for item in result["skipped"]], [1])
        self.assertEqual(list(self.root.rglob("*.mlt")), [])
        self.assertTrue(platform.summarize_media(Path(result["path"]))["warnings"])
        pixels = self._pixels(result["path"])
        self.assertEqual(len(pixels), 276 * 72 * 3)

        def sample(cell: int, x: int, y: int) -> tuple[int, ...]:
            pos = ((y + 4) * 276 + cell * 68 + x + 4) * 3
            return tuple(pixels[pos : pos + 3])

        self.assertGreater(sample(0, 32, 4)[0], 240)
        self.assertGreater(sample(1, 32, 4)[2], 240)
        self.assertLess(max(sample(0, 4, 32)), 8)
        self.assertLess(max(sample(2, 32, 4)), 8)
        self.assertGreater(sample(2, 4, 32)[0], 240)
        self.assertLess(max(sample(3, 32, 4)), 8)
        self.assertGreater(sample(3, 4, 32)[2], 240)

        single = self.root / "one frame.mp4"
        self._run_ffmpeg(
            "-i", str(landscape), "-frames:v", "1", "-c", "copy", str(single)
        )
        one = platform.render_source_contact_sheet(
            {"requests": [{"path": str(single), "samples": 3}], "cell_width": 64}
        )
        self.assertEqual([item["time_seconds"] for item in one["cells"]], [0.0])
        self.assertEqual(one["skipped"], [])

    def test_cut_sampling_matches_the_last_and_first_frame_of_adjacent_clips(
        self,
    ) -> None:
        project = self.root / "timeline.mlt"
        revision = write_preview_project(project)
        result = render_project_contact_sheet(
            {
                "project_path": str(project),
                "sampling": "cuts",
                "columns": 2,
                "expected_revision": revision,
                "cell_width": 64,
            }
        )
        self.assertEqual(result["revision"], revision)
        self.assertEqual([item["frame"] for item in result["cells"]], [29, 30])
        pixels = self._pixels(result["path"])
        self.assertEqual(len(pixels), 140 * 44 * 3)
        self.assertGreater(pixels[(22 * 140 + 36) * 3], 240)
        self.assertGreater(pixels[(22 * 140 + 104) * 3 + 2], 240)

    def test_short_silence_window_and_replaced_media_with_matching_size_and_mtime(
        self,
    ) -> None:
        first, second = self.root / "input.wav", self.root / "replacement.wav"
        for path, sample_rate in ((first, 48000), (second, 24000)):
            with wave.open(str(path), "wb") as audio:
                audio.setparams((1, 2, sample_rate, 0, "NONE", ""))
                audio.writeframes(bytes(48000 * 4 * 2))
        original = first.stat()
        self.assertEqual(platform.summarize_media(first)["duration_seconds"], 4)
        report = platform.analyze_media_quality(
            first,
            {
                "analyzers": ["silence"],
                "start_seconds": 0.5,
                "duration_seconds": 0.1,
                "silence_min_duration_seconds": 0.05,
            },
        )
        intervals = report["analyzers"]["silence"]["streams"][0]["intervals"]
        self.assertEqual(len(intervals), 1)
        self.assertAlmostEqual(intervals[0]["start_seconds"], 0.5, places=5)
        self.assertAlmostEqual(intervals[0]["end_seconds"], 0.6, places=5)
        os.utime(second, ns=(original.st_atime_ns, original.st_mtime_ns))
        os.replace(second, first)
        self.assertEqual(first.stat().st_size, original.st_size)
        self.assertEqual(first.stat().st_mtime_ns, original.st_mtime_ns)
        self.assertEqual(platform.summarize_media(first)["duration_seconds"], 8)
