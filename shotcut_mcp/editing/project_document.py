"""Structure-preserving Shotcut MLT document model and edit operations."""

from __future__ import annotations

import copy
import hashlib
import math
import os
import re
import uuid
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from types import MappingProxyType
from typing import TypeVar

from .. import MLT_VERSION, SHOTCUT_VERSION
from ..errors import ToolError
from ..infrastructure.mlt_xml import clock_to_frames as _clock_to_frames
from ..infrastructure.mlt_xml import property_value as _property
from ..infrastructure.mlt_xml import remove_property as _remove_property
from ..infrastructure.mlt_xml import set_property as _set_property
from ..media.analysis import probe_media_raw
from ..protocol import is_array, is_object
from . import (
    clip_animation,
    clip_speed,
    filters,
    markers,
    producers,
    subtitles,
    track_layout,
    transitions,
)
from .clip_trim import plan_trim
from .edit_values import boolean as _boolean
from .edit_values import integer as _int
from .edit_values import number as _number
from .playlist import SEQUENCE_TAGS as SEQUENCE_TAGS
from .playlist import locate_cut, plain_blank, write_sequence
from .track_layout import BACKGROUND_ID as BACKGROUND_ID
from .track_layout import MAIN_BIN_IDS as MAIN_BIN_IDS
from .track_layout import TrackRef as TrackRef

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


