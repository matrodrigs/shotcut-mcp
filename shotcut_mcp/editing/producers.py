from __future__ import annotations

import math
import os
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from pathlib import Path

from ..errors import ToolError
from ..infrastructure.mlt_xml import (
    property_value,
    remove_property,
    resource_references,
    set_property,
)
from ..media.analysis import ProbePayload, media_duration, shotcut_file_hash
from ..protocol import is_object
from .edit_values import boolean, integer, number

_STREAM_SELECTION = ("audio_index", "video_index", "astream", "vstream")


def _resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else path.expanduser().resolve()


def media_path(operation: Mapping[str, object]) -> Path:
    value = operation.get("path")
    if not isinstance(value, str):
        raise ToolError("path must be a string.")
    path = _resolve_path(value)
    if not path.is_file():
        raise ToolError(f"Media not found: {path}")
    return path


def _media_info(payload: ProbePayload) -> tuple[str, float | None]:
    duration = media_duration(payload)
    if duration is not None:
        return "avformat-novalidate", duration
    if any(
        stream.get("codec_type") == "video" for stream in payload.get("streams", [])
    ):
        return "qimage", None
    raise ToolError("Media has no duration or still-image video stream.")


def _frames_covering_seconds(seconds: float, fps: float) -> int:
    frames = seconds * fps
    nearest = round(frames)
    # FFprobe prints durations to microsecond precision, including exact frame boundaries.
    if round(nearest / fps, 6) == seconds:
        return nearest
    return math.ceil(frames)


def _new_clip(
    producer_id: str,
    length: int,
    frame_in: int = 0,
    frame_out: int | None = None,
) -> tuple[ET.Element, ET.Element]:
    producer = ET.Element(
        "producer", {"id": producer_id, "in": "0", "out": str(length - 1)}
    )
    set_property(producer, "length", length)
    set_property(producer, "eof", "pause")
    entry = ET.Element(
        "entry",
        {
            "producer": producer_id,
            "in": str(frame_in),
            "out": str(length - 1 if frame_out is None else frame_out),
        },
    )
    return producer, entry


def background(
    producer_id: str, playlist_id: str, duration: int
) -> tuple[ET.Element, ET.Element]:
    producer, entry = _new_clip(producer_id, duration)
    set_property(producer, "resource", "0")
    set_property(producer, "mlt_service", "color")
    set_property(producer, "mlt_image_format", "rgba")
    set_property(producer, "set.test_audio", 0)
    playlist = ET.Element("playlist", {"id": playlist_id})
    playlist.append(entry)
    return producer, playlist


def _playback_flags(producer: ET.Element, service: str) -> None:
    for name in ("seekable", "shotcut:skipConvert"):
        if service == "avformat-novalidate":
            set_property(producer, name, 1)
        else:
            remove_property(producer, name)


def create_clip(
    operation: Mapping[str, object],
    path: Path,
    payload: ProbePayload,
    fps: float,
    new_id: Callable[[str], str],
) -> tuple[ET.Element, ET.Element]:
    service, duration = _media_info(payload)
    image_duration = number(
        operation.get("image_duration_seconds", 5.0), "image_duration_seconds", 0.04
    )
    length = max(1, _frames_covering_seconds(duration or image_duration, fps))
    if "in_frame" in operation:
        frame_in = integer(operation["in_frame"], "in_frame", 0)
    else:
        frame_in = round(number(operation.get("in_seconds", 0), "in_seconds", 0) * fps)
    if "out_frame" in operation:
        frame_out = integer(operation["out_frame"], "out_frame", 0)
    elif "out_seconds" in operation:
        seconds = number(operation["out_seconds"], "out_seconds", 0.001)
        frame_out = _frames_covering_seconds(seconds, fps) - 1
    else:
        frame_out = length - 1
    if frame_out < frame_in or frame_out >= length:
        raise ToolError(
            f"Invalid range: in={frame_in}, out={frame_out}, media={length} frames."
        )
    producer, entry = _new_clip(new_id("producer"), length, frame_in, frame_out)
    set_property(producer, "resource", str(path).replace("\\", "/"))
    set_property(producer, "mlt_service", service)
    set_property(producer, "shotcut:caption", operation.get("caption") or path.name)
    set_property(producer, "shotcut:hash", shotcut_file_hash(path))
    _playback_flags(producer, service)
    return producer, entry


def check_replaceable(original: ET.Element | None) -> None:
    if original is None or original.tag != "producer":
        raise ToolError(
            "replace_item_media currently supports regular producer-backed clips only."
        )
    service = property_value(original, "mlt_service")
    if service not in {"avformat", "avformat-novalidate", "qimage"}:
        raise ToolError(
            "replace_item_media supports ordinary media and still-image clips only."
        )
    if property_value(original, "shotcut:proxy") or property_value(
        original, "shotcut:proxyResource"
    ):
        raise ToolError(
            "Proxy-backed clips require a dedicated proxy-aware replacement."
        )


