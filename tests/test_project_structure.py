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


def transitions(tree: ET.ElementTree, service: str) -> list[ET.Element]:
    return [
        node
        for node in tree.findall("tractor/transition")
        if node.findtext("property[@name='mlt_service']") == service
    ]


class ProjectStructureTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name).resolve() / "structure.mlt"
        validation = patch(
            "shotcut_mcp.project.validate_project_file", return_value={"valid": True}
        )
        validation.start()
        self.addCleanup(validation.stop)
        create_project(
            {
                "project_path": str(self.path),
                "tracks": [{"kind": "audio"}, {"kind": "video"}, {"kind": "video"}],
            }
        )

    def request(self, *operations: dict) -> dict:
        return {
            "project_path": str(self.path),
            "expected_revision": inspect_project({"path": str(self.path)})["revision"],
            "operations": list(operations),
        }

    def plan_and_reopen(self, *operations: dict) -> dict:
        request = self.request(*operations)
        original = self.path.read_bytes()
        plan = plan_project_edit(request)
        self.assertEqual(self.path.read_bytes(), original)
        saved = edit_project(request)
        self.assertEqual(plan["operation_results"], saved["operation_results"])
        reopened = inspect_project({"path": str(self.path)})
        self.assertEqual(plan["prospective_revision"], reopened["revision"])
        return reopened

    def test_removing_bottom_video_routes_composites_past_audio(self) -> None:
        original = transitions(ET.parse(self.path), "qtblend")
        reopened = self.plan_and_reopen(
            dict(op="move_track", track="A1", before="V1"),
            dict(op="remove_track", track="V1"),
        )
        self.assertEqual([t["name"] for t in reopened["tracks"]], ["A1", "V2", "V3"])
        tree = ET.parse(self.path)
        routes = [
            (
                node.get("id"),
                node.findtext("property[@name='a_track']"),
                node.findtext("property[@name='b_track']"),
                node.findtext("property[@name='disable']"),
            )
            for node in transitions(tree, "qtblend")
        ]
        self.assertEqual(
            routes,
            [
                (original[1].get("id"), "0", "2", "1"),
                (original[2].get("id"), "2", "3", "0"),
            ],
        )
        self.assertCountEqual(
            [
                node.findtext("property[@name='b_track']")
                for node in transitions(tree, "mix")
            ],
            ["1", "2", "3"],
        )

    def test_moving_tracks_preserves_external_composite_and_its_inputs(self) -> None:
        tree = ET.parse(self.path)
        overlay = transitions(tree, "qtblend")[1]
        overlay.remove(overlay.find("property[@name='shotcut:mcpDefault']"))
        overlay.find("property[@name='mlt_service']").text = "movit.overlay"
        ET.SubElement(overlay, "extension", id="editor_state", mode="screen")
        tree.write(self.path)
        self.plan_and_reopen(
            dict(op="move_track", track="V3", before="V1"),
            dict(op="update_track", track="V2", composite=False),
        )
        tree = ET.parse(self.path)
        self.assertEqual(len(transitions(tree, "qtblend")), 2)
        (saved,) = transitions(tree, "movit.overlay")
        self.assertEqual(saved.get("id"), overlay.get("id"))
        self.assertEqual(saved.findtext("property[@name='a_track']"), "2")
        self.assertEqual(saved.findtext("property[@name='b_track']"), "3")
        self.assertEqual(saved.findtext("property[@name='disable']"), "1")
        self.assertEqual(
            saved.find("extension[@id='editor_state']").get("mode"), "screen"
        )

    def test_removing_track_collects_only_its_unshared_producers(self) -> None:
        color = dict(
            op="add_generator", track="V1", generator="color", duration_frames=20
        )
        result = edit_project(self.request(color, color))
        shared, unused = [op["producer_id"] for op in result["operation_results"]]
        tree = ET.parse(self.path)
        track_id = result["project"]["tracks"][1]["track_id"]
        playlist = tree.find(f"playlist[@id='{track_id}']")
        playlist.remove(playlist.find("blank"))
        ET.SubElement(playlist, "entry", {"producer": shared, "in": "2", "out": "6"})
        tree.write(self.path)
        reopened = self.plan_and_reopen(dict(op="remove_track", track="V1"))
        self.assertEqual(reopened["duration_frames"], 5)
        self.assertEqual(reopened["tracks"][0]["items"][0]["producer_id"], shared)
        tree = ET.parse(self.path)
        self.assertIsNotNone(tree.find(f"producer[@id='{shared}']"))
        self.assertIsNone(tree.find(f"producer[@id='{unused}']"))

    def test_moving_filter_to_end_keeps_identity_and_unknown_xml(self) -> None:
        first, second = edit_project(
            self.request(
                dict(op="add_filter", service="brightness", properties={"level": 1}),
                dict(op="add_filter", service="volume"),
            )
        )["operation_results"]
        selected = first["filter_id"]
        xpath = f".//filter[@id='{selected}']"
        xml = ET.parse(self.path)
        ET.SubElement(xml.find(xpath), "extension", owner="editor").text = "keep"
        xml.write(self.path)

        state = self.plan_and_reopen(
            dict(op="move_filter", filter_id=selected),
            dict(op="update_filter", filter_id=selected, properties={"level": None}),
        )
        filters = state["filters"]
        self.assertEqual(
            [f["filter_id"] for f in filters], [second["filter_id"], selected]
        )
        self.assertNotIn("level", filters[1]["properties"])
        self.assertEqual(
            ET.parse(self.path).findtext(f"{xpath}/extension[@owner='editor']"), "keep"
        )

    def test_cross_host_move_rejects_the_entire_batch(self) -> None:
        project, track = edit_project(
            self.request(
                dict(op="add_filter", service="volume"),
                dict(op="add_filter", service="volume", target="track", track="V1"),
            )
        )["operation_results"]
        original = self.path.read_bytes()
        request = self.request(
            dict(op="update_filter", filter_id=project["filter_id"], enabled=False),
            dict(
                op="move_filter",
                filter_id=project["filter_id"],
                before_filter_id=track["filter_id"],
            ),
        )
        for operation in (plan_project_edit, edit_project):
            with self.subTest(operation=operation.__name__):
                with self.assertRaisesRegex(ToolError, "same host") as caught:
                    operation(request)
                self.assertEqual(caught.exception.details["operation_index"], 1)
                self.assertEqual(self.path.read_bytes(), original)

    def test_sparse_marker_ids_survive_removal_and_retiming(self) -> None:
        edit_project(
            self.request(
                dict(op="add_marker", start_frame=0),
                dict(op="add_marker", start_frame=5, text="Point"),
            )
        )
        xml = ET.parse(self.path)
        markers = ".//properties[@name='shotcut:markers']"
        point = xml.find(f"{markers}/properties[@name='1']")
        point.set("name", "7")
        ET.SubElement(point, "property", name="editor:data").text = "keep"
        xml.write(self.path)

        state = self.plan_and_reopen(
            dict(op="remove_marker", marker_id="0"),
            dict(op="update_marker", marker_id="7", start_frame=9),
            dict(op="add_marker", start_frame=10, end_frame=15),
        )
        self.assertEqual(
            [
                (m["marker_id"], m["start_frame"], m["end_frame"])
                for m in state["markers"]
            ],
            [("7", 9, 9), ("8", 10, 15)],
        )
        point_data = f"{markers}/properties[@name='7']/property[@name='editor:data']"
        self.assertEqual(ET.parse(self.path).findtext(point_data), "keep")
