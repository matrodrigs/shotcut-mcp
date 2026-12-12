from __future__ import annotations

import itertools
import math
import xml.etree.ElementTree as ET

from ..errors import ToolError
from ..infrastructure.mlt_xml import clock_to_frames, property_value
from ..protocol import is_array, is_object
from .edit_values import integer, number


def timewarp_range(
    source_in: int, source_out: int, length: int, speed: float
) -> tuple[int, int]:
    origin = source_in if speed > 0 else length - 1 - source_out
    mapped_in = math.floor(origin / abs(speed))
    duration = max(1, math.ceil((source_out - source_in + 1) / abs(speed)))
    return mapped_in, mapped_in + duration - 1


def _mapped_source_interval(
    source_in: int, source_out: int, start: float, end: float, *, forward: bool
) -> tuple[int, int]:
    first = math.floor(start + 1e-9)
    stop = math.ceil(end - 1e-9)
    if forward:
        return source_in + first, min(source_out, source_in + stop - 1)
    return max(source_in, source_out + 1 - stop), source_out - first


def timewarp_source_range(
    service: ET.Element, frame_in: int, frame_out: int
) -> tuple[int, int, int]:
    try:
        source_in, source_out, length = (
            int(property_value(service, f"shotcut:mcpOriginal{name}") or "")
            for name in ("In", "Out", "Length")
        )
        speed = float(property_value(service, "warp_speed") or "")
        if not (0 <= source_in <= source_out < length and 0.05 <= abs(speed) <= 100):
            raise ValueError
        mapped_in, mapped_out = timewarp_range(source_in, source_out, length, speed)
        if not mapped_in <= frame_in <= frame_out <= mapped_out:
            raise ValueError
    except (ValueError, OverflowError) as exc:
        raise ToolError(
            "Cannot determine the original source interval for this timewarp. "
            "Restore or reinsert the original clip before changing its speed."
        ) from exc
    first, last = _mapped_source_interval(
        source_in,
        source_out,
        (frame_in - mapped_in) * abs(speed),
        (frame_out - mapped_in + 1) * abs(speed),
        forward=speed > 0,
    )
    return first, last, length


def parse_keyframes(raw_keyframes: object) -> list[tuple[int, float]]:
    if not is_array(raw_keyframes) or not 2 <= len(raw_keyframes) <= 64:
        raise ToolError("keyframes must contain between 2 and 64 points.")
    keyframes: list[tuple[int, float]] = []
    for index, raw in enumerate(raw_keyframes):
        if not is_object(raw):
            raise ToolError(f"keyframes[{index}] must be an object.")
        frame = integer(raw.get("frame"), f"keyframes[{index}].frame", 0)
        speed = number(raw.get("speed"), f"keyframes[{index}].speed")
        keyframes.append((frame, speed))
    _validate_keyframes(keyframes)
    return keyframes


def _validate_keyframes(keyframes: list[tuple[int, float]]) -> None:
    for index, (frame, speed) in enumerate(keyframes):
        if not 0.01 <= abs(speed) <= 100:
            raise ToolError(
                f"keyframes[{index}].speed must be between -100 and -0.01 "
                "or 0.01 and 100."
            )
        if index and frame <= keyframes[index - 1][0]:
            raise ToolError("Speed-map frames must be strictly increasing.")
    if keyframes[0][0] != 0:
        raise ToolError("The first speed-map keyframe must be at frame 0.")
    forward = keyframes[0][1] > 0
    if any((speed > 0) != forward for _, speed in keyframes[1:]):
        raise ToolError(
            "All speed-map keyframes must use the same playback direction; "
            "zero-crossing maps are not supported."
        )


def _speed_map_distance(frames: int, keyframes: list[tuple[int, float]]) -> float:
    """Sum per-frame speeds, matching MLT's discrete timeremap integration."""

    distance = 0.0
    for (start, speed), (end, next_speed) in itertools.pairwise(keyframes):
        speed = abs(speed)
        next_speed = abs(next_speed)
        count = min(max(0, frames - start), end - start)
        slope = (next_speed - speed) / (end - start)
        distance += count * speed + slope * count * (count - 1) / 2
        if frames <= end:
            return distance
    start, speed = keyframes[-1]
    return distance + max(0, frames - start) * abs(speed)


