from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.protocol import schema_errors
from shotcut_mcp.server import handle_request


def call(name: str, **arguments: object) -> dict:
    return handle_request(
        {
            "jsonrpc": "2.0",
            "method": "tools/call",
            "id": 1,
            "params": {"name": name, "arguments": arguments},
        }
    )


def operation_schema(name: str) -> dict:
    reply = call("shotcut_capabilities", operation=name)
    return reply["result"]["structuredContent"]["operations"][name]["schema"]


class EditContractTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = str(Path(directory.name) / "project.mlt")

    def test_exclusion_only_rejects_the_complete_set_of_required_fields(self) -> None:
        schema = {"not": {"required": ["left", "right"]}}
        for value in ({}, {"left": 0}, {"right": False}):
            self.assertFalse(schema_errors(value, schema))
        error = schema_errors({"left": 0, "right": False}, schema)[0]
        self.assertIn("left", error)
        self.assertIn("right", error)

    def assert_rejected(self, operation: dict) -> None:
        schema = operation_schema(operation["op"])
        self.assertTrue(schema_errors(operation, schema))
        for tool in ("plan_project_edit", "edit_project"):
            with self.subTest(tool=tool):
                reply = call(
                    tool,
                    project_path=self.path,
                    expected_revision="a" * 64,
                    operations=[operation],
                )
                self.assertEqual(reply["error"]["code"], -32602)
                self.assertIn("$.operations[0]", str(reply["error"]["data"]))

    def test_filter_target_requires_exactly_its_own_selector(self) -> None:
        base = dict(op="add_filter", service="brightness")
        for selector in (
            dict(target="project", track="V1"),
            dict(target="project", item_ref="@intro"),
            dict(target="track"),
            dict(target="track", track="V1", item_index=0),
            dict(target="clip"),
            dict(target="clip", track="V1"),
            dict(target="clip", item_ref="@intro", item_index=0),
            dict(target="clip", item_ref="@intro", track="V1", item_index=0),
        ):
            with self.subTest(selector=selector):
                self.assert_rejected({**base, **selector})

    def test_mutating_a_capability_result_cannot_relax_later_validation(self) -> None:
        schema = operation_schema("add_clip")
        schema["properties"]["image_duration_seconds"]["minimum"] = 0
        self.assert_rejected(
            dict(op="add_clip", track="V1", path="frame.png", image_duration_seconds=0)
        )

    def test_project_track_and_clip_filters_can_be_planned_and_saved(self) -> None:
        with patch(
            "shotcut_mcp.project.validate_project_file",
            return_value={"valid": True, "return_code": 0, "diagnostic": None},
        ):
            path = self.path
            created = call("create_project", project_path=path)["result"][
                "structuredContent"
            ]
            operations = [
                {
                    "op": "add_generator",
                    "track": "V1",
                    "generator": "color",
                    "duration_frames": 30,
                    "as": "intro",
                },
                *(
                    dict(op="add_filter", service="brightness", **selector)
                    for selector in (
                        dict(target="project"),
                        dict(target="track", track="V1"),
                        dict(target="clip", item_ref="@intro"),
                        dict(target="clip", track="V1", item_index=0),
                    )
                ),
            ]
            for tool in ("plan_project_edit", "edit_project"):
                result = call(
                    tool,
                    project_path=path,
                    expected_revision=created["revision"],
                    operations=operations,
                )["result"]
                self.assertFalse(result["isError"], result)
                targets = [
                    item["target"]
                    for item in result["structuredContent"]["operation_results"][1:]
                ]
                self.assertEqual(targets, ["project", "track", "clip", "clip"])
            reopened = call("inspect_project", path=path)["result"]["structuredContent"]
            self.assertEqual(
                reopened["revision"], result["structuredContent"]["revision"]
            )
            filter_id = result["structuredContent"]["operation_results"][1]["filter_id"]
            update = dict(op="update_filter", filter_id=filter_id)
            response = call(
                "plan_project_edit",
                project_path=path,
                expected_revision=reopened["revision"],
                operations=[
                    dict(update, enabled=False, properties={}),
                    dict(update, in_frame=0, properties={}),
                    dict(update, properties={"level": None}),
                    dict(
                        op="set_profile", preserve_frame_numbers=True, progressive=False
                    ),
                ],
            )["result"]
            self.assertFalse(response["isError"], response)
            self.assertTrue(response["structuredContent"]["changed"])

    def test_native_properties_cannot_override_options_or_stringify_objects(
        self,
    ) -> None:
        generator = dict(
            op="add_generator",
            track="V1",
            generator="text",
            text="A",
            duration_frames=12,
        )
        effect = dict(op="add_filter", target="project", service="brightness")
        for operation in (
            dict(effect, properties={"level": None}),
            dict(effect, properties={"mlt_service": "volume"}),
            dict(effect, shotcut_filter="one", properties={"shotcut:filter": "other"}),
            dict(
                op="update_filter",
                filter_id="filter0",
                enabled=True,
                properties={"disable": 1},
            ),
            dict(generator, properties={"argument": "B"}),
            dict(generator, properties={"size": None}),
            dict(generator, properties={"size": []}),
            dict(generator, properties={"font": {"size": 12}}),
            dict(
                op="set_subtitle_track",
                name="EN",
                items=[],
                burn_in=True,
                style={"font": []},
            ),
        ):
            with self.subTest(operation=operation):
                self.assert_rejected(operation)

    def test_clip_endpoints_use_a_single_unit_each_in_creation_and_edits(self) -> None:
        catalog = handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        creation = next(
            tool["inputSchema"]
            for tool in catalog["result"]["tools"]
            if tool["name"] == "create_project"
        )
        clip = dict(path="media.mp4", in_frame=12, out_seconds=2.5)
        self.assertFalse(
            schema_errors(dict(project_path="sample.mlt", clips=[clip]), creation)
        )
        self.assertFalse(
            schema_errors(
                dict(op="add_clip", track="V1", **clip), operation_schema("add_clip")
            )
        )
        for extras in (
            dict(in_seconds=0),
            dict(out_frame=30),
            dict(image_duration_seconds=0),
            dict(out_seconds=0),
        ):
            with self.subTest(extras=extras):
                invalid = {**clip, **extras}
                self.assert_rejected(dict(op="add_clip", track="V1", **invalid))
                arguments = dict(project_path=self.path, clips=[invalid])
                self.assertTrue(schema_errors(arguments, creation))
                self.assertEqual(
                    call("create_project", **arguments)["error"]["code"], -32602
                )

    def test_inapplicable_options_and_empty_updates_are_rejected_before_loading(
        self,
    ) -> None:
        generator = dict(op="add_generator", track="V1", duration_frames=20)
        cut = dict(op="remove_range", position_frame=0, duration_frames=2)
        for operation in (
            dict(generator, generator="text"),
            dict(generator, generator="text", text=""),
            dict(generator, generator="color", text="ignored"),
            dict(generator, generator="tone", color="#ffffff"),
            dict(generator, generator="noise", frequency=440),
            dict(generator, generator="color", properties={"size": 24}),
            dict(op="set_color_workflow", workflow="hlg", colorspace=709),
            dict(op="set_color_workflow", workflow="pq", processing_mode="Native8Cpu"),
            dict(op="set_color_workflow", workflow="sdr", colorspace=2020),
            dict(op="set_profile", preserve_frame_numbers=False, width=1280),
            dict(op="set_profile", preserve_frame_numbers=True),
            dict(op="update_track", track="V1"),
            dict(op="update_filter", filter_id="filter0"),
            dict(op="update_filter", filter_id="filter0", properties={}),
            dict(op="update_filter", filter_id="filter0", properties={"value": []}),
            dict(op="add_filter", target="project", service="invalid service"),
            dict(
                op="add_filter",
                target="project",
                service="brightness",
                properties={str(i): i for i in range(201)},
            ),
            dict(op="update_marker", marker_id="0", color="blue"),
            dict(
                op="set_subtitle_track",
                name="EN",
                items=[],
                burn_in=False,
                style={"size": 24},
            ),
            dict(cut, tracks="V1"),
            dict(cut, tracks=[]),
            dict(cut, ripple=False, ripple_subtitles=True),
            dict(
                op="trim_item",
                item_ref="@intro",
                in_frame=3,
                ripple_scope="all_unlocked",
            ),
            dict(
                op="trim_item",
                item_ref="@intro",
                edge="end",
                delta=2,
                ripple=False,
                ripple_markers=True,
            ),
        ):
            with self.subTest(operation=operation):
                self.assert_rejected(operation)
