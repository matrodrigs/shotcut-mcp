"""Structure-preserving Shotcut MLT document model and edit operations."""

from __future__ import annotations

import copy
import hashlib
import itertools
import math
import os
import re
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import SupportsFloat, SupportsIndex, TypeVar

from . import MLT_VERSION, SHOTCUT_VERSION
from .errors import ToolError
from .media import ProbePayload, media_duration, probe_media_raw, shotcut_file_hash
from .mlt_xml import (
    clock_to_frames as _clock_to_frames,
)
from .mlt_xml import (
    properties as _properties,
)
from .mlt_xml import (
    property_value as _property,
)
from .mlt_xml import resource_references
from .protocol import is_array, is_object

SEQUENCE_TAGS = {"entry", "blank"}
BACKGROUND_ID = "background"
MAIN_BIN_IDS = {"main_bin", "main bin"}
DocumentT = TypeVar("DocumentT", bound="ProjectDocument")
OperationHandler = Callable[["ProjectDocument", dict[str, object]], dict[str, object]]
OperationHandlerT = TypeVar("OperationHandlerT", bound=OperationHandler)
ITEM_REF_PATTERN = re.compile(r"(?:item:[0-9a-f]{24}|@[A-Za-z][A-Za-z0-9_-]{0,63})")
MAX_PROJECT_BYTES = 128 * 1024 * 1024
MIN_PROJECT_SIZE_LIMIT = 1 * 1024 * 1024
MAX_PROJECT_SIZE_LIMIT = 512 * 1024 * 1024


@dataclass(frozen=True)
class EditOperationContract:
    """Runtime semantics that must also be projected into MCP capabilities."""

    selector_field: str | None = None
    item_ref_target: str | None = None
    alias_target: str | None = None


_EDIT_OPERATION_CONTRACTS: dict[str, EditOperationContract] = {}
_EDIT_OPERATION_HANDLERS: dict[str, OperationHandler] = {}


def edit_operation(
    *,
    selector_field: str | None = None,
    item_ref_target: str | None = None,
    alias_target: str | None = None,
) -> Callable[[OperationHandlerT], OperationHandlerT]:
    """Register one edit method and its selector/alias semantics together."""

    contract = EditOperationContract(
        selector_field=selector_field,
        item_ref_target=item_ref_target,
        alias_target=alias_target,
    )

    def register(method: OperationHandlerT) -> OperationHandlerT:
        name = method.__name__
        if name in _EDIT_OPERATION_CONTRACTS:
            raise RuntimeError(f"Duplicate edit operation registration: {name}")
        _EDIT_OPERATION_CONTRACTS[name] = contract
        _EDIT_OPERATION_HANDLERS[name] = method
        return method

    return register


def _project_size_limit() -> int:
    try:
        configured = int(
            os.environ.get("SHOTCUT_MCP_MAX_PROJECT_BYTES", str(MAX_PROJECT_BYTES))
        )
    except ValueError:
        configured = MAX_PROJECT_BYTES
    return max(MIN_PROJECT_SIZE_LIMIT, min(MAX_PROJECT_SIZE_LIMIT, configured))


def _ensure_project_size(path: Path, size: int) -> None:
    maximum = _project_size_limit()
    if size <= maximum:
        return
    maximum_mib = maximum / (1024 * 1024)
    raise ToolError(
        f"Project exceeds the {maximum_mib:g} MiB limit.",
        code="project_too_large",
        recommended_action="reduce_project_size_and_retry",
        details={
            "path": str(path),
            "maximum_bytes": maximum,
            "size_bytes": size,
        },
    )


def _unsupported_project_structure(
    message: str, path: Path, reason: str, **details: object
) -> ToolError:
    """Describe unsafe or ambiguous MLT structure through one recovery family."""

    return ToolError(
        message,
        code="unsupported_project_structure",
        recommended_action="restore_or_resave_project",
        recommended_tool="list_project_backups",
        details={"path": str(path), "reason": reason, **details},
    )


def project_revision(data: bytes) -> str:
    """Return the canonical content revision used for optimistic concurrency."""

    return hashlib.sha256(data).hexdigest()


def _set_property(element: ET.Element, name: str, value: object) -> None:
    for prop in element.findall("property"):
        if prop.get("name") == name:
            prop.text = str(value)
            return
    prop = ET.Element("property", {"name": name})
    prop.text = str(value)
    first_non_property = next(
        (index for index, child in enumerate(element) if child.tag != "property"),
        len(element),
    )
    element.insert(first_non_property, prop)


def _remove_property(element: ET.Element, name: str) -> None:
    for prop in list(element.findall("property")):
        if prop.get("name") == name:
            element.remove(prop)