def replace_media(
    operation: Mapping[str, object],
    path: Path,
    payload: ProbePayload,
    fps: float,
    frame_out: int,
    isolate: Callable[[], ET.Element],
) -> tuple[ET.Element, str | None]:
    service, duration = _media_info(payload)
    length = (
        max(1, _frames_covering_seconds(duration, fps))
        if duration is not None
        else frame_out + 1
    )
    if frame_out >= length:
        raise ToolError(
            f"Replacement media has {length} frames; source frame {frame_out} is required."
        )
    producer = isolate()
    old_path = property_value(producer, "resource")
    producer.set("in", "0")
    producer.set("out", str(length - 1))
    set_property(producer, "length", length)
    set_property(producer, "resource", str(path).replace("\\", "/"))
    set_property(producer, "mlt_service", service)
    _playback_flags(producer, service)
    set_property(producer, "shotcut:hash", shotcut_file_hash(path))
    caption = operation.get("caption", path.name)
    if not isinstance(caption, str):
        raise ToolError("caption must be a string.")
    set_property(producer, "shotcut:caption", caption)
    for prop in producer.findall("property"):
        name = prop.get("name", "")
        if name in _STREAM_SELECTION or name.startswith("meta."):
            producer.remove(prop)
    return producer, old_path


def generator(
    operation: Mapping[str, object],
    new_id: Callable[[str], str],
    profile: Callable[[], ET.Element],
) -> tuple[ET.Element, ET.Element]:
    kind = operation.get("generator")
    if kind not in {"color", "text", "tone", "noise"}:
        raise ToolError("generator must be color, text, tone, or noise.")
    length = integer(operation.get("duration_frames"), "duration_frames", 1)
    producer, entry = _new_clip(new_id("producer"), length)
    if kind in {"color", "text"}:
        color = operation.get("color", "#00000000" if kind == "text" else "#000000")
        set_property(producer, "resource", color)
        set_property(producer, "mlt_service", "color")
        set_property(producer, "mlt_image_format", "rgba")
    elif kind == "tone":
        set_property(producer, "resource", "tone:")
        set_property(producer, "mlt_service", "tone")
        set_property(producer, "frequency", operation.get("frequency", 440))
        set_property(producer, "level", operation.get("level", -12))
    else:
        set_property(producer, "resource", "noise:")
        set_property(producer, "mlt_service", "noise")
    if kind == "text":
        text = operation.get("text")
        if not isinstance(text, str) or not text:
            raise ToolError("text must be a non-empty string.")
        element = ET.SubElement(
            producer,
            "filter",
            {"id": new_id("filter"), "in": "0", "out": str(length - 1)},
        )
        defaults: dict[str, object] = {
            "mlt_service": "dynamictext",
            "shotcut:filter": "dynamicText",
            "argument": text,
            "geometry": "10%/10%:80%x80%",
            "family": "Verdana" if os.name == "nt" else "Sans",
            "size": max(24, int(profile().get("height", "1080")) // 18),
            "fgcolour": "#ffffffff",
            "bgcolour": "#00000000",
            "olcolour": "#aa000000",
            "outline": 3,
            "halign": "center",
            "valign": "middle",
        }
        properties = operation.get("properties", {})
        if not is_object(properties):
            raise ToolError("Text generator properties must be an object.")
        defaults.update(properties)
        for name, value in defaults.items():
            set_property(element, name, value)
    return producer, entry


def relink(root: ET.Element, operation: Mapping[str, object]) -> dict[str, object]:
    old = operation.get("from")
    new = operation.get("to")
    if not isinstance(old, str) or not isinstance(new, str):
        raise ToolError("from and to must be strings.")
    new_path = _resolve_path(new)
    if not new_path.exists():
        raise ToolError(f"New resource not found: {new_path}")
    match_basename = boolean(operation.get("match_basename", False), "match_basename")
    allow_multiple = boolean(operation.get("allow_multiple", False), "allow_multiple")
    matches = [
        reference
        for reference in resource_references(root)
        if reference.decoded_value == old
        or (
            match_basename
            and Path(reference.decoded_value).name.casefold() == old.casefold()
        )
    ]
    if not matches:
        raise ToolError(f"No resource matches {old!r}.")
    if match_basename and len(matches) > 1 and not allow_multiple:
        raise ToolError(
            f"The basename {old!r} matches {len(matches)} resources; "
            "use the full path or allow_multiple=true."
        )
    digest = shotcut_file_hash(new_path)
    expected_hash = operation.get("expected_hash")
    if expected_hash is not None and (
        not isinstance(expected_hash, str)
        or digest.casefold() != expected_hash.casefold()
    ):
        raise ToolError(
            "The replacement no longer matches the diagnosed Shotcut hash.",
            code="relink_hash_changed",
            recommended_tool="diagnose_missing_media",
            recommended_action="repeat_missing_media_search",
        )
    normalized = str(new_path).replace("\\", "/")
    for reference in matches:
        reference.replace_path(normalized)
        if (
            reference.name == "warp_resource"
            and property_value(reference.owner, "shotcut:mcpOriginalResource")
            is not None
        ):
            set_property(reference.owner, "shotcut:mcpOriginalResource", normalized)
    owners = dict.fromkeys(reference.owner for reference in matches)
    for owner in owners:
        set_property(owner, "shotcut:hash", digest)
        set_property(owner, "shotcut:caption", new_path.name)
        for name in _STREAM_SELECTION:
            remove_property(owner, name)
    return {
        "relinked": len(matches),
        "owners_updated": len(owners),
        "to": str(new_path),
        "shotcut_hash": digest,
    }
