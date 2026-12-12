from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.project import ProjectDocument


class ClipTimingTests(unittest.TestCase):
    def setUp(self) -> None:
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.path = Path(root.name) / "timing.mlt"
        self.doc = ProjectDocument.new(
            self.path, width=320, height=180, fps_num=30, fps_den=1, title="Timing"
        )

    def reopen(self) -> None:
        self.path.write_bytes(self.doc.to_bytes())
        self.doc = ProjectDocument.load(self.path)

    def test_opacity_edit_preserves_clip_relative_motion_and_audio(self) -> None:
        self.doc.apply_operation(
            dict(op="add_generator", track="V1", generator="color", duration_frames=12)
        )
        target = {"track": "V1", "item_index": 0}
        self.doc.apply_operation(dict(target, op="trim_item", in_frame=3))
        point = dict(center_x=0.5, center_y=0.5, opacity=0.5)
        animated = self.doc.apply_operation(
            dict(
                target,
                op="animate_clip",
                interpolation="discrete",
                keyframes=[
                    dict(point, frame=0, scale=1, rotation_degrees=0, volume_db=0),
                    dict(point, frame=8, scale=2, rotation_degrees=8, volume_db=-8),
                ],
            )
        )
        self.reopen()
        changed = self.doc.apply_operation(
            dict(
                target,
                op="set_clip_opacity",
                interpolation="smooth",
                opacity_keyframes=[dict(frame=0, opacity=0), dict(frame=8, opacity=1)],
            )
        )
        self.reopen()
        self.assertEqual(changed["filter_id"], animated["filter_ids"]["opacity"])
        item = self.doc.snapshot()["tracks"][0]["items"][0]
        transform, opacity, volume = (f["properties"] for f in item["filters"])
        self.assertEqual(
            transform["transition.rect"], "0|=0%/0%:100%x100%;8|=-50%/-50%:200%x200%"
        )
        self.assertEqual(transform["transition.fix_rotate_x"], "0|=0;8|=8")
        self.assertEqual(opacity["alpha"], "0~=0;8~=1")
        self.assertEqual(volume["level"], "0|=0;8|=-8")

    def test_trimming_a_ramp_preserves_partial_frames_when_reversed(self) -> None:
        source = self.path.with_suffix(".mp4")
        source.touch()
        with patch(
            "shotcut_mcp.editing.project_document.probe_media_raw",
            return_value={"format": {"duration": "4"}, "streams": []},
        ):
            self.doc.apply_operation(
                dict(
                    op="add_clip",
                    track="V1",
                    path=str(source),
                    in_frame=10,
                    out_frame=40,
                )
            )
        target = {"track": "V1", "item_index": 0}
        ramp = self.doc.apply_operation(
            dict(
                target,
                op="set_clip_speed_map",
                keyframes=[dict(frame=0, speed=1), dict(frame=4, speed=2)],
            )
        )
        self.assertEqual(ramp["duration_frames"], 17)
        self.doc.apply_operation(dict(target, op="trim_item", edge="start", delta=3))
        self.reopen()
        self.doc.apply_operation(
            dict(
                target,
                op="set_clip_speed_map",
                keyframes=[dict(frame=0, speed=-1), dict(frame=4, speed=-1)],
            )
        )
        self.reopen()
        item = self.doc.snapshot()["tracks"][0]["items"][0]
        self.assertEqual((item["in_frame"], item["out_frame"]), (40, 67))
        self.assertEqual(item["duration_frames"], 28)