MAX_OPERATIONS = 500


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
        self._track_durations: dict[ET.Element, int] = {}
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
        root.extend(producers.background("black", BACKGROUND_ID, 1))
        root.append(track_layout.empty_playlist("playlist_v1", "video", "V1"))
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
        self._track_durations.clear()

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
        return track_layout.read(
            self.track_container(), self.id_map(), include_special=include_special
        )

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
        tracks = self.tracks()
        matches = [track for track in tracks if selector in {track.id, track.name}]
        if len(matches) != 1:
            raise ToolError(
                f"Track {selector!r} was not found uniquely. Options: "
                + ", ".join(f"{track.name} ({track.id})" for track in tracks)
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
        self,
        playlist: ET.Element,
        sequence: list[ET.Element],
        *,
        duration_change: int | None = None,
    ) -> None:
        write_sequence(playlist, sequence)
        self._id_cache = None
        if duration_change is None:
            self._track_durations.clear()
        elif self._track_durations:
            if self._technical_blank(sequence):
                self._track_durations[playlist] = 0
            else:
                self._track_durations[playlist] += duration_change

    def remove_unreferenced_services(self, service_ids: set[str]) -> None:
        candidates = service_ids - {""}
        if not candidates:
            return
        for node in self.root.iter():
            candidates.discard(node.get("producer", ""))
            if not candidates:
                return
        removed = {
            node
            for node in self.root
            if node.tag in {"producer", "chain", "tractor"}
            and node.get("id") in candidates
        }
        if removed:
            self.root[:] = [node for node in self.root if node not in removed]
            self._id_cache = None

    def consolidate_blanks(self, sequence: list[ET.Element]) -> list[ET.Element]:
        if not sequence:
            return [ET.Element("blank", {"length": "1"})]
        result: list[ET.Element] = []
        for item in sequence:
            if result and item.tag == result[-1].tag == "blank":
                previous = result[-1]
                discard_item = plain_blank(item)
                if discard_item or plain_blank(previous):
                    duration = self.item_duration(previous) + self.item_duration(item)
                    result[-1] = previous if discard_item else item
                    result[-1].set("length", str(duration))
                    continue
            result.append(item)
        return result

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

    def split_sequence_at(
        self,
        sequence: list[ET.Element],
        frame: int,
        total: int | None = None,
        *,
        start_index: int = 0,
        start_frame: int = 0,
    ) -> int:
        if frame < 0:
            raise ToolError("The position must be zero or positive.")
        if total is None:
            total = sum(self.item_duration(item) for item in sequence)
        index, offset = locate_cut(
            sequence,
            frame,
            total,
            self.item_duration,
            start_index=start_index,
            start_frame=start_frame,
        )
        if not offset:
            return index
        if index == len(sequence):
            sequence.append(ET.Element("blank", {"length": str(offset)}))
            return index + 1
        left = sequence[index]
        if self.is_transition(left):
            raise ToolError("Cannot split inside a transition.")
        duration = self.item_duration(left)
        right = self.clone_service(left)
        if left.tag == "blank":
            left.set("length", str(offset))
            right.set("length", str(duration - offset))
        else:
            source_in = self._time(left.get("in")) or 0
            left.set("in", str(source_in))
            left.set("out", str(source_in + offset - 1))
            right.set("in", str(source_in + offset))
            right.set("out", str(source_in + duration - 1))
        sequence.insert(index + 1, right)
        return index + 1

    def _splice_frames(
        self,
        playlist: ET.Element,
        sequence: list[ET.Element],
        total: int,
        position: int,
        remove: int,
        replacement: ET.Element | None,
    ) -> set[str]:
        start = self.split_sequence_at(sequence, position, total)
        end = start
        if remove:
            end = self.split_sequence_at(
                sequence,
                position + remove,
                max(total, position),
                start_index=start,
                start_frame=position,
            )
        self._check_splice(sequence, start, end)
        removed = {
            node.get("producer", "")
            for node in sequence[start:end]
            if node.tag == "entry"
        }
        sequence[start:end] = [replacement] if replacement is not None else []
        added = self.item_duration(replacement) if replacement is not None else 0
        length = max(total - remove, position) + added
        self.replace_sequence(
            playlist,
            self.consolidate_blanks(sequence),
            duration_change=length - total,
        )
        return removed

    def place_item(
        self, playlist: ET.Element, item: ET.Element, position: int | None, mode: object
    ) -> None:
        if mode not in {"insert", "overwrite"}:
            raise ToolError("mode must be insert or overwrite.")
        if position is None and item.tag == "entry":
            self._append_entry(playlist, item)
            return
        sequence = self.timeline_items(playlist)
        total = self._track_length(playlist, sequence)
        frame = total if position is None else position
        remove = self.item_duration(item) if mode == "overwrite" else 0
        removed = self._splice_frames(playlist, sequence, total, frame, remove, item)
        self.remove_unreferenced_services(removed)
        self._finish_timeline_edit()

    def _technical_blank(self, sequence: list[ET.Element]) -> bool:
        return (
            len(sequence) == 1
            and plain_blank(sequence[0])
            and self.item_duration(sequence[0]) == 1
        )

    def timeline_items(self, playlist: ET.Element) -> list[ET.Element]:
        # Shotcut represents a new/emptied track with one technical blank frame.
        sequence = self.sequence(playlist)
        return [] if self._technical_blank(sequence) else sequence

    def _append_entry(self, playlist: ET.Element, entry: ET.Element) -> None:
        if not self._track_durations.get(playlist):
            sequence = self.sequence(playlist)
            if self._technical_blank(sequence):
                playlist.remove(sequence[0])
        index = len(playlist)
        while index and playlist[index - 1].tag == "filter":
            index -= 1
        self._register_ids(entry, self.id_map())
        playlist.insert(index, entry)
        if entry.get("out") is None:
            self._track_durations.clear()
        self._update_track_duration(playlist, self.item_duration(entry))

    def _measure_tracks(self) -> dict[ET.Element, int]:
        return {
            track.playlist: sum(
                self.item_duration(item) for item in self.timeline_items(track.playlist)
            )
            for track in self.tracks()
        }

    def _track_length(self, playlist: ET.Element, items: list[ET.Element]) -> int:
        if playlist in self._track_durations:
            return self._track_durations[playlist]
        return sum(self.item_duration(item) for item in items)

    def _update_track_duration(self, playlist: ET.Element, delta: int) -> None:
        if self._track_durations:
            self._track_durations[playlist] += delta
        self._finish_timeline_edit()

    def _finish_timeline_edit(self) -> None:
        durations = self._track_durations
        if not durations:
            durations = self._measure_tracks()
            # A missing out inherits a producer end that may change with the timeline.
            if all(
                entry.get("out") is not None
                for track in durations
                for entry in track.iterfind("entry")
            ):
                self._track_durations = durations
        self._set_main_duration(max(durations.values(), default=0))

    def timeline_duration(self) -> int:
        return max(self._measure_tracks().values(), default=0)

    def update_main_duration(self) -> None:
        self._track_durations.clear()
        self._set_main_duration(self.timeline_duration())

    def _set_main_duration(self, duration: int) -> None:
        duration = max(1, duration)
        frame_out = str(duration - 1)
        main = self.main_tractor()
        main.set("in", "0")
        main.set("out", frame_out)
        background = self.id_map().get(BACKGROUND_ID)
        black = self.id_map().get("black")
        if background is not None and black is not None:
            black.set("out", frame_out)
            _set_property(black, "length", duration)
            entries = self.sequence(background)
            if entries:
                entries[0].set("in", "0")
                entries[0].set("out", frame_out)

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
        for track in existing_tracks:
            if track.get("producer") != BACKGROUND_ID:
                continue
            if track is not existing_tracks[0]:
                track_layout.move_before(container, track, existing_tracks[0])
                self.remap_track_transitions(
                    track_layout.index_changes(existing_tracks, container)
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
        black, background = producers.background(black_id, background_id, duration)
        self.insert_root_before_main(black)
        self.insert_root_before_main(background)
        insertion_index = next(
            (index for index, child in enumerate(container) if child.tag == "track"),
            len(container),
        )
        container.insert(
            insertion_index, ET.Element("track", {"producer": background_id})
        )
        self._finish_track_change(existing_tracks)

    def ensure_default_track_transitions(self) -> None:
        main = self.main_tractor()
        for transition in transitions.defaults(main, self.tracks(), self.new_id):
            self._register_ids(transition, self.id_map())
            main.append(transition)

    def remap_track_transitions(self, mapping: Mapping[int, int | None]) -> None:
        transitions.remap(self.main_tractor(), self.tracks(), mapping)
        self.invalidate()

    def _finish_track_change(self, previous: list[ET.Element]) -> None:
        self.remap_track_transitions(
            track_layout.index_changes(previous, self.track_container())
        )
        self.ensure_default_track_transitions()

    @edit_operation()
    def add_track(self, operation: dict[str, object]) -> dict[str, object]:
        current = self.tracks()
        container = self.track_container()
        previous = container.findall("track")
        track = track_layout.insert(container, current, operation, self.new_id)
        self.insert_root_before_main(track.playlist)
        self._finish_track_change(previous)
        return {"track_id": track.id, "name": track.name, "kind": track.kind}

    @edit_operation()
    def remove_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        removed_service_ids = {
            item.get("producer", "")
            for item in self.sequence(track.playlist)
            if item.tag == "entry"
        }
        container = self.track_container()
        previous = container.findall("track")
        container.remove(track.element)
        if not any(
            item.get("producer") == track.id for item in container.findall("track")
        ):
            self.root.remove(track.playlist)
        self._finish_track_change(previous)
        self.remove_unreferenced_services(removed_service_ids)
        self.update_main_duration()
        return {"removed_track": track.name, "track_id": track.id}

    @edit_operation()
    def update_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        track_layout.update(track, operation, self.tracks())
        if "composite" in operation:
            composite = operation["composite"]
            if not isinstance(composite, bool) or track.kind != "video":
                raise ToolError(
                    "composite must be a boolean and applies only to video tracks."
                )
            main = self.main_tractor()
            transition = transitions.composite(main, track.xml_index)
            if transition is None:
                self.ensure_default_track_transitions()
                transition = transitions.composite(main, track.xml_index)
                assert transition is not None
            _set_property(transition, "disable", 0 if composite else 1)
        return {"track_id": track.id, "name": track.name, "updated": True}

    @edit_operation()
    def move_track(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        before = self.find_track(operation.get("before"))
        if track.id == before.id:
            return {"moved": False, "track_id": track.id}
        container = self.track_container()
        previous = container.findall("track")
        track_layout.move_before(container, track.element, before.element)
        self._finish_track_change(previous)
        return {"moved": True, "track_id": track.id, "before": before.id}

    def create_media_producer(
        self, operation: dict[str, object]
    ) -> tuple[ET.Element, ET.Element]:
        path = producers.media_path(operation)
        producer, entry = producers.create_clip(
            operation, path, probe_media_raw(path), self.fps, self.new_id
        )
        self.insert_root_before_main(producer)
        return producer, entry

    @edit_operation(alias_target="created_item")
    def add_clip(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        _, entry = self.create_media_producer(operation)
        return self._place_clip(track, entry, operation)

    def _place_clip(
        self, track: TrackRef, entry: ET.Element, operation: dict[str, object]
    ) -> dict[str, object]:
        position = operation.get("position_frame")
        if position is not None:
            position = _int(position, "position_frame", 0)
        self.place_item(
            track.playlist, entry, position, operation.get("mode", "insert")
        )
        return {
            "producer_id": entry.get("producer"),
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
        producers.check_replaceable(self.id_map().get(item.get("producer", "")))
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
        media_path = producers.media_path(operation)
        producer, old_path = producers.replace_media(
            operation,
            media_path,
            probe_media_raw(media_path),
            self.fps,
            frame_out,
            lambda: self.isolate_entry_service(item),
        )
        self._track_durations.clear()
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
        producer, entry = producers.generator(operation, self.new_id, self.profile)
        self.insert_root_before_main(producer)
        return self._place_clip(track, entry, operation)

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
        if ripple and len(sequence) > 1 and track.playlist.find("blank") is None:
            track.playlist.remove(item)
            for node in item.iter():
                if node_id := node.get("id"):
                    self.id_map().pop(node_id)
            if self._track_durations:
                self._track_durations[track.playlist] -= duration
        else:
            sequence[index : index + 1] = (
                [] if ripple else [ET.Element("blank", {"length": str(duration)})]
            )
            self.replace_sequence(
                track.playlist,
                self.consolidate_blanks(sequence),
                duration_change=-duration if ripple else 0,
            )
        self.remove_unreferenced_services({removed_service_id})
        self._finish_timeline_edit()
        return {"removed": True, "duration_frames": duration, "ripple": ripple}

    @edit_operation(selector_field="item_index")
    def trim_item(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        if _property(track.playlist, "shotcut:lock") == "1":
            raise ToolError("Unlock the target track before trimming its clips.")
        sequence, index, item, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        trim = plan_trim(operation, frame_in, frame_out)
        self._check_source_range(item, trim.in_frame, trim.out_frame)
        if trim.start_duration_change:
            self._check_splice(sequence, index, index)
        if trim.end_duration_change:
            self._check_splice(sequence, index + 1, index + 1)
        start = (
            sum(self.item_duration(node) for node in sequence[:index])
            if trim.ripple_markers or trim.ripple_scope == "all_unlocked"
            else 0
        )
        if not trim.ripple:
            if trim.end_duration_change:
                self._compensate_trim_blank(
                    sequence, index, "after", -trim.end_duration_change
                )
            if trim.start_duration_change:
                self._compensate_trim_blank(
                    sequence, index, "before", -trim.start_duration_change
                )

        item.set("in", str(trim.in_frame))
        item.set("out", str(trim.out_frame))
        if not trim.ripple or (
            track.playlist.find("blank") is not None
            and any(a.tag == b.tag == "blank" for a, b in pairwise(sequence))
        ):
            self.replace_sequence(track.playlist, self.consolidate_blanks(sequence))

        ripple_track_count = 0
        if trim.ripple_scope == "all_unlocked":
            position = start if trim.start_duration_change else start + trim.end_offset
            ripple_track_count = self._ripple_unlocked_tracks(
                track, position, trim.duration_change
            )
        if trim.ripple and trim.ripple_scope == "track":
            self._update_track_duration(track.playlist, trim.duration_change)
        else:
            self.update_main_duration()
        if trim.ripple_markers:
            container = self.markers_container()
            markers.shift(
                container, start + trim.end_offset, trim.end_duration_change, self._time
            )
            markers.shift(container, start, trim.start_duration_change, self._time)
        return {
            "trimmed": True,
            "in_frame": trim.in_frame,
            "out_frame": trim.out_frame,
            "duration_change_frames": trim.duration_change,
            "ripple": trim.ripple,
            "ripple_scope": trim.ripple_scope,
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
            total = self._track_length(track.playlist, sequence)
            if position >= total:
                continue
            if delta > 0:
                remove, gap = 0, delta
            else:
                remove = min(-delta, total - position)
                gap = 0 if ripple else remove
            replacement = ET.Element("blank", {"length": str(gap)}) if gap else None
            removed_service_ids.update(
                self._splice_frames(
                    track.playlist, sequence, total, position, remove, replacement
                )
            )
            longest = max(longest, remove)
            count += 1
        self.remove_unreferenced_services(removed_service_ids)
        return count, longest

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
        self._register_ids(right, self.id_map())
        track.playlist.insert(list(track.playlist).index(left) + 1, right)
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

    def _selected_tracks(self, selectors: object) -> list[TrackRef]:
        if selectors is None or selectors == "all":
            return self.tracks()
        if not is_array(selectors):
            raise ToolError("tracks must be all or an array of track selectors.")
        tracks = (self.find_track(item) for item in selectors)
        return list({track.id: track for track in tracks}.values())

    @edit_operation()
    def insert_gap(self, operation: dict[str, object]) -> dict[str, object]:
        duration = _int(operation.get("duration_frames"), "duration_frames", 1)
        position = _int(operation.get("position_frame"), "position_frame", 0)
        tracks = self._selected_tracks(operation.get("tracks"))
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
        ripple = _boolean(operation.get("ripple", True), "ripple")
        if not ripple and (
            operation.get("ripple_markers") or operation.get("ripple_subtitles")
        ):
            raise ToolError("Shifting markers and subtitles requires ripple=true.")
        tracks = self._selected_tracks(operation.get("tracks"))
        count, removed = self._change_track_ranges(
            tracks, start, -duration, ripple=ripple
        )
        if ripple and removed:
            self.retime_annotations(operation, start, removed)
        self._finish_timeline_edit()
        return {
            "removed_range_frames": removed,
            "track_count": count,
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
        left_out = (self._time(left.get("in")) or 0) + left_duration - 1
        right_in = self._time(right.get("in")) or 0
        tractor = transitions.overlap(
            operation, left, right, duration, left_out, right_in, self.new_id
        )
        self.insert_root_before_main(tractor)
        tractor_id = tractor.attrib["id"]
        transition_entry = ET.Element(
            "entry", {"producer": tractor_id, "in": "0", "out": str(duration - 1)}
        )
        sequence.insert(left_index + 1, transition_entry)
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
        transitions.restore_cut(
            tractor,
            sequence[index - 1],
            sequence[index + 1],
            self.item_duration(entry),
            self.fps,
        )
        del sequence[index]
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
        element = filters.create(operation, self.new_id)
        self._register_ids(element, self.id_map())
        host.append(element)
        return {
            "filter_id": element.attrib["id"],
            "service": operation["service"],
            "target": operation.get("target", "project"),
        }

    @edit_operation()
    def update_filter(self, operation: dict[str, object]) -> dict[str, object]:
        filter_id = operation.get("filter_id")
        element = filters.find(self.id_map(), filter_id)
        filters.update(element, operation)
        return {"filter_id": filter_id, "updated": True}

    @edit_operation()
    def move_filter(self, operation: dict[str, object]) -> dict[str, object]:
        return filters.move(
            self.root,
            self.id_map(),
            operation.get("filter_id"),
            operation.get("before_filter_id"),
        )

    @edit_operation()
    def remove_filter(self, operation: dict[str, object]) -> dict[str, object]:
        filter_id = operation.get("filter_id")
        element = filters.find(self.id_map(), filter_id)
        filters.parent_of(self.root, element).remove(element)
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
        return markers.add(container, operation, self.fps)

    @edit_operation()
    def update_marker(self, operation: dict[str, object]) -> dict[str, object]:
        marker_id = str(operation.get("marker_id", ""))
        mutable = {"start_frame", "end_frame", "text", "color"}
        if not any(name in operation for name in mutable):
            raise ToolError("update_marker requires at least one field to change.")
        _, marker = markers.find(self.markers_container(), marker_id)
        return markers.update(marker, operation, self.fps, self._time)

    @edit_operation()
    def remove_marker(self, operation: dict[str, object]) -> dict[str, object]:
        marker_id = str(operation.get("marker_id", ""))
        container, marker = markers.find(self.markers_container(), marker_id)
        container.remove(marker)
        return {"marker_id": marker_id, "removed": True}

    def retime_annotations(
        self, operation: dict[str, object], start: int, duration: int
    ) -> None:
        if _boolean(operation.get("ripple_markers", False), "ripple_markers"):
            markers.shift(self.markers_container(), start, -duration, self._time)
        if _boolean(operation.get("ripple_subtitles", False), "ripple_subtitles"):
            first = round(start * 1000 / self.fps)
            stop = round((start + duration) * 1000 / self.fps)
            for feed in self.main_tractor().findall("filter"):
                if _property(feed, "mlt_service") == "subtitle_feed":
                    original = _property(feed, "text") or ""
                    changed = subtitles.remove_interval(original, first, stop)
                    if changed != original:
                        _set_property(feed, "text", changed)

    @edit_operation()
    def set_subtitle_track(self, operation: dict[str, object]) -> dict[str, object]:
        name = operation.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ToolError("name must be a non-empty string.")
        main = self.main_tractor()
        feeds = [
            f
            for f in main.findall("filter")
            if _property(f, "mlt_service") == "subtitle_feed"
            and _property(f, "feed") == name
        ]
        if len(feeds) > 1:
            raise ToolError("The subtitle track name is ambiguous.")
        feed = feeds[0] if feeds else None
        lang = operation.get(
            "language", (_property(feed, "lang") if feed is not None else None) or "por"
        )
        if not isinstance(lang, str) or not lang.strip():
            raise ToolError("language must be a non-empty string.")
        cues = subtitles.edit_cues(
            operation, _property(feed, "text") if feed is not None else None
        )
        if feed is None:
            feed = ET.Element("filter", {"id": self.new_id("filter_subtitle")})
            _set_property(feed, "mlt_service", "subtitle_feed")
            _set_property(feed, "shotcut:hidden", 1)
            main.append(feed)
        _set_property(feed, "feed", name)
        if not feeds or "language" in operation:
            _set_property(feed, "lang", lang)
        _set_property(feed, "text", subtitles.serialize(cues))
        if "burn_in" in operation:
            _boolean(operation["burn_in"], "burn_in")
        if operation.get("burn_in") or (
            "style" in operation and "burn_in" not in operation
        ):
            burn = next(
                (
                    child
                    for child in main.findall("filter")
                    if _property(child, "mlt_service") == "subtitle"
                    and _property(child, "feed") == name
                ),
                None,
            )
            if burn is None and not operation.get("burn_in"):
                raise ToolError("Set burn_in=true to style a new subtitle overlay.")
            fresh = burn is None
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
            if {"mlt_service", "feed", "shotcut:filter"} & style.keys():
                raise ToolError(
                    "Subtitle style cannot change the service or feed identity."
                )
            for key, value in ({**defaults, **style} if fresh else style).items():
                _set_property(burn, key, value)
        elif operation.get("burn_in") is False:
            for child in list(main.findall("filter")):
                if (
                    _property(child, "mlt_service") == "subtitle"
                    and _property(child, "feed") == name
                ):
                    main.remove(child)
        return {"subtitle_track": name, "language": lang, "item_count": len(cues)}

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

    def _apply_animation(
        self, operation: dict[str, object], *, opacity_only: bool
    ) -> tuple[clip_animation.Animation, dict[str, str | None]]:
        track = self.find_track(operation.get("track"))
        _, _, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        animation = clip_animation.compile_animation(
            operation.get("opacity_keyframes" if opacity_only else "keyframes"),
            frame_out - frame_in + 1,
            operation.get("interpolation", "linear"),
            opacity_only=opacity_only,
        )
        service = self.isolate_entry_service(entry)
        if service.tag not in {"producer", "chain"}:
            label = "opacity" if opacity_only else "animation"
            raise ToolError(f"Clip {label} requires a producer or chain clip.")

        def create_filter() -> ET.Element:
            element = ET.SubElement(service, "filter", {"id": self.new_id("filter")})
            self._register_ids(element, self.id_map())
            return element

        filter_ids = {
            spec.channel: filters.write_animation(
                service, spec, frame_in, frame_out, create_filter
            )
            for spec in animation.filters
        }
        return animation, filter_ids

    @edit_operation(selector_field="item_index")
    def animate_clip(self, operation: dict[str, object]) -> dict[str, object]:
        """Compile creative clip animation into owned Shotcut/MLT filters."""

        animation, filter_ids = self._apply_animation(operation, opacity_only=False)
        return {
            "animated": True,
            "channels": list(filter_ids),
            "filter_ids": filter_ids,
            "keyframe_count": animation.keyframe_count,
            "interpolation": animation.interpolation,
        }

    @edit_operation(selector_field="item_index")
    def set_clip_opacity(self, operation: dict[str, object]) -> dict[str, object]:
        animation, filter_ids = self._apply_animation(operation, opacity_only=True)
        return {
            "opacity_updated": True,
            "filter_id": filter_ids["opacity"],
            "keyframe_count": animation.keyframe_count,
            "interpolation": animation.interpolation,
        }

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
            original_in, original_out, original_length = (
                clip_speed.timewarp_source_range(service, frame_in, frame_out)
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
        warped_in, warped_out = clip_speed.timewarp_range(
            original_in, original_out, original_length, speed
        )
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
            "duration_frames": warped_out - warped_in + 1,
            "in_frame": warped_in,
            "out_frame": warped_out,
        }

    @edit_operation(selector_field="item_index")
    def set_clip_speed_map(self, operation: dict[str, object]) -> dict[str, object]:
        track = self.find_track(operation.get("track"))
        sequence, index, entry, frame_in, frame_out = self._regular_clip(
            track, operation.get("item_index")
        )
        self._check_splice(sequence, index, index + 1)
        keyframes = clip_speed.parse_keyframes(operation.get("keyframes"))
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
            frame_in, frame_out = clip_speed.speed_map_source_range(
                service, link, frame_in, frame_out, self.fps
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
        mapped_in, mapped_out, direction = clip_speed.speed_map_range(
            frame_in, frame_out, keyframes
        )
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
            "duration_frames": mapped_out - mapped_in + 1,
            "keyframe_count": len(keyframes),
            "image_mode": image_mode,
            "pitch_compensation": pitch,
            "playback_direction": direction,
        }

    @edit_operation()
    def relink_media(self, operation: dict[str, object]) -> dict[str, object]:
        return producers.relink(self.root, operation)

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
        self._track_durations.clear()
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
