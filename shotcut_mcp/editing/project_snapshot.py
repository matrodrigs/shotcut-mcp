"""Read-only projection of an MLT project document for MCP clients."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TypedDict, TypeVar

from ..errors import ConflictError, ToolError
from ..infrastructure.mlt_xml import (
    clock_to_frames,
    properties,
    property_value,
    resource_references,
)
from ..infrastructure.path_policy import is_network_resource, resolve_project_resource

if TYPE_CHECKING:
    from xml.etree.ElementTree import Element

    from .project_document import ProjectDocument


_SERVICE_KIND_BY_TAG = {
    "producer": "producer",
    "chain": "producer",
    "filter": "filter",
    "transition": "transition",
    "consumer": "consumer",
    "link": "link",
}


FilterSummary = TypedDict(
    "FilterSummary",
    {
        "filter_index": int,
        "filter_id": str | None,
        "service": str | None,
        "shotcut_filter": str | None,
        "enabled": bool,
        "properties": dict[str, str],
    },
)


ExpectedMedia = TypedDict(
    "ExpectedMedia",
    {
        "duration_seconds": float | None,
        "width": str | None,
        "height": str | None,
    },
)


ResourceSummary = TypedDict(
    "ResourceSummary",
    {
        "reference_id": str,
        "owner_id": str | None,
        "owner_tag": str,
        "property": str,
        "resource": str,
        "decoded_resource": str,
        "resolved_path": str | None,
        "exists": bool | None,
        "shotcut_hash": str | None,
        "expected_media": ExpectedMedia,
    },
)


_ItemTiming = TypedDict(
    "_ItemTiming",
    {
        "item_index": int,
        "item_ref": str | None,
        "type": Literal["gap", "transition", "clip"],
        "start_frame": int,
        "duration_frames": int,
        "end_frame": int,
    },
)


# Entry fields are absent for gaps; timing fields are always present.
_ItemSummaryFields = TypedDict(
    "_ItemSummaryFields",
    {
        "producer_id": str | None,
        "in_frame": int,
        "out_frame": int | None,
        "resource": str | None,
        "caption": str | None,
        "filters": list[FilterSummary],
    },
    total=False,
)


class ItemSummary(_ItemTiming, _ItemSummaryFields):
    pass


TrackSummary = TypedDict(
    "TrackSummary",
    {
        "track_id": str,
        "name": str,
        "kind": str,
        "xml_index": int,
        "duration_frames": int,
        "properties": dict[str, str],
        "filters": list[FilterSummary],
        "items": list[ItemSummary],
    },
)


MarkerSummary = TypedDict(
    "MarkerSummary",
    {
        "marker_id": str | None,
        "text": str | None,
        "start_frame": int | None,
        "end_frame": int | None,
        "color": str | None,
    },
)


SubtitleSummary = TypedDict(
    "SubtitleSummary",
    {
        "name": str | None,
        "language": str | None,
        "srt": str | None,
    },
)


LinkSummary = TypedDict(
    "LinkSummary",
    {
        "link_id": str | None,
        "service": str | None,
        "properties": dict[str, str],
    },
)


ColorWorkflowSummary = TypedDict(
    "ColorWorkflowSummary",
    {
        "processing_mode": str,
        "color_transfer": str | None,
        "colorspace": str | None,
        "dynamic_range": Literal["hlg", "pq", "sdr"],
    },
)


# Static contract for the existing MCP projection, without runtime coercion.
ProjectSnapshot = TypedDict(
    "ProjectSnapshot",
    {
        "path": str,
        "revision": str,
        "shotcut_editable": bool,
        "profile": dict[str, str | float],
        "color_workflow": ColorWorkflowSummary,
        "notes": str | None,
        "duration_frames": int,
        "tracks": list[TrackSummary],
        "filters": list[FilterSummary],
        "links": list[LinkSummary],
        "markers": list[MarkerSummary],
        "subtitles": list[SubtitleSummary],
        "resources": list[ResourceSummary],
        "network_resources": list[str],
        "missing_resources": list[str],
        "counts": dict[str, int],
    },
)


@dataclass(frozen=True)
class ProjectRenderInput:
    """Exact project bytes and timing facts captured by one read."""

    source: bytes
    revision: str
    fps: float
    duration_frames: int
    markers: list[MarkerSummary]
    profile: dict[str, str] = field(default_factory=dict)
    cuts: tuple[int, ...] = ()

    def require_frame(self, frame: int) -> None:
        if (
            isinstance(frame, bool)
            or not isinstance(frame, int)
            or not 0 <= frame < self.duration_frames
        ):
            raise ToolError(
                f"Frame {frame} is outside the timeline ({self.duration_frames} frames).",
                code="preview_frame_out_of_range",
                recommended_action="inspect_project_and_choose_an_existing_frame",
                recommended_tool="inspect_project",
                details={"frame": frame, "duration_frames": self.duration_frames},
            )

    def sample_frames(
        self,
        sampling: str,
        count: int,
        in_frame: int | None,
        out_frame: int | None,
    ) -> list[int]:
        if (
            isinstance(count, bool)
            or not isinstance(count, int)
            or not 1 <= count <= 64
        ):
            raise ToolError("sample_count must be between 1 and 64.")
        first = 0 if in_frame is None else in_frame
        last = self.duration_frames - 1 if out_frame is None else out_frame
        if self.duration_frames <= 0:
            raise ToolError(
                "The project has no timeline frames to sample.",
                code="no_visual_frame",
                recommended_action="inspect_project_and_add_timeline_content",
                recommended_tool="inspect_project",
                details={"reason": "empty_timeline"},
            )
        self.require_frame(first)
        self.require_frame(last)
        if first > last:
            raise ToolError("out_frame must be at least in_frame.")
        if sampling == "even":
            return [
                first + offset for offset in _sample_offsets(last - first + 1, count)
            ]
        if sampling == "cuts":
            events = self.cuts
        elif sampling == "markers":
            events = tuple(
                sorted(
                    {
                        start
                        for item in self.markers
                        if (start := item["start_frame"]) is not None
                    }
                )
            )
        else:
            raise ToolError("sampling must be even, cuts, or markers.")
        selected = [event for event in events if first <= event <= last]
        if not selected:
            raise ToolError(
                f"No {sampling} in the selected timeline range. Try even sampling.",
                code="no_visual_frame",
                recommended_action="use_even_sampling_or_choose_another_range",
                recommended_tool="render_contact_sheet",
                details={"in_frame": first, "out_frame": last, "sampling": sampling},
            )
        anchors = {
            selected[index]
            for index in _sample_offsets(
                len(selected), min(len(selected), (count + 1) // 2)
            )
        }
        before = sorted({frame - 1 for frame in anchors if frame > first} - anchors)
        return sorted(anchors.union(before[: count - len(anchors)]))


def _sample_offsets(length: int, count: int) -> list[int]:
    if count == 1:
        return [0]
    return [round(index * (length - 1) / (count - 1)) for index in range(count)]


def _resource_path(document: ProjectDocument, resource: str) -> Path | None:
    try:
        return resolve_project_resource(
            document.path, document.root.get("root"), resource
        )
    except ToolError as exc:
        if exc.code in {"path_policy_denied", "network_resource_policy_denied"}:
            return None
        raise


def _filter_summaries(host: Element) -> list[FilterSummary]:
    return [
        {
            "filter_index": index,
            "filter_id": child.get("id"),
            "service": property_value(child, "mlt_service"),
            "shotcut_filter": property_value(child, "shotcut:filter"),
            "enabled": property_value(child, "disable") != "1",
            "properties": properties(child),
        }
        for index, child in enumerate(host.findall("filter"))
    ]


def _expected_media(owner: Element, fps: float) -> ExpectedMedia:
    length = clock_to_frames(property_value(owner, "length"), fps)
    if length is None:
        frame_out = clock_to_frames(owner.get("out"), fps)
        length = frame_out + 1 if frame_out is not None else None
    return {
        "duration_seconds": length / fps if length is not None else None,
        "width": property_value(owner, "meta.media.width")
        or property_value(owner, "meta.media.0.codec.width"),
        "height": property_value(owner, "meta.media.height")
        or property_value(owner, "meta.media.0.codec.height"),
    }


@dataclass
class _ItemPage:
    track_id: str | None
    first: int | None
    last: int | None
    offset: int
    limit: int
    total: int = 0

    def includes(self, track: str, start: int, end: int) -> bool:
        if self.track_id is not None and self.track_id != track:
            return False
        if (self.first is not None and end < self.first) or (
            self.last is not None and start > self.last
        ):
            return False
        index = self.total
        self.total += 1
        return self.offset <= index < self.offset + self.limit


def project_markers(document: ProjectDocument) -> list[MarkerSummary]:
    marker_container = document.markers_container()
    markers: list[MarkerSummary] = []
    if marker_container is not None:
        for marker in marker_container.findall("properties"):
            props = properties(marker)
            markers.append(
                {
                    "marker_id": marker.get("name"),
                    "text": props.get("text"),
                    "start_frame": clock_to_frames(props.get("start"), document.fps),
                    "end_frame": clock_to_frames(props.get("end"), document.fps),
                    "color": props.get("color"),
                }
            )
    return markers


def project_resources(document: ProjectDocument) -> list[ResourceSummary]:
    resources: list[ResourceSummary] = []
    seen: set[tuple[str | None, str, str]] = set()
    locations: dict[str, tuple[str | None, bool | None]] = {}
    for reference in resource_references(document.root):
        key = (reference.owner_id, reference.name, reference.stored_value)
        if key in seen:
            continue
        seen.add(key)
        value = reference.decoded_value
        if value not in locations:
            path = _resource_path(document, value)
            locations[value] = (str(path), path.exists()) if path else (None, None)
        resolved, exists = locations[value]
        resources.append(
            {
                "reference_id": (
                    f"{reference.owner_id or reference.owner_tag}:{reference.name}"
                ),
                "owner_id": reference.owner_id,
                "owner_tag": reference.owner_tag,
                "property": reference.name,
                "resource": reference.stored_value,
                "decoded_resource": reference.decoded_value,
                "resolved_path": resolved,
                "exists": exists,
                "shotcut_hash": property_value(reference.owner, "shotcut:hash"),
                "expected_media": _expected_media(reference.owner, document.fps),
            }
        )
    return resources


def build_project_snapshot(
    document: ProjectDocument, item_page: _ItemPage | None = None
) -> ProjectSnapshot:
    """Build the stable read-only representation exposed through MCP."""

    resources = project_resources(document)
    tracks: list[TrackSummary] = []
    for track in document.tracks():
        cursor = 0
        items: list[ItemSummary] = []
        for index, item in enumerate(document.timeline_items(track.playlist)):
            duration = document.item_duration(item)
            start = cursor
            cursor += duration
            if item_page and not item_page.includes(track.id, start, cursor - 1):
                continue
            summary: ItemSummary = {
                "item_index": index,
                "item_ref": (
                    document.item_reference(track, index, item)
                    if item.tag == "entry"
                    else None
                ),
                "type": "gap"
                if item.tag == "blank"
                else "transition"
                if document.is_transition(item)
                else "clip",
                "start_frame": start,
                "duration_frames": duration,
                "end_frame": cursor - 1,
            }
            if item.tag == "entry":
                producer_id = item.get("producer")
                producer = document.id_map().get(producer_id or "")
                summary.update(
                    {
                        "producer_id": producer_id,
                        "in_frame": clock_to_frames(item.get("in"), document.fps) or 0,
                        "out_frame": clock_to_frames(item.get("out"), document.fps),
                        "resource": property_value(producer, "resource")
                        if producer is not None
                        else None,
                        "caption": property_value(producer, "shotcut:caption")
                        if producer is not None
                        else None,
                        "filters": _filter_summaries(producer)
                        if producer is not None
                        else [],
                    }
                )
            items.append(summary)
        tracks.append(
            {
                "track_id": track.id,
                "name": track.name,
                "kind": track.kind,
                "xml_index": track.xml_index,
                "duration_frames": cursor,
                "properties": track.properties(),
                "filters": _filter_summaries(track.playlist),
                "items": items,
            }
        )
    main = document.main_tractor()
    subtitles: list[SubtitleSummary] = [
        {
            "name": property_value(child, "feed"),
            "language": property_value(child, "lang"),
            "srt": property_value(child, "text"),
        }
        for child in main.findall("filter")
        if property_value(child, "mlt_service") == "subtitle_feed"
    ]
    profile: dict[str, str | float] = dict(document.profile().attrib)
    profile["fps"] = document.fps
    processing_mode = property_value(main, "shotcut:processingMode") or "Native8Cpu"
    transfer = property_value(main, "shotcut:colorTransfer")
    dynamic_range: Literal["hlg", "pq", "sdr"] = (
        "hlg"
        if transfer == "arib-std-b67"
        else "pq"
        if transfer == "smpte2084"
        else "sdr"
    )
    return {
        "path": str(document.path),
        "revision": document.revision,
        "shotcut_editable": property_value(main, "shotcut") == "1",
        "profile": profile,
        "color_workflow": {
            "processing_mode": processing_mode,
            "color_transfer": transfer,
            "colorspace": document.profile().get("colorspace"),
            "dynamic_range": dynamic_range,
        },
        "notes": property_value(main, "shotcut:projectNote"),
        "duration_frames": max(
            (track["duration_frames"] for track in tracks), default=0
        ),
        "tracks": tracks,
        "filters": _filter_summaries(main),
        "links": [
            {
                "link_id": link.get("id"),
                "service": property_value(link, "mlt_service"),
                "properties": properties(link),
            }
            for link in document.root.findall(".//link")
        ],
        "markers": project_markers(document),
        "subtitles": subtitles,
        "resources": resources,
        "network_resources": [
            item["resource"]
            for item in resources
            if is_network_resource(item["decoded_resource"])
        ],
        "missing_resources": [
            resolved_path
            for item in resources
            if item["exists"] is False
            and (resolved_path := item["resolved_path"]) is not None
        ],
        "counts": {
            tag: len(document.root.findall(f".//{tag}"))
            for tag in (
                "producer",
                "chain",
                "playlist",
                "tractor",
                "filter",
                "transition",
                "link",
            )
        },
    }


PageItem = TypeVar("PageItem")


def project_snapshot_page(
    document: ProjectDocument,
    *,
    detail: str,
    track_id: str | None,
    in_frame: int | None,
    out_frame: int | None,
    offset: int,
    limit: int,
) -> dict[str, object]:
    selection = _ItemPage(track_id, in_frame, out_frame, offset, limit)
    snapshot = build_project_snapshot(document, selection)
    totals: dict[str, int] = {"items": selection.total}

    def page(name: str, values: list[PageItem]) -> list[PageItem]:
        totals[name] = len(values)
        return values[offset : offset + limit]

    selected_tracks = [
        track
        for track in snapshot["tracks"]
        if track_id is None or track["track_id"] == track_id
    ]
    visible_tracks = {track["track_id"] for track in page("tracks", selected_tracks)}
    result: ProjectSnapshot = {
        **snapshot,
        "tracks": [
            track
            for track in selected_tracks
            if track["items"] or track["track_id"] in visible_tracks
        ],
        "filters": page("filters", snapshot["filters"]),
        "links": page("links", snapshot["links"]),
        "markers": page("markers", snapshot["markers"]),
        "subtitles": page("subtitles", snapshot["subtitles"]),
        "resources": page("resources", snapshot["resources"]),
        "network_resources": page("network_resources", snapshot["network_resources"]),
        "missing_resources": page("missing_resources", snapshot["missing_resources"]),
    }
    if detail == "summary":
        result["notes"] = None
        result["filters"] = [{**item, "properties": {}} for item in result["filters"]]
        result["links"] = [{**item, "properties": {}} for item in result["links"]]
        result["subtitles"] = [{**item, "srt": None} for item in result["subtitles"]]
        for track in result["tracks"]:
            track["properties"] = {}
            track["filters"] = [{**item, "properties": {}} for item in track["filters"]]
            summaries: list[ItemSummary] = []
            for item in track["items"]:
                summary: ItemSummary = {**item}
                if item["type"] != "gap":
                    summary["caption"] = None
                    summary["filters"] = [
                        {**effect, "properties": {}}
                        for effect in item.get("filters", [])
                    ]
                summaries.append(summary)
            track["items"] = summaries
    next_offset = (
        offset + limit
        if any(total > offset + limit for total in totals.values())
        else None
    )
    return {
        **result,
        "pagination": {
            "detail": detail,
            "offset": offset,
            "limit": limit,
            "totals": totals,
            "next_offset": next_offset,
            "track_id": track_id,
            "in_frame": in_frame,
            "out_frame": out_frame,
        },
    }


@dataclass
class TrackTiming:
    name: str
    position: int
    duration: int = 0
    gap_frames: int = 0
    items: dict[Element, tuple[int, int, str | None, str | None]] = field(
        default_factory=dict
    )


def timeline_timing(document: ProjectDocument) -> dict[str, TrackTiming]:
    timing: dict[str, TrackTiming] = {}
    for track in document.tracks():
        state = TrackTiming(track.name, track.xml_index)
        for item in document.timeline_items(track.playlist):
            length = document.item_duration(item)
            if item.tag == "blank":
                state.gap_frames += length
            else:
                state.items[item] = (
                    state.duration,
                    length,
                    item.get("in"),
                    item.get("producer"),
                )
            state.duration += length
        timing[track.id] = state
    return timing


def summarize_changes(
    document: ProjectDocument, before: dict[str, TrackTiming]
) -> dict[str, object]:
    after = timeline_timing(document)
    rows: list[dict[str, object]] = []
    affected = 0
    for key in dict.fromkeys((*before, *after)):
        old = before.get(key, TrackTiming("", -1))
        new = after.get(key, TrackTiming("", -1))
        if old == new:
            continue
        affected += 1
        if len(rows) >= 50:
            continue
        common = old.items.keys() & new.items.keys()
        rows.append(
            {
                "track_id": key,
                "name": new.name or old.name,
                "before_frames": old.duration,
                "after_frames": new.duration,
                "added": len(new.items) - len(common),
                "removed": len(old.items) - len(common),
                "shifted": sum(old.items[i][0] != new.items[i][0] for i in common),
                "changed": sum(old.items[i][1:] != new.items[i][1:] for i in common),
                "gap_delta_frames": new.gap_frames - old.gap_frames,
            }
        )
    warnings: list[str] = []
    if affected:
        if document.markers_container() is not None:
            warnings.append("Check marker positions against the proposed cuts.")
        if any(
            property_value(f, "mlt_service") == "subtitle_feed"
            for f in document.main_tractor().findall("filter")
        ):
            warnings.append("Check subtitle timing against the proposed cuts.")
    return {
        "before_frames": max((t.duration for t in before.values()), default=0),
        "after_frames": max((t.duration for t in after.values()), default=0),
        "affected_track_count": affected,
        "tracks": rows,
        "warnings": warnings,
    }


def project_requirements(document: ProjectDocument) -> dict[str, list[str]]:
    """Project the installed MLT services required by this document."""

    required: dict[str, set[str]] = {
        kind: set() for kind in ("producer", "filter", "transition", "consumer", "link")
    }
    for element in document.root.iter():
        kind = _SERVICE_KIND_BY_TAG.get(element.tag)
        if kind is None:
            continue
        service = property_value(element, "mlt_service")
        if service:
            required[kind].add(service)
    return {kind: sorted(names) for kind, names in required.items()}


def load_project_render_input(
    path: Path, *, expected_revision: str | None = None, include_cuts: bool = False
) -> ProjectRenderInput:
    """Capture exact render bytes and timing without a second live-project read."""

    from .project_document import ProjectDocument

    document = ProjectDocument.load(path)
    if expected_revision is not None and expected_revision != document.revision:
        raise ConflictError(
            "The project changed before preparing the preview.",
            expected_revision=expected_revision,
            current_revision=document.revision,
        )
    cuts: set[int] = set()
    if include_cuts:
        for track in document.tracks():
            if track.kind == "audio":
                continue
            cursor = 0
            for item in document.timeline_items(track.playlist):
                if cursor:
                    cuts.add(cursor)
                cursor += document.item_duration(item)
    return ProjectRenderInput(
        source=document.source,
        revision=document.revision,
        fps=document.fps,
        duration_frames=document.timeline_duration(),
        markers=project_markers(document),
        profile=dict(document.profile().attrib),
        cuts=tuple(sorted(cuts)),
    )
