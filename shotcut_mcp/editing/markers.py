from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable

from ..errors import ToolError
from ..infrastructure.mlt_xml import clock_to_frames, property_value, set_property
from .edit_values import integer

FrameReader = Callable[[str | None], int | None]


def _frames_to_clock(frames: int, fps: float) -> str:
    total_ms = round(frames * 1000 / fps)
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def add(
    container: ET.Element, operation: dict[str, object], fps: float
) -> dict[str, object]:
    keys = [
        int(item.get("name", "-1"))
        for item in container.findall("properties")
        if item.get("name", "").isdigit()
    ]
    key = max(keys, default=-1) + 1
    start = integer(operation.get("start_frame"), "start_frame", 0)
    end = integer(operation.get("end_frame", start), "end_frame", start)
    text = operation.get("text", f"Marker {key + 1}")
    color = operation.get("color", "#00A0FF")
    if (
        not isinstance(text, str)
        or not isinstance(color, str)
        or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color)
    ):
        raise ToolError("Invalid marker text or color.")
    marker = ET.SubElement(container, "properties", {"name": str(key)})
    set_property(marker, "text", text)
    set_property(marker, "start", _frames_to_clock(start, fps))
    set_property(marker, "end", _frames_to_clock(end, fps))
    set_property(marker, "color", color.upper())
    return {"marker_id": str(key), "start_frame": start, "end_frame": end}


def find(container: ET.Element | None, marker_id: str) -> tuple[ET.Element, ET.Element]:
    matches = (
        [
            item
            for item in container.findall("properties")
            if item.get("name") == marker_id
        ]
        if container is not None
        else []
    )
    if len(matches) != 1 or container is None:
        raise ToolError(f"Marker not found uniquely: {marker_id}")
    return container, matches[0]


def update(
    marker: ET.Element,
    operation: dict[str, object],
    fps: float,
    read_frame: FrameReader,
) -> dict[str, object]:
    raw_start = property_value(marker, "start")
    raw_end = property_value(marker, "end")
    retime = "start_frame" in operation or "end_frame" in operation
    start = read_frame(raw_start) if retime else clock_to_frames(raw_start, fps)
    end = read_frame(raw_end) if retime else clock_to_frames(raw_end, fps)
    before = {
        "text": property_value(marker, "text"),
        "start_frame": start,
        "end_frame": end,
        "color": property_value(marker, "color"),
    }
    if retime:
        point = end is None or end == start
        start = integer(operation.get("start_frame", start or 0), "start_frame", 0)
        end = integer(
            operation.get("end_frame", start if point else end), "end_frame", 0
        )
        if end < start:
            raise ToolError("end_frame must be greater than or equal to start_frame.")
        set_property(marker, "start", _frames_to_clock(start, fps))
        set_property(marker, "end", _frames_to_clock(end, fps))
    if "text" in operation:
        text = operation["text"]
        if not isinstance(text, str):
            raise ToolError("text must be a string.")
        set_property(marker, "text", text)
    if "color" in operation:
        color = operation["color"]
        if not isinstance(color, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            raise ToolError("color must use #RRGGBB.")
        set_property(marker, "color", color.upper())
    return {
        "marker_id": marker.get("name"),
        "updated": True,
        "before": before,
        "after": {
            "text": property_value(marker, "text"),
            "start_frame": start,
            "end_frame": end,
            "color": property_value(marker, "color"),
        },
    }


def shift(
    container: ET.Element | None,
    boundary: int,
    delta: int,
    read_frame: FrameReader,
) -> None:
    if delta == 0 or container is None:
        return
    for marker in container.findall("properties"):
        start = read_frame(property_value(marker, "start"))
        for prop in marker.findall("property"):
            if prop.get("name") not in {"start", "end"} or not prop.text:
                continue
            frame = read_frame(prop.text)
            if frame is None or frame < boundary:
                continue
            if prop.get("name") == "end" and frame == boundary and start != frame:
                continue
            prop.text = str(max(boundary, frame + delta))