def _speed_map_duration(
    source_frames: int, keyframes: list[tuple[int, float]], *, forward: bool
) -> int:
    low, high = (
        1,
        math.ceil(source_frames / min(abs(speed) for _, speed in keyframes)),
    )
    while low < high:
        middle = (low + high) // 2
        distance = _speed_map_distance(middle, keyframes)
        past_end = (
            distance + 1e-9 >= source_frames
            if forward
            else distance > source_frames - 1 + 1e-9
        )
        if past_end:
            high = middle
        else:
            low = middle + 1
    return low


def speed_map_range(
    frame_in: int, frame_out: int, keyframes: list[tuple[int, float]]
) -> tuple[int, int, str]:
    forward = keyframes[0][1] > 0
    source_frames = frame_out - frame_in + 1
    duration = _speed_map_duration(source_frames, keyframes, forward=forward)
    if not forward and frame_out - _speed_map_distance(duration - 1, keyframes) <= 1e-9:
        raise ToolError(
            "This reverse speed map reaches source frame zero, where the tested MLT "
            "timeremap can return an invalid frame due to floating-point integration. "
            "Use set_clip_speed for constant reversal, or select a source range above zero.",
            code="speed_map_reverse_boundary_unsupported",
            recommended_action="use_constant_speed_or_select_source_range_above_zero",
            recommended_tool="shotcut_capabilities",
        )
    if keyframes[-1][0] >= duration:
        raise ToolError("A speed-map keyframe lies beyond the resulting clip duration.")
    mapped_in = frame_in if forward else frame_out
    mapped_out = mapped_in + duration - 1
    return mapped_in, mapped_out, "forward" if forward else "reverse"


def speed_map_source_range(
    service: ET.Element, link: ET.Element, frame_in: int, frame_out: int, fps: float
) -> tuple[int, int]:
    """Recover the selected source interval after entry-only trims or splits.

    Persisted source bounds preserve the partial last frame across replacements.
    A legacy or externally changed map lacks that evidence: never guess a range.
    """

    try:
        source_in, source_out, mapped_in, mapped_out = (
            int(property_value(link, f"shotcut:mcp{name}") or "")
            for name in ("SourceIn", "SourceOut", "MapIn", "MapOut")
        )
        serialized = property_value(link, "speed_map") or ""
        if not serialized or serialized != property_value(link, "shotcut:mcpSpeedMap"):
            raise ValueError("unowned speed map")
        if not (
            0 <= source_in <= source_out
            and mapped_in <= frame_in <= frame_out <= mapped_out
        ):
            raise ValueError("selection outside the mapped interval")
        if (
            clock_to_frames(service.get("in"), fps),
            clock_to_frames(service.get("out"), fps),
        ) != (0, mapped_out) or (
            clock_to_frames(link.get("in"), fps),
            clock_to_frames(link.get("out"), fps),
        ) != (mapped_in, mapped_out):
            raise ValueError("changed mapping origin")
        points = serialized.split(";", 64)
        if not 2 <= len(points) <= 64:
            raise ValueError("invalid map")
        previous = []
        for point in points:
            frame, speed = point.split("=", 1)
            previous.append((int(frame), float(speed)))
        _validate_keyframes(previous)
    except (ValueError, TypeError, ToolError) as exc:
        raise ToolError(
            "The existing speed map has no trustworthy original source range. "
            "Restore the source clip from a backup or reinsert it before replacing its map.",
            code="speed_map_source_range_unknown",
            recommended_action="restore_source_clip_before_replacing_speed_map",
            recommended_tool="list_project_backups",
        ) from exc
    start = _speed_map_distance(frame_in - mapped_in, previous)
    end = _speed_map_distance(frame_out - mapped_in + 1, previous)
    return _mapped_source_interval(
        source_in, source_out, start, end, forward=previous[0][1] > 0
    )
