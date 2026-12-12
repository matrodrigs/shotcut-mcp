from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from ..errors import ToolError
from ..infrastructure.mlt_xml import properties, set_property
from .edit_values import boolean

BACKGROUND_ID = "background"
MAIN_BIN_IDS = {"main_bin", "main bin"}
_TRACK_HIDE_MODES = ("", "video", "audio", "both")


@dataclass
class TrackRef:
    xml_index: int
    element: ET.Element
    playlist: ET.Element
    kind: str
    name: str

    @property
    def id(self) -> str:
        return self.playlist.get("id", "")

    def properties(self) -> dict[str, str]:
        result = properties(self.playlist)
        mode = self.element.get("hide")
        if mode in _TRACK_HIDE_MODES[1:]:
            result["hide"] = str(_TRACK_HIDE_MODES.index(mode))
        return result

    def update_visibility(self, operation: dict[str, object]) -> None:
        if "hidden" not in operation and "muted" not in operation:
            return
        current = self.properties().get("hide", "0")
        if current not in {"0", "1", "2", "3"}:
            raise ToolError(f"Unrecognized track visibility value: {current}")
        hide = int(current)
        for field, bit in (("hidden", 1), ("muted", 2)):
            if field in operation:
                enabled = boolean(operation[field], field)
                hide = (hide | bit) if enabled else (hide & ~bit)
        set_property(self.playlist, "hide", hide)
        if hide:
            self.element.set("hide", _TRACK_HIDE_MODES[hide])
        else:
            self.element.attrib.pop("hide", None)


def read(
    container: ET.Element, ids: Mapping[str, ET.Element], *, include_special: bool
) -> list[TrackRef]:
    refs: list[TrackRef] = []
    for xml_index, track in enumerate(container.findall("track")):
        playlist = ids.get(track.get("producer", ""))
        if playlist is None or playlist.tag != "playlist":
            continue
        playlist_id = playlist.get("id", "")
        if not include_special and playlist_id in {BACKGROUND_ID, *MAIN_BIN_IDS}:
            continue
        props = properties(playlist)
        kind = "audio" if props.get("shotcut:audio") == "1" else "video"
        if props.get("shotcut:video") != "1" and props.get("shotcut:audio") != "1":
            kind = "unknown"
        refs.append(
            TrackRef(
                xml_index=xml_index,
                element=track,
                playlist=playlist,
                kind=kind,
                name=props.get("shotcut:name") or playlist_id or f"Track {xml_index}",
            )
        )
    return refs


def _unique_name(
    name: object, tracks: list[TrackRef], current: TrackRef | None = None
) -> str:
    if not isinstance(name, str) or not name.strip():
        raise ToolError("name must be a non-empty string.")
    if any(
        track.name == name and (current is None or track.id != current.id)
        for track in tracks
    ):
        raise ToolError(f"A track named {name!r} already exists.")
    return name


def empty_playlist(playlist_id: str, kind: str, name: str) -> ET.Element:
    playlist = ET.Element("playlist", {"id": playlist_id})
    set_property(playlist, f"shotcut:{kind}", 1)
    set_property(playlist, "shotcut:name", name)
    if kind == "audio":
        set_property(playlist, "hide", 1)
    ET.SubElement(playlist, "blank", {"length": "1"})
    return playlist


def insert(
    container: ET.Element,
    tracks: list[TrackRef],
    operation: dict[str, object],
    new_id: Callable[[str], str],
) -> TrackRef:
    kind = operation.get("kind")
    if not isinstance(kind, str) or kind not in {"video", "audio"}:
        raise ToolError("kind must be video or audio.")
    number = 1 + sum(track.kind == kind for track in tracks)
    default = ("V" if kind == "video" else "A") + str(number)
    name = _unique_name(operation.get("name") or default, tracks)
    playlist_id = new_id("playlist")
    playlist = empty_playlist(playlist_id, kind, name)
    element = ET.Element("track", {"producer": playlist_id})
    first_audio = next((t.element for t in tracks if t.kind == "audio"), None)
    position = xml_index = 0
    for index, child in enumerate(container):
        if kind == "video" and child is first_audio:
            position = index
            break
        if child.tag == "track":
            position = index + 1
            xml_index += 1
    container.insert(position, element)
    return TrackRef(xml_index, element, playlist, kind, name)


def index_changes(
    previous: list[ET.Element], container: ET.Element
) -> dict[int, int | None]:
    positions = {item: i for i, item in enumerate(container.findall("track"))}
    return {i: positions.get(item) for i, item in enumerate(previous)}


def move_before(container: ET.Element, track: ET.Element, before: ET.Element) -> None:
    container.remove(track)
    container.insert(list(container).index(before), track)


def update(
    track: TrackRef,
    operation: dict[str, object],
    tracks: list[TrackRef],
) -> None:
    if "name" in operation:
        track.name = _unique_name(operation["name"], tracks, track)
        set_property(track.playlist, "shotcut:name", track.name)
    if "locked" in operation:
        locked = boolean(operation["locked"], "locked")
        set_property(track.playlist, "shotcut:lock", int(locked))
    track.update_visibility(operation)
