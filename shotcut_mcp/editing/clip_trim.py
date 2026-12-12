from __future__ import annotations

from dataclasses import dataclass

from ..errors import ToolError
from .edit_values import boolean, integer


@dataclass(frozen=True)
class Trim:
    in_frame: int
    out_frame: int
    start_duration_change: int
    end_duration_change: int
    end_offset: int
    ripple: bool
    ripple_scope: str
    ripple_markers: bool

    @property
    def duration_change(self) -> int:
        return self.start_duration_change + self.end_duration_change


def plan_trim(operation: dict[str, object], frame_in: int, frame_out: int) -> Trim:
    scope = operation.get("ripple_scope", "track")
    if scope != "track" and scope != "all_unlocked":
        raise ToolError("ripple_scope must be track or all_unlocked.")
    edge = operation.get("edge")
    if edge is None:
        if scope != "track":
            raise ToolError("ripple_scope requires an edge+delta trim.")
        start = integer(operation.get("in_frame", frame_in), "in_frame", 0)
        end = integer(operation.get("out_frame", frame_out), "out_frame", 0)
    else:
        if edge not in {"start", "end"}:
            raise ToolError("edge must be start or end.")
        delta = integer(operation.get("delta"), "delta")
        if delta == 0:
            raise ToolError("delta must not be zero.")
        start = frame_in + delta if edge == "start" else frame_in
        end = frame_out + delta if edge == "end" else frame_out

    ripple = boolean(operation.get("ripple", True), "ripple")
    markers = boolean(operation.get("ripple_markers", False), "ripple_markers")
    if not ripple and (scope != "track" or markers):
        raise ToolError("Ripple scope and marker shifting require ripple=true.")
    if operation.get("ripple_tracks") not in (None, [], False):
        raise ToolError(
            "ripple_tracks is not supported; use ripple_scope=all_unlocked."
        )
    return Trim(
        in_frame=start,
        out_frame=end,
        start_duration_change=frame_in - start,
        end_duration_change=end - frame_out,
        end_offset=min(frame_out, end) - frame_in + 1,
        ripple=ripple,
        ripple_scope=scope,
        ripple_markers=markers,
    )
