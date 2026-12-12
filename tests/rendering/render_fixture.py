from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from xml.etree.ElementTree import Element

from shotcut_mcp.infrastructure.processes import start_background_process
from shotcut_mcp.rendering.render import start_render


@contextmanager
def synthetic_ffprobe(
    *, streams: tuple[str, ...] = ("audio", "video"), duration: float = 100 / 30
) -> Iterator[None]:
    def probe(
        command: list[str], **_options: object
    ) -> subprocess.CompletedProcess[str]:
        if "-show_streams" not in command or not Path(command[-1]).is_file():
            raise AssertionError(command)
        payload = {
            "streams": [
                {
                    "index": i,
                    "codec_type": kind,
                    "codec_name": "aac" if kind == "audio" else "h264",
                    "duration": str(duration),
                }
                for i, kind in enumerate(streams)
            ],
            "format": {"duration": str(duration)},
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")

    with (
        patch(
            "shotcut_mcp.media.analysis.discover_executables",
            return_value=SimpleNamespace(ffprobe=Path(sys.executable)),
        ),
        patch("shotcut_mcp.media.analysis.run_capture", side_effect=probe),
    ):
        yield


def _start_fixture_worker(command: list[str]) -> subprocess.Popen[bytes]:
    bootstrap = """
import runpy, sys
sys.argv.pop(0)
entry = runpy.run_path(sys.argv[0])["main"]
from tests.rendering.render_fixture import synthetic_ffprobe
with synthetic_ffprobe():
    raise SystemExit(entry())
"""
    return start_background_process([command[0], "-B", "-c", bootstrap, *command[1:]])


def start_with_python_renderer(
    renderer_path: Path, output_path: Path, **arguments: object
) -> dict[str, object]:
    source = renderer_path.read_bytes()
    render_input = SimpleNamespace(
        source=source,
        revision=hashlib.sha256(source).hexdigest(),
        fps=30.0,
        duration_frames=100,
        profile={"width": "96", "height": "96"},
        markers=[],
    )
    with (
        patch(
            "shotcut_mcp.rendering.render.load_project_render_input",
            return_value=render_input,
        ),
        patch(
            "shotcut_mcp.rendering.render.require_ready_melt",
            return_value=Path(sys.executable),
        ),
        patch(
            "shotcut_mcp.infrastructure.processes.start_background_process",
            _start_fixture_worker,
        ),
        # Python stands in for Melt. Its script is the snapshot payload in these process tests.
        patch(
            "shotcut_mcp.infrastructure.path_policy.parsed_project_resources",
            return_value=(Element("mlt"), []),
        ),
    ):
        return start_render(
            {
                "project_path": str(renderer_path),
                "output_path": str(output_path),
                **arguments,
            }
        )
