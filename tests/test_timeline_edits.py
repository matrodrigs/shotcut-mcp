from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.errors import ToolError
from shotcut_mcp.project import (
    create_project,
    edit_project,
    inspect_project,
    plan_project_edit,
)


def color(frames: int = 30, track: str = "V1", **options: object) -> dict:
    return {
        "op": "add_generator",
        "generator": "color",
        "track": track,
        "duration_frames": frames,
        **options,
    }


class TimelineEditsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / "timeline.mlt"
        validation = patch(
            "shotcut_mcp.project.validate_project_file", return_value={"valid": True}
        )
        validation.start()
        self.addCleanup(validation.stop)
        create_project({"project_path": str(self.path), "width": 160, "height": 90})

    def inspect(self) -> dict:
        return inspect_project({"path": str(self.path)})

    def edit(self, *operations: dict) -> dict:
        return edit_project(
            {
                "project_path": str(self.path),
                "expected_revision": self.inspect()["revision"],
                "operations": list(operations),
            }
        )["project"]

    def reject(self, *operations: dict) -> None:
        original = self.path.read_bytes()
        with self.assertRaises(ToolError):
            self.edit(*operations)
        self.assertEqual(self.path.read_bytes(), original)

    def plan_and_save(self, operation: dict) -> tuple[dict, dict]:
        arguments = {
            "project_path": str(self.path),
            "expected_revision": self.inspect()["revision"],
            "operations": [operation],
        }
        plan = plan_project_edit(arguments)
        saved = edit_project(arguments)
        self.assertEqual(saved["operation_results"], plan["operation_results"])
        reopened = self.inspect()
        self.assertEqual(reopened["revision"], plan["prospective_revision"])
        return saved["operation_results"][0], reopened

    def test_smpte_times_survive_append_and_frame_rate_change(self) -> None:
        self.edit(color(), color())
        xml = ET.parse(self.path)
        for producer in xml.findall("producer"):
            if producer.get("id") != "black":
                producer.set("in", "00:00:00:00")
                producer.set("out", "00:00:00:29")
                producer.find("property[@name='length']").text = "00:00:01:00"
        for item in xml.findall("playlist[@id='playlist_v1']/entry"):
            item.set("in", "00:00:00:00")
            item.set("out", "00:00:00:29")
        xml.write(self.path)
        self.assertEqual(self.inspect()["duration_frames"], 60)
        state = self.edit(
            color(),
            dict(op="set_profile", frame_rate_num=25, preserve_frame_numbers=True),
            dict(op="add_marker", start_frame=50),
        )
        self.assertEqual(state["profile"]["fps"], 25)
        self.assertEqual(self.inspect()["markers"][0]["start_frame"], 50)
        self.assertEqual(
            [item["duration_frames"] for item in self.inspect()["tracks"][0]["items"]],
            [30, 30, 30],
        )

    def test_unknown_entry_timing_cannot_be_overwritten_or_discarded(self) -> None:
        self.edit(color())
        xml = ET.parse(self.path)
        item = xml.find("playlist[@id='playlist_v1']/entry")
        for invalid in ("unknown", "00:00:00:30", "00:00:00;11"):
            with self.subTest(invalid=invalid):
                item.set("out", invalid)
                xml.write(self.path)
                self.reject(color())

    def test_marker_metadata_preserves_fractional_rate_smpte_times(self) -> None:
        self.edit(
            dict(
                op="set_profile",
                frame_rate_num=30000,
                frame_rate_den=1001,
                preserve_frame_numbers=True,
            ),
            color(60),
            dict(op="add_marker", start_frame=45, end_frame=55),
        )
        xml = ET.parse(self.path)
        marker = ".//properties[@name='shotcut:markers']/properties"
        times = {"start": "00:00:01:15", "end": "00:00:01:25"}
        for name, value in times.items():
            xml.find(f"{marker}/property[@name='{name}']").text = value
        xml.write(self.path)

        update = dict(op="update_marker", marker_id="0")
        result, reopened = self.plan_and_save(
            dict(update, text="Chapter", color="#abcdef")
        )
        saved = ET.parse(self.path)
        for name, value in times.items():
            self.assertEqual(
                saved.findtext(f"{marker}/property[@name='{name}']"), value
            )
        item = reopened["markers"][0]
        self.assertEqual((item["text"], item["color"]), ("Chapter", "#ABCDEF"))
        for state in (item, result["before"], result["after"]):
            self.assertIsNone(state["start_frame"])
            self.assertIsNone(state["end_frame"])
        for field in ("start_frame", "end_frame"):
            with self.subTest(field=field):
                with self.assertRaises(ToolError) as rejected:
                    self.edit({**update, field: 50})
                self.assertEqual(
                    rejected.exception.details["reason"], "unsupported_timecode"
                )
                self.assertEqual(self.inspect()["revision"], reopened["revision"])

    def test_cloned_entries_keep_distinct_xml_ids_on_reopen(self) -> None:
        self.edit(color())
        xml = ET.parse(self.path)
        entry = xml.find("playlist[@id='playlist_v1']/entry")
        entry.set("id", "original")
        ET.SubElement(entry, "extension", id="metadata", value="keep")
        xml.write(self.path)
        self.edit(
            dict(op="insert_gap", position_frame=10, duration_frames=2),
            dict(op="split_item", track="V1", item_index=0, offset_frame=5),
            dict(op="duplicate_item", track="V1", item_index=0),
        )
        self.assertEqual(self.inspect()["duration_frames"], 37)
        entries = ET.parse(self.path).findall("playlist[@id='playlist_v1']/entry")
        self.assertEqual(entries[0].get("id"), "original")
        self.assertEqual(len({item.get("id") for item in entries}), 4)
        self.assertEqual(len({item.find("extension").get("id") for item in entries}), 4)
        self.assertTrue(
            all(item.find("extension").get("value") == "keep" for item in entries)
        )

    def test_set_profile_updates_geometry_and_boolean_scan_mode(self) -> None:
        operation = dict(op="set_profile", preserve_frame_numbers=True)
        profile = self.edit(
            dict(operation, width=1080, height=1920, progressive=False)
        )["profile"]
        self.assertEqual(profile["progressive"], "0")
        self.assertEqual(profile["display_aspect_num"], "9")
        self.assertEqual(profile["display_aspect_den"], "16")
        self.assertEqual(profile["description"], "1080x1920 30.000 fps")
        profile = self.edit(
            dict(
                operation,
                width=720,
                height=576,
                sample_aspect_num=16,
                sample_aspect_den=15,
            )
        )["profile"]
        self.assertEqual(profile["display_aspect_num"], "4")
        self.assertEqual(profile["display_aspect_den"], "3")
        profile = self.edit(
            dict(operation, width=640, display_aspect_num=16, display_aspect_den=9)
        )["profile"]
        self.assertEqual(profile["display_aspect_num"], "16")
        self.assertEqual(profile["display_aspect_den"], "9")

    def test_first_insert_consumes_only_the_technical_blank(self) -> None:
        state = self.edit(color(position_frame=0), color())
        self.assertEqual(state["duration_frames"], 60)
        self.assertEqual(len(state["tracks"][0]["items"]), 2)
        state = self.edit(
            dict(op="add_track", kind="video"),
            color(track="V2", position_frame=3),
            color(track="V2"),
        )
        self.assertEqual(
            [item["duration_frames"] for item in state["tracks"][1]["items"]],
            [3, 30, 30],
        )

    def test_only_real_gaps_shift_annotations_when_removing_an_audio_range(
        self,
    ) -> None:
        self.edit(
            color(60),
            dict(op="add_track", kind="audio", name="A1"),
            dict(op="add_marker", start_frame=15, end_frame=18),
            dict(
                op="set_subtitle_track",
                name="Speech",
                items=[dict(start_ms=1000, end_ms=1500, text="Hello")],
            ),
        )
        remove = dict(
            op="remove_range",
            tracks=["A1"],
            position_frame=0,
            duration_frames=10,
            ripple_markers=True,
            ripple_subtitles=True,
        )
        for gap, srt in (
            (0, "00:00:01,000 --> 00:00:01,500"),
            (3, "00:00:00,900 --> 00:00:01,400"),
        ):
            with self.subTest(gap=gap):
                if gap:
                    self.edit(
                        dict(
                            op="insert_gap",
                            tracks=["A1"],
                            position_frame=0,
                            duration_frames=gap,
                        )
                    )
                result, reopened = self.plan_and_save(remove)
                self.assertEqual(result["removed_range_frames"], gap)
                self.assertEqual(result["track_count"], int(gap > 0))
                tracks = {t["name"]: t["duration_frames"] for t in reopened["tracks"]}
                self.assertEqual(tracks, {"A1": 0, "V1": 60})
                self.assertIn(srt, reopened["subtitles"][0]["srt"])
                marker = reopened["markers"][0]
                self.assertEqual(
                    (marker["start_frame"], marker["end_frame"]), (15 - gap, 18 - gap)
                )

    def test_range_edits_resolve_track_aliases_once_and_clip_to_each_track(
        self,
    ) -> None:
        state = self.edit(
            color(60), dict(op="add_track", kind="video"), color(35, "V2")
        )
        selectors = ["V1", state["tracks"][0]["track_id"], "V2"]
        state = self.edit(
            dict(
                op="remove_range",
                tracks=selectors,
                position_frame=30,
                duration_frames=10,
            )
        )
        self.assertEqual([t["duration_frames"] for t in state["tracks"]], [50, 30])
        for ripple in (True, False):
            state = self.edit(
                dict(
                    op="remove_range",
                    position_frame=100,
                    duration_frames=20,
                    ripple=ripple,
                )
            )
            self.assertEqual([t["duration_frames"] for t in state["tracks"]], [50, 30])
        state = self.edit(
            dict(
                op="insert_gap", tracks=selectors, position_frame=10, duration_frames=3
            )
        )
        self.assertEqual([t["duration_frames"] for t in state["tracks"]], [53, 33])

    def test_range_removal_cleans_only_unreferenced_media(self) -> None:
        media = self.path.parent / "source.mp4"
        media.touch()
        with patch(
            "shotcut_mcp.project_document.probe_media_raw",
            return_value={"format": {"duration": "2"}, "streams": []},
        ):
            self.edit(dict(op="add_clip", track="V1", path=str(media)), color())
        state = self.edit(
            dict(op="remove_range", position_frame=10, duration_frames=10)
        )
        self.assertEqual(len(state["resources"]), 1)
        state = self.edit(dict(op="remove_range", position_frame=0, duration_frames=50))
        self.assertEqual(state["resources"], [])
        self.assertEqual(state["duration_frames"], 30)

    def test_non_ripple_absolute_trim_compensates_both_edges(self) -> None:
        self.edit(color(), color())
        trim = dict(op="trim_item", track="V1", item_index=0, ripple=False)
        state = self.edit(dict(trim, in_frame=5, out_frame=14))
        self.assertEqual(
            [i["duration_frames"] for i in state["tracks"][0]["items"]],
            [5, 10, 15, 30],
        )
        state = self.edit(dict(trim, item_index=1, in_frame=0, out_frame=29))
        self.assertEqual(
            [i["duration_frames"] for i in state["tracks"][0]["items"]], [30, 30]
        )

    def test_ripple_trim_respects_the_target_lock_and_marker_intervals(self) -> None:
        self.edit(
            color(),
            color(),
            dict(op="update_track", track="V1", locked=True),
            dict(op="add_marker", start_frame=25, end_frame=32),
            dict(op="add_marker", start_frame=18, end_frame=20),
            dict(op="add_marker", start_frame=28),
        )
        trim = dict(
            op="trim_item",
            track="V1",
            item_index=0,
            edge="end",
            delta=-10,
            ripple_scope="all_unlocked",
            ripple_markers=True,
        )
        self.reject(trim)
        state = self.edit(dict(op="update_track", track="V1", locked=False), trim)
        self.assertEqual(
            [(m["start_frame"], m["end_frame"]) for m in state["markers"]],
            [(20, 22), (18, 20), (20, 20)],
        )
        state = self.edit(dict(trim, delta=10))
        self.assertEqual(
            [(m["start_frame"], m["end_frame"]) for m in state["markers"]],
            [(30, 32), (18, 20), (30, 30)],
        )

    def test_transition_cannot_be_detached_by_a_splice_or_trim(self) -> None:
        self.edit(
            color(),
            color(),
            dict(op="add_transition", track="V1", left_item_index=0, duration_frames=5),
        )
        for op in (
            dict(op="remove_item", track="V1", item_index=0, ripple=True),
            dict(op="remove_range", position_frame=30, duration_frames=10),
            dict(op="remove_range", position_frame=5, duration_frames=20),
            dict(op="insert_gap", position_frame=25, duration_frames=5),
            dict(op="trim_item", track="V1", item_index=0, edge="end", delta=-1),
            color(5, position_frame=25, mode="overwrite"),
        ):
            with self.subTest(op=op):
                self.reject(op)
        state = self.edit(dict(op="remove_transition", track="V1", item_index=1))
        self.assertEqual(state["duration_frames"], 60)

    def test_constant_speed_respects_prior_trim_split_and_relink(self) -> None:
        first = self.path.parent / "first.mp4"
        second = self.path.parent / "second.mp4"
        first.touch()
        second.touch()
        with patch(
            "shotcut_mcp.project_document.probe_media_raw",
            return_value={"format": {"duration": "4"}, "streams": []},
        ):
            self.edit(dict(op="add_clip", track="V1", path=str(first)))
        speed = dict(op="set_clip_speed", track="V1", item_index=0)
        state = self.edit(
            dict(speed, speed=2),
            dict(op="split_item", track="V1", item_index=0, offset_frame=30),
            dict(speed, speed=1, item_index=1),
        )
        self.assertEqual(state["duration_frames"], 90)
        self.assertEqual(state["tracks"][0]["items"][1]["in_frame"], 60)
        state = self.edit(
            {"op": "relink_media", "from": first.as_posix(), "to": str(second)},
            dict(speed, speed=-1),
            dict(op="trim_item", track="V1", item_index=0, edge="start", delta=5),
            dict(speed, speed=1),
        )
        self.assertEqual(
            {item["decoded_resource"] for item in state["resources"]},
            {second.as_posix()},
        )
        self.assertNotIn(first.as_posix(), self.path.read_text(encoding="utf-8"))
        item = state["tracks"][0]["items"][0]
        self.assertEqual((item["in_frame"], item["out_frame"]), (0, 54))

    def test_constant_speed_preserves_a_partial_last_frame(self) -> None:
        source = self.path.parent / "video.mp4"
        source.touch()
        with patch(
            "shotcut_mcp.project_document.probe_media_raw",
            return_value={"format": {"duration": "4"}, "streams": []},
        ):
            self.edit(
                dict(
                    op="add_clip",
                    track="V1",
                    path=str(source),
                    in_frame=4,
                    out_frame=34,
                )
            )
        speed = dict(op="set_clip_speed", track="V1", item_index=0)
        for factor in (2, -1, -1.1, 1):
            state = self.edit(dict(speed, speed=factor))
        item = state["tracks"][0]["items"][0]
        self.assertEqual((item["in_frame"], item["out_frame"]), (4, 34))