def _int(value: object, label: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{label} must be an integer.")
    if minimum is not None and value < minimum:
        raise ToolError(f"{label} must be at least {minimum}.")
    return value


def _number(value: object, label: str, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(
        value, (str, bytes, bytearray, SupportsFloat, SupportsIndex)
    ):
        raise ToolError(f"{label} must be numeric.")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{label} must be numeric.") from exc
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        raise ToolError(f"{label} must be at least {minimum}.")
    return result


def _media_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else path.expanduser().resolve()


@dataclass(frozen=True)
class _AnimationPoint:
    frame: int
    transform: tuple[float, float, float, float] | None = None
    opacity: float | None = None
    volume_db: float | None = None


@dataclass(frozen=True)
class _ClipAnimation:
    points: tuple[_AnimationPoint, ...]
    has_transform: bool
    has_opacity: bool
    has_volume: bool


def _parse_clip_animation(raw_keyframes: object, duration: int) -> _ClipAnimation:
    """Validate creative keyframes independently from their MLT encoding."""

    if not is_array(raw_keyframes) or not 1 <= len(raw_keyframes) <= 64:
        raise ToolError("keyframes must contain between 1 and 64 points.")
    transform_fields = ("center_x", "center_y", "scale", "rotation_degrees")
    object_points = [point for point in raw_keyframes if is_object(point)]
    has_transform = any(
        any(field in point for field in transform_fields) for point in object_points
    )
    has_opacity = any("opacity" in point for point in object_points)
    has_volume = any("volume_db" in point for point in object_points)
    if not any((has_transform, has_opacity, has_volume)):
        raise ToolError(
            "keyframes must animate transform, opacity, volume_db, or a combination."
        )

    points: list[_AnimationPoint] = []
    for index, raw in enumerate(raw_keyframes):
        if not is_object(raw):
            raise ToolError(f"keyframes[{index}] must be an object.")
        frame = _int(raw.get("frame"), f"keyframes[{index}].frame", 0)
        if points and frame <= points[-1].frame:
            raise ToolError("Animation keyframe frames must be strictly increasing.")
        if frame >= duration:
            raise ToolError(
                f"Animation keyframes must be within the clip duration ({duration} frames)."
            )
        if has_transform and not all(field in raw for field in transform_fields):
            raise ToolError(
                "Every transform keyframe requires center_x, center_y, scale, "
                "and rotation_degrees."
            )
        if has_opacity and "opacity" not in raw:
            raise ToolError("Every keyframe requires opacity when opacity is animated.")
        if has_volume and "volume_db" not in raw:
            raise ToolError(
                "Every keyframe requires volume_db when volume is animated."
            )

        transform: tuple[float, float, float, float] | None = None
        if has_transform:
            center_x = _number(raw.get("center_x"), f"keyframes[{index}].center_x")
            center_y = _number(raw.get("center_y"), f"keyframes[{index}].center_y")
            scale = _number(raw.get("scale"), f"keyframes[{index}].scale")
            rotation = _number(
                raw.get("rotation_degrees"),
                f"keyframes[{index}].rotation_degrees",
            )
            if not -10 <= center_x <= 10 or not -10 <= center_y <= 10:
                raise ToolError("center_x and center_y must be between -10 and 10.")
            if not 0.01 <= scale <= 20:
                raise ToolError("scale must be between 0.01 and 20.")
            if not -3600 <= rotation <= 3600:
                raise ToolError("rotation_degrees must be between -3600 and 3600.")
            transform = (center_x, center_y, scale, rotation)

        opacity: float | None = None
        if has_opacity:
            opacity = _number(raw.get("opacity"), f"keyframes[{index}].opacity")
            if not 0 <= opacity <= 1:
                raise ToolError("opacity must be between 0 and 1.")

        volume_db: float | None = None
        if has_volume:
            volume_db = _number(raw.get("volume_db"), f"keyframes[{index}].volume_db")
            if not -70 <= volume_db <= 24:
                raise ToolError("volume_db must be between -70 and 24.")

        points.append(
            _AnimationPoint(
                frame=frame,
                transform=transform,
                opacity=opacity,
                volume_db=volume_db,
            )
        )
    if points[0].frame != 0:
        raise ToolError("The first animation keyframe must be at frame 0.")
    return _ClipAnimation(
        points=tuple(points),
        has_transform=has_transform,
        has_opacity=has_opacity,
        has_volume=has_volume,
    )


def _boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ToolError(f"{label} must be a boolean.")
    return value


def _media_producer_service(
    payload: ProbePayload, duration_seconds: float | None
) -> str:
    if duration_seconds is not None:
        return "avformat-novalidate"
    streams = payload.get("streams")
    if is_array(streams) and any(
        is_object(stream) and stream.get("codec_type") == "video" for stream in streams
    ):
        return "qimage"
    raise ToolError("Media has no duration or still-image video stream.")


def _frames_to_clock(frames: int, fps: float) -> str:
    total_ms = round(frames * 1000 / fps)
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d}.{milliseconds:03d}"


def _frames_covering_seconds(seconds: float, fps: float) -> int:
    frames = seconds * fps
    nearest = round(frames)
    # FFprobe prints durations to microsecond precision, including exact frame boundaries.
    if round(nearest / fps, 6) == seconds:
        return nearest
    return math.ceil(frames)


def _srt_time(milliseconds: int) -> str:
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _srt(items: list[object]) -> str:
    object_items = [item for item in items if is_object(item)]
    if len(object_items) != len(items):
        raise ToolError("Each subtitle item must be an object.")
    lines: list[str] = []
    previous_end = -1
    for index, item in enumerate(
        sorted(
            object_items, key=lambda value: _int(value.get("start_ms"), "start_ms", 0)
        ),
        start=1,
    ):
        start = _int(item.get("start_ms"), f"items[{index - 1}].start_ms", 0)
        end = _int(item.get("end_ms"), f"items[{index - 1}].end_ms", 1)
        text = item.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ToolError(f"items[{index - 1}].text must be a non-empty string.")
        if end <= start:
            raise ToolError(f"items[{index - 1}].end_ms must be greater than start_ms.")
        if start < previous_end:
            raise ToolError("Subtitle items on the same track cannot overlap.")
        previous_end = end
        lines.extend([str(index), f"{_srt_time(start)} --> {_srt_time(end)}", text, ""])
    return "\n".join(lines)


MAX_OPERATIONS = 500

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
        result = _properties(self.playlist)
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
                enabled = _boolean(operation[field], field)
                hide = (hide | bit) if enabled else (hide & ~bit)
        _set_property(self.playlist, "hide", hide)
        if hide:
            self.element.set("hide", _TRACK_HIDE_MODES[hide])
        else:
            self.element.attrib.pop("hide", None)


class ProjectDocument:
    def __init__(self, path: Path, tree: ET.ElementTree, source: bytes) -> None:
        self.path = path
        self.tree = tree
        root = tree.getroot()
        if root is None:
            raise _unsupported_project_structure(
                "The MLT XML project has no root element.",
                path,
                "missing_root",
            )
        self.root: ET.Element = root
        if root.tag != "mlt":
            raise _unsupported_project_structure(
                f"Unexpected XML root: <{root.tag}>; expected <mlt>.",
                path,
                "unexpected_root",
                actual_root=root.tag,
                expected_root="mlt",
            )
        self.source = source
        self.revision = project_revision(source)
        self._id_cache: dict[str, ET.Element] | None = None
        self._fps: float | None = None
        self._append_durations: dict[ET.Element, int] = {}
        self._item_refs: dict[str, ET.Element] = {}
        self._item_refs_prepared = False

    @classmethod
    def load(cls: type[DocumentT], path: Path) -> DocumentT:
        if not path.is_file():
            raise ToolError(
                f"Project not found: {path}",
                code="project_not_found",
                recommended_action="check_project_path_and_retry",
                details={"path": str(path)},
            )
        _ensure_project_size(path, path.stat().st_size)
        source = path.read_bytes()
        parser = ET.XMLParser(target=ET.TreeBuilder(insert_comments=True))
        try:
            root = ET.fromstring(source, parser=parser)
        except ET.ParseError as exc:
            raise ToolError(
                f"Invalid MLT XML: {exc}",
                code="invalid_project_xml",
                recommended_action="restore_or_resave_project",
                recommended_tool="list_project_backups",
                details={"path": str(path)},
            ) from exc
        return cls(path, ET.ElementTree(root), source)

    @classmethod
    def new(
        cls: type[DocumentT],
        path: Path,
        *,
        width: int,
        height: int,
        fps_num: int,
        fps_den: int,
        title: str,
    ) -> DocumentT:
        divisor = math.gcd(width, height)
        root = ET.Element(
            "mlt",
            {
                "LC_NUMERIC": "C",
                "version": MLT_VERSION,
                "title": f"Shotcut version {SHOTCUT_VERSION}",
                "producer": "tractor0",
                "root": str(path.parent).replace("\\", "/"),
            },
        )
        ET.SubElement(
            root,
            "profile",
            {
                "description": f"{width}x{height} {fps_num / fps_den:.3f} fps",
                "width": str(width),
                "height": str(height),
                "progressive": "1",
                "sample_aspect_num": "1",
                "sample_aspect_den": "1",
                "display_aspect_num": str(width // divisor),
                "display_aspect_den": str(height // divisor),
                "frame_rate_num": str(fps_num),
                "frame_rate_den": str(fps_den),
                "colorspace": "709" if height >= 720 else "601",
            },
        )
        background_producer = ET.SubElement(
            root, "producer", {"id": "black", "in": "0", "out": "0"}
        )
        for name, value in (
            ("length", "1"),
            ("eof", "pause"),
            ("resource", "0"),
            ("mlt_service", "color"),
            ("mlt_image_format", "rgba"),
            ("set.test_audio", "0"),
        ):
            _set_property(background_producer, name, value)
        background = ET.SubElement(root, "playlist", {"id": BACKGROUND_ID})
        ET.SubElement(background, "entry", {"producer": "black", "in": "0", "out": "0"})
        video = ET.SubElement(root, "playlist", {"id": "playlist_v1"})
        _set_property(video, "shotcut:video", 1)
        _set_property(video, "shotcut:name", "V1")
        ET.SubElement(video, "blank", {"length": "1"})
        main = ET.SubElement(root, "tractor", {"id": "tractor0", "in": "0", "out": "0"})
        _set_property(main, "shotcut", 1)
        _set_property(main, "shotcut:projectAudioChannels", 2)
        _set_property(main, "shotcut:processingMode", "Native8Cpu")
        _set_property(main, "shotcut:projectNote", title)
        ET.SubElement(main, "track", {"producer": BACKGROUND_ID})
        ET.SubElement(main, "track", {"producer": "playlist_v1"})
        document = cls(path, ET.ElementTree(root), b"")
        document.ensure_default_track_transitions()
        document.source = document.to_bytes()
        document.revision = project_revision(document.source)
        return document

    def invalidate(self) -> None:
        self._id_cache = None
        self._append_durations.clear()

    def _register_ids(self, root: ET.Element, mapping: dict[str, ET.Element]) -> None:
        for element in root.iter():
            element_id = element.get("id")
            if not element_id:
                continue
            if element_id in mapping:
                raise _unsupported_project_structure(
                    f"Duplicate XML id: {element_id}",
                    self.path,
                    "duplicate_xml_id",
                    duplicate_id=element_id,
                )
            mapping[element_id] = element

    def id_map(self) -> dict[str, ET.Element]:
        if self._id_cache is None:
            mapping: dict[str, ET.Element] = {}
            self._register_ids(self.root, mapping)
            self._id_cache = mapping
        return self._id_cache

    def validate_structure(self) -> None:
        self.invalidate()
        self._fps = None
        self.timeline_duration()

    def profile(self) -> ET.Element:
        profile = self.root.find("profile")
        if profile is None:
            raise _unsupported_project_structure(
                "The project does not contain an MLT profile.",
                self.path,
                "missing_profile",
            )
        return profile

    @property
    def fps(self) -> float:
        if self._fps is not None:
            return self._fps
        profile = self.profile()
        num = profile.get("frame_rate_num", "25")
        den = profile.get("frame_rate_den", "1")
        try:
            numerator, denominator = int(num), int(den)
            if numerator > 0 and denominator > 0:
                rate = numerator / denominator
                if rate > 0:
                    self._fps = rate
                    return rate
        except (ValueError, OverflowError):
            pass
        raise _unsupported_project_structure(
            f"The profile has an invalid frame rate: {num}/{den}.",
            self.path,
            "invalid_frame_rate",
            frame_rate_num=num,
            frame_rate_den=den,
        )

    def main_tractor(self) -> ET.Element:
        producer_id = self.root.get("producer")
        candidate = self.id_map().get(producer_id or "")
        if candidate is not None and candidate.tag == "tractor":
            return candidate
        tractors = self.root.findall("tractor")
        shotcut = [
            tractor for tractor in tractors if _property(tractor, "shotcut") == "1"
        ]
        if shotcut:
            if len(shotcut) == 1:
                return shotcut[0]
            raise _unsupported_project_structure(
                "The project contains multiple tractors marked as the Shotcut timeline.",
                self.path,
                "ambiguous_shotcut_timeline",
                shotcut_tractor_count=len(shotcut),
            )
        if len(tractors) == 1:
            return tractors[0]
        if tractors:
            raise _unsupported_project_structure(
                "The project contains multiple tractors and does not identify the main one.",
                self.path,
                "ambiguous_main_timeline",
                tractor_count=len(tractors),
            )
        raise _unsupported_project_structure(
            "The project does not contain a timeline tractor.",
            self.path,
            "missing_timeline",
        )

    def track_container(self) -> ET.Element:
        tractor = self.main_tractor()
        multitrack = tractor.find("multitrack")
        return multitrack if multitrack is not None else tractor

    def tracks(self, include_special: bool = False) -> list[TrackRef]:
        refs: list[TrackRef] = []
        for xml_index, track in enumerate(self.track_container().findall("track")):
            playlist = self.id_map().get(track.get("producer", ""))
            if playlist is None or playlist.tag != "playlist":
                continue
            playlist_id = playlist.get("id", "")
            if not include_special and playlist_id in {BACKGROUND_ID, *MAIN_BIN_IDS}:
                continue
            props = _properties(playlist)
            kind = "audio" if props.get("shotcut:audio") == "1" else "video"
            if props.get("shotcut:video") != "1" and props.get("shotcut:audio") != "1":
                kind = "unknown"
            refs.append(
                TrackRef(
                    xml_index=xml_index,
                    element=track,
                    playlist=playlist,
                    kind=kind,
                    name=props.get("shotcut:name")
                    or playlist_id
                    or f"Track {xml_index}",
                )
            )
        return refs

    def item_reference(self, track: TrackRef, item_index: int, item: ET.Element) -> str:
        """Return an opaque occurrence identity scoped to this project revision."""

        identity = "\0".join(
            (
                self.revision,
                track.id,
                str(item_index),
                item.tag,
                item.get("producer", ""),
                item.get("in", ""),
                item.get("out", ""),
                item.get("length", ""),
            )
        )
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
        return f"item:{digest}"

    def prepare_item_references(self) -> None:
        """Capture revision-scoped item occurrences before a batch mutates indexes."""

        if self._item_refs_prepared:
            return
        for track in self.tracks():
            for item_index, item in enumerate(self.sequence(track.playlist)):
                self.item_duration(item)
                reference = self.item_reference(track, item_index, item)
                if reference in self._item_refs:
                    raise ToolError(
                        "The project produced a duplicate item reference.",
                        code="item_ref_collision",
                        recommended_action="reinspect_project_and_retry",
                        recommended_tool="inspect_project",
                    )
                self._item_refs[reference] = item
        self._item_refs_prepared = True

    def _locate_referenced_item(
        self, reference: str, item: ET.Element
    ) -> tuple[TrackRef, int, ET.Element]:
        for track in self.tracks():
            for item_index, candidate in enumerate(self.sequence(track.playlist)):
                if candidate is item:
                    return track, item_index, candidate
        raise ToolError(
            f"Item reference is no longer available after a prior operation: {reference}",
            code="item_ref_removed",
            recommended_action="reconsider_batch_item_order",
            details={"item_ref": reference},
        )

    def _resolve_item_selector(self, operation: dict[str, object]) -> dict[str, object]:
        name = operation.get("op")
        contract = EDIT_OPERATION_CONTRACTS.get(name) if isinstance(name, str) else None
        selector_field = contract.selector_field if contract is not None else None
        if (
            contract is not None
            and contract.item_ref_target is not None
            and operation.get("target") != contract.item_ref_target
        ):
            selector_field = None
        reference = operation.get("item_ref")
        if reference is None:
            return operation
        if selector_field is None:
            raise ToolError(
                f"{name} does not accept item_ref for this target.",
                code="item_ref_not_supported",
                recommended_action="inspect_operation_capabilities_and_retry",
                recommended_tool="shotcut_capabilities",
            )
        if not isinstance(reference, str) or not ITEM_REF_PATTERN.fullmatch(reference):
            raise ToolError(
                "item_ref must be an opaque inspect_project reference or an @alias.",
                code="invalid_item_ref",
                recommended_action="inspect_project_and_retry",
                recommended_tool="inspect_project",
            )
        if "track" in operation or selector_field in operation:
            raise ToolError(
                "Use item_ref or the legacy track/index selector, not both.",
                code="item_selector_conflict",
                recommended_action="choose_one_item_selector",
            )
        self.prepare_item_references()
        item = self._item_refs.get(reference)
        if item is None:
            is_alias = reference.startswith("@")
            raise ToolError(
                (
                    f"Batch item alias is not bound yet: {reference}"
                    if is_alias
                    else f"Item reference was not found in this project revision: {reference}"
                ),
                code="batch_alias_not_found" if is_alias else "item_ref_not_found",
                recommended_action=(
                    "move_alias_producing_operation_earlier"
                    if is_alias
                    else "inspect_project_and_retry"
                ),
                recommended_tool=None if is_alias else "inspect_project",
                details={"item_ref": reference},
            )
        track, item_index, _ = self._locate_referenced_item(reference, item)
        resolved = dict(operation)
        resolved["track"] = track.id
        resolved[selector_field] = item_index
        return resolved

    def _prepare_item_alias(self, operation: dict[str, object]) -> str | None:
        alias = operation.get("as")
        if alias is None:
            return None
        name = operation.get("op")
        contract = EDIT_OPERATION_CONTRACTS.get(name) if isinstance(name, str) else None
        if contract is None or contract.alias_target is None:
            raise ToolError(
                f"{name} cannot bind a created item alias.",
                code="batch_alias_not_supported",
                recommended_action="inspect_operation_capabilities_and_retry",
                recommended_tool="shotcut_capabilities",
            )
        if not isinstance(alias, str) or not re.fullmatch(
            r"[A-Za-z][A-Za-z0-9_-]{0,63}", alias
        ):
            raise ToolError(
                "as must start with a letter and contain at most 64 letters, digits, _ or -.",
                code="invalid_batch_alias",
                recommended_action="choose_valid_batch_alias",
            )
        reference = f"@{alias}"
        self.prepare_item_references()
        if reference in self._item_refs:
            raise ToolError(
                f"Batch item alias is already bound: {reference}",
                code="batch_alias_already_bound",
                recommended_action="choose_unique_batch_alias",
                details={"item_ref": reference},
            )
        return reference

    def _bind_item_alias(
        self,
        operation: dict[str, object],
        result: dict[str, object],
        reference: str | None,
    ) -> None:
        if reference is None:
            return
        name = operation.get("op")
        contract = EDIT_OPERATION_CONTRACTS.get(name) if isinstance(name, str) else None
        if contract is not None and contract.alias_target == "split_right":
            track = self.find_track(operation.get("track"))
            _, _, item = self._item(track, result.get("right_index"))
        else:
            producer_id = result.get("producer_id")
            matches = [
                item
                for track in self.tracks()
                for item in self.sequence(track.playlist)
                if item.tag == "entry" and item.get("producer") == producer_id
            ]
            if len(matches) != 1:
                raise ToolError(
                    "The created item could not be identified uniquely for its alias.",
                    code="batch_alias_target_ambiguous",
                    recommended_action="split_the_edit_batch_and_reinspect",
                    details={"producer_id": producer_id},
                )
            item = matches[0]
        self._item_refs[reference] = item
        result["item_ref"] = reference

    def item_bindings(self) -> dict[str, str]:
        """Project live batch aliases into references for the document's revision."""

        bindings: dict[str, str] = {}
        for reference, item in self._item_refs.items():
            if not reference.startswith("@"):
                continue
            with suppress(ToolError):
                track, item_index, current = self._locate_referenced_item(
                    reference, item
                )
                bindings[reference[1:]] = self.item_reference(
                    track, item_index, current
                )
        return bindings

    def find_track(self, selector: object) -> TrackRef:
        if not isinstance(selector, str) or not selector.strip():
            raise ToolError("track must be a track name or id.")
        matches = [
            track for track in self.tracks() if selector in {track.id, track.name}
        ]
        if len(matches) != 1:
            raise ToolError(
                f"Track {selector!r} was not found uniquely. Options: "
                + ", ".join(f"{track.name} ({track.id})" for track in self.tracks())
            )
        return matches[0]

    def new_id(self, prefix: str) -> str:
        existing = self.id_map()
        for _ in range(10000):
            candidate = f"{prefix}_{uuid.uuid4().hex[:12]}"
            if candidate not in existing:
                return candidate
        raise ToolError("Could not generate a unique XML id.")

    def clone_service(self, original: ET.Element) -> ET.Element:
        clone = copy.deepcopy(original)
        if not clone.get("id") and not len(clone):
            return clone
        existing = self.id_map()
        replacements: dict[str, str] = {}
        for element in clone.iter():
            old_id = element.get("id")
            if not old_id:
                continue
            prefix = re.sub(r"[^A-Za-z0-9_]+", "_", element.tag) or "service"
            for _ in range(10000):
                candidate = f"{prefix}_{uuid.uuid4().hex[:12]}"
                if candidate not in existing and candidate not in replacements.values():
                    break
            else:
                raise ToolError("Could not clone the service with unique XML ids.")
            replacements[old_id] = candidate
            element.set("id", candidate)
        for element in clone.iter():
            for name, value in list(element.attrib.items()):
                if value in replacements:
                    element.set(name, replacements[value])
        return clone

    def isolate_entry_service(self, entry: ET.Element) -> ET.Element:
        service_id = entry.get("producer", "")
        original = self.id_map().get(service_id)
        if original is None:
            raise ToolError("The clip producer was not found.")
        references = sum(
            1 for element in self.root.iter() if element.get("producer") == service_id
        )
        if references <= 1:
            return original
        clone = self.clone_service(original)
        self.insert_root_before_main(clone)
        entry.set("producer", clone.get("id", ""))
        return clone

    def insert_root_before_main(self, element: ET.Element) -> None:
        main = self.main_tractor()
        children = list(self.root)
        index = children.index(main)
        if element.tag in {"producer", "chain", "tractor"}:
            # Shotcut's UI resolves timeline entries while reading each playlist.
            # Keep services referenced by editable tracks before those playlists;
            # MLT itself accepts forward references, but Shotcut drops them when
            # it converts the XML into its timeline model.
            for track in self.track_container().findall("track"):
                playlist = self.id_map().get(track.get("producer", ""))
                if playlist is not None and playlist.tag == "playlist":
                    with suppress(ValueError):
                        index = min(index, children.index(playlist))
        self._register_ids(element, self.id_map())
        self.root.insert(index, element)

    def normalize_root_service_order(self) -> None:
        """Place existing timeline services before editable track playlists."""
        main = self.main_tractor()
        editable_playlists = {track.playlist for track in self.tracks()}
        children = list(self.root)
        anchor_index = next(
            (
                index
                for index, child in enumerate(children)
                if child in editable_playlists
            ),
            None,
        )
        if anchor_index is None:
            return
        services = []
        remaining = []
        for child in children[anchor_index:]:
            if (
                child is not main
                and child.tag in {"producer", "chain", "tractor"}
                and child.get("id") != "black"
            ):
                services.append(child)
            else:
                remaining.append(child)
        if services:
            self.root[:] = children[:anchor_index] + services + remaining
            self.invalidate()

    def _time(self, value: str | None) -> int | None:
        frame = _clock_to_frames(value, self.fps)
        if value is not None and frame is None:
            raise _unsupported_project_structure(
                f"Cannot determine the frame number for {value!r}.",
                self.path,
                "unsupported_timecode",
            )
        return frame

    def item_duration(self, element: ET.Element) -> int:
        if element.tag == "blank":
            duration = self._time(element.get("length"))
        elif element.tag == "entry":
            frame_in = self._time(element.get("in")) or 0
            frame_out = self._time(element.get("out"))
            if frame_out is None:
                producer = self.id_map().get(element.get("producer", ""))
                if producer is not None:
                    frame_out = self._time(producer.get("out"))
                    if frame_out is None:
                        frame_out = (self._time(_property(producer, "length")) or 0) - 1
            duration = frame_out - frame_in + 1 if frame_out is not None else None
        else:
            return 0
        if duration is None or duration <= 0:
            raise _unsupported_project_structure(
                f"Cannot determine a positive duration for <{element.tag}>.",
                self.path,
                "invalid_item_duration",
            )
        return duration

    def sequence(self, playlist: ET.Element) -> list[ET.Element]:
        return [child for child in playlist if child.tag in SEQUENCE_TAGS]

    def replace_sequence(
        self, playlist: ET.Element, sequence: list[ET.Element]
    ) -> None:
        indices = [
            index for index, child in enumerate(playlist) if child.tag in SEQUENCE_TAGS
        ]
        insertion_index = indices[0] if indices else len(playlist)
        for child in list(playlist):
            if child.tag in SEQUENCE_TAGS:
                playlist.remove(child)
        for offset, child in enumerate(sequence):
            playlist.insert(insertion_index + offset, child)
        self.invalidate()

    def remove_unreferenced_services(self, service_ids: set[str]) -> None:
        removed = False
        for service_id in service_ids:
            if not service_id or self.root.get("producer") == service_id:
                continue
            if any(
                element.get("producer") == service_id for element in self.root.iter()
            ):
                continue
            service = self.id_map().get(service_id)
            if service is None or service not in list(self.root):
                continue
            if service.tag not in {"producer", "chain", "tractor"}:
                continue
            self.root.remove(service)
            removed = True
        if removed:
            self.invalidate()

    def consolidate_blanks(self, sequence: list[ET.Element]) -> list[ET.Element]:
        result: list[ET.Element] = []
        for item in sequence:
            duration = self.item_duration(item)
            if item.tag == "blank" and result and result[-1].tag == "blank":
                result[-1].set("length", str(self.item_duration(result[-1]) + duration))
            else:
                result.append(item)
        return result or [ET.Element("blank", {"length": "1"})]

    def is_transition(self, entry: ET.Element) -> bool:
        if entry.tag != "entry":
            return False
        producer = self.id_map().get(entry.get("producer", ""))
        return (
            producer is not None
            and producer.tag == "tractor"
            and _property(producer, "shotcut:transition") not in (None, "", "0")
        )

    def _check_splice(self, sequence: list[ET.Element], start: int, stop: int) -> None:
        if any(self.is_transition(item) for item in sequence[start:stop]):
            raise ToolError("The range contains a transition; remove it first.")
        if (start and self.is_transition(sequence[start - 1])) or (
            stop < len(sequence) and self.is_transition(sequence[stop])
        ):
            raise ToolError("Remove the adjacent transition before changing this cut.")

    def split_sequence_at(self, sequence: list[ET.Element], frame: int) -> int:
        if frame < 0:
            raise ToolError("The position must be zero or positive.")
        cursor = 0
        for index, item in enumerate(sequence):
            duration = self.item_duration(item)
            if frame == cursor:
                return index
            if cursor < frame < cursor + duration:
                if self.is_transition(item):
                    raise ToolError("Cannot split inside a transition.")
                offset = frame - cursor
                left = item
                right = self.clone_service(item)
                if item.tag == "blank":
                    left.set("length", str(offset))
                    right.set("length", str(duration - offset))
                else:
                    source_in = _clock_to_frames(item.get("in"), self.fps) or 0
                    left.set("in", str(source_in))
                    left.set("out", str(source_in + offset - 1))
                    right.set("in", str(source_in + offset))
                    right.set("out", str(source_in + duration - 1))
                sequence[index : index + 1] = [left, right]
                return index + 1
            cursor += duration
        if frame == cursor:
            return len(sequence)
        sequence.append(ET.Element("blank", {"length": str(frame - cursor)}))
        return len(sequence)

    def place_item(
        self, playlist: ET.Element, item: ET.Element, position: int | None, mode: object
    ) -> None:
        if mode not in {"insert", "overwrite"}:
            raise ToolError("mode must be insert or overwrite.")
        if position is None and item.tag == "entry":
            self._append_entry(playlist, item)
            return
        sequence = self.timeline_items(playlist)
        frame = (
            sum(self.item_duration(node) for node in sequence)
            if position is None
            else position
        )
        start_index = self.split_sequence_at(sequence, frame)
        removed_service_ids: set[str] = set()
        if mode == "insert":
            self._check_splice(sequence, start_index, start_index)
            sequence.insert(start_index, item)
        else:
            end_index = self.split_sequence_at(
                sequence, frame + self.item_duration(item)
            )
            self._check_splice(sequence, start_index, end_index)
            removed_service_ids = {
                node.get("producer", "")
                for node in sequence[start_index:end_index]
                if node.tag == "entry"
            }
            sequence[start_index:end_index] = [item]
        self.replace_sequence(playlist, self.consolidate_blanks(sequence))
        if mode == "overwrite":
            self.remove_unreferenced_services(removed_service_ids)
        self.update_main_duration()

    def _technical_blank(self, sequence: list[ET.Element]) -> bool:
        return (
            len(sequence) == 1
            and sequence[0].tag == "blank"
            and set(sequence[0].attrib) == {"length"}
            and len(sequence[0]) == 0
            and self.item_duration(sequence[0]) == 1
        )

    def timeline_items(self, playlist: ET.Element) -> list[ET.Element]:
        # Shotcut represents a new/emptied track with one technical blank frame.
        sequence = self.sequence(playlist)
        return [] if self._technical_blank(sequence) else sequence

    def _append_entry(self, playlist: ET.Element, entry: ET.Element) -> None:
        if not self._append_durations:
            for track in self.tracks():
                self._append_durations[track.playlist] = sum(
                    self.item_duration(item) for item in self.sequence(track.playlist)
                )
        duration = self._append_durations[playlist]
        if duration == 1:
            sequence = self.sequence(playlist)
            if self._technical_blank(sequence):
                playlist.remove(sequence[0])
                duration = 0
        index = len(playlist)
        while index and playlist[index - 1].tag == "filter":
            index -= 1
        self._register_ids(entry, self.id_map())
        playlist.insert(index, entry)
        self._append_durations[playlist] = duration + self.item_duration(entry)
        self._set_main_duration(max(self._append_durations.values()))

    def timeline_duration(self) -> int:
        return max(
            (
                sum(
                    self.item_duration(item)
                    for item in self.timeline_items(track.playlist)
                )
                for track in self.tracks()
            ),
            default=0,
        )

    def update_main_duration(self) -> None:
        self._append_durations.clear()
        self._set_main_duration(max(1, self.timeline_duration()))

    def _set_main_duration(self, duration: int) -> None:
        main = self.main_tractor()
        main.set("in", "0")
        main.set("out", str(max(0, duration - 1)))
        background = self.id_map().get(BACKGROUND_ID)
        black = self.id_map().get("black")
        if background is not None and black is not None:
            black.set("out", str(max(0, duration - 1)))
            _set_property(black, "length", duration)
            entries = self.sequence(background)
            if entries:
                entries[0].set("in", "0")
                entries[0].set("out", str(max(0, duration - 1)))

    def ensure_shotcut_structure(self) -> None:
        """Upgrade minimal/legacy MLT timelines to Shotcut's expected background layout."""
        main = self.main_tractor()
        _set_property(main, "shotcut", 1)
        self.normalize_root_service_order()
        if _property(main, "shotcut:projectNote") is None:
            legacy_notes = _property(main, "shotcut:projectNotes")
            if legacy_notes is not None:
                _set_property(main, "shotcut:projectNote", legacy_notes)
        container = self.track_container()
        existing_tracks = container.findall("track")
        if existing_tracks:
            first = self.id_map().get(existing_tracks[0].get("producer", ""))
            if first is not None and first.get("id") == BACKGROUND_ID:
                return
            background_index = next(
                (
                    index
                    for index, item in enumerate(existing_tracks)
                    if item.get("producer") == BACKGROUND_ID
                ),
                None,
            )
            if background_index is not None:
                background_track = existing_tracks[background_index]
                old_indices = {
                    id(element): index for index, element in enumerate(existing_tracks)
                }
                container.remove(background_track)
                first_track_position = next(
                    (
                        index
                        for index, child in enumerate(container)
                        if child.tag == "track"
                    ),
                    len(container),
                )
                container.insert(first_track_position, background_track)
                new_elements = container.findall("track")
                self.remap_track_transitions(
                    {
                        old_indices[id(element)]: index
                        for index, element in enumerate(new_elements)
                    }
                )
                return
        duration = max(
            (
                sum(self.item_duration(item) for item in self.sequence(track.playlist))
                for track in self.tracks()
            ),
            default=1,
        )
        black_id = "black" if "black" not in self.id_map() else self.new_id("black")
        background_id = (
            BACKGROUND_ID
            if BACKGROUND_ID not in self.id_map()
            else self.new_id("background")
        )
        black = ET.Element(
            "producer", {"id": black_id, "in": "0", "out": str(duration - 1)}
        )
        for name, value in (
            ("length", duration),
            ("eof", "pause"),
            ("resource", "0"),
            ("mlt_service", "color"),
            ("mlt_image_format", "rgba"),
            ("set.test_audio", 0),
        ):
            _set_property(black, name, value)
        background = ET.Element("playlist", {"id": background_id})
        ET.SubElement(
            background,
            "entry",
            {"producer": black_id, "in": "0", "out": str(duration - 1)},
        )
        self.insert_root_before_main(black)
        self.insert_root_before_main(background)
        old_count = len(existing_tracks)
        insertion_index = next(
            (index for index, child in enumerate(container) if child.tag == "track"),
            len(container),
        )
        container.insert(
            insertion_index, ET.Element("track", {"producer": background_id})
        )
        self.remap_track_transitions({old: old + 1 for old in range(old_count)})
        self.invalidate()
        self.ensure_default_track_transitions()

    def _transition(
        self, service: str, a_track: int, b_track: int, **props: object
    ) -> ET.Element:
        transition = ET.Element("transition", {"id": self.new_id("transition")})
        _set_property(transition, "a_track", a_track)
        _set_property(transition, "b_track", b_track)
        for key, value in props.items():
            _set_property(transition, key, value)
        _set_property(transition, "mlt_service", service)
        return transition

    def ensure_default_track_transitions(self) -> None:
        main = self.main_tractor()
        tracks = self.tracks()
        existing = [child for child in main if child.tag == "transition"]
        bottom_video = next(
            (track.xml_index for track in tracks if track.kind == "video"), 0
        )
        for track in tracks:
            has_mix = any(
                _property(item, "mlt_service") == "mix"
                and _property(item, "b_track") == str(track.xml_index)
                and _property(item, "always_active") == "1"
                for item in existing
            )
            if not has_mix:
                mix = self._transition(
                    "mix", 0, track.xml_index, always_active=1, sum=1
                )
                _set_property(mix, "shotcut:mcpDefault", 1)
                main.append(mix)
                existing.append(mix)
            if track.kind == "video":
                has_composite = any(
                    _property(item, "mlt_service")
                    in {"qtblend", "movit.overlay", "frei0r.cairoblend"}
                    and _property(item, "b_track") == str(track.xml_index)
                    for item in existing
                )
                if not has_composite:
                    a_track = 0 if track.xml_index == bottom_video else bottom_video
                    composite = self._transition(
                        "qtblend", a_track, track.xml_index, threads=0
                    )
                    _set_property(
                        composite,
                        "disable",
                        1 if track.xml_index == bottom_video else 0,
                    )
                    _set_property(composite, "shotcut:mcpDefault", 1)
                    main.append(composite)
                    existing.append(composite)

    def remap_track_transitions(self, mapping: Mapping[int, int | None]) -> None:
        main = self.main_tractor()
        bottom_video = next(
            (track.xml_index for track in self.tracks() if track.kind == "video"), 0
        )
        composites: dict[ET.Element, int] = {}
        for transition in list(main.findall("transition")):
            a = _property(transition, "a_track")
            b = _property(transition, "b_track")
            if a is None or b is None:
                continue
            old_a, old_b = int(a), int(b)
            new_a, new_b = mapping.get(old_a, old_a), mapping.get(old_b, old_b)
            if (
                new_b is not None
                and _property(transition, "shotcut:mcpDefault") == "1"
                and _property(transition, "mlt_service") == "qtblend"
            ):
                new_a = 0 if new_b == bottom_video else bottom_video
                if (old_a == 0) != (new_a == 0):
                    _set_property(transition, "disable", 1 if new_a == 0 else 0)
                composites[transition] = new_b
            if new_a is None or new_b is None:
                main.remove(transition)
                continue
            _set_property(transition, "a_track", new_a)
            _set_property(transition, "b_track", new_b)
        ordered = iter(sorted(composites, key=composites.__getitem__))
        for index, child in enumerate(main):
            if child in composites:
                main[index] = next(ordered)

    @edit_operation()
    def add_track(self, operation: dict[str, object]) -> dict[str, object]:
        kind = operation.get("kind")
        if kind not in {"video", "audio"}:
            raise ToolError("kind must be video or audio.")
        current = self.tracks()
        number = 1 + sum(track.kind == kind for track in current)
        name = operation.get("name") or ("V" if kind == "video" else "A") + str(number)
        if not isinstance(name, str) or not name.strip():
            raise ToolError("name must be a non-empty string.")
        if any(track.name == name for track in current):
            raise ToolError(f"A track named {name!r} already exists.")
        playlist_id = self.new_id("playlist")
        playlist = ET.Element("playlist", {"id": playlist_id})
        _set_property(playlist, f"shotcut:{kind}", 1)
        _set_property(playlist, "shotcut:name", name)
        if kind == "audio":
            _set_property(playlist, "hide", 1)
        ET.SubElement(playlist, "blank", {"length": "1"})
        self.insert_root_before_main(playlist)

        container = self.track_container()
        track_elements = container.findall("track")
        if kind == "video":
            insertion_index = next(
                (
                    list(container).index(track.element)
                    for track in current
                    if track.kind == "audio"
                ),
                max(
                    (list(container).index(item) for item in track_elements), default=-1
                )
                + 1,
            )
        else:
            insertion_index = (
                max(
                    (list(container).index(item) for item in track_elements), default=-1
                )
                + 1
            )
        old_count = len(track_elements)
        new_xml_index = sum(
            1 for child in list(container)[:insertion_index] if child.tag == "track"
        )
        container.insert(
            insertion_index, ET.Element("track", {"producer": playlist_id})
        )
        mapping = {
            old: (old + 1 if old >= new_xml_index else old) for old in range(old_count)
        }
        self.remap_track_transitions(mapping)
        self.invalidate()
        self.ensure_default_track_transitions()
        return {"track_id": playlist_id, "name": name, "kind": kind}

    @edit_operation()
    def remove_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        removed_service_ids = {
            item.get("producer", "")
            for item in self.sequence(track.playlist)
            if item.tag == "entry"
        }
        container = self.track_container()
        old_count = len(container.findall("track"))
        container.remove(track.element)
        mapping: dict[int, int | None] = {
            old: (
                None
                if old == track.xml_index
                else old - 1
                if old > track.xml_index
                else old
            )
            for old in range(old_count)
        }
        self.remap_track_transitions(mapping)
        if not any(
            item.get("producer") == track.id for item in container.findall("track")
        ):
            self.root.remove(track.playlist)
        self.invalidate()
        self.remove_unreferenced_services(removed_service_ids)
        self.ensure_default_track_transitions()
        self.update_main_duration()
        return {"removed_track": track.name, "track_id": track.id}

    @edit_operation()
    def update_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        if "name" in operation:
            name = operation["name"]
            if not isinstance(name, str) or not name.strip():
                raise ToolError("name must be a non-empty string.")
            if any(item.id != track.id and item.name == name for item in self.tracks()):
                raise ToolError(f"A track named {name!r} already exists.")
            _set_property(track.playlist, "shotcut:name", name)
            track.name = name
        if "locked" in operation:
            value = operation["locked"]
            if not isinstance(value, bool):
                raise ToolError("locked must be a boolean.")
            _set_property(track.playlist, "shotcut:lock", 1 if value else 0)
        track.update_visibility(operation)
        if "composite" in operation:
            composite = operation["composite"]
            if not isinstance(composite, bool) or track.kind != "video":
                raise ToolError(
                    "composite must be a boolean and applies only to video tracks."
                )
            transition = next(
                (
                    item
                    for item in self.main_tractor().findall("transition")
                    if _property(item, "b_track") == str(track.xml_index)
                    and _property(item, "mlt_service")
                    in {"qtblend", "movit.overlay", "frei0r.cairoblend"}
                ),
                None,
            )
            if transition is None:
                self.ensure_default_track_transitions()
                transition = next(
                    item
                    for item in self.main_tractor().findall("transition")
                    if _property(item, "b_track") == str(track.xml_index)
                    and _property(item, "mlt_service") == "qtblend"
                )
            _set_property(transition, "disable", 0 if composite else 1)
        return {"track_id": track.id, "name": track.name, "updated": True}

    @edit_operation()
    def move_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        before = self.find_track(operation.get("before"))
        if track.id == before.id:
            return {"moved": False, "track_id": track.id}
        container = self.track_container()
        old_elements = container.findall("track")
        old_indices = {id(element): index for index, element in enumerate(old_elements)}
        container.remove(track.element)
        insertion_index = list(container).index(before.element)
        container.insert(insertion_index, track.element)
        new_elements = container.findall("track")
        mapping = {
            old_indices[id(element)]: index
            for index, element in enumerate(new_elements)
        }
        self.remap_track_transitions(mapping)
        self.invalidate()
        self.ensure_default_track_transitions()
        return {"moved": True, "track_id": track.id, "before": before.id}

    def create_media_producer(
        self, operation: dict[str, object]
    ) -> tuple[ET.Element, ET.Element]:
        raw_path = operation.get("path")
        if not isinstance(raw_path, str):
            raise ToolError("path must be a string.")
        media_path = _media_path(raw_path)
        if not media_path.is_file():
            raise ToolError(f"Media not found: {media_path}")
        probe = probe_media_raw(media_path)
        duration_seconds = media_duration(probe)
        producer_service = _media_producer_service(probe, duration_seconds)
        image_duration = _number(
            operation.get("image_duration_seconds", 5.0), "image_duration_seconds", 0.04
        )
        full_frames = max(
            1, _frames_covering_seconds(duration_seconds or image_duration, self.fps)
        )
        if "in_frame" in operation:
            frame_in = _int(operation["in_frame"], "in_frame", 0)
        else:
            frame_in = round(
                _number(operation.get("in_seconds", 0), "in_seconds", 0) * self.fps
            )
        if "out_frame" in operation:
            frame_out = _int(operation["out_frame"], "out_frame", 0)
        elif "out_seconds" in operation:
            out_seconds = _number(
                operation["out_seconds"],
                "out_seconds",
                0.001,
            )
            frame_out = _frames_covering_seconds(out_seconds, self.fps) - 1
        else:
            frame_out = full_frames - 1
        if frame_out < frame_in or frame_out >= full_frames:
            raise ToolError(
                f"Invalid range: in={frame_in}, out={frame_out}, media={full_frames} frames."
            )
        producer_id = self.new_id("producer")
        producer = ET.Element(
            "producer", {"id": producer_id, "in": "0", "out": str(full_frames - 1)}
        )
        for name, value in (
            ("length", full_frames),
            ("eof", "pause"),
            ("resource", str(media_path).replace("\\", "/")),
            ("mlt_service", producer_service),
            ("shotcut:caption", operation.get("caption") or media_path.name),
            ("shotcut:hash", shotcut_file_hash(media_path)),
        ):
            _set_property(producer, name, value)
        if producer_service == "avformat-novalidate":
            _set_property(producer, "seekable", 1)
            _set_property(producer, "shotcut:skipConvert", 1)
        entry = ET.Element(
            "entry",
            {"producer": producer_id, "in": str(frame_in), "out": str(frame_out)},
        )
        self.insert_root_before_main(producer)
        return producer, entry

    @edit_operation(alias_target="created_item")
    def add_clip(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        producer, entry = self.create_media_producer(operation)
        position = operation.get("position_frame")
        if position is not None:
            position = _int(position, "position_frame", 0)
        self.place_item(
            track.playlist, entry, position, operation.get("mode", "insert")
        )
        return {
            "producer_id": producer.get("id"),
            "track_id": track.id,
            "duration_frames": self.item_duration(entry),
        }

    @edit_operation(selector_field="item_index", alias_target="created_item")
    def duplicate_item(self, operation: dict[str, object]) -> dict[str, object]:
        source_track = self.find_track(operation.get("track"))
        target_track = self.find_track(
            operation.get("target_track", operation.get("track"))
        )
        sequence, index, item = self._item(source_track, operation.get("item_index"))
        if item.tag != "entry" or self.is_transition(item):
            raise ToolError("Only regular clips can be duplicated.")
        if (index > 0 and self.is_transition(sequence[index - 1])) or (
            index + 1 < len(sequence) and self.is_transition(sequence[index + 1])
        ):
            raise ToolError(
                "Remove the adjacent transition before duplicating this clip."
            )
        original = self.id_map().get(item.get("producer", ""))
        if original is None or original.tag not in {"producer", "chain"}:
            raise ToolError("The selected clip service cannot be duplicated safely.")
        clone = self.clone_service(original)
        self.insert_root_before_main(clone)
        duplicate = self.clone_service(item)
        duplicate.set("producer", clone.get("id", ""))
        raw_position = operation.get("position_frame")
        position = (
            _int(raw_position, "position_frame", 0)
            if raw_position is not None
            else sum(self.item_duration(node) for node in sequence[: index + 1])
            if source_track.id == target_track.id
            else None
        )
        mode = operation.get("mode", "insert")
        self.place_item(target_track.playlist, duplicate, position, mode)
        return {
            "duplicated": True,
            "producer_id": clone.get("id"),
            "source_track": source_track.id,
            "target_track": target_track.id,
            "position_frame": position,
            "duration_frames": self.item_duration(duplicate),
            "mode": mode,
        }

    @edit_operation(selector_field="item_index")
    def replace_item_media(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, item = self._item(track, operation.get("item_index"))
        if item.tag != "entry" or self.is_transition(item):
            raise ToolError("Only regular clips can have their media replaced.")
        original_id = item.get("producer", "")
        original = self.id_map().get(original_id)
        if original is None or original.tag != "producer":
            raise ToolError(
                "replace_item_media currently supports regular producer-backed clips only."
            )
        service = _property(original, "mlt_service")
        if service not in {"avformat", "avformat-novalidate", "qimage"}:
            raise ToolError(
                "replace_item_media supports ordinary media and still-image clips only."
            )
        if _property(original, "shotcut:proxy") or _property(
            original, "shotcut:proxyResource"
        ):
            raise ToolError(
                "Proxy-backed clips require a dedicated proxy-aware replacement."
            )
        if (index > 0 and self.is_transition(sequence[index - 1])) or (
            index + 1 < len(sequence) and self.is_transition(sequence[index + 1])
        ):
            raise ToolError(
                "Remove the adjacent transition before replacing this clip's media."
            )
        frame_in = _clock_to_frames(item.get("in"), self.fps) or 0
        frame_out = _clock_to_frames(item.get("out"), self.fps)
        if frame_out is None:
            frame_out = frame_in + self.item_duration(item) - 1
        raw_path = operation.get("path")
        if not isinstance(raw_path, str):
            raise ToolError("path must be a string.")
        media_path = _media_path(raw_path)
        if not media_path.is_file():
            raise ToolError(f"Media not found: {media_path}")
        payload = probe_media_raw(media_path)
        duration_seconds = media_duration(payload)
        producer_service = _media_producer_service(payload, duration_seconds)
        full_frames = (
            max(1, _frames_covering_seconds(duration_seconds, self.fps))
            if duration_seconds is not None
            else frame_out + 1
        )
        if frame_out >= full_frames:
            raise ToolError(
                f"Replacement media has {full_frames} frames; source frame {frame_out} is required."
            )
        producer = self.isolate_entry_service(item)
        old_path = _property(producer, "resource")
        producer.set("in", "0")
        producer.set("out", str(full_frames - 1))
        _set_property(producer, "length", full_frames)
        _set_property(producer, "resource", str(media_path).replace("\\", "/"))
        _set_property(producer, "mlt_service", producer_service)
        if producer_service == "avformat-novalidate":
            _set_property(producer, "seekable", 1)
            _set_property(producer, "shotcut:skipConvert", 1)
        else:
            _remove_property(producer, "seekable")
            _remove_property(producer, "shotcut:skipConvert")
        _set_property(producer, "shotcut:hash", shotcut_file_hash(media_path))
        caption = operation.get("caption", media_path.name)
        if not isinstance(caption, str):
            raise ToolError("caption must be a string.")
        _set_property(producer, "shotcut:caption", caption)
        for prop in list(producer.findall("property")):
            name = prop.get("name", "")
            if name in {
                "audio_index",
                "video_index",
                "astream",
                "vstream",
            } or name.startswith("meta."):
                producer.remove(prop)
        return {
            "replaced": True,
            "producer_id": producer.get("id"),
            "track_id": track.id,
            "old_path": old_path,
            "path": str(media_path),
            "in_frame": frame_in,
            "out_frame": frame_out,
            "duration_frames": frame_out - frame_in + 1,
            "shotcut_hash": _property(producer, "shotcut:hash"),
        }

    @edit_operation(alias_target="created_item")
    def add_generator(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        generator = operation.get("generator")
        if generator not in {"color", "text", "tone", "noise"}:
            raise ToolError("generator must be color, text, tone, or noise.")
        duration = _int(operation.get("duration_frames"), "duration_frames", 1)
        producer_id = self.new_id("producer")
        producer = ET.Element(
            "producer", {"id": producer_id, "in": "0", "out": str(duration - 1)}
        )
        _set_property(producer, "length", duration)
        _set_property(producer, "eof", "pause")
        if generator in {"color", "text"}:
            color = operation.get(
                "color", "#00000000" if generator == "text" else "#000000"
            )
            _set_property(producer, "resource", color)
            _set_property(producer, "mlt_service", "color")
            _set_property(producer, "mlt_image_format", "rgba")
        elif generator == "tone":
            _set_property(producer, "resource", "tone:")
            _set_property(producer, "mlt_service", "tone")
            _set_property(producer, "frequency", operation.get("frequency", 440))
            _set_property(producer, "level", operation.get("level", -12))
        else:
            _set_property(producer, "resource", "noise:")
            _set_property(producer, "mlt_service", "noise")
        if generator == "text":
            text = operation.get("text")
            if not isinstance(text, str) or not text:
                raise ToolError("text must be a non-empty string.")
            filter_element = ET.SubElement(
                producer,
                "filter",
                {"id": self.new_id("filter"), "in": "0", "out": str(duration - 1)},
            )
            defaults: dict[str, object] = {
                "mlt_service": "dynamictext",
                "shotcut:filter": "dynamicText",
                "argument": text,
                "geometry": "10%/10%:80%x80%",
                "family": "Verdana" if os.name == "nt" else "Sans",
                "size": max(24, int(self.profile().get("height", "1080")) // 18),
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
                _set_property(filter_element, name, value)
        entry = ET.Element(
            "entry", {"producer": producer_id, "in": "0", "out": str(duration - 1)}
        )
        self.insert_root_before_main(producer)
        position = operation.get("position_frame")
        self.place_item(
            track.playlist,
            entry,
            _int(position, "position_frame", 0) if position is not None else None,
            operation.get("mode", "insert"),
        )
        return {
            "producer_id": producer_id,
            "track_id": track.id,
            "duration_frames": duration,
        }

    def _item(
        self, track: TrackRef, index: object
    ) -> tuple[list[ET.Element], int, ET.Element]:
        item_index = _int(index, "item_index", 0)
        sequence = self.sequence(track.playlist)
        if item_index >= len(sequence):
            raise ToolError(
                f"item_index {item_index} is out of range for track {track.name}."
            )
        return sequence, item_index, sequence[item_index]

    @edit_operation(selector_field="item_index")
    def remove_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, item = self._item(track, operation.get("item_index"))
        if self.is_transition(item):
            raise ToolError("Use remove_transition to remove a transition.")
        self._check_splice(sequence, index, index + 1)
        duration = self.item_duration(item)
        removed_service_id = item.get("producer", "") if item.tag == "entry" else ""
        ripple = operation.get("ripple", False)
        if not isinstance(ripple, bool):
            raise ToolError("ripple must be a boolean.")
        sequence[index : index + 1] = (
            [] if ripple else [ET.Element("blank", {"length": str(duration)})]
        )
        self.replace_sequence(track.playlist, self.consolidate_blanks(sequence))
        self.remove_unreferenced_services({removed_service_id})
        self.update_main_duration()
        return {"removed": True, "duration_frames": duration, "ripple": ripple}

    @edit_operation(selector_field="item_index")
    def trim_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        if _property(track.playlist, "shotcut:lock") == "1":
            raise ToolError("Unlock the target track before trimming its clips.")
        sequence, index, item, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        ripple_scope = operation.get("ripple_scope", "track")
        if ripple_scope not in {"track", "all_unlocked"}:
            raise ToolError("ripple_scope must be track or all_unlocked.")
        edge = operation.get("edge")
        if edge is not None:
            if edge not in {"start", "end"}:
                raise ToolError("edge must be start or end.")
            delta = _int(operation.get("delta"), "delta")
            if delta == 0:
                raise ToolError("delta must not be zero.")
            new_in = frame_in + delta if edge == "start" else frame_in
            new_out = frame_out + delta if edge == "end" else frame_out
        else:
            if ripple_scope != "track":
                raise ToolError("ripple_scope requires an edge+delta trim.")
            new_in = _int(operation.get("in_frame", frame_in), "in_frame", 0)
            new_out = _int(operation.get("out_frame", frame_out), "out_frame", 0)
        self._check_source_range(item, new_in, new_out)
        if new_in != frame_in:
            self._check_splice(sequence, index, index)
        if new_out != frame_out:
            self._check_splice(sequence, index + 1, index + 1)
        old_duration = frame_out - frame_in + 1
        new_duration = new_out - new_in + 1
        duration_change = new_duration - old_duration
        timeline_start = sum(self.item_duration(node) for node in sequence[:index])
        ripple = _boolean(operation.get("ripple", True), "ripple")
        ripple_markers = _boolean(
            operation.get("ripple_markers", False), "ripple_markers"
        )
        if not ripple:
            if ripple_scope != "track" or ripple_markers:
                raise ToolError("Ripple scope and marker shifting require ripple=true.")
            if new_out != frame_out:
                self._compensate_trim_blank(
                    sequence, index, "after", frame_out - new_out
                )
            if new_in != frame_in:
                self._compensate_trim_blank(
                    sequence, index, "before", new_in - frame_in
                )
        item.set("in", str(new_in))
        item.set("out", str(new_out))
        self.replace_sequence(track.playlist, self.consolidate_blanks(sequence))
        ripple_track_count = 0
        if edge is not None and ripple and ripple_scope == "all_unlocked":
            ripple_position = (
                timeline_start
                if edge == "start"
                else timeline_start + min(old_duration, new_duration)
            )
            ripple_track_count = self._ripple_unlocked_tracks(
                track, ripple_position, duration_change
            )
        if ripple_markers:
            end_delta = new_out - frame_out
            self._shift_markers(
                timeline_start + old_duration + min(0, end_delta), end_delta
            )
            self._shift_markers(timeline_start, frame_in - new_in)
        ripple_tracks = operation.get("ripple_tracks")
        if ripple_tracks not in (None, [], False):
            raise ToolError(
                "ripple_tracks is not supported; use ripple_scope=all_unlocked."
            )
        self.update_main_duration()
        return {
            "trimmed": True,
            "in_frame": new_in,
            "out_frame": new_out,
            "duration_change_frames": duration_change,
            "ripple": ripple,
            "ripple_scope": ripple_scope,
            "ripple_track_count": ripple_track_count,
        }

    def _compensate_trim_blank(
        self,
        sequence: list[ET.Element],
        item_index: int,
        side: str,
        blank_change: int,
    ) -> None:
        adjacent_index = item_index - 1 if side == "before" else item_index + 1
        adjacent = (
            sequence[adjacent_index] if 0 <= adjacent_index < len(sequence) else None
        )
        if blank_change > 0:
            if adjacent is not None and adjacent.tag == "blank":
                adjacent.set("length", str(self.item_duration(adjacent) + blank_change))
            else:
                blank = ET.Element("blank", {"length": str(blank_change)})
                sequence.insert(
                    item_index if side == "before" else item_index + 1, blank
                )
        elif blank_change < 0:
            needed = -blank_change
            if adjacent is None or adjacent.tag != "blank":
                raise ToolError(
                    "Non-ripple extension requires an adjacent gap with enough frames."
                )
            available = self.item_duration(adjacent)
            if available < needed:
                raise ToolError(
                    f"Adjacent gap has {available} frames; {needed} are required."
                )
            if available == needed:
                sequence.remove(adjacent)
            else:
                adjacent.set("length", str(available - needed))

    def _ripple_unlocked_tracks(
        self, target: TrackRef, position: int, delta: int
    ) -> int:
        tracks = [
            track
            for track in self.tracks()
            if track.id != target.id
            and _property(track.playlist, "shotcut:lock") != "1"
        ]
        count, _ = self._change_track_ranges(tracks, position, delta, ripple=True)
        return count

    def _change_track_ranges(
        self, tracks: list[TrackRef], position: int, delta: int, *, ripple: bool
    ) -> tuple[int, int]:
        count = longest = 0
        removed_service_ids: set[str] = set()
        for track in tracks:
            sequence = self.timeline_items(track.playlist)
            total = sum(self.item_duration(item) for item in sequence)
            if position >= total:
                continue
            start = self.split_sequence_at(sequence, position)
            if delta > 0:
                self._check_splice(sequence, start, start)
                sequence.insert(start, ET.Element("blank", {"length": str(delta)}))
            else:
                duration = min(-delta, total - position)
                end = self.split_sequence_at(sequence, position + duration)
                self._check_splice(sequence, start, end)
                removed_service_ids.update(
                    item.get("producer", "")
                    for item in sequence[start:end]
                    if item.tag == "entry"
                )
                sequence[start:end] = (
                    [] if ripple else [ET.Element("blank", {"length": str(duration)})]
                )
                longest = max(longest, duration)
            self.replace_sequence(track.playlist, self.consolidate_blanks(sequence))
            count += 1
        self.remove_unreferenced_services(removed_service_ids)
        return count, longest

    def _shift_markers(self, boundary: int, delta: int) -> None:
        if delta == 0:
            return
        container = self.markers_container()
        if container is None:
            return
        for marker in container.findall("properties"):
            start = self._time(_property(marker, "start"))
            for prop in marker.findall("property"):
                if prop.get("name") not in {"start", "end"} or not prop.text:
                    continue
                frame = self._time(prop.text)
                if frame is None or frame < boundary:
                    continue
                if prop.get("name") == "end" and frame == boundary and start != frame:
                    continue
                prop.text = str(max(boundary, frame + delta))

    def _regular_clip(
        self, track: TrackRef, item_index: object
    ) -> tuple[list[ET.Element], int, ET.Element, int, int]:
        sequence, index, item = self._item(track, item_index)
        if item.tag != "entry" or self.is_transition(item):
            raise ToolError("The operation requires a regular clip.")
        frame_in = _clock_to_frames(item.get("in"), self.fps) or 0
        frame_out = _clock_to_frames(item.get("out"), self.fps)
        if frame_out is None:
            frame_out = frame_in + self.item_duration(item) - 1
        return sequence, index, item, frame_in, frame_out

    def _check_source_range(
        self, item: ET.Element, frame_in: int, frame_out: int
    ) -> None:
        if frame_in < 0 or frame_out < frame_in:
            raise ToolError("The requested edit exceeds the source handles.")
        producer = self.id_map().get(item.get("producer", ""))
        producer_out = (
            _clock_to_frames(producer.get("out"), self.fps)
            if producer is not None
            else None
        )
        if producer_out is not None and frame_out > producer_out:
            raise ToolError(
                f"The requested edit exceeds the source end ({producer_out})."
            )

    @edit_operation(selector_field="item_index")
    def slip_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, item, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        self._check_splice(sequence, index, index + 1)
        delta = _int(operation.get("delta"), "delta")
        if delta == 0:
            raise ToolError("delta must not be zero.")
        new_in, new_out = frame_in + delta, frame_out + delta
        self._check_source_range(item, new_in, new_out)
        item.set("in", str(new_in))
        item.set("out", str(new_out))
        return {
            "slipped": True,
            "delta_frames": delta,
            "before": {"in_frame": frame_in, "out_frame": frame_out},
            "after": {"in_frame": new_in, "out_frame": new_out},
        }

    @edit_operation(selector_field="left_item_index")
    def roll_edit(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, left_index, left, left_in, left_out = self._regular_clip(
            track, operation.get("left_item_index")
        )
        right_index = left_index + 1
        if right_index >= len(sequence):
            raise ToolError("roll_edit requires a contiguous right-hand clip.")
        _, _, right, right_in, right_out = self._regular_clip(track, right_index)
        delta = _int(operation.get("delta"), "delta")
        if delta == 0:
            raise ToolError("delta must not be zero.")
        new_left_out = left_out + delta
        new_right_in = right_in + delta
        self._check_source_range(left, left_in, new_left_out)
        self._check_source_range(right, new_right_in, right_out)
        left.set("out", str(new_left_out))
        right.set("in", str(new_right_in))
        self.update_main_duration()
        return {
            "rolled": True,
            "delta_frames": delta,
            "left": {"in_frame": left_in, "out_frame": new_left_out},
            "right": {"in_frame": new_right_in, "out_frame": right_out},
            "duration_change_frames": 0,
        }

    @edit_operation(selector_field="item_index")
    def slide_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, _selected, selected_in, selected_out = self._regular_clip(
            track, operation.get("item_index")
        )
        if index == 0 or index + 1 >= len(sequence):
            raise ToolError("slide_item requires contiguous clips on both sides.")
        _, _, left, left_in, left_out = self._regular_clip(track, index - 1)
        _, _, right, right_in, right_out = self._regular_clip(track, index + 1)
        delta = _int(operation.get("delta"), "delta")
        if delta == 0:
            raise ToolError("delta must not be zero.")
        new_left_out = left_out + delta
        new_right_in = right_in + delta
        self._check_source_range(left, left_in, new_left_out)
        self._check_source_range(right, new_right_in, right_out)
        left.set("out", str(new_left_out))
        right.set("in", str(new_right_in))
        self.update_main_duration()
        return {
            "slid": True,
            "delta_frames": delta,
            "selected": {"in_frame": selected_in, "out_frame": selected_out},
            "left": {"in_frame": left_in, "out_frame": new_left_out},
            "right": {"in_frame": new_right_in, "out_frame": right_out},
            "duration_change_frames": 0,
        }

    @edit_operation(selector_field="item_index", alias_target="split_right")
    def split_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, item = self._item(track, operation.get("item_index"))
        if item.tag != "entry" or self.is_transition(item):
            raise ToolError("Only regular clips can be split.")
        self._check_splice(sequence, index + 1, index + 1)
        offset = _int(operation.get("offset_frame"), "offset_frame", 1)
        duration = self.item_duration(item)
        if offset >= duration:
            raise ToolError(
                f"offset_frame must be less than the duration ({duration})."
            )
        frame_in = _clock_to_frames(item.get("in"), self.fps) or 0
        left = item
        right = self.clone_service(item)
        left.set("out", str(frame_in + offset - 1))
        right.set("in", str(frame_in + offset))
        original = self.id_map().get(item.get("producer", ""))
        if original is not None and original.tag in {"producer", "chain"}:
            clone = self.clone_service(original)
            right.set("producer", clone.get("id", ""))
            self.insert_root_before_main(clone)
        sequence[index : index + 1] = [left, right]
        self.replace_sequence(track.playlist, sequence)
        return {"split": True, "left_index": index, "right_index": index + 1}

    @edit_operation(selector_field="item_index")
    def move_item(self, operation: dict[str, object]) -> dict[str, object]:
        source_track = self.find_track(operation.get("track"))
        target_track = self.find_track(
            operation.get("target_track", operation.get("track"))
        )
        sequence, index, item = self._item(source_track, operation.get("item_index"))
        if item.tag != "entry" or self.is_transition(item):
            raise ToolError("Only regular clips can be moved.")
        if (index > 0 and self.is_transition(sequence[index - 1])) or (
            index + 1 < len(sequence) and self.is_transition(sequence[index + 1])
        ):
            raise ToolError("Remove the adjacent transition before moving this clip.")
        duration = self.item_duration(item)
        ripple_source = _boolean(operation.get("ripple_source", False), "ripple_source")
        sequence[index : index + 1] = (
            [] if ripple_source else [ET.Element("blank", {"length": str(duration)})]
        )
        self.replace_sequence(source_track.playlist, self.consolidate_blanks(sequence))
        position = _int(operation.get("position_frame"), "position_frame", 0)
        self.place_item(
            target_track.playlist, item, position, operation.get("mode", "overwrite")
        )
        return {
            "moved": True,
            "target_track": target_track.id,
            "position_frame": position,
        }

    @edit_operation()
    def insert_gap(self, operation: dict[str, object]) -> dict[str, object]:
        duration = _int(operation.get("duration_frames"), "duration_frames", 1)
        position = _int(operation.get("position_frame"), "position_frame", 0)
        selectors = operation.get("tracks")
        if selectors is None or selectors == "all":
            tracks = self.tracks()
        elif is_array(selectors):
            tracks = [self.find_track(item) for item in selectors]
        else:
            raise ToolError("tracks must be all or an array of track selectors.")
        for track in tracks:
            self.place_item(
                track.playlist,
                ET.Element("blank", {"length": str(duration)}),
                position,
                "insert",
            )
        return {"inserted_gap_frames": duration, "track_count": len(tracks)}

    @edit_operation()
    def remove_range(self, operation: dict[str, object]) -> dict[str, object]:
        start = _int(operation.get("position_frame"), "position_frame", 0)
        duration = _int(operation.get("duration_frames"), "duration_frames", 1)
        ripple = operation.get("ripple", True)
        if not isinstance(ripple, bool):
            raise ToolError("ripple must be a boolean.")
        selectors = operation.get("tracks")
        if selectors is None or selectors == "all":
            tracks = self.tracks()
        elif is_array(selectors):
            tracks = [self.find_track(item) for item in selectors]
        else:
            raise ToolError("tracks must be all or an array of track selectors.")
        for track in tracks:
            sequence = self.sequence(track.playlist)
            left = self.split_sequence_at(sequence, start)
            right = self.split_sequence_at(sequence, start + duration)
            if any(self.is_transition(item) for item in sequence[left:right]):
                raise ToolError("The range contains a transition; remove it first.")
            replacement = (
                [] if ripple else [ET.Element("blank", {"length": str(duration)})]
            )
            sequence[left:right] = replacement
            self.replace_sequence(track.playlist, self.consolidate_blanks(sequence))
        self.update_main_duration()
        return {
            "removed_range_frames": duration,
            "track_count": len(tracks),
            "ripple": ripple,
        }

    @edit_operation(selector_field="left_item_index")
    def add_transition(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, left_index, left = self._item(track, operation.get("left_item_index"))
        if left_index + 1 >= len(sequence):
            raise ToolError(
                "There is no clip to the right for creating the transition."
            )
        right = sequence[left_index + 1]
        if (
            left.tag != "entry"
            or right.tag != "entry"
            or self.is_transition(left)
            or self.is_transition(right)
        ):
            raise ToolError("A transition requires two adjacent regular clips.")
        duration = _int(operation.get("duration_frames"), "duration_frames", 1)
        left_duration, right_duration = (
            self.item_duration(left),
            self.item_duration(right),
        )
        if duration >= left_duration or duration >= right_duration:
            raise ToolError("The transition must be shorter than both clips.")
        left_in = _clock_to_frames(left.get("in"), self.fps) or 0
        left_out = (
            _clock_to_frames(left.get("out"), self.fps) or left_in + left_duration - 1
        )
        right_in = _clock_to_frames(right.get("in"), self.fps) or 0
        # These occurrences survive the transition; retain their batch identities.
        pre = left
        pre.set("out", str(left_out - duration))
        post = right
        post.set("in", str(right_in + duration))
        tractor_id = self.new_id("tractor_transition")
        tractor = ET.Element(
            "tractor", {"id": tractor_id, "in": "0", "out": str(duration - 1)}
        )
        _set_property(tractor, "shotcut:transition", 1)
        _set_property(tractor, "shotcut:caption", operation.get("name", "Transition"))
        ET.SubElement(
            tractor,
            "track",
            {
                "producer": left.get("producer", ""),
                "in": str(left_out - duration + 1),
                "out": str(left_out),
            },
        )
        ET.SubElement(
            tractor,
            "track",
            {
                "producer": right.get("producer", ""),
                "in": str(right_in),
                "out": str(right_in + duration - 1),
            },
        )
        video_service = operation.get("service", "luma")
        if not isinstance(video_service, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:+-]+", video_service
        ):
            raise ToolError("Invalid transition service.")
        video = self._transition(video_service, 0, 1)
        video.set("out", str(duration - 1))
        properties = operation.get("properties", {})
        if not is_object(properties):
            raise ToolError("Transition properties must be an object.")
        for name, value in properties.items():
            _set_property(video, name, value)
        tractor.append(video)
        audio_crossfade = _boolean(
            operation.get("audio_crossfade", True), "audio_crossfade"
        )
        if audio_crossfade:
            audio = self._transition("mix", 0, 1, start=-2, accepts_blanks=1)
            audio.set("out", str(duration - 1))
            tractor.append(audio)
        self.insert_root_before_main(tractor)
        transition_entry = ET.Element(
            "entry", {"producer": tractor_id, "in": "0", "out": str(duration - 1)}
        )
        sequence[left_index : left_index + 2] = [pre, transition_entry, post]
        self.replace_sequence(track.playlist, sequence)
        self.update_main_duration()
        return {
            "transition_id": tractor_id,
            "item_index": left_index + 1,
            "duration_frames": duration,
        }

    @edit_operation(selector_field="item_index")
    def remove_transition(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, entry = self._item(track, operation.get("item_index"))
        if not self.is_transition(entry) or index == 0 or index + 1 >= len(sequence):
            raise ToolError("item_index does not point to a removable transition.")
        tractor = self.id_map().get(entry.get("producer", ""))
        assert tractor is not None
        nested_tracks = tractor.findall("track")
        nested_transitions = tractor.findall("transition")
        allowed_tags = {"property", "track", "transition"}
        duration = self.item_duration(entry)
        nested_durations = []
        for item in nested_tracks:
            nested_in = _clock_to_frames(item.get("in"), self.fps)
            nested_out = _clock_to_frames(item.get("out"), self.fps)
            nested_durations.append(
                nested_out - (nested_in or 0) + 1 if nested_out is not None else None
            )
        signature_is_known = (
            len(nested_tracks) == 2
            and 1 <= len(nested_transitions) <= 2
            and all(child.tag in allowed_tags for child in tractor)
            and nested_tracks[0].get("producer") == sequence[index - 1].get("producer")
            and nested_tracks[1].get("producer") == sequence[index + 1].get("producer")
            and all(
                _property(item, "a_track") == "0" and _property(item, "b_track") == "1"
                for item in nested_transitions
            )
            and all(item_duration == duration for item_duration in nested_durations)
        )
        if not signature_is_known:
            raise ToolError("The transition structure is not recognized.")
        left, right = (
            sequence[index - 1],
            sequence[index + 1],
        )
        if left.tag != "entry" or right.tag != "entry":
            raise ToolError("The transition does not have recognizable adjacent clips.")
        left.set("out", nested_tracks[0].get("out", left.get("out", "0")))
        right.set("in", nested_tracks[1].get("in", right.get("in", "0")))
        sequence[index - 1 : index + 2] = [left, right]
        self.replace_sequence(track.playlist, sequence)
        self.root.remove(tractor)
        self.invalidate()
        self.update_main_duration()
        return {"removed_transition": entry.get("producer")}

    def _filter_host(self, operation: dict[str, object]) -> ET.Element:
        target = operation.get("target", "project")
        if target == "project":
            return self.main_tractor()
        track = self.find_track(operation.get("track"))
        if target == "track":
            return track.playlist
        if target == "clip":
            _, _, entry = self._item(track, operation.get("item_index"))
            if entry.tag != "entry":
                raise ToolError("The selected item is not a clip.")
            return self.isolate_entry_service(entry)
        raise ToolError("target must be project, track, or clip.")

    @edit_operation(selector_field="item_index", item_ref_target="clip")
    def add_filter(self, operation: dict[str, object]) -> dict[str, object]:
        host = self._filter_host(operation)
        service = operation.get("service")
        if not isinstance(service, str) or not re.fullmatch(
            r"[A-Za-z0-9_.:+-]+", service
        ):
            raise ToolError("Invalid filter service.")
        filter_id = self.new_id("filter")
        attrs = {"id": filter_id}
        if "in_frame" in operation:
            attrs["in"] = str(_int(operation["in_frame"], "in_frame", 0))
        if "out_frame" in operation:
            attrs["out"] = str(_int(operation["out_frame"], "out_frame", 0))
        element = ET.Element("filter", attrs)
        _set_property(element, "mlt_service", service)
        shotcut_filter = operation.get("shotcut_filter")
        if shotcut_filter:
            _set_property(element, "shotcut:filter", shotcut_filter)
        properties = operation.get("properties", {})
        if not is_object(properties) or len(properties) > 200:
            raise ToolError("properties must be an object with at most 200 properties.")
        for name, value in properties.items():
            if not isinstance(name, str) or not name:
                raise ToolError("Invalid filter property name.")
            if isinstance(value, (dict, list)):
                raise ToolError(
                    f"properties.{name} must be a scalar; animations use MLT strings."
                )
            _set_property(element, name, value)
        host.append(element)
        self.invalidate()
        return {
            "filter_id": filter_id,
            "service": service,
            "target": operation.get("target", "project"),
        }

    @edit_operation()
    def update_filter(self, operation: dict[str, object]) -> dict[str, object]:
        filter_id = operation.get("filter_id")
        element = self.id_map().get(filter_id) if isinstance(filter_id, str) else None
        if element is None or element.tag != "filter":
            raise ToolError(f"Filter not found: {filter_id}")
        if "enabled" in operation:
            enabled = operation["enabled"]
            if not isinstance(enabled, bool):
                raise ToolError("enabled must be a boolean.")
            _set_property(element, "disable", 0 if enabled else 1)
        for attr, label in (("in_frame", "in"), ("out_frame", "out")):
            if attr in operation:
                element.set(label, str(_int(operation[attr], attr, 0)))
        properties = operation.get("properties", {})
        if not is_object(properties):
            raise ToolError("properties must be an object.")
        for name, value in properties.items():
            if value is None:
                _remove_property(element, name)
            elif isinstance(value, (str, int, float, bool)):
                _set_property(
                    element,
                    name,
                    1 if value is True else 0 if value is False else value,
                )
            else:
                raise ToolError(f"properties.{name} must be a scalar or null.")
        return {"filter_id": filter_id, "updated": True}

    @edit_operation()
    def move_filter(self, operation: dict[str, object]) -> dict[str, object]:
        filter_id = operation.get("filter_id")
        element = self.id_map().get(filter_id) if isinstance(filter_id, str) else None
        if element is None or element.tag != "filter":
            raise ToolError(f"Filter not found: {filter_id}")
        parent = next(
            (node for node in self.root.iter() if element in list(node)), None
        )
        if parent is None or parent.tag not in {
            "producer",
            "chain",
            "playlist",
            "tractor",
        }:
            raise ToolError("The filter is not attached to a supported filter host.")
        filters = parent.findall("filter")
        old_position = filters.index(element)
        before_filter_id = operation.get("before_filter_id")
        if before_filter_id is not None and not isinstance(before_filter_id, str):
            raise ToolError("before_filter_id must be a string.")
        if before_filter_id == filter_id:
            return {
                "filter_id": filter_id,
                "moved": False,
                "old_position": old_position,
                "position": old_position,
            }
        before = (
            self.id_map().get(before_filter_id)
            if isinstance(before_filter_id, str)
            else None
        )
        if before_filter_id is not None and (before is None or before.tag != "filter"):
            raise ToolError(f"Filter not found: {before_filter_id}")
        if before is not None and before not in filters:
            raise ToolError("Both filters must belong to the same host.")
        parent.remove(element)
        remaining = parent.findall("filter")
        if before is not None:
            insertion_index = list(parent).index(before)
        elif remaining:
            insertion_index = list(parent).index(remaining[-1]) + 1
        else:
            insertion_index = next(
                (
                    index
                    for index, child in enumerate(parent)
                    if child.tag not in {"property", "properties"}
                ),
                len(parent),
            )
        parent.insert(insertion_index, element)
        position = parent.findall("filter").index(element)
        return {
            "filter_id": filter_id,
            "moved": True,
            "old_position": old_position,
            "position": position,
            "host_id": parent.get("id"),
        }

    @edit_operation()
    def remove_filter(self, operation: dict[str, object]) -> dict[str, object]:
        filter_id = operation.get("filter_id")
        element = self.id_map().get(filter_id) if isinstance(filter_id, str) else None
        if element is None or element.tag != "filter":
            raise ToolError(f"Filter not found: {filter_id}")
        parent = next(
            (node for node in self.root.iter() if element in list(node)), None
        )
        if parent is None:
            raise ToolError("The filter's XML parent was not found.")
        parent.remove(element)
        self.invalidate()
        return {"filter_id": filter_id, "removed": True}

    @edit_operation()
    def set_notes(self, operation: dict[str, object]) -> dict[str, object]:
        notes = operation.get("notes", "")
        if not isinstance(notes, str):
            raise ToolError("notes must be a string.")
        if notes:
            _set_property(self.main_tractor(), "shotcut:projectNote", notes)
        else:
            _remove_property(self.main_tractor(), "shotcut:projectNote")
        return {"notes_updated": True, "length": len(notes)}

    def markers_container(self, create: bool = False) -> ET.Element | None:
        main = self.main_tractor()
        for child in main.findall("properties"):
            if child.get("name") == "shotcut:markers":
                return child
        if create:
            container = ET.Element("properties", {"name": "shotcut:markers"})
            first_non_property = next(
                (
                    index
                    for index, child in enumerate(main)
                    if child.tag not in {"property", "properties"}
                ),
                len(main),
            )
            main.insert(first_non_property, container)
            return container
        return None

    @edit_operation()
    def add_marker(self, operation: dict[str, object]) -> dict[str, object]:
        container = self.markers_container(create=True)
        assert container is not None
        keys = [
            int(item.get("name", "-1"))
            for item in container.findall("properties")
            if item.get("name", "").isdigit()
        ]
        key = max(keys, default=-1) + 1
        marker = ET.SubElement(container, "properties", {"name": str(key)})
        start = _int(operation.get("start_frame"), "start_frame", 0)
        end = _int(operation.get("end_frame", start), "end_frame", start)
        text = operation.get("text", f"Marker {key + 1}")
        color = operation.get("color", "#00A0FF")
        if (
            not isinstance(text, str)
            or not isinstance(color, str)
            or not re.fullmatch(r"#[0-9A-Fa-f]{6}", color)
        ):
            raise ToolError("Invalid marker text or color.")
        _set_property(marker, "text", text)
        _set_property(marker, "start", _frames_to_clock(start, self.fps))
        _set_property(marker, "end", _frames_to_clock(end, self.fps))
        _set_property(marker, "color", color.upper())
        return {"marker_id": str(key), "start_frame": start, "end_frame": end}

    def _marker(self, marker_id: str) -> tuple[ET.Element, ET.Element]:
        container = self.markers_container()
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

    @edit_operation()
    def update_marker(self, operation: dict[str, object]) -> dict[str, object]:
        marker_id = str(operation.get("marker_id", ""))
        mutable = {"start_frame", "end_frame", "text", "color"}
        if not any(name in operation for name in mutable):
            raise ToolError("update_marker requires at least one field to change.")
        _, marker = self._marker(marker_id)
        raw_start = _property(marker, "start")
        raw_end = _property(marker, "end")
        retime = "start_frame" in operation or "end_frame" in operation
        start = (
            self._time(raw_start) if retime else _clock_to_frames(raw_start, self.fps)
        )
        end = self._time(raw_end) if retime else _clock_to_frames(raw_end, self.fps)
        before = {
            "text": _property(marker, "text"),
            "start_frame": start,
            "end_frame": end,
            "color": _property(marker, "color"),
        }
        if retime:
            point = end is None or end == start
            start = _int(operation.get("start_frame", start or 0), "start_frame", 0)
            end = _int(
                operation.get("end_frame", start if point else end), "end_frame", 0
            )
            if end < start:
                raise ToolError(
                    "end_frame must be greater than or equal to start_frame."
                )
            _set_property(marker, "start", _frames_to_clock(start, self.fps))
            _set_property(marker, "end", _frames_to_clock(end, self.fps))
        if "text" in operation:
            text = operation["text"]
            if not isinstance(text, str):
                raise ToolError("text must be a string.")
            _set_property(marker, "text", text)
        if "color" in operation:
            color = operation["color"]
            if not isinstance(color, str) or not re.fullmatch(
                r"#[0-9A-Fa-f]{6}", color
            ):
                raise ToolError("color must use #RRGGBB.")
            _set_property(marker, "color", color.upper())
        return {
            "marker_id": marker_id,
            "updated": True,
            "before": before,
            "after": {
                "text": _property(marker, "text"),
                "start_frame": start,
                "end_frame": end,
                "color": _property(marker, "color"),
            },
        }

    @edit_operation()
    def remove_marker(self, operation: dict[str, object]) -> dict[str, object]:
        marker_id = str(operation.get("marker_id", ""))
        container, marker = self._marker(marker_id)
        container.remove(marker)
        return {"marker_id": marker_id, "removed": True}

    @edit_operation()
    def set_subtitle_track(self, operation: dict[str, object]) -> dict[str, object]:
        name = operation.get("name")
        lang = operation.get("language", "por")
        items = operation.get("items")
        if not isinstance(name, str) or not name.strip() or not isinstance(lang, str):
            raise ToolError("name and language must be non-empty strings.")
        if not is_array(items):
            raise ToolError("items must be a list.")
        main = self.main_tractor()
        feed = next(
            (
                child
                for child in main.findall("filter")
                if _property(child, "mlt_service") == "subtitle_feed"
                and _property(child, "feed") == name
            ),
            None,
        )
        if feed is None:
            feed = ET.Element("filter", {"id": self.new_id("filter_subtitle")})
            _set_property(feed, "mlt_service", "subtitle_feed")
            _set_property(feed, "shotcut:hidden", 1)
            main.append(feed)
        _set_property(feed, "feed", name)
        _set_property(feed, "lang", lang)
        _set_property(feed, "text", _srt(items))
        burn_in = _boolean(operation.get("burn_in", False), "burn_in")
        if burn_in:
            burn = next(
                (
                    child
                    for child in main.findall("filter")
                    if _property(child, "mlt_service") == "subtitle"
                    and _property(child, "feed") == name
                ),
                None,
            )
            if burn is None:
                burn = ET.Element("filter", {"id": self.new_id("filter_subtitle_burn")})
                main.append(burn)
            defaults: dict[str, object] = {
                "mlt_service": "subtitle",
                "shotcut:filter": "subtitles",
                "feed": name,
                "family": "Verdana" if os.name == "nt" else "Sans",
                "fgcolour": "#ffffffff",
                "bgcolour": "#00000000",
                "olcolour": "#aa000000",
                "outline": 3,
                "size": max(24, int(self.profile().get("height", "1080")) // 20),
                "geometry": "20%/75%:60%x20%",
                "valign": "bottom",
                "halign": "center",
            }
            style = operation.get("style", {})
            if not is_object(style):
                raise ToolError("style must be an object.")
            defaults.update(style)
            for key, value in defaults.items():
                _set_property(burn, key, value)
        else:
            for child in list(main.findall("filter")):
                if (
                    _property(child, "mlt_service") == "subtitle"
                    and _property(child, "feed") == name
                ):
                    main.remove(child)
        return {"subtitle_track": name, "language": lang, "item_count": len(items)}

    @edit_operation()
    def remove_subtitle_track(self, operation: dict[str, object]) -> dict[str, object]:
        name = operation.get("name")
        if not isinstance(name, str):
            raise ToolError("name must be a string.")
        main = self.main_tractor()
        removed = 0
        for child in list(main.findall("filter")):
            if _property(child, "feed") == name and _property(child, "mlt_service") in {
                "subtitle_feed",
                "subtitle",
            }:
                main.remove(child)
                removed += 1
        if not removed:
            raise ToolError(f"Subtitle track not found: {name}")
        self.invalidate()
        return {"subtitle_track": name, "removed_filters": removed}

    @edit_operation()
    def set_color_workflow(self, operation: dict[str, object]) -> dict[str, object]:
        workflow = operation.get("workflow")
        if workflow not in {"sdr", "hlg", "pq"}:
            raise ToolError("workflow must be sdr, hlg, or pq.")
        allowed_modes = {
            "sdr": {"Native8Cpu", "Native10Cpu", "Linear10Cpu", "Linear10GpuCpu"},
            "hlg": {"Native10Cpu", "Linear10Cpu", "Linear10GpuCpu"},
            "pq": {"Native10Cpu", "Linear10Cpu", "Linear10GpuCpu"},
        }
        default_mode = "Native8Cpu" if workflow == "sdr" else "Native10Cpu"
        processing_mode = operation.get("processing_mode", default_mode)
        if processing_mode not in allowed_modes[workflow]:
            options = ", ".join(sorted(allowed_modes[workflow]))
            raise ToolError(
                f"processing_mode {processing_mode!r} is incompatible with {workflow}; "
                f"options: {options}."
            )
        main = self.main_tractor()
        profile = self.profile()
        _set_property(main, "shotcut:processingMode", processing_mode)
        if workflow == "sdr":
            _remove_property(main, "shotcut:colorTransfer")
            colorspace = operation.get("colorspace", 709)
            if colorspace not in {601, 709}:
                raise ToolError("SDR colorspace must be 601 or 709.")
        else:
            transfer = "arib-std-b67" if workflow == "hlg" else "smpte2084"
            _set_property(main, "shotcut:colorTransfer", transfer)
            colorspace = 2020
        profile.set("colorspace", str(colorspace))
        return {
            "color_workflow_updated": True,
            "workflow": workflow,
            "processing_mode": processing_mode,
            "color_transfer": _property(main, "shotcut:colorTransfer"),
            "colorspace": str(colorspace),
        }

    def _semantic_filter(
        self,
        service: ET.Element,
        *,
        ownership_property: str,
        mlt_service: str,
        frame_in: int,
        frame_out: int,
        shotcut_filter: str | None = None,
    ) -> ET.Element:
        owned = [
            element
            for element in service.findall("filter")
            if _property(element, ownership_property) == "1"
        ]
        if len(owned) > 1:
            raise ToolError(
                f"The clip contains multiple MCP-owned {mlt_service} filters."
            )
        if owned:
            element = owned[0]
        else:
            element = ET.Element("filter", {"id": self.new_id("filter")})
            service.append(element)
            self.invalidate()
        element.set("in", str(frame_in))
        element.set("out", str(frame_out))
        _set_property(element, "mlt_service", mlt_service)
        _set_property(element, ownership_property, 1)
        if shotcut_filter is not None:
            _set_property(element, "shotcut:filter", shotcut_filter)
        _remove_property(element, "disable")
        return element

    @staticmethod
    def _animation_separator(interpolation: object) -> tuple[str, str]:
        separators = {"linear": "=", "discrete": "|=", "smooth": "~="}
        if not isinstance(interpolation, str) or interpolation not in separators:
            raise ToolError("interpolation must be linear, discrete, or smooth.")
        return interpolation, separators[interpolation]

    @staticmethod
    def _percent(value: float) -> str:
        rounded = round(value * 100, 10)
        if abs(rounded) < 1e-10:
            rounded = 0.0
        return f"{rounded:g}%"

    def _apply_transform_animation(
        self,
        service: ET.Element,
        animation: _ClipAnimation,
        separator: str,
        frame_in: int,
        frame_out: int,
    ) -> str | None:
        transform = self._semantic_filter(
            service,
            ownership_property="shotcut:mcpTransform",
            mlt_service="affine",
            shotcut_filter="affineSizePosition",
            frame_in=frame_in,
            frame_out=frame_out,
        )
        rectangles: list[str] = []
        rotations: list[str] = []
        for point in animation.points:
            if point.transform is None:
                raise AssertionError("validated transform animation lost its values")
            center_x, center_y, scale, rotation = point.transform
            left = center_x - scale / 2
            top = center_y - scale / 2
            rectangle = (
                f"{self._percent(left)}/{self._percent(top)}:"
                f"{self._percent(scale)}x{self._percent(scale)}"
            )
            rectangles.append(f"{point.frame}{separator}{rectangle}")
            rotations.append(f"{point.frame}{separator}{rotation:g}")
        _set_property(transform, "background", "color:#00000000")
        _set_property(transform, "transition.threads", 0)
        _set_property(transform, "transition.fill", 1)
        _set_property(transform, "transition.distort", 0)
        _set_property(transform, "transition.rect", ";".join(rectangles))
        _set_property(transform, "transition.fix_rotate_x", ";".join(rotations))
        return transform.get("id")

    def _apply_opacity_animation(
        self,
        service: ET.Element,
        animation: _ClipAnimation,
        separator: str,
        frame_in: int,
        frame_out: int,
    ) -> str | None:
        opacity_filter = self._semantic_filter(
            service,
            ownership_property="shotcut:mcpOpacity",
            mlt_service="brightness",
            frame_in=frame_in,
            frame_out=frame_out,
        )
        alpha = ";".join(
            f"{point.frame}{separator}{point.opacity:g}"
            for point in animation.points
            if point.opacity is not None
        )
        _set_property(opacity_filter, "level", 1)
        _set_property(opacity_filter, "alpha", alpha)
        return opacity_filter.get("id")

    def _apply_volume_animation(
        self,
        service: ET.Element,
        animation: _ClipAnimation,
        separator: str,
        frame_in: int,
        frame_out: int,
    ) -> str | None:
        volume_filter = self._semantic_filter(
            service,
            ownership_property="shotcut:mcpVolume",
            mlt_service="volume",
            shotcut_filter="audioGain",
            frame_in=frame_in,
            frame_out=frame_out,
        )
        level = ";".join(
            f"{point.frame}{separator}{point.volume_db:g}"
            for point in animation.points
            if point.volume_db is not None
        )
        _set_property(volume_filter, "level", level)
        return volume_filter.get("id")

    @edit_operation(selector_field="item_index")
    def animate_clip(self, operation: dict[str, object]) -> dict[str, object]:
        """Compile creative clip animation into owned Shotcut/MLT filters."""

        track = self.find_track(operation.get("track"))
        _, _, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        duration = frame_out - frame_in + 1
        animation = _parse_clip_animation(operation.get("keyframes"), duration)

        interpolation, separator = self._animation_separator(
            operation.get("interpolation", "linear")
        )
        service = self.isolate_entry_service(entry)
        if service.tag not in {"producer", "chain"}:
            raise ToolError("Clip animation requires a producer or chain clip.")
        filter_ids: dict[str, str | None] = {}
        if animation.has_transform:
            filter_ids["transform"] = self._apply_transform_animation(
                service,
                animation,
                separator,
                frame_in=frame_in,
                frame_out=frame_out,
            )
        if animation.has_opacity:
            filter_ids["opacity"] = self._apply_opacity_animation(
                service,
                animation,
                separator,
                frame_in=frame_in,
                frame_out=frame_out,
            )
        if animation.has_volume:
            filter_ids["volume"] = self._apply_volume_animation(
                service,
                animation,
                separator,
                frame_in=frame_in,
                frame_out=frame_out,
            )
        return {
            "animated": True,
            "channels": list(filter_ids),
            "filter_ids": filter_ids,
            "keyframe_count": len(animation.points),
            "interpolation": interpolation,
        }

    @edit_operation(selector_field="item_index")
    def set_clip_opacity(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        _, _, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        animation = _parse_clip_animation(
            operation.get("opacity_keyframes"), frame_out - frame_in + 1
        )
        if not animation.has_opacity:
            raise ToolError("Every opacity keyframe requires opacity.")
        interpolation, separator = self._animation_separator(
            operation.get("interpolation", "linear")
        )
        service = self.isolate_entry_service(entry)
        if service.tag not in {"producer", "chain"}:
            raise ToolError("Clip opacity requires a producer or chain clip.")
        filter_id = self._apply_opacity_animation(
            service, animation, separator, frame_in, frame_out
        )
        return {
            "opacity_updated": True,
            "filter_id": filter_id,
            "keyframe_count": len(animation.points),
            "interpolation": interpolation,
        }

    @staticmethod
    def _mapped_source_interval(
        source_in: int, source_out: int, start: float, end: float, *, forward: bool
    ) -> tuple[int, int]:
        first = math.floor(start + 1e-9)
        stop = math.ceil(end - 1e-9)
        if forward:
            return source_in + first, min(source_out, source_in + stop - 1)
        return max(source_in, source_out + 1 - stop), source_out - first

    def _timewarp_source_range(
        self, service: ET.Element, frame_in: int, frame_out: int
    ) -> tuple[int, int, int]:
        try:
            source_in, source_out, length = (
                int(_property(service, f"shotcut:mcpOriginal{name}") or "")
                for name in ("In", "Out", "Length")
            )
            speed = float(_property(service, "warp_speed") or "")
            if not (
                0 <= source_in <= source_out < length and 0.05 <= abs(speed) <= 100
            ):
                raise ValueError
            origin = source_in if speed > 0 else length - 1 - source_out
            mapped_in = math.floor(origin / abs(speed))
            mapped_stop = mapped_in + math.ceil(
                (source_out - source_in + 1) / abs(speed)
            )
            if not mapped_in <= frame_in <= frame_out < mapped_stop:
                raise ValueError
        except (ValueError, OverflowError) as exc:
            raise ToolError(
                "Cannot determine the original source interval for this timewarp. "
                "Restore or reinsert the original clip before changing its speed."
            ) from exc
        first, last = self._mapped_source_interval(
            source_in,
            source_out,
            (frame_in - mapped_in) * abs(speed),
            (frame_out - mapped_in + 1) * abs(speed),
            forward=speed > 0,
        )
        return first, last, length

    @edit_operation(selector_field="item_index")
    def set_clip_speed(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        self._check_splice(sequence, index, index + 1)
        speed = _number(operation.get("speed"), "speed")
        if speed == 0 or not 0.05 <= abs(speed) <= 100:
            raise ToolError("speed must be between -100 and 100 and not cross zero.")
        pitch = _boolean(
            operation.get("pitch_compensation", True), "pitch_compensation"
        )
        service = self.isolate_entry_service(entry)
        if service.tag not in {"producer", "chain"}:
            raise ToolError("Constant speed requires a producer or chain clip.")
        if service.findall("link"):
            raise ToolError("Constant speed cannot replace an existing chain link.")
        current_service = _property(service, "mlt_service")
        if current_service not in {"avformat", "avformat-novalidate", "timewarp"}:
            raise ToolError(
                "Constant speed is supported only for ordinary media clips."
            )
        original_resource = _property(service, "warp_resource")
        if not original_resource:
            resource = _property(service, "resource") or ""
            match = re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+):(.+)$", resource)
            original_resource = match.group(1) if match else resource
        if not original_resource:
            raise ToolError("The clip does not expose a timewarp-compatible resource.")
        if current_service == "timewarp":
            original_in, original_out, original_length = self._timewarp_source_range(
                service, frame_in, frame_out
            )
        else:
            original_in, original_out = frame_in, frame_out
            length = self._time(_property(service, "length"))
            if length is None:
                source_out = self._time(service.get("out"))
                if source_out is None:
                    raise ToolError("The clip has no trustworthy source length.")
                length = source_out + 1
            original_length = length
            if not 0 <= original_in <= original_out < original_length:
                raise ToolError("The clip exceeds its source length.")
            _set_property(
                service,
                "shotcut:mcpOriginalService",
                current_service or "avformat-novalidate",
            )
        _set_property(service, "shotcut:mcpOriginalResource", original_resource)
        _set_property(service, "shotcut:mcpOriginalIn", original_in)
        _set_property(service, "shotcut:mcpOriginalOut", original_out)
        _set_property(service, "shotcut:mcpOriginalLength", original_length)
        speed_text = f"{speed:.17g}"
        _set_property(service, "resource", f"{speed_text}:{original_resource}")
        _set_property(service, "warp_resource", original_resource)
        _set_property(service, "warp_speed", speed_text)
        _set_property(service, "warp_pitch", 1 if pitch else 0)
        _set_property(service, "mlt_service", "timewarp")
        warped_length = max(1, math.ceil(original_length / abs(speed)))
        origin = original_in if speed > 0 else original_length - 1 - original_out
        warped_in = math.floor(origin / abs(speed))
        duration = max(1, math.ceil((original_out - original_in + 1) / abs(speed)))
        warped_out = warped_in + duration - 1
        service.set("in", "0")
        service.set("out", str(warped_length - 1))
        _set_property(service, "length", warped_length)
        entry.set("in", str(warped_in))
        entry.set("out", str(warped_out))
        self.update_main_duration()
        return {
            "speed_updated": True,
            "speed": speed,
            "pitch_compensation": pitch,
            "duration_frames": duration,
            "in_frame": warped_in,
            "out_frame": warped_out,
        }

    @staticmethod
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

    @classmethod
    def _speed_map_duration(
        cls, source_frames: int, keyframes: list[tuple[int, float]], *, forward: bool
    ) -> int:
        low, high = (
            1,
            math.ceil(source_frames / min(abs(speed) for _, speed in keyframes)),
        )
        while low < high:
            middle = (low + high) // 2
            distance = cls._speed_map_distance(middle, keyframes)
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

    def _speed_map_source_range(
        self, service: ET.Element, link: ET.Element, frame_in: int, frame_out: int
    ) -> tuple[int, int]:
        """Recover the selected source interval after entry-only trims or splits.

        Persisted source bounds preserve the partial last frame across replacements.
        A legacy or externally changed map lacks that evidence: never guess a range.
        """

        try:
            source_in, source_out, mapped_in, mapped_out = (
                int(_property(link, f"shotcut:mcp{name}") or "")
                for name in ("SourceIn", "SourceOut", "MapIn", "MapOut")
            )
            serialized = _property(link, "speed_map") or ""
            if not serialized or serialized != _property(link, "shotcut:mcpSpeedMap"):
                raise ValueError("unowned speed map")
            if not (
                0 <= source_in <= source_out
                and mapped_in <= frame_in <= frame_out <= mapped_out
            ):
                raise ValueError("selection outside the mapped interval")
            if (
                _clock_to_frames(service.get("in"), self.fps),
                _clock_to_frames(service.get("out"), self.fps),
            ) != (0, mapped_out) or (
                _clock_to_frames(link.get("in"), self.fps),
                _clock_to_frames(link.get("out"), self.fps),
            ) != (mapped_in, mapped_out):
                raise ValueError("changed mapping origin")
            points = [item.split("=") for item in serialized.split(";")]
            if not 2 <= len(points) <= 64:
                raise ValueError("invalid map")
            previous = [(int(frame), float(speed)) for frame, speed in points]
            if (
                previous[0][0] != 0
                or any(
                    not math.isfinite(speed)
                    or not 0.01 <= abs(speed) <= 100
                    or (speed > 0) != (previous[0][1] > 0)
                    for _, speed in previous
                )
                or any(a[0] >= b[0] for a, b in itertools.pairwise(previous))
            ):
                raise ValueError("invalid map")
        except (ValueError, TypeError) as exc:
            raise ToolError(
                "The existing speed map has no trustworthy original source range. "
                "Restore the source clip from a backup or reinsert it before replacing its map.",
                code="speed_map_source_range_unknown",
                recommended_action="restore_source_clip_before_replacing_speed_map",
                recommended_tool="list_project_backups",
            ) from exc
        start = self._speed_map_distance(frame_in - mapped_in, previous)
        end = self._speed_map_distance(frame_out - mapped_in + 1, previous)
        return self._mapped_source_interval(
            source_in, source_out, start, end, forward=previous[0][1] > 0
        )

    @edit_operation(selector_field="item_index")
    def set_clip_speed_map(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        self._check_splice(sequence, index, index + 1)
        raw_keyframes = operation.get("keyframes")
        if not is_array(raw_keyframes) or not 2 <= len(raw_keyframes) <= 64:
            raise ToolError("keyframes must contain between 2 and 64 points.")
        keyframes: list[tuple[int, float]] = []
        for index, raw in enumerate(raw_keyframes):
            if not is_object(raw):
                raise ToolError(f"keyframes[{index}] must be an object.")
            frame = _int(raw.get("frame"), f"keyframes[{index}].frame", 0)
            speed = _number(raw.get("speed"), f"keyframes[{index}].speed")
            if not 0.01 <= abs(speed) <= 100:
                raise ToolError(
                    f"keyframes[{index}].speed must be between -100 and -0.01 "
                    "or 0.01 and 100."
                )
            if keyframes and frame <= keyframes[-1][0]:
                raise ToolError("Speed-map frames must be strictly increasing.")
            keyframes.append((frame, speed))
        if keyframes[0][0] != 0:
            raise ToolError("The first speed-map keyframe must be at frame 0.")
        forward = keyframes[0][1] > 0
        if any((speed > 0) != forward for _, speed in keyframes[1:]):
            raise ToolError(
                "All speed-map keyframes must use the same playback direction; "
                "zero-crossing maps are not supported."
            )
        image_mode = operation.get("image_mode", "blend")
        if image_mode not in {"blend", "nearest"}:
            raise ToolError("image_mode must be blend or nearest.")
        pitch = _boolean(
            operation.get("pitch_compensation", True), "pitch_compensation"
        )
        service = self.isolate_entry_service(entry)
        if service.tag not in {"producer", "chain"}:
            raise ToolError("Speed maps require a producer or chain clip.")
        links = service.findall("link")
        timeremap_links = [
            link for link in links if _property(link, "mlt_service") == "timeremap"
        ]
        if len(timeremap_links) > 1 or (links and len(timeremap_links) != len(links)):
            raise ToolError("The clip contains an unowned or ambiguous chain link.")
        if _property(service, "mlt_service") == "timewarp":
            raise ToolError("Remove constant speed before applying a speed map.")
        if _property(service, "mlt_service") not in {
            "avformat",
            "avformat-novalidate",
            None,
        }:
            raise ToolError("Speed maps are supported only for ordinary media clips.")
        if service.tag == "producer":
            service.tag = "chain"
        if timeremap_links:
            link = timeremap_links[0]
            frame_in, frame_out = self._speed_map_source_range(
                service, link, frame_in, frame_out
            )
        else:
            link = ET.Element("link", {"id": self.new_id("link")})
            first_filter = next(
                (index for index, child in enumerate(service) if child.tag == "filter"),
                len(service),
            )
            service.insert(first_filter, link)
            self.invalidate()
        serialized = ";".join(f"{frame}={speed:.17g}" for frame, speed in keyframes)
        _set_property(link, "mlt_service", "timeremap")
        _set_property(link, "speed_map", serialized)
        _set_property(link, "image_mode", image_mode)
        _set_property(link, "pitch", 1 if pitch else 0)
        source_frames = frame_out - frame_in + 1
        duration = self._speed_map_duration(source_frames, keyframes, forward=forward)
        if (
            not forward
            and frame_out - self._speed_map_distance(duration - 1, keyframes) <= 1e-9
        ):
            raise ToolError(
                "This reverse speed map reaches source frame zero, where the tested MLT "
                "timeremap can return an invalid frame due to floating-point integration. "
                "Use set_clip_speed for constant reversal, or select a source range above zero.",
                code="speed_map_reverse_boundary_unsupported",
                recommended_action="use_constant_speed_or_select_source_range_above_zero",
                recommended_tool="shotcut_capabilities",
            )
        if keyframes[-1][0] >= duration:
            raise ToolError(
                "A speed-map keyframe lies beyond the resulting clip duration."
            )
        mapped_in = frame_in if forward else frame_out
        mapped_out = mapped_in + duration - 1
        # MLT integrates speed_map relative to the link's own in point.
        # The chain's in point alone does not anchor reverse playback.
        link.set("in", str(mapped_in))
        link.set("out", str(mapped_out))
        for name, value in (
            ("SourceIn", frame_in),
            ("SourceOut", frame_out),
            ("MapIn", mapped_in),
            ("MapOut", mapped_out),
            ("SpeedMap", serialized),
        ):
            _set_property(link, f"shotcut:mcp{name}", value)
        entry.set("in", str(mapped_in))
        entry.set("out", str(mapped_out))
        # Playlist entry positions are absolute within the chain. Giving the chain
        # a nonzero in would apply the source offset twice when MLT makes its cut.
        service.set("in", "0")
        service.set("out", str(mapped_out))
        _set_property(service, "length", mapped_out + 1)
        self.update_main_duration()
        return {
            "speed_map_updated": True,
            "duration_frames": duration,
            "keyframe_count": len(keyframes),
            "image_mode": image_mode,
            "pitch_compensation": pitch,
            "playback_direction": "forward" if forward else "reverse",
        }

    @edit_operation()
    def relink_media(self, operation: dict[str, object]) -> dict[str, object]:
        old = operation.get("from")
        new = operation.get("to")
        if not isinstance(old, str) or not isinstance(new, str):
            raise ToolError("from and to must be strings.")
        new_path = _media_path(new)
        if not new_path.exists():
            raise ToolError(f"New resource not found: {new_path}")
        match_basename = _boolean(
            operation.get("match_basename", False), "match_basename"
        )
        allow_multiple = _boolean(
            operation.get("allow_multiple", False), "allow_multiple"
        )
        matches = [
            reference
            for reference in resource_references(self.root)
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
        owners: dict[int, ET.Element] = {}
        for reference in matches:
            reference.replace_path(normalized)
            if (
                reference.name == "warp_resource"
                and _property(reference.owner, "shotcut:mcpOriginalResource")
                is not None
            ):
                _set_property(
                    reference.owner, "shotcut:mcpOriginalResource", normalized
                )
            owners[id(reference.owner)] = reference.owner
        for owner in owners.values():
            _set_property(owner, "shotcut:hash", digest)
            _set_property(owner, "shotcut:caption", new_path.name)
            for name in ("audio_index", "video_index", "astream", "vstream"):
                _remove_property(owner, name)
        return {
            "relinked": len(matches),
            "owners_updated": len(owners),
            "to": str(new_path),
            "shotcut_hash": digest,
        }

    @edit_operation()
    def set_profile(self, operation: dict[str, object]) -> dict[str, object]:
        if not _boolean(
            operation.get("preserve_frame_numbers", False),
            "preserve_frame_numbers",
        ):
            raise ToolError(
                "set_profile requires preserve_frame_numbers=true to confirm the timing change."
            )
        profile = self.profile()
        old_fps = self.fps
        requested_num = operation.get(
            "frame_rate_num", int(profile.get("frame_rate_num", "25"))
        )
        requested_den = operation.get(
            "frame_rate_den", int(profile.get("frame_rate_den", "1"))
        )
        new_fps = _int(requested_num, "frame_rate_num", 1) / _int(
            requested_den, "frame_rate_den", 1
        )
        if not math.isclose(old_fps, new_fps):
            markers = self.markers_container()
            if markers is not None:
                for marker in markers.findall("properties"):
                    for prop in marker.findall("property"):
                        if prop.get("name") in {"start", "end"} and prop.text:
                            frames = self._time(prop.text)
                            if frames is not None:
                                prop.text = str(frames)
            for element in self.root.iter():
                for attribute in ("in", "out", "length"):
                    value = element.get(attribute)
                    if value is not None and not value.isdigit():
                        frames = self._time(value)
                        if frames is not None:
                            element.set(attribute, str(frames))
                for prop in element.findall("property"):
                    if prop.get("name") == "length" and prop.text:
                        frames = self._time(prop.text)
                        if frames is not None:
                            prop.text = str(frames)
        for key in (
            "width",
            "height",
            "frame_rate_num",
            "frame_rate_den",
            "sample_aspect_num",
            "sample_aspect_den",
            "display_aspect_num",
            "display_aspect_den",
            "colorspace",
        ):
            if key in operation:
                minimum = 0 if key == "colorspace" else 1
                profile.set(key, str(_int(operation[key], key, minimum)))
        if "progressive" in operation:
            progressive = _boolean(operation["progressive"], "progressive")
            profile.set("progressive", "1" if progressive else "0")
        self._fps = None
        self._append_durations.clear()
        geometry = {"width", "height", "sample_aspect_num", "sample_aspect_den"}
        if geometry.intersection(operation) and not {
            "display_aspect_num",
            "display_aspect_den",
        }.intersection(operation):
            try:
                width = int(profile.get("width", "0"))
                height = int(profile.get("height", "0"))
                sar_num = int(profile.get("sample_aspect_num", "1"))
                sar_den = int(profile.get("sample_aspect_den", "1"))
                if min(width, height, sar_num, sar_den) <= 0:
                    raise ValueError
            except ValueError as exc:
                raise ToolError(
                    "Specify positive profile dimensions and sample aspect ratio."
                ) from exc
            numerator = width * sar_num
            denominator = height * sar_den
            divisor = math.gcd(numerator, denominator)
            profile.set("display_aspect_num", str(numerator // divisor))
            profile.set("display_aspect_den", str(denominator // divisor))
        if (
            {"width", "height", "frame_rate_num", "frame_rate_den"}.intersection(
                operation
            )
            and profile.get("width")
            and profile.get("height")
        ):
            profile.set(
                "description",
                f"{profile.get('width')}x{profile.get('height')} {self.fps:.3f} fps",
            )
        return {"profile_updated": True, "fps": self.fps}

    def apply_operation(self, operation: dict[str, object]) -> dict[str, object]:
        if not is_object(operation):
            raise ToolError("Each operation must be an object.")
        name = operation.get("op")
        if not isinstance(name, str):
            raise ToolError("Every operation requires a textual op field.")
        if name not in EDIT_OPERATION_CONTRACTS:
            raise ToolError(
                f"Unknown operation: {name}. Options: "
                f"{', '.join(EDIT_OPERATION_CONTRACTS)}"
            )
        operation = self._resolve_item_selector(operation)
        alias_reference = self._prepare_item_alias(operation)
        handler = _EDIT_OPERATION_HANDLERS[name]
        result = handler(self, operation)
        self._bind_item_alias(operation, result, alias_reference)
        return {"op": name, **result}

    def to_bytes(self) -> bytes:
        ET.indent(self.tree, space="  ")
        data: bytes = ET.tostring(self.root, encoding="utf-8", xml_declaration=True)
        _ensure_project_size(self.path, len(data))
        return data


EDIT_OPERATION_CONTRACTS: Mapping[str, EditOperationContract] = MappingProxyType(
    _EDIT_OPERATION_CONTRACTS
)
