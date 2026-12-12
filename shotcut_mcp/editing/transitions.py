from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator, Mapping

from ..errors import ToolError
from ..infrastructure.mlt_xml import clock_to_frames, property_value, set_property
from ..protocol import is_object
from .edit_values import boolean
from .track_layout import TrackRef

_COMPOSITES = {"qtblend", "movit.overlay", "frei0r.cairoblend"}


def _transition(
    new_id: Callable[[str], str],
    service: str,
    a_track: int,
    b_track: int,
    **props: object,
) -> ET.Element:
    transition = ET.Element("transition", {"id": new_id("transition")})
    set_property(transition, "a_track", a_track)
    set_property(transition, "b_track", b_track)
    for key, value in props.items():
        set_property(transition, key, value)
    set_property(transition, "mlt_service", service)
    return transition


def composite(main: ET.Element, index: int) -> ET.Element | None:
    for item in main.findall("transition"):
        if (
            property_value(item, "b_track") == str(index)
            and property_value(item, "mlt_service") in _COMPOSITES
        ):
            return item
    return None


def _bottom_video(tracks: list[TrackRef]) -> int:
    return next((track.xml_index for track in tracks if track.kind == "video"), 0)


def defaults(
    main: ET.Element,
    tracks: list[TrackRef],
    new_id: Callable[[str], str],
) -> Iterator[ET.Element]:
    mixes = set()
    composites = set()
    for item in main.findall("transition"):
        service = property_value(item, "mlt_service")
        target = property_value(item, "b_track")
        if service == "mix" and property_value(item, "always_active") == "1":
            mixes.add(target)
        elif service in _COMPOSITES:
            composites.add(target)
    bottom = _bottom_video(tracks)
    for track in tracks:
        index = track.xml_index
        if str(index) not in mixes:
            mix = _transition(new_id, "mix", 0, index, always_active=1, sum=1)
            set_property(mix, "shotcut:mcpDefault", 1)
            yield mix
        if track.kind == "video" and str(index) not in composites:
            source = 0 if index == bottom else bottom
            blend = _transition(new_id, "qtblend", source, index, threads=0)
            set_property(blend, "disable", int(index == bottom))
            set_property(blend, "shotcut:mcpDefault", 1)
            yield blend


def remap(
    main: ET.Element,
    tracks: list[TrackRef],
    mapping: Mapping[int, int | None],
) -> None:
    bottom_video = _bottom_video(tracks)
    composites: dict[ET.Element, int] = {}
    for transition in main.findall("transition"):
        a = property_value(transition, "a_track")
        b = property_value(transition, "b_track")
        if a is None or b is None:
            continue
        old_a, old_b = int(a), int(b)
        new_a, new_b = mapping.get(old_a, old_a), mapping.get(old_b, old_b)
        if (
            new_b is not None
            and property_value(transition, "shotcut:mcpDefault") == "1"
            and property_value(transition, "mlt_service") == "qtblend"
        ):
            new_a = 0 if new_b == bottom_video else bottom_video
            if (old_a == 0) != (new_a == 0):
                set_property(transition, "disable", 1 if new_a == 0 else 0)
            composites[transition] = new_b
        if new_a is None or new_b is None:
            main.remove(transition)
            continue
        set_property(transition, "a_track", new_a)
        set_property(transition, "b_track", new_b)
    ordered = iter(sorted(composites, key=composites.__getitem__))
    for index, child in enumerate(main):
        if child in composites:
            main[index] = next(ordered)


def overlap(
    operation: dict[str, object],
    left: ET.Element,
    right: ET.Element,
    duration: int,
    left_out: int,
    right_in: int,
    new_id: Callable[[str], str],
) -> ET.Element:
    tractor_id = new_id("tractor_transition")
    tractor = ET.Element(
        "tractor", {"id": tractor_id, "in": "0", "out": str(duration - 1)}
    )
    set_property(tractor, "shotcut:transition", 1)
    set_property(tractor, "shotcut:caption", operation.get("name", "Transition"))
    left_cut = left_out - duration
    right_cut = right_in + duration
    ET.SubElement(
        tractor,
        "track",
        {
            "producer": left.get("producer", ""),
            "in": str(left_cut + 1),
            "out": str(left_out),
        },
    )
    ET.SubElement(
        tractor,
        "track",
        {
            "producer": right.get("producer", ""),
            "in": str(right_in),
            "out": str(right_cut - 1),
        },
    )
    video_service = operation.get("service", "luma")
    if not isinstance(video_service, str) or not re.fullmatch(
        r"[A-Za-z0-9_.:+-]+", video_service
    ):
        raise ToolError("Invalid transition service.")
    video = _transition(new_id, video_service, 0, 1)
    video.set("out", str(duration - 1))
    properties = operation.get("properties", {})
    if not is_object(properties):
        raise ToolError("Transition properties must be an object.")
    for name, value in properties.items():
        set_property(video, name, value)
    tractor.append(video)
    audio_crossfade = boolean(operation.get("audio_crossfade", True), "audio_crossfade")
    if audio_crossfade:
        audio = _transition(new_id, "mix", 0, 1, start=-2, accepts_blanks=1)
        audio.set("out", str(duration - 1))
        tractor.append(audio)
    # These occurrences survive the transition; retain their batch identities.
    left.set("out", str(left_cut))
    right.set("in", str(right_cut))
    return tractor


def restore_cut(
    tractor: ET.Element, left: ET.Element, right: ET.Element, duration: int, fps: float
) -> None:
    nested_tracks = tractor.findall("track")
    nested_transitions = tractor.findall("transition")
    allowed_tags = {"property", "track", "transition"}
    nested_durations = []
    for item in nested_tracks:
        nested_in = clock_to_frames(item.get("in"), fps)
        nested_out = clock_to_frames(item.get("out"), fps)
        nested_durations.append(
            nested_out - (nested_in or 0) + 1 if nested_out is not None else None
        )
    signature_is_known = (
        len(nested_tracks) == 2
        and 1 <= len(nested_transitions) <= 2
        and all(child.tag in allowed_tags for child in tractor)
        and nested_tracks[0].get("producer") == left.get("producer")
        and nested_tracks[1].get("producer") == right.get("producer")
        and all(
            property_value(item, "a_track") == "0"
            and property_value(item, "b_track") == "1"
            for item in nested_transitions
        )
        and all(item_duration == duration for item_duration in nested_durations)
    )
    if not signature_is_known:
        raise ToolError("The transition structure is not recognized.")
    if left.tag != "entry" or right.tag != "entry":
        raise ToolError("The transition does not have recognizable adjacent clips.")
    left.set("out", nested_tracks[0].get("out", left.get("out", "0")))
    right.set("in", nested_tracks[1].get("in", right.get("in", "0")))
