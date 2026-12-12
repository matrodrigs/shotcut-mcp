from __future__ import annotations

import hashlib
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from shotcut_mcp.errors import ConflictError, ToolError
from shotcut_mcp.infrastructure.storage import OutputTransaction
from shotcut_mcp.project import create_project, edit_project, export_marker_chapters
from shotcut_mcp.rendering import render as render_module
from shotcut_mcp.rendering import render_worker


class RangeRenderAndChapterTests(unittest.TestCase):
    def test_chapter_export_orders_same_frame_markers_without_an_id(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True},
            ),
        ):
            root = Path(directory)
            project = root / "chapters.mlt"
            created = create_project({"project_path": str(project)})
            edit_project(
                {
                    "project_path": str(project),
                    "expected_revision": created["revision"],
                    "operations": [
                        {"op": "add_marker", "start_frame": 30, "text": "Unnamed"},
                        {"op": "add_marker", "start_frame": 30, "text": "Named"},
                    ],
                }
            )
            tree = ET.parse(project)
            marker = tree.find(".//properties[@name='shotcut:markers']/properties")
            assert marker is not None
            del marker.attrib["name"]
            tree.write(project, encoding="utf-8", xml_declaration=True)
            original = project.read_bytes()
            output = root / "chapters.txt"
            result = export_marker_chapters(
                {
                    "project_path": str(project),
                    "output_path": str(output),
                }
            )
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "00:00 Intro\n00:01 Unnamed\n00:01 Named\n",
            )
            self.assertEqual(result["marker_count"], 2)
            self.assertEqual(project.read_bytes(), original)

    @staticmethod
    def _start(
        arguments: dict[str, object], timing: dict[str, object]
    ) -> dict[str, object]:
        fake_process = SimpleNamespace(pid=4321)
        fake_thread = SimpleNamespace(start=lambda: None)
        job_directory = Path(str(arguments["project_path"])).parent / "render-jobs"
        project_path = Path(str(arguments["project_path"]))
        render_input = SimpleNamespace(
            source=project_path.read_bytes(),
            revision=timing["revision"],
            fps=timing.get("fps", 30.0),
            duration_frames=timing["duration_frames"],
            profile={"width": "96", "height": "96"},
            markers=timing["markers"],
        )
        with (
            patch("shotcut_mcp.rendering.render_jobs.JOB_DIR", job_directory),
            patch(
                "shotcut_mcp.rendering.render.load_project_render_input",
                return_value=render_input,
            ),
            patch(
                "shotcut_mcp.rendering.render.require_ready_melt",
                return_value=Path("melt"),
            ),
            patch(
                "shotcut_mcp.rendering.render.subprocess.Popen",
                return_value=fake_process,
            ),
            patch(
                "shotcut_mcp.rendering.render.threading.Thread",
                return_value=fake_thread,
            ),
        ):
            result = render_module.start_render(arguments)
        render_module.RUNNING_JOBS.pop(str(result["job_id"]), None)
        return result

    def test_range_and_marker_bounds_are_persisted_for_worker(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project.mlt"
            project.write_text("<mlt/>\n", encoding="utf-8")
            revision = hashlib.sha256(project.read_bytes()).hexdigest()
            timing = {
                "duration_frames": 100,
                "revision": revision,
                "markers": [
                    {
                        "marker_id": "7",
                        "text": "Scene",
                        "start_frame": 20,
                        "end_frame": 31,
                    }
                ],
            }
            job = self._start(
                {
                    "project_path": str(project),
                    "output_path": str(root / "range.mp4"),
                    "marker_id": "7",
                },
                timing,
            )
            self.assertEqual((job["in_frame"], job["out_frame"]), (20, 30))
            self.assertEqual(job["range_duration_frames"], 11)
            self.assertEqual(job["marker_text"], "Scene")
            self.assertEqual(job["rendered_project_revision"], revision)
            self.assertNotEqual(job["editable_project_path"], str(project))
            self.assertEqual(
                Path(str(job["editable_project_path"])).read_bytes(),
                project.read_bytes(),
            )
            output = OutputTransaction.deserialize(job["output_transaction"])
            command = render_worker._command(job, output)
            self.assertEqual(command[1], job["editable_project_path"])
            self.assertEqual(command[2:5], ["in=20", "out=30", "-progress2"])

            with self.assertRaisesRegex(ToolError, "provided together"):
                self._start(
                    {
                        "project_path": str(project),
                        "output_path": str(root / "invalid.mp4"),
                        "in_frame": 10,
                    },
                    timing,
                )

    def test_full_render_captures_revision_and_rejects_a_stale_expectation(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project.mlt"
            project.write_text("<mlt/>\n", encoding="utf-8")
            revision = hashlib.sha256(project.read_bytes()).hexdigest()
            timing = {
                "duration_frames": 90,
                "revision": revision,
                "markers": [],
            }
            job = self._start(
                {
                    "project_path": str(project),
                    "output_path": str(root / "full.mp4"),
                    "expected_revision": revision,
                },
                timing,
            )
            self.assertEqual(job["rendered_project_revision"], revision)
            self.assertEqual(job["total_frames"], 90)

            with self.assertRaises(ConflictError) as caught:
                self._start(
                    {
                        "project_path": str(project),
                        "output_path": str(root / "stale.mp4"),
                        "expected_revision": "f" * 64,
                    },
                    timing,
                )
            self.assertEqual(caught.exception.code, "project_revision_conflict")
            snapshots = list(root.glob(f"{project.stem}.render-*{project.suffix}"))
            self.assertEqual(len(snapshots), 1)

    def test_chapter_export_matches_shotcut_text_format(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch(
                "shotcut_mcp.project.validate_project_file",
                return_value={"valid": True},
            ),
        ):
            root = Path(directory)
            project = root / "chapters.mlt"
            created = create_project({"project_path": str(project)})
            edited = edit_project(
                {
                    "project_path": str(project),
                    "expected_revision": created["revision"],
                    "operations": [
                        {
                            "op": "add_marker",
                            "start_frame": 30,
                            "text": "Olá",
                            "color": "#00A0FF",
                        },
                        {
                            "op": "add_marker",
                            "start_frame": 60,
                            "end_frame": 90,
                            "text": "Range",
                            "color": "#FF8800",
                        },
                    ],
                }
            )
            output = root / "chapters.txt"
            result = export_marker_chapters(
                {
                    "project_path": str(project),
                    "output_path": str(output),
                    "expected_revision": edited["revision"],
                }
            )
            self.assertEqual(
                output.read_text(encoding="utf-8"), "00:00 Intro\n00:01 Olá\n"
            )
            self.assertEqual(result["marker_count"], 1)
            self.assertEqual(result["chapter_count"], 2)

            range_output = root / "range-chapters.txt"
            range_result = export_marker_chapters(
                {
                    "project_path": str(project),
                    "output_path": str(range_output),
                    "expected_revision": edited["revision"],
                    "include_range_markers": True,
                    "colors": ["#ff8800"],
                }
            )
            self.assertEqual(
                range_output.read_text(encoding="utf-8"),
                "00:00 Intro\n00:02 Range\n",
            )
            self.assertEqual(range_result["marker_count"], 1)


if __name__ == "__main__":
    unittest.main()
