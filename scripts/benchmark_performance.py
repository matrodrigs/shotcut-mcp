"""Measure synthetic timeline edits or public MCP calls with real MLT."""

from __future__ import annotations

import argparse
import copy
import json
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from collections.abc import Callable, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shotcut_mcp import __version__  # noqa: E402
from shotcut_mcp.platform import discover_executables, run_capture  # noqa: E402
from shotcut_mcp.project import ProjectDocument  # noqa: E402
from shotcut_mcp.server import ProtocolSession, handle_request  # noqa: E402


def _timings(seconds: list[float]) -> dict[str, object]:
    durations = [round(value * 1000, 3) for value in seconds]
    return {
        "first_ms": durations[0],
        "median_ms": statistics.median(durations),
        "repeat_median_ms": statistics.median(durations[1:])
        if len(durations) > 1
        else None,
        "samples_ms": durations,
    }


def measure(operation: Callable[[], object], samples: int) -> dict[str, object]:
    durations = []
    for _ in range(samples):
        started = time.perf_counter()
        operation()
        durations.append(time.perf_counter() - started)
    return _timings(durations)


def _repeat_clip(document: ProjectDocument, clips: int) -> None:
    playlist = document.tracks()[0].playlist
    entry = playlist.find("entry")
    assert entry is not None
    for _ in range(clips - 1):
        playlist.append(copy.deepcopy(entry))
    document.update_main_duration()


