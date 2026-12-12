from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from shotcut_mcp.platform import discover_executables, render_preview
from shotcut_mcp.project import create_project, edit_project, inspect_project


@unittest.skipUnless(
    os.environ.get("SHOTCUT_MCP_INTEGRATION") == "1", "real Shotcut integration"
)
class TimelineIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / "timeline.mlt"
        ffmpeg = discover_executables().ffmpeg
        self.assertIsNotNone(ffmpeg)
        self.ffmpeg = str(ffmpeg)

    def create(self, **options: object) -> None:
        create_project(
            dict(
                project_path=str(self.path), width=64, height=64, fps_num=30, **options
            )
        )

    def edit(self, *operations: dict) -> dict:
        return edit_project(
            {
                "project_path": str(self.path),
                "expected_revision": inspect_project({"path": str(self.path)})[
                    "revision"
                ],
                "operations": list(operations),
            }
        )["project"]

    def check_color(self, frame: int, expected: str) -> None:
        preview = self.path.with_suffix(".png")
        render_preview(self.path, preview, frame, True)
        rgb = subprocess.run(
            [
                self.ffmpeg,
                "-v",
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
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
        self.assertEqual(len(rgb), 3)
        for channel, value in enumerate(rgb):
            self.assertAlmostEqual(
                value,
                255 if channel == {"red": 0, "green": 1, "blue": 2}[expected] else 0,
                delta=5,
                msg=(frame, expected, tuple(rgb)),
            )

    def test_moving_bottom_track_recomposes_the_video_stack(self) -> None:
        self.create(tracks=[{"kind": "video"}, {"kind": "video"}])
        self.edit(
            *(
                dict(
                    op="add_generator",
                    track=track,
                    generator="color",
                    color=color,
                    duration_frames=30,
                )
                for track, color in (
                    ("V1", "#ff0000"),
                    ("V2", "#00ff00"),
                    ("V3", "#0000ff"),
                )
            )
        )
        self.check_color(1, "blue")
        self.edit(dict(op="move_track", track="V3", before="V1"))
        self.check_color(1, "green")
        self.edit(dict(op="move_track", track="V2", before="V3"))
        self.check_color(1, "red")

    def test_smpte_entries_retain_their_frames_after_append(self) -> None:
        self.create()
        generator = dict(
            op="add_generator", track="V1", generator="color", duration_frames=30
        )
        self.edit(
            dict(generator, color="#ff0000", position_frame=0),
            dict(generator, color="#0000ff"),
        )
        xml = ET.parse(self.path)
        for producer in xml.findall("producer"):
            if producer.get("id") != "black":
                producer.set("in", "00:00:00:00")
                producer.set("out", "00:00:00:29")
                producer.find("property[@name='length']").text = "00:00:01:00"
        for item in xml.findall("playlist[@id='playlist_v1']/entry"):
            item.set("in", "00:00:00:00")
            item.set("out", "00:00:00:29")
        xml.write(self.path, encoding="utf-8", xml_declaration=True)
        state = self.edit(dict(generator, color="#00ff00"))
        self.assertEqual(state["duration_frames"], 90)
        self.check_color(29, "red")
        self.check_color(30, "blue")
        self.check_color(60, "green")

    def test_constant_reverse_and_split_keep_only_the_selected_source_frames(
        self,
    ) -> None:
        media = self.path.with_suffix(".mp4")
        subprocess.run(
            [
                self.ffmpeg,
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
                "-threads",
                "1",
                str(media),
            ],
            check=True,
            capture_output=True,
            timeout=30,
        )
        self.create(clips=[{"path": str(media), "in_frame": 5, "out_frame": 34}])
        speed = dict(op="set_clip_speed", track="V1", item_index=0)
        self.edit(dict(speed, speed=-1))
        self.check_color(0, "red")
        self.check_color(29, "red")

        self.path = self.path.with_name("split.mlt")
        self.create(clips=[{"path": str(media)}])
        self.edit(
            dict(speed, speed=2),
            dict(op="split_item", track="V1", item_index=0, offset_frame=30),
        )
        replacement = media.with_name("moved.mp4")
        media.rename(replacement)
        state = self.edit(
            {"op": "relink_media", "from": media.as_posix(), "to": str(replacement)},
            dict(speed, speed=1, item_index=1),
        )
        self.assertEqual(state["duration_frames"], 90)
        self.assertEqual(state["missing_resources"], [])
        self.check_color(29, "red")
        self.check_color(30, "blue")
        self.check_color(89, "blue")
