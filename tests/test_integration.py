from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from unittest.mock import patch

from scripts.build_release import build_release
from shotcut_mcp import __version__
from shotcut_mcp.errors import ToolError
from shotcut_mcp.media.silence import plan_silence_cuts
from shotcut_mcp.platform import (
    analyze_media_quality,
    compatibility_doctor,
    discover_executables,
    discover_media,
    render_contact_sheet,
    render_media_contact_sheet,
    render_preview,
    render_preview_batch,
    run_capture,
    summarize_media,
)
from shotcut_mcp.project import (
    ProjectDocument,
    create_project,
    edit_project,
    plan_project_edit,
    validate_project,
)
from shotcut_mcp.rendering.render import (
    cancel_render,
    render_review_clip,
    render_status,
    start_render,
)

PLUGIN_ROOT = Path(__file__).parents[1]


@unittest.skipUnless(
    os.environ.get("SHOTCUT_MCP_INTEGRATION") == "1", "real Shotcut integration"
)
class RealShotcutIntegrationTests(unittest.TestCase):
    def test_planned_frame_shows_before_and_after_without_saving(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "colors.mlt"
            state = create_project(
                {"project_path": str(path), "width": 96, "height": 96}
            )
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "color": color,
                            "duration_frames": 20,
                        }
                        for color in ("#ff0000", "#0000ff")
                    ],
                }
            )
            before = path.read_bytes()
            plan = plan_project_edit(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {
                            "op": "remove_range",
                            "tracks": ["V1"],
                            "position_frame": 0,
                            "duration_frames": 20,
                        }
                    ],
                    "review": {"frame": 2},
                }
            )
            raw = subprocess.check_output(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    plan["review"]["path"],
                    "-vf",
                    "scale=2:1:flags=neighbor",
                    "-pix_fmt",
                    "rgb24",
                    "-f",
                    "rawvideo",
                    "-",
                ],
                timeout=30,
            )
            self.assertGreater(raw[0], 180)
            self.assertGreater(raw[5], 180)
            self.assertEqual(path.read_bytes(), before)

    def test_silence_plan_detects_the_timeline_mix_and_previews_the_edit(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "speech.mlt"
            source = path.with_suffix(".mp4")
            subprocess.run(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=96x64:rate=25:duration=5",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=5",
                    "-af",
                    "volume=0:enable='between(t,1,4)'",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    str(source),
                ],
                check=True,
                timeout=30,
            )
            state = create_project(
                {
                    "project_path": str(path),
                    "fps_num": 25,
                    "width": 96,
                    "height": 64,
                    "clips": [{"path": str(source)}],
                }
            )
            before = path.read_bytes()
            plan = plan_silence_cuts(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "silence_threshold_db": -45,
                    "margin_seconds": 0.2,
                }
            )
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(plan["cuts"]), 1, plan)
            cut = plan["cuts"][0]
            self.assertTrue(27 <= cut["in_frame"] <= 33, cut)
            self.assertTrue(60 <= cut["duration_frames"] <= 68, cut)
            self.assertTrue(Path(plan["review"]["path"]).is_file())
            streams = summarize_media(Path(plan["review"]["path"]))["streams"]
            self.assertEqual({stream["type"] for stream in streams}, {"audio", "video"})
            edited = edit_project(
                {
                    "project_path": str(path),
                    "operations": plan["operations"],
                    "expected_revision": plan["expected_revision"],
                }
            )
            self.assertEqual(
                edited["project"]["duration_frames"],
                state["project"]["duration_frames"] - cut["duration_frames"],
            )

            music = path.with_suffix(".wav")
            subprocess.run(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=300:duration=5",
                    str(music),
                ],
                check=True,
                timeout=30,
            )
            path = path.with_name("mixed.mlt")
            mixed = create_project(
                {
                    "project_path": str(path),
                    "fps_num": 25,
                    "width": 96,
                    "height": 64,
                    "tracks": [{"kind": "audio", "name": "Music"}],
                    "clips": [
                        {"path": str(source)},
                        {"path": str(music), "track": "Music"},
                    ],
                }
            )
            srt = path.with_suffix(".srt")
            srt.write_text(
                "1\n00:00:04,100 --> 00:00:04,900\nOlá\n", encoding="utf-8-sig"
            )
            sub = {"op": "set_subtitle_track", "name": "PT"}
            captions = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": mixed["revision"],
                    "operations": [
                        dict(sub, srt_path=str(srt)),
                        dict(sub, updates=[{"index": 0, "text": "Final"}]),
                    ],
                }
            )
            options = {
                "project_path": str(path),
                "expected_revision": captions["revision"],
                "silence_threshold_db": -45,
                "margin_seconds": 0.2,
            }
            before = path.read_bytes()
            self.assertEqual(plan_silence_cuts(options)["cuts"], [])
            speech = plan_silence_cuts(
                dict(options, analysis_track="V1", ripple_subtitles=True)
            )
            self.assertEqual(path.read_bytes(), before)
            self.assertEqual(len(speech["cuts"]), 1)
            self.assertEqual(len(speech["affected_tracks"]), 2)
            saved = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": captions["revision"],
                    "operations": speech["operations"],
                }
            )
            self.assertEqual(
                saved["project"]["duration_frames"], speech["remaining_frames"]
            )
            stored = saved["project"]["subtitles"][0]["srt"]
            self.assertIn("Final", stored)
            self.assertIn("00:00:01,", stored)

    def test_discovery_pages_probe_real_media_and_preserve_unreadable_candidates(
        self,
    ) -> None:
        ffmpeg = discover_executables().ffmpeg
        self.assertIsNotNone(ffmpeg)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            media = root / "a-source.mp4"
            result = run_capture(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=160x90:rate=25:duration=1",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=800:duration=1",
                    "-shortest",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    str(media),
                ],
                timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            (root / "b-broken.mp4").write_bytes(b"invalid media")
            arguments = {
                "folder_path": str(root),
                "include_metadata": True,
                "limit": 1,
            }
            with patch.dict(os.environ, {"SHOTCUT_MCP_ALLOWED_ROOTS": str(root)}):
                first = discover_media(arguments)
                self.assertEqual(first["total"], 2)
                self.assertEqual(first["items"][0]["path"], str(media))
                metadata = first["items"][0]["metadata"]
                self.assertEqual((metadata["width"], metadata["height"]), (160, 90))
                self.assertEqual(metadata["frame_rate"], 25)
                self.assertTrue(metadata["has_video"])
                self.assertTrue(metadata["has_audio"])
                self.assertGreaterEqual(metadata["audio_channels"], 1)
                self.assertAlmostEqual(metadata["duration_seconds"], 1, delta=0.1)
                second = discover_media({**arguments, "cursor": first["next_cursor"]})
                self.assertIsNone(second["next_cursor"])
                self.assertEqual(second["revision"], first["revision"])
                self.assertEqual(second["items"][0]["relative_path"], "b-broken.mp4")
                self.assertEqual(
                    second["items"][0]["probe_error"]["code"], "media_probe_failed"
                )
                media.rename(root / "renamed.mp4")
                with self.assertRaises(ToolError) as caught:
                    discover_media({**arguments, "cursor": first["next_cursor"]})
                self.assertEqual(
                    caught.exception.code, "media_discovery_revision_conflict"
                )

    def test_review_clip_preserves_moving_video_audio_and_exact_range(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        assert executables.ffprobe is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            media = root / "moving-source.mp4"
            subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=320x240:rate=30000/1001:duration=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440:duration=2",
                    "-shortest",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    str(media),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            project = root / "review.mlt"
            created = create_project(
                {
                    "project_path": str(project),
                    "width": 1920,
                    "height": 1080,
                    "fps_num": 30000,
                    "fps_den": 1001,
                    "clips": [{"path": str(media)}],
                }
            )
            original = project.read_bytes()
            result = render_review_clip(
                {
                    "project_path": str(project),
                    "expected_revision": created["revision"],
                    "in_frame": 15,
                    "out_frame": 44,
                }
            )
            output = Path(result["path"])
            summary = summarize_media(output)
            video = next(
                stream for stream in summary["streams"] if stream["type"] == "video"
            )
            self.assertEqual((video["width"], video["height"]), (1280, 720))
            probe = run_capture(
                [
                    str(executables.ffprobe),
                    "-v",
                    "error",
                    "-show_streams",
                    "-of",
                    "json",
                    str(output),
                ]
            )
            streams = json.loads(probe.stdout)["streams"]
            encoded_video = next(
                stream for stream in streams if stream["codec_type"] == "video"
            )
            self.assertEqual(encoded_video["sample_aspect_ratio"], "1:1")
            self.assertEqual(encoded_video["display_aspect_ratio"], "16:9")
            self.assertEqual(encoded_video["avg_frame_rate"], "30000/1001")
            self.assertEqual(encoded_video["nb_frames"], "30")
            self.assertAlmostEqual(
                float(encoded_video["duration"]),
                result["duration_seconds"],
                delta=0.001,
            )
            self.assertTrue(
                any(stream["type"] == "audio" for stream in summary["streams"])
            )
            frames = subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(output),
                    "-map",
                    "0:v:0",
                    "-f",
                    "framemd5",
                    "-",
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=30,
            )
            hashes = [
                line.rsplit(",", 1)[-1].strip()
                for line in frames.stdout.splitlines()
                if line and not line.startswith("#")
            ]
            self.assertEqual(len(hashes), 30)
            self.assertNotEqual(hashes[0], hashes[-1])
            source_frames = subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(media),
                    "-vf",
                    "scale=32:24:flags=area",
                    "-fps_mode",
                    "passthrough",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            ).stdout
            review_frames = subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(output),
                    "-vf",
                    "select=eq(n\\,0)+eq(n\\,29),crop=960:720:160:0,scale=32:24:flags=area",
                    "-fps_mode",
                    "passthrough",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            ).stdout
            frame_bytes = 32 * 24 * 3
            self.assertEqual(len(review_frames), 2 * frame_bytes)
            source_images = [
                source_frames[index : index + frame_bytes]
                for index in range(0, len(source_frames), frame_bytes)
            ]
            for index, expected_frame in enumerate((15, 44)):
                review_image = review_frames[
                    index * frame_bytes : (index + 1) * frame_bytes
                ]
                differences = [
                    sum(
                        abs(source - rendered)
                        for source, rendered in zip(
                            source_image, review_image, strict=True
                        )
                    )
                    for source_image in source_images
                ]
                self.assertEqual(
                    min(range(len(differences)), key=differences.__getitem__),
                    expected_frame,
                )
            audio = subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(output),
                    "-map",
                    "0:a:0",
                    "-f",
                    "s16le",
                    "-",
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            self.assertGreater(len(audio.stdout), 40_000)
            self.assertTrue(any(audio.stdout))
            self.assertEqual(result["revision"], created["revision"])
            self.assertEqual(project.read_bytes(), original)
            self.assertEqual(list(root.glob("*.render-*.mlt")), [])

    def test_review_clip_uses_square_pixels_for_portrait_and_anamorphic_projects(
        self,
    ) -> None:
        executables = discover_executables()
        assert executables.ffprobe is not None
        cases = (
            (640, 480, 4, 3, 1, 1, 25, 1, (640, 480), "4:3"),
            (1080, 1920, 9, 16, 1, 1, 60, 1, (404, 720), "101:180"),
            (720, 576, 16, 9, 64, 45, 30000, 1001, (720, 404), "180:101"),
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            for (
                width,
                height,
                dar_num,
                dar_den,
                sar_num,
                sar_den,
                fps_num,
                fps_den,
                size,
                dar,
            ) in cases:
                with self.subTest(width=width, height=height):
                    project = root / f"review-{width}.mlt"
                    created = create_project(
                        {
                            "project_path": str(project),
                            "width": width,
                            "height": height,
                            "fps_num": fps_num,
                            "fps_den": fps_den,
                        }
                    )
                    edited = edit_project(
                        {
                            "project_path": str(project),
                            "expected_revision": created["revision"],
                            "operations": [
                                {
                                    "op": "set_profile",
                                    "preserve_frame_numbers": True,
                                    "display_aspect_num": dar_num,
                                    "display_aspect_den": dar_den,
                                    "sample_aspect_num": sar_num,
                                    "sample_aspect_den": sar_den,
                                },
                                {
                                    "op": "add_generator",
                                    "track": "V1",
                                    "generator": "color",
                                    "duration_frames": 60,
                                },
                            ],
                        }
                    )
                    result = render_review_clip(
                        {
                            "project_path": str(project),
                            "expected_revision": edited["revision"],
                            "in_frame": 15,
                            "out_frame": 44,
                        }
                    )
                    probe = run_capture(
                        [
                            str(executables.ffprobe),
                            "-v",
                            "error",
                            "-select_streams",
                            "v:0",
                            "-show_streams",
                            "-of",
                            "json",
                            result["path"],
                        ]
                    )
                    video = json.loads(probe.stdout)["streams"][0]
                    self.assertEqual((video["width"], video["height"]), size)
                    self.assertEqual(video["sample_aspect_ratio"], "1:1")
                    self.assertEqual(video["display_aspect_ratio"], dar)
                    self.assertEqual(video["avg_frame_rate"], f"{fps_num}/{fps_den}")
                    self.assertEqual(video["nb_frames"], "30")
                    self.assertAlmostEqual(
                        float(video["duration"]),
                        result["duration_seconds"],
                        delta=0.001,
                    )

    def test_batch_previews_preserve_fractional_fps_relative_media_and_frame_order(
        self,
    ) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            media = root / "moving pattern.mp4"
            subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=64x64:rate=30000/1001:duration=2",
                    "-c:v",
                    "libx264",
                    str(media),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            project = root / "fractional project.mlt"
            create_project(
                {
                    "project_path": str(project),
                    "width": 64,
                    "height": 64,
                    "fps_num": 30000,
                    "fps_den": 1001,
                    "clips": [{"path": str(media)}],
                }
            )
            tree = ET.parse(project)
            resources = [
                node
                for node in tree.iter("property")
                if node.get("name") == "resource"
                and node.text in {str(media), media.as_posix()}
            ]
            self.assertTrue(resources)
            for node in resources:
                node.text = media.name
            tree.write(project, encoding="utf-8", xml_declaration=True)
            original = project.read_bytes()
            frames = [29, 0, 58, 2, 29]
            requests = [
                (frame, root / f"batch-{index}.png")
                for index, frame in enumerate(frames)
            ]
            result = render_preview_batch(project, requests)
            self.assertEqual(result["created"], len(frames))
            for index, (frame, preview) in enumerate(requests):
                reference = root / f"reference-{index}.png"
                render_preview(project, reference, frame, False)
                self.assertEqual(preview.read_bytes(), reference.read_bytes())
            self.assertEqual(project.read_bytes(), original)

    def test_installed_runtime_matches_compatibility_contract(self) -> None:
        report = compatibility_doctor()
        self.assertTrue(report["runtime_ready"], report)
        self.assertEqual(report["status"], "tested", report)
        self.assertTrue(report["compatible"], report)
        for name in ("shotcut", "mlt"):
            expected = os.environ.get(f"SHOTCUT_MCP_EXPECTED_{name.upper()}")
            if expected:
                self.assertRegex(
                    report["checks"][name]["detected"],
                    rf"\b{re.escape(expected)}(?![\w.+-])",
                )

    def test_speed_ramps_render_distinguishable_source_frames(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "frame-counter.mkv"
            # Lossless RGB: red identifies each source frame. Use unmapped MLT
            # previews as the reference because RGB conversion varies by build.
            subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "nullsrc=s=64x64:r=30:d=0.8,format=gbrp,geq=r='10+8*N':g=0:b=0",
                    "-c:v",
                    "ffv1",
                    "-pix_fmt",
                    "bgr0",
                    str(media),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            cases = (
                (1, 1, 18, ((0, 4), (1, 5), (17, 21))),
                (1, 2, 11, ((0, 4), (1, 5), (2, 6), (4, 9), (10, 21))),
                (-1, -2, 10, ((0, 21), (1, 20), (2, 18), (4, 15), (9, 5))),
            )
            reference_path = root / "reference.mlt"
            create_project(
                {
                    "project_path": str(reference_path),
                    "width": 64,
                    "height": 64,
                    "fps_num": 30,
                    "clips": [{"path": str(media), "in_frame": 4, "out_frame": 21}],
                }
            )
            reference_pixels = {}
            for source_frame in range(4, 22):
                preview = root / f"reference-{source_frame}.png"
                render_preview(reference_path, preview, source_frame - 4, False)
                reference_pixels[source_frame] = self._preview_pixel(
                    executables.ffmpeg, preview
                )
            # A one-frame error must remain distinguishable from conversion noise.
            for source_frame in range(4, 21):
                self.assertGreater(
                    reference_pixels[source_frame + 1][0]
                    - reference_pixels[source_frame][0],
                    4,
                    msg=(source_frame, reference_pixels),
                )
            for initial_speed, final_speed, duration, expected_frames in cases:
                with self.subTest(initial_speed=initial_speed, final_speed=final_speed):
                    path = root / f"ramp-{initial_speed}-{final_speed}.mlt"
                    state = create_project(
                        {
                            "project_path": str(path),
                            "width": 64,
                            "height": 64,
                            "fps_num": 30,
                            "clips": [
                                {"path": str(media), "in_frame": 4, "out_frame": 21}
                            ],
                        }
                    )
                    operation = {
                        "op": "set_clip_speed_map",
                        "track": "V1",
                        "item_index": 0,
                        "image_mode": "nearest",
                        "keyframes": [
                            {"frame": 0, "speed": initial_speed},
                            {"frame": 4, "speed": final_speed},
                        ],
                    }
                    for _ in range(2):
                        state = edit_project(
                            {
                                "project_path": str(path),
                                "expected_revision": state["revision"],
                                "operations": [operation],
                            }
                        )
                        self.assertEqual(state["project"]["duration_frames"], duration)
                    batch_frames = [frame for frame, _ in reversed(expected_frames)]
                    batch_frames.append(batch_frames[0])
                    batch = render_preview_batch(
                        path,
                        [
                            (frame, root / f"batch-{index}.png")
                            for index, frame in enumerate(batch_frames)
                        ],
                        overwrite=True,
                    )
                    self.assertEqual(batch["created"], len(batch_frames))
                    for frame, source_frame in expected_frames:
                        with self.subTest(frame=frame, source_frame=source_frame):
                            preview = (
                                root / f"ramp-{initial_speed}-{final_speed}-{frame}.png"
                            )
                            render_preview(path, preview, frame, False)
                            actual = self._preview_pixel(executables.ffmpeg, preview)
                            batch_preview = (
                                root / f"batch-{batch_frames.index(frame)}.png"
                            )
                            self.assertEqual(
                                self._preview_pixel(executables.ffmpeg, batch_preview),
                                actual,
                            )
                            self.assertEqual(
                                batch_preview.read_bytes(), preview.read_bytes()
                            )
                            expected = reference_pixels[source_frame]
                            for channel, value in enumerate(actual):
                                self.assertAlmostEqual(
                                    value,
                                    expected[channel],
                                    delta=2,
                                    msg=(actual, expected),
                                )

    def test_replacing_speed_maps_preserves_rendered_source_after_trim_and_split(
        self,
    ) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "red-blue.mp4"
            subprocess.run(
                [
                    str(executables.ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=red:s=64x64:r=30:d=2",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=blue:s=64x64:r=30:d=2",
                    "-filter_complex",
                    "[0:v][1:v]concat=n=2:v=1:a=0",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-threads",
                    "1",
                    str(media),
                ],
                check=True,
                capture_output=True,
                timeout=30,
            )
            for direction in (1, -1):
                with self.subTest(direction=direction):
                    path = root / f"map-{direction}.mlt"
                    state = create_project(
                        {
                            "project_path": str(path),
                            "width": 64,
                            "height": 64,
                            "fps_num": 30,
                            "clips": [{"path": str(media)}],
                        }
                    )
                    operation = {
                        "op": "set_clip_speed_map",
                        "track": "V1",
                        "item_index": 0,
                        "keyframes": [
                            {"frame": 0, "speed": 2 * direction},
                            {"frame": 10, "speed": 2 * direction},
                        ],
                    }
                    for _ in range(2):
                        state = edit_project(
                            {
                                "project_path": str(path),
                                "expected_revision": state["revision"],
                                "operations": [operation],
                            }
                        )
                        self.assertEqual(state["project"]["duration_frames"], 60)
                    state = edit_project(
                        {
                            "project_path": str(path),
                            "expected_revision": state["revision"],
                            "operations": [
                                {
                                    "op": "trim_item",
                                    "track": "V1",
                                    "item_index": 0,
                                    "edge": "start",
                                    "delta": 5,
                                },
                                {
                                    "op": "trim_item",
                                    "track": "V1",
                                    "item_index": 0,
                                    "edge": "end",
                                    "delta": -5,
                                },
                                {
                                    "op": "split_item",
                                    "track": "V1",
                                    "item_index": 0,
                                    "offset_frame": 25,
                                },
                                *[
                                    {
                                        **operation,
                                        "item_index": index,
                                        "keyframes": [
                                            {"frame": 0, "speed": direction},
                                            {"frame": 10, "speed": direction},
                                        ],
                                    }
                                    for index in (0, 1)
                                ],
                            ],
                        }
                    )
                    self.assertEqual(
                        [
                            item["duration_frames"]
                            for item in state["project"]["tracks"][0]["items"]
                        ],
                        [50, 50],
                    )
                    for frame, channel in (
                        (0, 0 if direction == 1 else 2),
                        (99, 2 if direction == 1 else 0),
                    ):
                        preview = root / f"preview-{direction}-{frame}.png"
                        render_preview(path, preview, frame, False)
                        pixel = self._preview_pixel(executables.ffmpeg, preview)
                        self.assertGreater(
                            pixel[channel], 120, (direction, frame, pixel)
                        )
                        self.assertLess(
                            max(
                                value
                                for index, value in enumerate(pixel)
                                if index != channel
                            ),
                            30,
                            (direction, frame, pixel),
                        )

    def test_packaged_stdio_render_from_external_directory(self) -> None:
        executables = discover_executables()
        self.assertIsNotNone(executables.ffmpeg)
        with tempfile.TemporaryDirectory(prefix="packaged render space ") as directory:
            root = Path(directory).resolve()
            result = build_release(__version__, root / "dist")
            extension = root / "extension space"
            with zipfile.ZipFile(result["artifact"]) as bundle:
                bundle.extractall(extension)
            client = root / "client working directory"
            client.mkdir()
            environment = os.environ.copy()
            environment.pop("PYTHONPATH", None)
            environment.update(TEMP=str(root), TMP=str(root), TMPDIR=str(root))

            def call_tool(name: str, arguments: dict) -> dict:
                messages = [
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {
                                "name": "packaged-render-test",
                                "version": "1",
                            },
                        },
                    },
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                ]
                response = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        str(extension / "scripts/shotcut_mcp_server.py"),
                    ],
                    input="".join(json.dumps(message) + "\n" for message in messages),
                    text=True,
                    encoding="utf-8",
                    capture_output=True,
                    cwd=client,
                    env=environment,
                    timeout=120,
                    check=False,
                )
                self.assertEqual(response.returncode, 0, response.stderr)
                replies = [json.loads(line) for line in response.stdout.splitlines()]
                reply = next(item for item in replies if item.get("id") == 2)
                self.assertNotIn("error", reply)
                payload = reply["result"]
                self.assertFalse(payload.get("isError"), payload)
                return payload["structuredContent"]

            media = root / "source.mp4"
            self._create_media(executables.ffmpeg, media, duration=5)
            image = root / "still.png"
            self._create_image(executables.ffmpeg, image, "red")
            # Match #3's profile, three video clips plus a PNG, and 900-frame range.
            project = call_tool(
                "create_project",
                {
                    "project_path": str(root / "timeline.mlt"),
                    "width": 720,
                    "height": 1200,
                    "fps_num": 60,
                    "clips": [
                        *[
                            {"path": str(media), "in_frame": 0, "out_frame": 239}
                            for _ in range(3)
                        ],
                        {"path": str(image), "in_frame": 0, "out_frame": 179},
                    ],
                },
            )
            for preset in ("h264-high", "h264-web"):
                with self.subTest(preset=preset):
                    output = root / f"{preset}.mp4"
                    job = call_tool(
                        "start_render",
                        {
                            "project_path": project["path"],
                            "output_path": str(output),
                            "preset": preset,
                            "expected_revision": project["revision"],
                            "in_frame": 0,
                            "out_frame": 899,
                        },
                    )
                    # Each call starts a fresh MCP process: the original owner exits
                    # before polling, as it would after restarting a desktop client.
                    deadline = time.monotonic() + 180
                    status = call_tool("render_status", {"job_id": job["job_id"]})
                    while (
                        status["status"] in {"queued", "running"}
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.2)
                        status = call_tool("render_status", {"job_id": job["job_id"]})
                    self.assertEqual(status["status"], "completed", status)
                    self.assertTrue(status["delivery_complete"], status)
                    self.assertEqual(
                        Path(status["editable_project_path"]).read_bytes(),
                        Path(project["path"]).read_bytes(),
                    )
                    info = summarize_media(output)
                    self.assertAlmostEqual(info["duration_seconds"], 15, delta=0.1)
                    video = next(
                        stream
                        for stream in info["streams"]
                        if stream["type"] == "video"
                    )
                    self.assertEqual((video["width"], video["height"]), (720, 1200))
                    self.assertEqual(video["frame_rate"], 60)

    @staticmethod
    def _create_media(ffmpeg: Path, media: Path, duration: int = 2) -> None:
        subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c=0x3366cc:s=320x240:d={duration}:r=30",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:duration={duration}",
                "-shortest",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(media),
            ],
            check=True,
            timeout=30,
        )

    @staticmethod
    def _create_image(
        ffmpeg: Path, image: Path, color: str, size: str = "64x64"
    ) -> None:
        subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                f"color=c={color}:s={size}",
                "-frames:v",
                "1",
                str(image),
            ],
            check=True,
            timeout=30,
        )

    @staticmethod
    def _preview_pixel(ffmpeg: Path, preview: Path) -> tuple[int, int, int]:
        raw = subprocess.run(
            [
                str(ffmpeg),
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(preview),
                "-vf",
                "scale=1:1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgb24",
                "-",
            ],
            check=True,
            capture_output=True,
            timeout=30,
        ).stdout
        if len(raw) < 3:
            raise AssertionError("Preview did not contain an RGB pixel.")
        return raw[0], raw[1], raw[2]

    def test_create_edit_preview_validate_and_render(self) -> None:
        executables = discover_executables()
        self.assertIsNotNone(executables.ffmpeg)
        self.assertIsNotNone(executables.melt)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "source.mp4"
            self._create_media(executables.ffmpeg, media)
            quality = analyze_media_quality(media, {"analyzers": ["black", "loudness"]})
            self.assertEqual(quality["analyzers"]["black"]["status"], "ok")
            self.assertEqual(quality["analyzers"]["loudness"]["status"], "ok")
            project = create_project(
                {
                    "project_path": str(root / "timeline.mlt"),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "clips": [
                        {"path": str(media), "in_frame": 0, "out_frame": 29},
                        {"path": str(media), "in_frame": 30, "out_frame": 59},
                    ],
                    "validate": True,
                }
            )
            edited = edit_project(
                {
                    "project_path": project["path"],
                    "expected_revision": project["revision"],
                    "validate": True,
                    "operations": [
                        {
                            "op": "add_transition",
                            "track": "V1",
                            "left_item_index": 0,
                            "duration_frames": 10,
                        },
                        {"op": "add_track", "kind": "video", "name": "Titles"},
                        {
                            "op": "add_generator",
                            "track": "Titles",
                            "generator": "text",
                            "text": "Shotcut MCP",
                            "duration_frames": 30,
                            "position_frame": 0,
                            "mode": "overwrite",
                        },
                        {
                            "op": "add_marker",
                            "start_frame": 0,
                            "end_frame": 20,
                            "text": "Opening",
                            "color": "#00A0FF",
                        },
                    ],
                }
            )
            preview = render_preview(
                Path(edited["path"]), root / "preview.png", 10, False
            )
            self.assertGreater(preview["size_bytes"], 100)
            readiness = validate_project({"path": edited["path"]})
            self.assertTrue(readiness["ready"], readiness["checks"])
            self.assertEqual(readiness["checks"]["resources"]["status"], "passed")
            self.assertEqual(readiness["checks"]["mlt_services"]["status"], "passed")
            job = start_render(
                {
                    "project_path": edited["path"],
                    "output_path": str(root / "export.mp4"),
                    "preset": "h264-web",
                    "marker_id": edited["operation_results"][-1]["marker_id"],
                }
            )
            self.assertEqual((job["in_frame"], job["out_frame"]), (0, 19))
            deadline = time.time() + 60
            while time.time() < deadline:
                result = render_status(job["job_id"])
                if result["status"] != "running":
                    break
                time.sleep(0.2)
            self.assertEqual(result["status"], "completed", result.get("log_tail"))
            self.assertTrue(result["output_exists"])
            self.assertGreater(result["output_size_bytes"], 1000)
            self.assertTrue(result["delivery_complete"])
            self.assertEqual(result["rendered_project_revision"], edited["revision"])
            self.assertEqual(
                [artifact["kind"] for artifact in result["artifacts"]],
                ["rendered_media", "editable_project"],
            )
            editable = Path(result["editable_project_path"])
            self.assertEqual(editable.read_bytes(), Path(edited["path"]).read_bytes())

    def test_timewarp_timeremap_and_contact_sheet_validate_with_real_mlt(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "source.mp4"
            self._create_media(executables.ffmpeg, media, duration=4)

            constant_path = root / "constant.mlt"
            constant = create_project(
                {
                    "project_path": str(constant_path),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "clips": [{"path": str(media)}],
                }
            )
            constant = edit_project(
                {
                    "project_path": str(constant_path),
                    "expected_revision": constant["revision"],
                    "operations": [
                        {
                            "op": "set_clip_speed",
                            "track": "V1",
                            "item_index": 0,
                            "speed": 2,
                        }
                    ],
                }
            )
            preview = render_preview(constant_path, root / "constant.png", 10, False)
            self.assertGreater(preview["size_bytes"], 100)
            sheet = render_contact_sheet(
                constant_path,
                root / "sheet.png",
                [0, 10, 20, 30],
                columns=2,
                cell_width=160,
                overwrite=False,
            )
            self.assertGreater(sheet["size_bytes"], 100)

            ramp_path = root / "ramp.mlt"
            ramp = create_project(
                {
                    "project_path": str(ramp_path),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "clips": [{"path": str(media)}],
                }
            )
            ramp = edit_project(
                {
                    "project_path": str(ramp_path),
                    "expected_revision": ramp["revision"],
                    "operations": [
                        {
                            "op": "set_clip_speed_map",
                            "track": "V1",
                            "item_index": 0,
                            "keyframes": [
                                {"frame": 0, "speed": 1},
                                {"frame": 30, "speed": 2},
                            ],
                        }
                    ],
                }
            )
            self.assertTrue(ramp["validation"]["valid"])
            preview = render_preview(ramp_path, root / "ramp.png", 10, False)
            self.assertGreater(preview["size_bytes"], 100)

            reverse_path = root / "reverse-ramp.mlt"
            reverse = create_project(
                {
                    "project_path": str(reverse_path),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "clips": [{"path": str(media)}],
                }
            )
            reverse = edit_project(
                {
                    "project_path": str(reverse_path),
                    "expected_revision": reverse["revision"],
                    "operations": [
                        {
                            "op": "set_clip_speed_map",
                            "track": "V1",
                            "item_index": 0,
                            "keyframes": [
                                {"frame": 0, "speed": -1},
                                {"frame": 30, "speed": -2},
                            ],
                        }
                    ],
                }
            )
            self.assertTrue(reverse["validation"]["valid"])
            preview = render_preview(reverse_path, root / "reverse.png", 10, False)
            self.assertGreater(preview["size_bytes"], 100)

    def test_cross_track_ripple_respects_locked_tracks_with_real_mlt(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "source.mp4"
            self._create_media(executables.ffmpeg, media, duration=4)
            project_path = root / "ripple.mlt"
            created = create_project(
                {
                    "project_path": str(project_path),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "tracks": [
                        {"kind": "video", "name": "V2"},
                        {"kind": "audio", "name": "A1"},
                    ],
                    "clips": [
                        {"track": "V1", "path": str(media)},
                        {"track": "V2", "path": str(media)},
                        {"track": "A1", "path": str(media)},
                    ],
                }
            )
            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {"op": "update_track", "track": "V2", "locked": True},
                        {"op": "add_marker", "start_frame": 120},
                        {
                            "op": "trim_item",
                            "track": "V1",
                            "item_index": 0,
                            "edge": "end",
                            "delta": -10,
                            "ripple_scope": "all_unlocked",
                            "ripple_markers": True,
                        },
                    ],
                }
            )
            self.assertTrue(edited["validation"]["valid"])
            tracks = {track["name"]: track for track in edited["project"]["tracks"]}
            self.assertEqual(tracks["V1"]["duration_frames"], 110)
            self.assertEqual(tracks["A1"]["duration_frames"], 110)
            self.assertEqual(tracks["V2"]["duration_frames"], 120)
            self.assertEqual(edited["project"]["markers"][0]["start_frame"], 110)

    def test_still_images_render_after_split_and_replacement(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            red = root / "red.png"
            green = root / "green.jpg"
            self._create_image(executables.ffmpeg, red, "red")
            self._create_image(executables.ffmpeg, green, "green")
            project_path = root / "images.mlt"
            created = create_project(
                {
                    "project_path": str(project_path),
                    "width": 64,
                    "height": 64,
                    "fps_num": 30,
                    "clips": [{"path": str(red), "image_duration_seconds": 1.5}],
                }
            )
            split = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "split_item",
                            "track": "V1",
                            "item_index": 0,
                            "offset_frame": 15,
                        }
                    ],
                }
            )
            first_preview = root / "first.png"
            render_preview(project_path, first_preview, 10, False)
            first_pixel = self._preview_pixel(executables.ffmpeg, first_preview)
            self.assertGreater(first_pixel[0], 120)
            self.assertLess(max(first_pixel[1:]), 30)

            replaced = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": split["revision"],
                    "operations": [
                        {
                            "op": "replace_item_media",
                            "track": "V1",
                            "item_index": 1,
                            "path": str(green),
                        }
                    ],
                }
            )
            second = replaced["project"]["tracks"][0]["items"][1]
            self.assertEqual((second["in_frame"], second["out_frame"]), (15, 44))
            second_preview = root / "second.png"
            render_preview(project_path, second_preview, 30, False)
            second_pixel = self._preview_pixel(executables.ffmpeg, second_preview)
            self.assertGreater(second_pixel[1], 60)
            self.assertLess(max(second_pixel[0], second_pixel[2]), 30)

    def test_unhide_native_track_preserves_mute_and_restores_picture(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "hidden.mlt"
            state = create_project(
                {"project_path": str(path), "width": 64, "height": 64}
            )
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "color": "#ff0000",
                            "duration_frames": 5,
                        }
                    ],
                }
            )
            tree = ET.parse(path)
            track_id = state["project"]["tracks"][0]["track_id"]
            track = tree.find(f".//tractor/track[@producer='{track_id}']")
            self.assertIsNotNone(track)
            track.set("hide", "both")
            tree.write(path, encoding="utf-8", xml_declaration=True)
            saved = ProjectDocument.load(path)
            self.assertEqual(saved.snapshot()["tracks"][0]["properties"]["hide"], "3")
            edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": saved.revision,
                    "operations": [
                        {"op": "update_track", "track": "V1", "hidden": False}
                    ],
                }
            )
            preview = root / "visible.png"
            render_preview(path, preview, 0, False)
            self.assertGreater(self._preview_pixel(ffmpeg, preview)[0], 180)
            self.assertEqual(
                ET.parse(path)
                .find(f".//tractor/track[@producer='{track_id}']")
                .get("hide"),
                "audio",
            )

    def test_jpeg_slideshow_uses_the_requested_duration(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            slide = root / "slide-01.jpg"
            subprocess.run(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=s=64x64",
                    "-frames:v",
                    "1",
                    str(slide),
                ],
                check=True,
                timeout=30,
            )
            created = create_project(
                {
                    "project_path": str(root / "slides.mlt"),
                    "width": 64,
                    "height": 64,
                    "fps_num": 25,
                    "clips": [{"path": str(slide), "image_duration_seconds": 6}],
                }
            )
            self.assertEqual(
                created["project"]["tracks"][0]["items"][0]["duration_frames"], 150
            )

    def test_import_keeps_the_source_frame_count_at_the_project_rate(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for numerator, denominator in ((25, 1), (24, 1), (30000, 1001)):
                with self.subTest(rate=(numerator, denominator)):
                    source = root / f"source-{numerator}.mp4"
                    subprocess.run(
                        [
                            str(ffmpeg),
                            "-v",
                            "error",
                            "-f",
                            "lavfi",
                            "-i",
                            f"color=s=64x64:r={numerator}/{denominator}",
                            "-frames:v",
                            "7",
                            str(source),
                        ],
                        check=True,
                        timeout=30,
                    )
                    created = create_project(
                        {
                            "project_path": str(source.with_suffix(".mlt")),
                            "fps_num": numerator,
                            "fps_den": denominator,
                            "clips": [{"path": str(source)}],
                        }
                    )
                    self.assertEqual(created["project"]["duration_frames"], 7)

    def test_candidate_sheet_preserves_landscape_and_portrait_cells(self) -> None:
        ffmpeg = discover_executables().ffmpeg
        assert ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            candidates = []
            for color, size in (("red", "128x64"), ("blue", "64x128")):
                source = root / f"{color}.png"
                self._create_image(ffmpeg, source, color, size)
                candidates.append((color, source))
            sheet = root / "sheet.png"
            render_media_contact_sheet(candidates, sheet, columns=2, cell_width=64)
            pixels = subprocess.check_output(
                [
                    str(ffmpeg),
                    "-v",
                    "error",
                    "-i",
                    str(sheet),
                    "-vf",
                    "scale=2:1:flags=neighbor",
                    "-frames:v",
                    "1",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "-",
                ],
                timeout=30,
            )
            self.assertGreater(pixels[0], 180)
            self.assertGreater(pixels[5], 180)

    def test_structured_opacity_preserves_color_during_composition(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_path = root / "opacity.mlt"
            created = create_project(
                {
                    "project_path": str(project_path),
                    "width": 64,
                    "height": 64,
                    "fps_num": 30,
                }
            )
            tracked = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {"op": "add_track", "kind": "video", "name": "Overlay"}
                    ],
                }
            )
            edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": tracked["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 25,
                            "color": "#0000ff",
                        },
                        {
                            "op": "add_generator",
                            "track": "Overlay",
                            "generator": "color",
                            "duration_frames": 25,
                            "color": "#ff0000",
                        },
                        {
                            "op": "split_item",
                            "track": "Overlay",
                            "item_index": 0,
                            "offset_frame": 10,
                        },
                        {
                            "op": "set_clip_opacity",
                            "track": "Overlay",
                            "item_index": 1,
                            "opacity_keyframes": [
                                {"frame": 0, "opacity": 0},
                                {"frame": 14, "opacity": 1},
                            ],
                        },
                    ],
                }
            )
            preview = root / "midpoint.png"
            render_preview(project_path, preview, 17, False)
            red, green, blue = self._preview_pixel(executables.ffmpeg, preview)
            self.assertGreater(red, 100)
            self.assertLess(green, 15)
            self.assertLessEqual(abs(red - blue), 15)

    def test_semantic_animation_and_item_aliases_validate_with_real_mlt(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project_path = root / "semantic-animation.mlt"
            created = create_project(
                {
                    "project_path": str(project_path),
                    "width": 64,
                    "height": 64,
                    "fps_num": 30,
                }
            )
            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "validate": True,
                    "operations": [
                        {"op": "add_track", "kind": "video", "name": "Overlay"},
                        {"op": "add_track", "kind": "audio", "name": "Bed"},
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 30,
                            "color": "#0000ff",
                        },
                        {
                            "op": "add_generator",
                            "track": "Overlay",
                            "generator": "color",
                            "duration_frames": 30,
                            "color": "#ff0000",
                            "as": "hero",
                        },
                        {
                            "op": "add_generator",
                            "track": "Bed",
                            "generator": "tone",
                            "duration_frames": 30,
                            "as": "bed",
                        },
                        {
                            "op": "animate_clip",
                            "item_ref": "@hero",
                            "keyframes": [
                                {
                                    "frame": 0,
                                    "center_x": 0.5,
                                    "center_y": 0.5,
                                    "scale": 1,
                                    "rotation_degrees": 0,
                                    "opacity": 0.25,
                                },
                                {
                                    "frame": 29,
                                    "center_x": 0.5,
                                    "center_y": 0.5,
                                    "scale": 0.5,
                                    "rotation_degrees": 0,
                                    "opacity": 1,
                                },
                            ],
                        },
                        {
                            "op": "animate_clip",
                            "item_ref": "@bed",
                            "keyframes": [
                                {"frame": 0, "volume_db": -24},
                                {"frame": 29, "volume_db": -6},
                            ],
                        },
                    ],
                }
            )
            self.assertRegex(edited["item_bindings"]["hero"], r"^item:[0-9a-f]{24}$")
            self.assertRegex(edited["item_bindings"]["bed"], r"^item:[0-9a-f]{24}$")
            self.assertEqual(
                edited["operation_results"][-2]["channels"],
                ["transform", "opacity"],
            )
            self.assertEqual(edited["operation_results"][-1]["channels"], ["volume"])

            readiness = validate_project({"path": str(project_path)})
            self.assertTrue(readiness["ready"], readiness["checks"])
            preview = root / "semantic-animation.png"
            render_preview(project_path, preview, 29, False)
            red, green, blue = self._preview_pixel(executables.ffmpeg, preview)
            self.assertGreater(red, 40)
            self.assertLess(green, 15)
            self.assertGreater(blue, 120)
            self.assertGreater(blue - red, 50)

    def test_hlg_workflow_and_named_10bit_export_preset(self) -> None:
        executables = discover_executables()
        assert executables.ffmpeg is not None
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            media = root / "source.mp4"
            self._create_media(executables.ffmpeg, media, duration=1)
            project_path = root / "hlg.mlt"
            project = create_project(
                {
                    "project_path": str(project_path),
                    "width": 320,
                    "height": 240,
                    "fps_num": 30,
                    "clips": [{"path": str(media), "out_frame": 2}],
                }
            )
            project = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": project["revision"],
                    "operations": [
                        {
                            "op": "set_color_workflow",
                            "workflow": "hlg",
                            "processing_mode": "Native10Cpu",
                        }
                    ],
                }
            )
            self.assertEqual(
                project["project"]["color_workflow"]["color_transfer"],
                "arib-std-b67",
            )
            output = root / "hlg.mp4"
            job = start_render(
                {
                    "project_path": str(project_path),
                    "output_path": str(output),
                    "preset": "hdr-hlg-hevc",
                    "consumer_properties": {"preset": "ultrafast"},
                }
            )
            deadline = time.time() + 120
            try:
                while time.time() < deadline:
                    result = render_status(job["job_id"])
                    if result["status"] != "running":
                        break
                    time.sleep(0.2)
            finally:
                latest = render_status(job["job_id"])
                if latest["status"] == "running":
                    cancel_render(job["job_id"])
            self.assertEqual(result["status"], "completed", result.get("log_tail"))
            summary = summarize_media(output)
            video = next(
                stream for stream in summary["streams"] if stream["type"] == "video"
            )
            self.assertEqual(video["color_transfer"], "arib-std-b67")
            self.assertGreaterEqual(video["pixel_bit_depth"], 10)