def benchmark_edits(root: Path, clips: int, samples: int) -> dict[str, object]:
    path = root / "timeline.mlt"
    document = ProjectDocument.new(
        path, width=320, height=180, fps_num=30, fps_den=1, title="Benchmark"
    )
    generator: dict[str, object] = {
        "op": "add_generator",
        "track": "V1",
        "generator": "color",
        "color": "#ff0000",
        "duration_frames": 30,
    }
    indices = range(clips - 1, clips - 51, -1)

    def items(op: str, **fields: object) -> list[dict[str, object]]:
        return [{"op": op, "track": "V1", "item_index": i, **fields} for i in indices]

    def ranges(
        op: str, positions: Sequence[int] = indices, **fields: object
    ) -> list[dict[str, object]]:
        return [
            {
                "op": op,
                "tracks": ["V1"],
                "position_frame": 30 * i + 10,
                "duration_frames": 5,
                **fields,
            }
            for i in positions
        ]

    def batch(
        operations: list[dict[str, object]], expected_frames: int, expected_clips: int
    ) -> dict[str, object]:
        durations = []
        for _ in range(samples):
            candidate = ProjectDocument.load(path)
            started = time.perf_counter()
            for operation in operations:
                candidate.apply_operation(operation)
            durations.append(time.perf_counter() - started)
            frames = candidate.timeline_duration()
            entries = len(candidate.tracks()[0].playlist.findall("entry"))
            if frames != expected_frames or entries != expected_clips:
                raise RuntimeError(
                    f"{operations[0]['op']} produced {frames} frames and {entries} clips, "
                    f"expected {expected_frames} frames and {expected_clips} clips."
                )
        return _timings(durations)

    path.write_bytes(document.to_bytes())
    append = batch([generator] * 400, 400 * 30, 400)
    document.apply_operation(generator)
    _repeat_clip(document, clips)
    path.write_bytes(document.to_bytes())
    frames = clips * 30
    spread = [i * (clips - 1) // 49 for i in reversed(range(50))]
    return {
        "version": __version__,
        "python": platform.python_version(),
        "system": platform.platform(),
        "clips": clips,
        "scope": "In-memory edits on synthetic color clips. Excludes loading, saving and MLT validation.",
        "measurements": {
            "append_400": append,
            "trim_50": batch(
                items("trim_item", out_frame=28, ripple=True), frames - 50, clips
            ),
            "split_50": batch(items("split_item", offset_frame=15), frames, clips + 50),
            "remove_item_50": batch(
                items("remove_item", ripple=True), frames - 50 * 30, clips - 50
            ),
            "insert_gap_50": batch(ranges("insert_gap"), frames + 50 * 5, clips + 50),
            "remove_range_50": batch(
                ranges("remove_range", ripple=True), frames - 50 * 5, clips + 50
            ),
            "remove_range_spread_50": batch(
                ranges("remove_range", spread, ripple=True), frames - 50 * 5, clips + 50
            ),
        },
    }


def benchmark(
    root: Path, clips: int, samples: int, uhd: bool, diff_lines: int
) -> dict[str, object]:
    executables = discover_executables()
    if executables.ffmpeg is None:
        raise RuntimeError("Install Shotcut or configure SHOTCUT_FFMPEG_PATH.")
    width, height = (3840, 2160) if uhd else (1920, 1080)
    media = root / "source.mp4"
    generated = run_capture(
        [
            str(executables.ffmpeg),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={width}x{height}:rate=30:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-g",
            "15",
            str(media),
        ],
        timeout=120,
    )
    if generated.returncode:
        raise RuntimeError(generated.stderr)
    path = root / "timeline.mlt"
    document = ProjectDocument.new(
        path, width=width, height=height, fps_num=30, fps_den=1, title="Benchmark"
    )
    document.add_clip(
        {"path": str(media), "track": "V1", "in_frame": 0, "out_frame": 29}
    )
    _repeat_clip(document, clips)
    path.write_bytes(document.to_bytes())
    revision = ProjectDocument.load(path).revision
    session = ProtocolSession(protocol_version="2025-11-25")

    def call(name: str, arguments: dict[str, object]) -> object:
        response = handle_request(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            session,
        )
        if response is None or "error" in response:
            raise RuntimeError(response)
        result = response["result"]
        if not isinstance(result, dict) or result.get("isError"):
            raise RuntimeError(result)
        return result

    operations: dict[str, Callable[[], object]] = {
        "status": lambda: call("shotcut_status", {}),
        "doctor": lambda: call("shotcut_doctor", {}),
        "inspect": lambda: call("inspect_project", {"path": str(path)}),
        "plan_notes": lambda: call(
            "plan_project_edit",
            {
                "project_path": str(path),
                "expected_revision": revision,
                "operations": [{"op": "set_notes", "notes": "Planned benchmark"}],
                "max_diff_lines": 20,
            },
        ),
        "preview": lambda: call(
            "render_preview",
            {
                "project_path": str(path),
                "frame": 15,
                "output_path": str(root / "preview.png"),
                "overwrite": True,
            },
        ),
        "contact_sheet_12": lambda: call(
            "render_contact_sheet",
            {
                "project_path": str(path),
                "sample_count": 12,
                "output_path": str(root / "sheet.png"),
                "overwrite": True,
            },
        ),
    }
    measurements = {}
    for name, operation in operations.items():
        measurements[name] = measure(operation, samples)
        print(f"{name}: {measurements[name]}", file=sys.stderr, flush=True)
    if diff_lines:
        diff_path = root / "large-notes.mlt"
        diff_document = ProjectDocument.new(
            diff_path,
            width=320,
            height=240,
            fps_num=30,
            fps_den=1,
            title="\n".join(
                f"Original note {index}: {'a' * 80}" for index in range(diff_lines)
            ),
        )
        diff_path.write_bytes(diff_document.to_bytes())
        diff_arguments: dict[str, object] = {
            "project_path": str(diff_path),
            "expected_revision": ProjectDocument.load(diff_path).revision,
            "operations": [
                {
                    "op": "set_notes",
                    "notes": "\n".join(
                        f"Revised note {index}: {'b' * 80}"
                        for index in range(diff_lines)
                    ),
                }
            ],
            "max_diff_lines": 20,
        }
        tracemalloc.start()
        try:
            measurements["plan_large_diff"] = measure(
                lambda: call("plan_project_edit", diff_arguments), 1
            )
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        measurements["plan_large_diff"]["peak_python_bytes"] = peak
        print(
            f"plan_large_diff: {measurements['plan_large_diff']}",
            file=sys.stderr,
            flush=True,
        )
    return {
        "version": __version__,
        "python": platform.python_version(),
        "system": platform.platform(),
        "clips": clips,
        "width": width,
        "height": height,
        "project_bytes": path.stat().st_size,
        "diff_input_lines": diff_lines,
        "scope": "Public MCP dispatch; excludes client transport and AI latency. Synthetic repeated one-second source; no effects.",
        "measurements": measurements,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clips", type=int, default=1000)
    parser.add_argument("--samples", type=int, default=3)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--4k", dest="uhd", action="store_true")
    mode.add_argument(
        "--edits-only",
        action="store_true",
        help="Time in-memory edits without Shotcut.",
    )
    parser.add_argument("--diff-lines", type=int, default=10000)
    arguments = parser.parse_args()
    if not 1 <= arguments.clips <= 10000 or not 1 <= arguments.samples <= 20:
        parser.error("Use 1..10000 clips and 1..20 samples.")
    if arguments.edits_only and arguments.clips < 50:
        parser.error("Use at least 50 clips with --edits-only.")
    if not 0 <= arguments.diff_lines <= 100000:
        parser.error("Use 0..100000 diff lines; zero skips the memory measurement.")
    with tempfile.TemporaryDirectory(prefix="shotcut-mcp-benchmark-") as directory:
        root = Path(directory)
        if arguments.edits_only:
            result = benchmark_edits(root, arguments.clips, arguments.samples)
        else:
            result = benchmark(
                root,
                arguments.clips,
                arguments.samples,
                arguments.uhd,
                arguments.diff_lines,
            )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
