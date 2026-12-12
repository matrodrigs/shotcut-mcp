from __future__ import annotations

import os
import shutil
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp import project as project_module
from shotcut_mcp.errors import ToolError
from shotcut_mcp.infrastructure.path_policy import project_network_resources
from shotcut_mcp.media.analysis import shotcut_file_hash
from shotcut_mcp.project import (
    ProjectDocument,
    create_project,
    diagnose_missing_media,
    edit_project,
    inspect_project,
    plan_project_edit,
    render_project_contact_sheet,
)
from tests.media.preview_fixture import preview_runtime


class ProjectFeatureTests(unittest.TestCase):
    def test_reverse_map_reaching_source_zero_is_rejected_without_changing_project(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            path = Path(directory) / "reverse.mlt"
            media = Path(directory) / "source.mp4"
            media.touch()
            state = create_project(
                {"project_path": str(path), "clips": [{"path": str(media)}]}
            )
            before = path.read_bytes()
            with self.assertRaises(ToolError) as caught:
                edit_project(
                    {
                        "project_path": str(path),
                        "expected_revision": state["revision"],
                        "operations": [
                            {
                                "op": "set_clip_speed_map",
                                "track": "V1",
                                "item_index": 0,
                                "keyframes": [
                                    {"frame": 0, "speed": -1},
                                    {"frame": 10, "speed": -1},
                                ],
                            }
                        ],
                    }
                )
            self.assertEqual(
                caught.exception.code, "speed_map_reverse_boundary_unsupported"
            )
            self.assertEqual(path.read_bytes(), before)

    def test_speed_map_serialization_retains_the_requested_precision(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            path = Path(directory) / "precision.mlt"
            media = Path(directory) / "source.mp4"
            media.touch()
            state = create_project(
                {"project_path": str(path), "clips": [{"path": str(media)}]}
            )
            operation = {
                "op": "set_clip_speed_map",
                "track": "V1",
                "item_index": 0,
                "keyframes": [
                    {"frame": 0, "speed": 1.499999},
                    {"frame": 10, "speed": 1.499999},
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
                self.assertEqual(state["project"]["duration_frames"], 201)
                serialized = state["project"]["links"][0]["properties"]["speed_map"]
                self.assertEqual(
                    float(serialized.split(";")[0].split("=")[1]), 1.499999
                )

    def test_speed_map_keeps_partial_source_frame_and_rejects_unknown_provenance(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            path = Path(directory) / "map.mlt"
            media = Path(directory) / "clip.mp4"
            media.touch()
            state = create_project(
                {"project_path": str(path), "clips": [{"path": str(media)}]}
            )
            operation = {
                "op": "set_clip_speed_map",
                "track": "V1",
                "item_index": 0,
                "keyframes": [{"frame": 0, "speed": 1.1}, {"frame": 10, "speed": 1.1}],
            }
            for _ in range(3):
                state = edit_project(
                    {
                        "project_path": str(path),
                        "expected_revision": state["revision"],
                        "operations": [operation],
                    }
                )
                self.assertEqual(state["project"]["duration_frames"], 273)
            tree = ET.parse(path)
            link = tree.find(".//link")
            assert link is not None
            for prop in list(link):
                if prop.get("name", "").startswith("shotcut:mcp"):
                    link.remove(prop)
            tree.write(path)
            before = path.read_bytes()
            with self.assertRaises(ToolError) as caught:
                edit_project(
                    {
                        "project_path": str(path),
                        "expected_revision": ProjectDocument.load(path).snapshot()[
                            "revision"
                        ],
                        "operations": [operation],
                    }
                )
            self.assertEqual(caught.exception.code, "speed_map_source_range_unknown")
            self.assertEqual(path.read_bytes(), before)

    def test_speed_map_replacement_preserves_source_range_after_trim_and_split(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            media = root / "clip.mp4"
            media.touch()
            for direction in (1, -1):
                with self.subTest(direction=direction):
                    path = root / f"map-{direction}.mlt"
                    state = create_project(
                        {"project_path": str(path), "clips": [{"path": str(media)}]}
                    )

                    def apply(
                        operations: list[dict[str, object]], project_path: Path = path
                    ) -> dict[str, object]:
                        nonlocal state
                        state = edit_project(
                            {
                                "project_path": str(project_path),
                                "expected_revision": state["revision"],
                                "operations": operations,
                            }
                        )
                        return state

                    def speed(value: int, index: int = 0) -> dict[str, object]:
                        return {
                            "op": "set_clip_speed_map",
                            "track": "V1",
                            "item_index": index,
                            "keyframes": [
                                {"frame": 0, "speed": value},
                                {"frame": 10, "speed": value},
                            ],
                        }

                    for _ in range(2):
                        apply([speed(2 * direction)])
                        self.assertEqual(state["project"]["duration_frames"], 150)
                    apply(
                        [
                            {
                                "op": "trim_item",
                                "track": "V1",
                                "item_index": 0,
                                "edge": "start",
                                "delta": 10,
                            },
                            {
                                "op": "trim_item",
                                "track": "V1",
                                "item_index": 0,
                                "edge": "end",
                                "delta": -10,
                            },
                            {
                                "op": "split_item",
                                "track": "V1",
                                "item_index": 0,
                                "offset_frame": 65,
                            },
                        ]
                    )
                    apply([speed(direction, 0), speed(direction, 1)])
                    self.assertEqual(
                        [
                            item["duration_frames"]
                            for item in state["project"]["tracks"][0]["items"]
                        ],
                        [130, 130],
                    )
                    apply([speed(-direction, 0), speed(-direction, 1)])
                    self.assertEqual(
                        [
                            item["duration_frames"]
                            for item in state["project"]["tracks"][0]["items"]
                        ],
                        [130, 130],
                    )

    def test_transition_edits_preserve_references_to_surviving_clips(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "refs.mlt"
            created = create_project({"project_path": str(path)})
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "color": color,
                            "duration_frames": 100,
                        }
                        for color in ("#ff0000", "#0000ff")
                    ],
                }
            )
            left, right = state["project"]["tracks"][0]["items"]
            original = path.read_bytes()
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {
                            "op": "add_transition",
                            "item_ref": left["item_ref"],
                            "duration_frames": 10,
                        },
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "item_ref": right["item_ref"],
                            "service": "brightness",
                        },
                    ],
                }
            )
            self.assertEqual(
                len(state["project"]["tracks"][0]["items"][2]["filters"]), 1
            )
            # Removal requires the original shared transition sources; a clip-local
            # filter intentionally isolates its producer. Exercise removal separately.
            path.write_bytes(original)
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": ProjectDocument.load(path).snapshot()[
                        "revision"
                    ],
                    "operations": [
                        {
                            "op": "add_transition",
                            "item_ref": left["item_ref"],
                            "duration_frames": 10,
                        }
                    ],
                }
            )
            left, transition, right = state["project"]["tracks"][0]["items"]
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {"op": "remove_transition", "item_ref": transition["item_ref"]},
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "item_ref": left["item_ref"],
                            "service": "brightness",
                        },
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "item_ref": right["item_ref"],
                            "service": "volume",
                        },
                    ],
                }
            )
            items = state["project"]["tracks"][0]["items"]
            self.assertEqual([item["duration_frames"] for item in items], [100, 100])
            self.assertEqual([len(item["filters"]) for item in items], [1, 1])

    def test_update_track_accepts_its_current_name_but_rejects_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "tracks.mlt"
            state = create_project({"project_path": str(path)})
            state = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": state["revision"],
                    "operations": [
                        {
                            "op": "update_track",
                            "track": "V1",
                            "name": "V1",
                            "muted": True,
                        },
                        {"op": "add_track", "kind": "video", "name": "V2"},
                    ],
                }
            )
            self.assertEqual(state["project"]["tracks"][0]["properties"]["hide"], "2")
            with self.assertRaisesRegex(ToolError, "already exists"):
                edit_project(
                    {
                        "project_path": str(path),
                        "expected_revision": state["revision"],
                        "operations": [
                            {"op": "update_track", "track": "V1", "name": "V2"}
                        ],
                    }
                )

    def setUp(self) -> None:
        validation = patch(
            "shotcut_mcp.project.validate_project_file", return_value={"valid": True}
        )
        validation.start()
        self.addCleanup(validation.stop)

    @staticmethod
    def _media_patch() -> object:
        return patch(
            "shotcut_mcp.editing.project_document.probe_media_raw",
            return_value={"format": {"duration": "10"}, "streams": []},
        )

    def test_new_projects_use_canonical_processing_mode_and_semantic_hdr(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "color.mlt"
            created = create_project({"project_path": str(path)})
            self.assertEqual(
                created["project"]["color_workflow"]["processing_mode"],
                "Native8Cpu",
            )
            changed = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": created["revision"],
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
                changed["project"]["color_workflow"],
                {
                    "processing_mode": "Native10Cpu",
                    "color_transfer": "arib-std-b67",
                    "colorspace": "2020",
                    "dynamic_range": "hlg",
                },
            )

    def test_validate_project_combines_mlt_resources_and_required_services(
        self,
    ) -> None:
        fixture = (
            Path(__file__).resolve().parents[1]
            / "fixtures/shotcut-26.6/multitrack-ripple.mlt"
        )
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "project.mlt"
            shutil.copy2(fixture, project_path)

            def services(kind: str) -> dict[str, object]:
                available = {
                    "producer": ["color", "avformat-novalidate"],
                    "filter": [],
                    "transition": [],
                    "consumer": [],
                    "link": [],
                }
                return {
                    "kind": kind,
                    "count": len(available[kind]),
                    "services": available[kind],
                }

            with patch(
                "shotcut_mcp.project.list_services", side_effect=services, create=True
            ):
                result = project_module.validate_project({"path": str(project_path)})

        self.assertTrue(result["valid"])
        self.assertFalse(result["ready"])
        self.assertEqual(result["checks"]["resources"]["status"], "failed")
        self.assertEqual(
            result["checks"]["resources"]["missing_resources"],
            [str((project_path.parent / "missing.mp4").resolve())],
        )
        self.assertEqual(result["checks"]["mlt_services"]["status"], "failed")
        self.assertEqual(
            result["checks"]["mlt_services"]["missing"],
            {"filter": ["fixture_missing_filter"]},
        )
        self.assertEqual(
            result["checks"]["mlt_services"]["required"]["producer"],
            ["avformat-novalidate", "color"],
        )

    def test_constant_and_same_direction_speed_maps_use_owned_mlt_primitives(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"media")
            path = root / "speed.mlt"
            created = create_project(
                {"project_path": str(path), "clips": [{"path": str(media)}]}
            )
            sped = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "set_clip_speed",
                            "track": "V1",
                            "item_index": 0,
                            "speed": 2,
                            "pitch_compensation": True,
                        }
                    ],
                }
            )
            self.assertEqual(
                sped["project"]["tracks"][0]["items"][0]["duration_frames"], 150
            )
            producer_id = sped["project"]["tracks"][0]["items"][0]["producer_id"]
            producer = ProjectDocument.load(path).id_map()[producer_id]
            props = {
                item.get("name"): item.text for item in producer.findall("property")
            }
            self.assertEqual(props["mlt_service"], "timewarp")
            self.assertEqual(props["warp_speed"], "2")

            # A fresh source proves timeremap without speculatively merging timewarp.
            second_path = root / "ramp.mlt"
            second = create_project(
                {"project_path": str(second_path), "clips": [{"path": str(media)}]}
            )
            ramped = edit_project(
                {
                    "project_path": str(second_path),
                    "expected_revision": second["revision"],
                    "operations": [
                        {
                            "op": "set_clip_speed_map",
                            "track": "V1",
                            "item_index": 0,
                            "keyframes": [
                                {"frame": 0, "speed": 1},
                                {"frame": 100, "speed": 2},
                            ],
                        }
                    ],
                }
            )
            # MLT sums speeds at each frame: the first 100 consume 149.5 source
            # frames, so another 76 frames at 2x are needed to cover the source.
            self.assertEqual(ramped["operation_results"][0]["duration_frames"], 176)
            document = ProjectDocument.load(second_path)
            producer_id = ramped["project"]["tracks"][0]["items"][0]["producer_id"]
            chain = document.id_map()[producer_id]
            self.assertEqual(chain.tag, "chain")
            self.assertEqual(
                next(
                    prop.text
                    for prop in chain.find("link").findall("property")
                    if prop.get("name") == "speed_map"
                ),
                "0=1;100=2",
            )

            reverse_path = root / "reverse-ramp.mlt"
            reverse = create_project(
                {"project_path": str(reverse_path), "clips": [{"path": str(media)}]}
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
                                {"frame": 100, "speed": -2},
                            ],
                        }
                    ],
                }
            )
            self.assertEqual(reverse["operation_results"][0]["duration_frames"], 175)
            document = ProjectDocument.load(reverse_path)
            reverse_item = reverse["project"]["tracks"][0]["items"][0]
            chain = document.id_map()[reverse_item["producer_id"]]
            link = chain.find("link")
            assert link is not None
            self.assertEqual(chain.get("in"), "0")
            self.assertEqual(chain.get("out"), "473")
            self.assertEqual(link.get("in"), "299")
            self.assertEqual(reverse_item["in_frame"], 299)
            self.assertEqual(reverse_item["out_frame"], 473)
            self.assertEqual(
                next(
                    prop.text
                    for prop in link.findall("property")
                    if prop.get("name") == "speed_map"
                ),
                "0=-1;100=-2",
            )

            with self.assertRaisesRegex(ToolError, "same playback direction"):
                edit_project(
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
                                    {"frame": 100, "speed": 1},
                                ],
                            }
                        ],
                    }
                )

    def test_slide_and_non_ripple_trim_preserve_total_duration(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"media")
            path = root / "timeline.mlt"
            created = create_project({"project_path": str(path)})
            clips = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_clip",
                            "track": "V1",
                            "path": str(media),
                            "in_frame": 50,
                            "out_frame": 99,
                        }
                        for _ in range(3)
                    ],
                }
            )
            slid = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": clips["revision"],
                    "operations": [
                        {
                            "op": "slide_item",
                            "track": "V1",
                            "item_index": 1,
                            "delta": 10,
                        }
                    ],
                }
            )
            self.assertEqual(slid["project"]["duration_frames"], 150)
            items = slid["project"]["tracks"][0]["items"]
            self.assertEqual([item["duration_frames"] for item in items], [60, 50, 40])

            trimmed = edit_project(
                {
                    "project_path": str(path),
                    "expected_revision": slid["revision"],
                    "operations": [
                        {
                            "op": "trim_item",
                            "track": "V1",
                            "item_index": 2,
                            "edge": "end",
                            "delta": -10,
                            "ripple": False,
                        }
                    ],
                }
            )
            self.assertEqual(trimmed["project"]["duration_frames"], 150)
            self.assertEqual(
                trimmed["project"]["tracks"][0]["items"][-1]["type"], "gap"
            )

    def test_ripple_trim_updates_all_unlocked_tracks_and_preserves_fixture_xml(
        self,
    ) -> None:
        fixture = (
            Path(__file__).resolve().parents[1]
            / "fixtures/shotcut-26.6/multitrack-ripple.mlt"
        )
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "project.mlt"
            shutil.copy2(fixture, project_path)
            snapshot = ProjectDocument.load(project_path).snapshot()
            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": snapshot["revision"],
                    "operations": [
                        {
                            "op": "trim_item",
                            "track": "V1",
                            "item_index": 0,
                            "edge": "end",
                            "delta": -10,
                            "ripple": True,
                            "ripple_scope": "all_unlocked",
                            "ripple_markers": True,
                        }
                    ],
                }
            )

            tracks = {track["name"]: track for track in edited["project"]["tracks"]}
            self.assertEqual(tracks["V1"]["duration_frames"], 50)
            self.assertEqual(tracks["A1"]["duration_frames"], 50)
            self.assertEqual(tracks["V2"]["duration_frames"], 60)
            self.assertEqual(edited["project"]["markers"][0]["start_frame"], 50)
            self.assertEqual(edited["operation_results"][0]["ripple_track_count"], 1)

            root = ET.parse(project_path).getroot()
            tractor = root.find("tractor[@id='tractor0']")
            producer = root.find("producer[@id='media_v1']")
            assert tractor is not None and producer is not None
            self.assertEqual(
                next(
                    prop.text
                    for prop in tractor.findall("property")
                    if prop.get("name") == "shotcut:fixtureKeep"
                ),
                "preserved",
            )
            self.assertIsNotNone(producer.find("filter[@id='fixture_filter']"))

    def test_allowed_roots_cover_media_operations(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            allowed = root / "allowed"
            allowed.mkdir()
            media = root / "outside.mp4"
            media.write_bytes(b"media")
            with (
                patch.dict(os.environ, {"SHOTCUT_MCP_ALLOWED_ROOTS": str(allowed)}),
                self.assertRaisesRegex(ToolError, "allowed roots"),
            ):
                create_project(
                    {
                        "project_path": str(allowed / "project.mlt"),
                        "clips": [{"path": str(media)}],
                    }
                )

    def test_resource_policy_sees_timewarp_and_filter_resource_names(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "remote.mlt"
            path.write_text(
                "<mlt><producer><property name='warp_resource'>https://x/a.mp4</property>"
                "<property name='src'>smb://host/b.png</property></producer></mlt>",
                encoding="utf-8",
            )
            self.assertEqual(
                project_network_resources(path),
                ["https://x/a.mp4", "smb://host/b.png"],
            )

    def test_missing_media_uses_shotcut_hash_before_basename(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            original = root / "original.mp4"
            original.write_bytes(b"same-content")
            second = root / "copied.mp4"
            second.write_bytes(original.read_bytes())
            project_path = root / "missing.mlt"
            create_project(
                {
                    "project_path": str(project_path),
                    "clips": [{"path": str(original)}, {"path": str(second)}],
                }
            )
            original.unlink()
            second.unlink()
            search = root / "search"
            search.mkdir()
            replacement = search / "renamed.mov"
            replacement.write_bytes(b"same-content")
            result = diagnose_missing_media(
                {
                    "project_path": str(project_path),
                    "search_roots": [str(search), str(search)],
                    "max_hash_bytes": replacement.stat().st_size,
                    "max_probe_candidates": 0,
                }
            )
            self.assertEqual(result["missing_count"], 2)
            self.assertEqual(len(result["operations"]), 2)
            batch = {
                "project_path": str(project_path),
                "expected_revision": result["expected_revision"],
                "operations": result["operations"],
            }
            original_bytes = project_path.read_bytes()
            replacement.write_bytes(b"changed")
            with self.assertRaises(ToolError) as caught:
                edit_project(batch)
            self.assertEqual(caught.exception.code, "relink_hash_changed")
            self.assertEqual(original_bytes, project_path.read_bytes())
            replacement.write_bytes(b"same-content")
            self.assertFalse(edit_project(batch)["project"]["missing_resources"])
            self.assertEqual(result["search"]["files_examined"], 1)
            self.assertEqual(
                result["search"]["hash_bytes_read"], replacement.stat().st_size
            )
            for resource in result["resources"]:
                self.assertEqual(resource["candidate_count"], 1)
                candidate = resource["candidates"][0]
                self.assertEqual(candidate["match"], "shotcut_hash")
                self.assertTrue(candidate["verified"])

    def test_missing_media_continues_when_a_candidate_disappears(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            source = root / "original.mp4"
            source.write_bytes(b"media")
            project = root / "missing.mlt"
            create_project(
                {"project_path": str(project), "clips": [{"path": str(source)}]}
            )
            search = root / "search"
            search.mkdir()
            survivor = source.rename(search / "renamed.mp4")
            disappearing = search / "temporary.mp4"
            disappearing.touch()

            def read_hash(path: Path) -> str:
                if path == disappearing.resolve():
                    path.unlink()
                return shotcut_file_hash(path)

            with patch(
                "shotcut_mcp.media.missing_media.shotcut_file_hash",
                side_effect=read_hash,
            ):
                result = diagnose_missing_media(
                    {
                        "project_path": str(project),
                        "search_roots": [str(search)],
                        "max_probe_candidates": 0,
                    }
                )
            candidates = result["resources"][0]["candidates"]
            self.assertEqual(
                [(item["path"], item["verified"]) for item in candidates],
                [(str(survivor.resolve()), True)],
            )

    def test_invalid_profile_rate_returns_a_recovery_action(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "damaged.mlt"
            create_project({"project_path": str(path)})
            tree = ET.parse(path)
            profile = tree.find("profile")
            assert profile is not None
            for num, den in (("0", "1"), ("25", "0"), ("broken", "1")):
                with self.subTest(num=num, den=den):
                    profile.set("frame_rate_num", num)
                    profile.set("frame_rate_den", den)
                    tree.write(path, encoding="utf-8")
                    before = path.read_bytes()
                    with self.assertRaises(ToolError) as caught:
                        inspect_project({"path": str(path)})
                    self.assertEqual(
                        caught.exception.details["reason"], "invalid_frame_rate"
                    )
                    self.assertEqual(
                        caught.exception.recommended_action, "restore_or_resave_project"
                    )
                    self.assertEqual(path.read_bytes(), before)

    def test_relink_batch_omits_ties_and_partial_searches(self) -> None:
        with tempfile.TemporaryDirectory() as folder, self._media_patch():
            root = Path(folder)
            project = root / "film.mlt"
            old = root / "clip.mp4"
            old.write_bytes(b"footage")
            create_project(
                {"project_path": str(project), "clips": [{"path": str(old)}]}
            )
            search = root / "moved"
            search.mkdir()
            other = search / "second.mp4"
            other.write_bytes(old.read_bytes())
            old.rename(search / "first.mp4")
            args = {
                "project_path": str(project),
                "search_roots": [str(search)],
                "max_candidates_per_resource": 1,
                "max_probe_candidates": 0,
            }
            self.assertFalse(diagnose_missing_media(args)["operations"])
            real_walk = os.walk

            def incomplete_walk(*args, onerror, **kwargs):
                onerror(PermissionError("unreadable folder"))
                yield from real_walk(*args, **kwargs)

            other.unlink()
            with patch(
                "shotcut_mcp.media.missing_media.os.walk", side_effect=incomplete_walk
            ):
                result = diagnose_missing_media(args)
            self.assertTrue(result["resources"][0]["candidates"])
            self.assertFalse(result["operations"])

    def test_missing_media_visualization_caps_the_sheet_across_resources(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            originals = root / "originals"
            originals.mkdir()
            paths = [originals / f"slide-{index}.jpg" for index in range(65)]
            for path in paths:
                path.touch()
            project = root / "slideshow.mlt"
            create_project(
                {
                    "project_path": str(project),
                    "clips": [{"path": str(path)} for path in paths],
                }
            )
            search = originals.rename(root / "moved")
            with patch(
                "shotcut_mcp.media.missing_media.render_media_contact_sheet",
                return_value={"created": True},
            ) as sheet:
                result = diagnose_missing_media(
                    {
                        "project_path": str(project),
                        "search_roots": [str(search)],
                        "max_hash_bytes": 0,
                        "max_probe_candidates": 0,
                        "visual_output_path": str(root / "sheet.png"),
                    }
                )
            self.assertEqual(result["missing_count"], 65)
            self.assertEqual(len(sheet.call_args.args[0]), 64)

    def test_contact_sheet_sampling_crosses_the_project_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            media = root / "clip.mp4"
            media.write_bytes(b"media")
            project_path = root / "contact-sheet.mlt"
            create_project(
                {
                    "project_path": str(project_path),
                    "clips": [{"path": str(media)}],
                }
            )
            duration = ProjectDocument.load(project_path).snapshot()["duration_frames"]
            with preview_runtime():
                result = render_project_contact_sheet(
                    {
                        "project_path": str(project_path),
                        "output_path": str(root / "sheet.png"),
                        "sample_count": 4,
                    }
                )
            self.assertTrue(result["created"])
            self.assertEqual(
                [cell["frame"] for cell in result["cells"]],
                [round(index * (duration - 1) / 3) for index in range(4)],
            )

    def test_contact_sheet_can_use_managed_output(self) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            project_path = root / "managed-contact-sheet.mlt"
            source = root / "source.mp4"
            source.write_bytes(b"source")
            create_project(
                {"project_path": str(project_path), "clips": [{"path": str(source)}]}
            )
            with preview_runtime():
                result = render_project_contact_sheet(
                    {"project_path": str(project_path), "sample_count": 1}
                )
            self.assertTrue(result["managed_output"])
            self.assertTrue(Path(result["path"]).is_file())

    def test_duplicate_replace_filter_order_and_marker_update_are_transactional(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            source = root / "source.mp4"
            replacement = root / "replacement.mp4"
            source.write_bytes(b"source")
            replacement.write_bytes(b"replacement")
            project_path = root / "primitives.mlt"
            created = create_project(
                {"project_path": str(project_path), "clips": [{"path": str(source)}]}
            )
            prepared = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "track": "V1",
                            "item_index": 0,
                            "service": "brightness",
                        },
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "track": "V1",
                            "item_index": 0,
                            "service": "volume",
                        },
                        {
                            "op": "add_marker",
                            "start_frame": 30,
                            "text": "Draft",
                            "color": "#00A0FF",
                        },
                    ],
                }
            )
            first_filter = prepared["operation_results"][0]["filter_id"]
            second_filter = prepared["operation_results"][1]["filter_id"]
            marker_id = prepared["operation_results"][2]["marker_id"]
            operations = [
                {
                    "op": "move_filter",
                    "filter_id": second_filter,
                    "before_filter_id": first_filter,
                },
                {"op": "duplicate_item", "track": "V1", "item_index": 0},
                {
                    "op": "replace_item_media",
                    "track": "V1",
                    "item_index": 0,
                    "path": str(replacement),
                    "caption": "New take",
                },
                {
                    "op": "update_marker",
                    "marker_id": marker_id,
                    "start_frame": 60,
                    "text": "Approved",
                    "color": "#FF8800",
                },
            ]
            before_plan = project_path.read_bytes()
            planned = plan_project_edit(
                {
                    "project_path": str(project_path),
                    "expected_revision": prepared["revision"],
                    "operations": operations,
                }
            )
            self.assertTrue(planned["planned"])
            self.assertEqual(project_path.read_bytes(), before_plan)
            changed = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": prepared["revision"],
                    "operations": operations,
                }
            )
            items = changed["project"]["tracks"][0]["items"]
            self.assertEqual(len(items), 2)
            self.assertNotEqual(items[0]["producer_id"], items[1]["producer_id"])
            self.assertEqual(
                [item["service"] for item in items[0]["filters"]],
                ["volume", "brightness"],
            )
            self.assertEqual(
                [item["filter_index"] for item in items[0]["filters"]], [0, 1]
            )
            self.assertEqual(
                [item["service"] for item in items[1]["filters"]],
                ["volume", "brightness"],
            )
            self.assertEqual(items[0]["caption"], "New take")
            self.assertEqual(
                Path(items[0]["resource"]).resolve(), replacement.resolve()
            )
            marker = changed["project"]["markers"][0]
            self.assertEqual(marker["marker_id"], marker_id)
            self.assertEqual(marker["start_frame"], 60)
            self.assertEqual(marker["end_frame"], 60)
            self.assertEqual(marker["text"], "Approved")
            self.assertEqual(marker["color"], "#FF8800")

    def test_still_images_use_qimage_across_creation_and_replacement(self) -> None:
        def probe(path: Path) -> dict[str, object]:
            if path.suffix == ".jpg":
                return {
                    "format": {"format_name": "image2", "duration": "0.040000"},
                    "streams": [{"codec_type": "video", "avg_frame_rate": "25/1"}],
                }
            if path.suffix.lower() == ".png":
                return {
                    "format": {},
                    "streams": [{"codec_type": "video", "codec_name": "png"}],
                }
            return {
                "format": {"duration": "10"},
                "streams": [{"codec_type": "video", "codec_name": "h264"}],
            }

        def producer_properties(path: Path, producer_id: str) -> dict[str, str]:
            producer = next(
                element
                for element in ET.parse(path).getroot().findall("producer")
                if element.get("id") == producer_id
            )
            return {
                prop.get("name", ""): prop.text or ""
                for prop in producer.findall("property")
            }

        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "shotcut_mcp.editing.project_document.probe_media_raw",
                side_effect=probe,
            ),
        ):
            root = Path(directory)
            video = root / "source.mp4"
            first_image = root / "first.jpg"
            second_image = root / "second.png"
            for path in (video, first_image, second_image):
                path.write_bytes(path.name.encode())

            image_project = root / "image.mlt"
            created = create_project(
                {
                    "project_path": str(image_project),
                    "clips": [
                        {
                            "path": str(first_image),
                            "image_duration_seconds": 2,
                        }
                    ],
                }
            )
            item = created["project"]["tracks"][0]["items"][0]
            self.assertEqual(
                producer_properties(image_project, item["producer_id"])["mlt_service"],
                "qimage",
            )

            replaced_image = edit_project(
                {
                    "project_path": str(image_project),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "replace_item_media",
                            "track": "V1",
                            "item_index": 0,
                            "path": str(second_image),
                        }
                    ],
                }
            )
            item = replaced_image["project"]["tracks"][0]["items"][0]
            self.assertEqual(
                producer_properties(image_project, item["producer_id"])["mlt_service"],
                "qimage",
            )

            replaced_video = edit_project(
                {
                    "project_path": str(image_project),
                    "expected_revision": replaced_image["revision"],
                    "operations": [
                        {
                            "op": "replace_item_media",
                            "track": "V1",
                            "item_index": 0,
                            "path": str(video),
                        }
                    ],
                }
            )
            item = replaced_video["project"]["tracks"][0]["items"][0]
            self.assertEqual(
                producer_properties(image_project, item["producer_id"])["mlt_service"],
                "avformat-novalidate",
            )

            video_project = root / "video.mlt"
            video_created = create_project(
                {
                    "project_path": str(video_project),
                    "clips": [{"path": str(video), "in_frame": 120, "out_frame": 179}],
                }
            )
            filtered = edit_project(
                {
                    "project_path": str(video_project),
                    "expected_revision": video_created["revision"],
                    "operations": [
                        {
                            "op": "add_filter",
                            "target": "clip",
                            "track": "V1",
                            "item_index": 0,
                            "service": "brightness",
                            "in_frame": 130,
                            "out_frame": 150,
                        }
                    ],
                }
            )
            filter_id = filtered["operation_results"][0]["filter_id"]
            replaced_still = edit_project(
                {
                    "project_path": str(video_project),
                    "expected_revision": filtered["revision"],
                    "operations": [
                        {
                            "op": "replace_item_media",
                            "track": "V1",
                            "item_index": 0,
                            "path": str(first_image),
                        }
                    ],
                }
            )
            item = replaced_still["project"]["tracks"][0]["items"][0]
            self.assertEqual((item["in_frame"], item["out_frame"]), (120, 179))
            self.assertEqual(item["filters"][0]["filter_id"], filter_id)
            self.assertEqual(
                producer_properties(video_project, item["producer_id"])["mlt_service"],
                "qimage",
            )

    def test_set_clip_opacity_reuses_one_owned_filter(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "opacity.mlt"
            created = create_project({"project_path": str(project_path)})
            generated = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 25,
                            "color": "#ff0000",
                        }
                    ],
                }
            )
            animated = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": generated["revision"],
                    "operations": [
                        {
                            "op": "set_clip_opacity",
                            "track": "V1",
                            "item_index": 0,
                            "opacity_keyframes": [
                                {"frame": 0, "opacity": 0},
                                {"frame": 12, "opacity": 1},
                                {"frame": 24, "opacity": 0},
                            ],
                        }
                    ],
                }
            )
            operation_result = animated["operation_results"][0]
            filters = animated["project"]["tracks"][0]["items"][0]["filters"]
            self.assertEqual(len(filters), 1)
            self.assertEqual(operation_result["filter_id"], filters[0]["filter_id"])
            self.assertEqual(filters[0]["service"], "brightness")
            self.assertEqual(filters[0]["properties"]["level"], "1")
            self.assertEqual(filters[0]["properties"]["alpha"], "0=0;12=1;24=0")
            self.assertEqual(filters[0]["properties"]["shotcut:mcpOpacity"], "1")

            updated = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": animated["revision"],
                    "operations": [
                        {
                            "op": "set_clip_opacity",
                            "track": "V1",
                            "item_index": 0,
                            "opacity_keyframes": [
                                {"frame": 0, "opacity": 1},
                                {"frame": 24, "opacity": 0},
                            ],
                            "interpolation": "smooth",
                        }
                    ],
                }
            )
            filters = updated["project"]["tracks"][0]["items"][0]["filters"]
            self.assertEqual(len(filters), 1)
            self.assertEqual(filters[0]["filter_id"], operation_result["filter_id"])
            self.assertEqual(filters[0]["properties"]["alpha"], "0~=1;24~=0")

            before = project_path.read_bytes()
            with self.assertRaisesRegex(ToolError, "between 0 and 1"):
                edit_project(
                    {
                        "project_path": str(project_path),
                        "expected_revision": updated["revision"],
                        "operations": [
                            {
                                "op": "set_clip_opacity",
                                "track": "V1",
                                "item_index": 0,
                                "opacity_keyframes": [{"frame": 0, "opacity": 1.1}],
                            }
                        ],
                    }
                )
            self.assertEqual(project_path.read_bytes(), before)

    def test_item_refs_survive_prior_index_changes_in_one_batch(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "stable-refs.mlt"
            created = create_project({"project_path": str(project_path)})
            seeded = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 20,
                            "color": "#ff0000",
                        },
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 20,
                            "color": "#00ff00",
                        },
                    ],
                }
            )
            items = seeded["project"]["tracks"][0]["items"]
            target_ref = items[1]["item_ref"]
            target_producer = items[1]["producer_id"]

            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": seeded["revision"],
                    "operations": [
                        {
                            "op": "remove_item",
                            "track": "V1",
                            "item_index": 0,
                            "ripple": True,
                        },
                        {
                            "op": "animate_clip",
                            "item_ref": target_ref,
                            "keyframes": [
                                {
                                    "frame": 0,
                                    "center_x": 0.5,
                                    "center_y": 0.5,
                                    "scale": 1.0,
                                    "rotation_degrees": 0,
                                },
                                {
                                    "frame": 19,
                                    "center_x": 0.5,
                                    "center_y": 0.5,
                                    "scale": 1.1,
                                    "rotation_degrees": 0,
                                },
                            ],
                        },
                    ],
                }
            )

            remaining = edited["project"]["tracks"][0]["items"]
            self.assertEqual(len(remaining), 1)
            self.assertEqual(remaining[0]["producer_id"], target_producer)
            self.assertNotEqual(remaining[0]["item_ref"], target_ref)
            self.assertEqual(remaining[0]["filters"][0]["service"], "affine")

    def test_animate_clip_hides_mlt_and_supports_batch_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "semantic-animation.mlt"
            created = create_project({"project_path": str(project_path)})
            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 25,
                            "color": "#ff0000",
                            "as": "hero",
                        },
                        {
                            "op": "animate_clip",
                            "item_ref": "@hero",
                            "keyframes": [
                                {
                                    "frame": 0,
                                    "center_x": 0.5,
                                    "center_y": 0.5,
                                    "scale": 1.0,
                                    "rotation_degrees": 0,
                                    "opacity": 0,
                                    "volume_db": -70,
                                },
                                {
                                    "frame": 24,
                                    "center_x": 0.45,
                                    "center_y": 0.55,
                                    "scale": 1.2,
                                    "rotation_degrees": 5,
                                    "opacity": 1,
                                    "volume_db": 0,
                                },
                            ],
                            "interpolation": "smooth",
                        },
                    ],
                }
            )

            item = edited["project"]["tracks"][0]["items"][0]
            filters = {entry["service"]: entry for entry in item["filters"]}
            self.assertEqual(set(filters), {"affine", "brightness", "volume"})
            self.assertEqual(
                filters["affine"]["properties"]["transition.rect"],
                "0~=0%/0%:100%x100%;24~=-15%/-5%:120%x120%",
            )
            self.assertEqual(
                filters["affine"]["properties"]["transition.fix_rotate_x"],
                "0~=0;24~=5",
            )
            self.assertEqual(filters["brightness"]["properties"]["alpha"], "0~=0;24~=1")
            self.assertEqual(filters["volume"]["properties"]["level"], "0~=-70;24~=0")
            self.assertEqual(edited["item_bindings"], {"hero": item["item_ref"]})

    def test_split_alias_names_the_right_item_without_losing_the_left(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            project_path = Path(directory) / "split-alias.mlt"
            created = create_project({"project_path": str(project_path)})
            edited = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_generator",
                            "track": "V1",
                            "generator": "color",
                            "duration_frames": 20,
                            "as": "source",
                        },
                        {
                            "op": "split_item",
                            "item_ref": "@source",
                            "offset_frame": 10,
                            "as": "tail",
                        },
                        {
                            "op": "animate_clip",
                            "item_ref": "@tail",
                            "keyframes": [{"frame": 0, "opacity": 0.5}],
                        },
                    ],
                }
            )

            items = edited["project"]["tracks"][0]["items"]
            self.assertEqual([item["duration_frames"] for item in items], [10, 10])
            self.assertEqual(items[0]["filters"], [])
            self.assertEqual(items[1]["filters"][0]["service"], "brightness")
            self.assertEqual(
                edited["item_bindings"],
                {"source": items[0]["item_ref"], "tail": items[1]["item_ref"]},
            )

    def test_media_replacement_rejects_adjacent_transition_without_writing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory, self._media_patch():
            root = Path(directory)
            first = root / "first.mp4"
            second = root / "second.mp4"
            replacement = root / "replacement.mp4"
            for path in (first, second, replacement):
                path.write_bytes(path.name.encode())
            project_path = root / "transition-replace.mlt"
            created = create_project(
                {
                    "project_path": str(project_path),
                    "clips": [{"path": str(first)}, {"path": str(second)}],
                }
            )
            transitioned = edit_project(
                {
                    "project_path": str(project_path),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_transition",
                            "track": "V1",
                            "left_item_index": 0,
                            "duration_frames": 10,
                        }
                    ],
                }
            )
            before = project_path.read_bytes()
            with self.assertRaisesRegex(ToolError, "adjacent transition"):
                edit_project(
                    {
                        "project_path": str(project_path),
                        "expected_revision": transitioned["revision"],
                        "operations": [
                            {
                                "op": "replace_item_media",
                                "track": "V1",
                                "item_index": 0,
                                "path": str(replacement),
                            }
                        ],
                    }
                )
            self.assertEqual(project_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
