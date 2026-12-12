from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from shotcut_mcp.editing.project_document import ProjectDocument
from shotcut_mcp.platform import Executables


def write_preview_project(path: Path) -> str:
    document = ProjectDocument.new(
        path, width=320, height=180, fps_num=30, fps_den=1, title="Preview"
    )
    for color in ("#ff0000", "#0000ff"):
        document.apply_operation(
            {
                "op": "add_generator",
                "track": "V1",
                "generator": "color",
                "color": color,
                "duration_frames": 30,
            }
        )
    document.apply_operation({"op": "add_marker", "start_frame": 16})
    path.write_bytes(document.to_bytes())
    return ProjectDocument.load(path).revision


@contextmanager
def preview_runtime() -> Iterator[None]:
    def render(
        command: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        if "-consumer" in command:
            target = command[command.index("-consumer") + 1].removeprefix("avformat:")
            if "%06d" in target:
                for index, item in enumerate(ET.parse(command[1]).iter("entry")):
                    Path(target % index).write_bytes(str(item.get("in")).encode())
            else:
                Path(target).write_bytes(b"preview")
        else:
            Path(command[-1]).write_bytes(b"media")
        return subprocess.CompletedProcess(command, 0, "", "")

    with (
        patch(
            "shotcut_mcp.platform.discover_executables",
            return_value=Executables(None, Path("melt"), None, Path("ffmpeg")),
        ),
        patch("shotcut_mcp.platform.ensure_melt_ready"),
        patch("shotcut_mcp.platform.run_capture", side_effect=render),
    ):
        yield
