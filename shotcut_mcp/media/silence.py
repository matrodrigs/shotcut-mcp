from __future__ import annotations

import math
from collections import Counter

from ..editing.edit_values import boolean as _boolean
from ..editing.edit_values import integer as _int
from ..editing.edit_values import number as _number
from ..editing.project_snapshot import project_resources
from ..errors import ConflictError, ToolError
from ..infrastructure.storage import staged_file
from ..platform import expand_path, timeline_silences
from ..project import (
    MAX_OPERATIONS,
    ProjectDocument,
    check_project_revision,
    preview_edit_operations,
)


def _track_timing(
    document: ProjectDocument,
) -> tuple[dict[str, int], set[str], list[tuple[int, int]]]:
    durations: dict[str, int] = {}
    unlocked: set[str] = set()
    transitions: list[tuple[int, int]] = []
    for track in document.tracks():
        editable = track.properties().get("shotcut:lock") != "1"
        if editable:
            unlocked.add(track.id)
        cursor = 0
        for item in document.timeline_items(track.playlist):
            end = cursor + document.item_duration(item)
            if editable and document.is_transition(item):
                transitions.append((cursor, end))
            cursor = end
        durations[track.id] = cursor
    merged: list[tuple[int, int]] = []
    for start, end in sorted(transitions):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return durations, unlocked, merged


def plan_silence_cuts(arguments: dict[str, object]) -> dict[str, object]:
    path = expand_path(arguments.get("project_path", ""))
    document = ProjectDocument.load(path)
    if arguments.get("expected_revision") != document.revision:
        raise ConflictError(
            "Inspect the saved project before planning cuts.",
            current_revision=document.revision,
        )
    if any(ref["exists"] is False for ref in project_resources(document)):
        raise ToolError(
            "Resolve missing media before measuring timeline silence.",
            recommended_tool="diagnose_missing_media",
        )
    durations, unlocked, transitions = _track_timing(document)
    timeline_end = max(durations.values(), default=0)
    analysis_end = timeline_end
    source_data = document.source
    selected_id = None
    if "analysis_track" in arguments:
        selected_id = document.find_track(arguments["analysis_track"]).id
        analysis_end = durations[selected_id]
        for track in document.tracks():
            track.update_visibility({"muted": track.id != selected_id})
        source_data = document.to_bytes()
    options = {
        key: _boolean(arguments.get(key, False), key)
        for key in ("ripple_markers", "ripple_subtitles")
    }
    fps = document.fps
    first = _int(arguments.get("in_frame", 0), "in_frame", 0)
    last = _int(arguments.get("out_frame", analysis_end - 1), "out_frame", first)
    if last >= analysis_end or (last - first + 1) / fps > 600:
        raise ToolError("Select up to 10 minutes within the saved timeline.")
    margin = _number(arguments.get("margin_seconds", 0.15), "margin_seconds", 0)
    with staged_file(path, source_data) as source:
        intervals = timeline_silences(source, first, last, arguments)

    remaining = durations.copy()
    cuts: list[tuple[int, int]] = []
    operations: list[dict[str, object]] = []
    skipped: Counter[str] = Counter()
    for start, end in reversed(intervals):
        left = max(first, first + math.ceil((start + margin) * fps))
        stop = min(last + 1, first + math.floor((end - margin) * fps))
        if start <= 0 and end + 1 / 48000 >= (last - first + 1) / fps:
            skipped["fully_silent"] += 1
            continue
        if stop <= left:
            skipped["margin"] += 1
            continue
        while transitions and transitions[-1][0] > stop:
            transitions.pop()
        if transitions and transitions[-1][1] >= left:
            skipped["transition"] += 1
            continue
        ids = [
            tid
            for tid, length in durations.items()
            if tid in unlocked and length > left
        ]
        if not ids:
            skipped["no_editable_track"] += 1
            continue
        duration = min(stop, max(durations[tid] for tid in ids)) - left
        for tid in ids:
            remaining[tid] -= min(stop, durations[tid]) - left
        operations.append(
            {
                "op": "remove_range",
                "tracks": ids,
                "position_frame": left,
                "duration_frames": duration,
                "ripple": True,
                **options,
            }
        )
        cuts.append((left, duration))
        if len(operations) > MAX_OPERATIONS:
            raise ToolError(
                "The cuts exceed one edit batch. Choose a shorter analysis range."
            )
    affected = [tid for tid in durations if remaining[tid] != durations[tid]]
    remaining_frames = max(remaining.values(), default=0)
    warnings = []
    if cuts and len(unlocked) < len(durations):
        warnings.append("Locked tracks stay in place. Check sync against the preview.")
    if (
        cuts
        and not options["ripple_markers"]
        and document.markers_container() is not None
    ):
        warnings.append(
            "Markers stay in place. Set ripple_markers to move them with cuts."
        )
    if (
        cuts
        and not options["ripple_subtitles"]
        and document.main_tractor().find(
            "filter/property[@name='mlt_service'][.='subtitle_feed']"
        )
        is not None
    ):
        warnings.append(
            "Captions stay in place. Set ripple_subtitles to move them with cuts."
        )
    result: dict[str, object] = {
        "analysis_track": selected_id,
        "affected_tracks": affected,
        "remaining_frames": remaining_frames,
        "removed_frames": timeline_end - remaining_frames,
        "skipped": dict(skipped),
        "warnings": warnings,
        "project_path": str(path),
        "expected_revision": document.revision,
        "operations": operations,
        "cuts": [
            {"in_frame": at, "duration_frames": length} for at, length in reversed(cuts)
        ],
        "review": None,
    }
    if cuts:
        focus, _ = max(cuts, key=lambda cut: cut[1])
        focus -= sum(length for at, length in cuts if at < focus)
        end_frame = remaining_frames - 1
        if end_frame < 0:
            raise ToolError("The proposed edit leaves no timeline to review.")
        first_review = max(0, min(focus - round(2 * fps), end_frame))
        last_review = min(end_frame, first_review + max(1, math.floor(4 * fps)) - 1)
        result["review"] = preview_edit_operations(
            {
                "project_path": str(path),
                "expected_revision": document.revision,
                "operations": operations,
            },
            {"in_frame": first_review, "out_frame": last_review},
        )
    else:
        check_project_revision(path, document.revision)
    return result
