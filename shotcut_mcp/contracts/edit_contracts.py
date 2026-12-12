from __future__ import annotations

from copy import deepcopy
from typing import Literal, TypedDict

from ..project import EDIT_OPERATION_CONTRACTS, MAX_OPERATIONS
from ..protocol import JsonSchema, schema_errors

OperationSummary = TypedDict(
    "OperationSummary",
    {
        "required": list[str],
        "optional": list[str],
        "notes": str,
    },
    total=False,
)


_Example = TypedDict("_Example", {"example": dict[str, object]})


class _OperationDefinition(OperationSummary, _Example):
    pass


class OperationDetails(_OperationDefinition):
    schema: JsonSchema


_OPERATION_CATALOG_BASE: dict[str, _OperationDefinition] = {
    "add_track": {
        "example": {"op": "add_track", "kind": "video", "name": "Titles"},
        "required": ["kind"],
        "optional": ["name"],
        "notes": "kind: video|audio",
    },
    "remove_track": {
        "example": {"op": "remove_track", "track": "V2"},
        "required": ["track"],
    },
    "update_track": {
        "example": {"op": "update_track", "track": "A1", "muted": True},
        "required": ["track"],
        "optional": ["name", "locked", "hidden", "muted", "composite"],
    },
    "move_track": {
        "example": {"op": "move_track", "track": "V2", "before": "V1"},
        "required": ["track", "before"],
    },
    "add_clip": {
        "example": {
            "op": "add_clip",
            "track": "V1",
            "path": "C:/media/clip.mp4",
            "position_frame": 0,
            "mode": "insert",
        },
        "required": ["track", "path"],
        "optional": [
            "position_frame",
            "mode",
            "in_frame",
            "out_frame",
            "in_seconds",
            "out_seconds",
            "caption",
            "image_duration_seconds",
        ],
        "notes": "Omit position_frame to append. Use frames or seconds for each endpoint.",
    },
    "duplicate_item": {
        "example": {
            "op": "duplicate_item",
            "track": "V1",
            "item_index": 0,
            "position_frame": 120,
            "mode": "insert",
        },
        "optional": ["target_track", "position_frame", "mode"],
        "notes": "Clones the producer/filter chain; on the same track, omission places it after the source.",
    },
    "replace_item_media": {
        "example": {
            "op": "replace_item_media",
            "track": "V1",
            "item_index": 0,
            "path": "C:/media/replacement.mp4",
        },
        "required": ["path"],
        "optional": ["caption"],
        "notes": (
            "Preserves source range, placement, filters, and unknown producer "
            "properties; static images use the MLT still-image producer."
        ),
    },
    "add_generator": {
        "example": {
            "op": "add_generator",
            "track": "V1",
            "generator": "text",
            "duration_frames": 90,
            "text": "Opening title",
        },
        "required": ["track", "generator", "duration_frames"],
        "optional": [
            "position_frame",
            "mode",
            "color",
            "text",
            "frequency",
            "level",
            "properties",
        ],
        "notes": "Text needs text and accepts properties. Color and text accept color. Only tone accepts frequency and level.",
    },
    "remove_item": {
        "example": {
            "op": "remove_item",
            "track": "V1",
            "item_index": 0,
            "ripple": True,
        },
        "optional": ["ripple"],
    },
    "trim_item": {
        "example": {
            "op": "trim_item",
            "track": "V1",
            "item_index": 0,
            "edge": "end",
            "delta": -12,
            "ripple": True,
            "ripple_scope": "all_unlocked",
        },
        "optional": [
            "in_frame",
            "out_frame",
            "edge",
            "delta",
            "ripple",
            "ripple_scope",
            "ripple_markers",
        ],
        "notes": (
            "Use in_frame and/or out_frame, or edge with delta. Only a ripple edge "
            "trim can shift all unlocked tracks. Moving markers is opt-in."
        ),
    },
    "roll_edit": {
        "example": {"op": "roll_edit", "track": "V1", "left_item_index": 0, "delta": 6},
        "required": ["delta"],
        "notes": "Moves one contiguous clip boundary without changing total duration.",
    },
    "slip_item": {
        "example": {"op": "slip_item", "track": "V1", "item_index": 0, "delta": 12},
        "required": ["delta"],
        "notes": "Changes source in/out while preserving timeline position and duration.",
    },
    "slide_item": {
        "example": {"op": "slide_item", "track": "V1", "item_index": 1, "delta": -6},
        "required": ["delta"],
        "notes": "Moves a clip between two contiguous clips without changing source or total duration.",
    },
    "split_item": {
        "example": {
            "op": "split_item",
            "track": "V1",
            "item_index": 0,
            "offset_frame": 30,
        },
        "required": ["offset_frame"],
        "notes": "as binds the right-hand item; the original reference stays with the left.",
    },
    "move_item": {
        "example": {
            "op": "move_item",
            "track": "V1",
            "item_index": 0,
            "position_frame": 90,
            "target_track": "V2",
        },
        "required": ["position_frame"],
        "optional": ["target_track", "mode", "ripple_source"],
    },
    "insert_gap": {
        "example": {
            "op": "insert_gap",
            "position_frame": 90,
            "duration_frames": 30,
            "tracks": "all",
        },
        "required": ["position_frame", "duration_frames"],
        "optional": ["tracks"],
        "notes": "tracks: list of names/ids or 'all'",
    },
    "remove_range": {
        "example": {
            "op": "remove_range",
            "position_frame": 90,
            "duration_frames": 30,
            "tracks": ["V1", "A1"],
            "ripple": True,
        },
        "required": ["position_frame", "duration_frames"],
        "optional": ["tracks", "ripple", "ripple_markers", "ripple_subtitles"],
    },
    "add_transition": {
        "example": {
            "op": "add_transition",
            "track": "V1",
            "left_item_index": 0,
            "duration_frames": 12,
            "audio_crossfade": True,
        },
        "required": ["duration_frames"],
        "optional": ["service", "properties", "audio_crossfade", "name"],
        "notes": "Creates a nested Shotcut tractor between two adjacent clips.",
    },
    "remove_transition": {
        "example": {"op": "remove_transition", "track": "V1", "item_index": 1},
    },
    "add_filter": {
        "example": {
            "op": "add_filter",
            "target": "clip",
            "track": "V1",
            "item_index": 0,
            "service": "brightness",
            "properties": {"level": "0.1"},
        },
        "required": ["target", "service"],
        "optional": [
            "shotcut_filter",
            "in_frame",
            "out_frame",
            "properties",
        ],
        "notes": "Project needs no selector. Track needs track. Clip needs item_ref or track and item_index. Use MLT strings for animations.",
    },
    "update_filter": {
        "example": {"op": "update_filter", "filter_id": "filter0", "enabled": False},
        "required": ["filter_id"],
        "optional": ["enabled", "in_frame", "out_frame", "properties"],
        "notes": "Set a property to null to remove it.",
    },
    "move_filter": {
        "example": {
            "op": "move_filter",
            "filter_id": "filter1",
            "before_filter_id": "filter0",
        },
        "required": ["filter_id"],
        "optional": ["before_filter_id"],
        "notes": "Moves before a sibling filter, or after the last sibling when omitted.",
    },
    "remove_filter": {
        "example": {"op": "remove_filter", "filter_id": "filter0"},
        "required": ["filter_id"],
    },
    "set_notes": {
        "example": {"op": "set_notes", "notes": "Rough cut approved"},
        "required": ["notes"],
    },
    "add_marker": {
        "example": {
            "op": "add_marker",
            "start_frame": 0,
            "text": "Intro",
            "color": "#00A0FF",
        },
        "required": ["start_frame"],
        "optional": ["end_frame", "text", "color"],
    },
    "update_marker": {
        "example": {
            "op": "update_marker",
            "marker_id": "0",
            "text": "Approved intro",
            "end_frame": 90,
        },
        "required": ["marker_id"],
        "optional": ["start_frame", "end_frame", "text", "color"],
        "notes": "Updates marker fields without changing marker identity.",
    },
    "remove_marker": {
        "example": {"op": "remove_marker", "marker_id": "0"},
        "required": ["marker_id"],
    },
    "set_subtitle_track": {
        "example": {
            "op": "set_subtitle_track",
            "name": "Portuguese",
            "language": "por",
            "items": [{"start_ms": 0, "end_ms": 1500, "text": "Olá"}],
            "burn_in": True,
        },
        "required": ["name"],
        "optional": ["items", "srt_path", "updates", "language", "burn_in", "style"],
        "notes": "Supply exactly one source. Replace with items or srt_path, or correct cues using updates. Preserve omitted language, overlay and style on existing tracks.",
    },
    "remove_subtitle_track": {
        "example": {"op": "remove_subtitle_track", "name": "Portuguese"},
        "required": ["name"],
    },
    "relink_media": {
        "example": {
            "op": "relink_media",
            "from": "C:/old/clip.mp4",
            "to": "C:/media/clip.mp4",
        },
        "required": ["from", "to"],
        "optional": ["match_basename", "allow_multiple", "expected_hash"],
        "notes": "match_basename requires a unique target unless allow_multiple=true.",
    },
    "set_profile": {
        "example": {
            "op": "set_profile",
            "preserve_frame_numbers": True,
            "width": 1920,
            "height": 1080,
            "frame_rate_num": 30,
            "frame_rate_den": 1,
        },
        "required": ["preserve_frame_numbers"],
        "optional": [
            "width",
            "height",
            "frame_rate_num",
            "frame_rate_den",
            "progressive",
            "sample_aspect_num",
            "sample_aspect_den",
            "display_aspect_num",
            "display_aspect_den",
            "colorspace",
        ],
        "notes": "Requires preserve_frame_numbers=true; existing positions are not resampled.",
    },
    "set_color_workflow": {
        "example": {"op": "set_color_workflow", "workflow": "sdr"},
        "required": ["workflow"],
        "optional": ["processing_mode", "colorspace"],
        "notes": "workflow: sdr|hlg|pq; owns processing mode, transfer, and colorspace together.",
    },
    "set_clip_opacity": {
        "example": {
            "op": "set_clip_opacity",
            "track": "V2",
            "item_index": 0,
            "opacity_keyframes": [
                {"frame": 0, "opacity": 0.0},
                {"frame": 12, "opacity": 1.0},
                {"frame": 48, "opacity": 0.0},
            ],
            "interpolation": "linear",
        },
        "required": ["opacity_keyframes"],
        "optional": ["interpolation"],
        "notes": (
            "Animates transparency without changing RGB brightness and reuses one "
            "MCP-owned filter."
        ),
    },
    "animate_clip": {
        "example": {
            "op": "animate_clip",
            "item_ref": "item:6f023d7277c546f3aa1540c2",
            "keyframes": [
                {
                    "frame": 0,
                    "center_x": 0.5,
                    "center_y": 0.5,
                    "scale": 1.0,
                    "rotation_degrees": 0,
                    "opacity": 0,
                    "volume_db": -70,
                },
                {
                    "frame": 24,
                    "center_x": 0.5,
                    "center_y": 0.5,
                    "scale": 1.15,
                    "rotation_degrees": 0,
                    "opacity": 1,
                    "volume_db": 0,
                },
            ],
            "interpolation": "smooth",
        },
        "required": ["keyframes"],
        "optional": ["interpolation"],
        "notes": (
            "Structured clip-relative pan, zoom, rotation, opacity, and volume; "
            "compiles to MCP-owned Shotcut filters without native MLT properties."
        ),
    },
    "set_clip_speed": {
        "example": {
            "op": "set_clip_speed",
            "track": "V1",
            "item_index": 0,
            "speed": 1.25,
            "pitch_compensation": True,
        },
        "required": ["speed"],
        "optional": ["pitch_compensation"],
        "notes": "Uses MLT timewarp; speed range is -100..-0.05 or 0.05..100.",
    },
    "set_clip_speed_map": {
        "example": {
            "op": "set_clip_speed_map",
            "track": "V1",
            "item_index": 0,
            "keyframes": [{"frame": 0, "speed": 1.0}, {"frame": 60, "speed": 2.0}],
        },
        "required": ["keyframes"],
        "optional": ["image_mode", "pitch_compensation"],
        "notes": (
            "Uses one owned timeremap link. Entirely forward or entirely reverse maps "
            "are supported; zero speeds and direction changes are rejected. Replacing "
            "a map preserves its selected source range, including after trim/split. "
            "Legacy or externally changed maps without trustworthy source bounds "
            "must be rebuilt from the source clip before replacement. Reverse maps "
            "landing on source frame zero are rejected due to an MLT integration "
            "boundary; use set_clip_speed for constant reversal."
        ),
    },
}

if set(_OPERATION_CATALOG_BASE) != set(EDIT_OPERATION_CONTRACTS):
    raise RuntimeError(
        "Edit operation catalog does not match the project runtime contract."
    )


def _operation_summary(name: str, base: OperationSummary) -> OperationSummary:
    """Project runtime selector/alias semantics into one public summary."""

    summary: OperationSummary = {"required": list(base.get("required", []))}
    if "notes" in base:
        summary["notes"] = base["notes"]
    contract = EDIT_OPERATION_CONTRACTS[name]
    optional = list(base.get("optional", []))
    if contract.selector_field is not None:
        optional.extend(("track", contract.selector_field, "item_ref"))
        if contract.item_ref_target is None:
            selector = f"Select with item_ref or track and {contract.selector_field}."
            summary["notes"] = f"{base.get('notes', '')} {selector}".strip()
    if contract.alias_target is not None:
        optional.append("as")
    if optional:
        summary["optional"] = optional
    return summary


OPERATION_CATALOG: dict[str, OperationSummary] = {
    name: _operation_summary(name, descriptor)
    for name, descriptor in _OPERATION_CATALOG_BASE.items()
}

CUE_FIELDS: dict[str, JsonSchema] = {
    "start_ms": {
        "type": "integer",
        "minimum": 0,
        "description": "Inclusive timeline start in milliseconds.",
    },
    "end_ms": {
        "type": "integer",
        "minimum": 1,
        "description": "Exclusive timeline end in milliseconds, after start_ms.",
    },
    "text": {
        "type": "string",
        "description": "Non-empty caption. Only single line breaks are allowed.",
    },
}


def _mlt_properties(
    description: str, *reserved: str, allow_removal: bool = False
) -> JsonSchema:
    keys: JsonSchema = {"minLength": 1}
    if reserved:
        keys["not"] = {"enum": list(reserved)}
    types = ["string", "number", "boolean"]
    if allow_removal:
        types.append("null")
    return {
        "type": "object",
        "description": description,
        "propertyNames": keys,
        "additionalProperties": {"type": types},
    }


OPERATION_FIELD_SCHEMAS: dict[str, JsonSchema] = {
    "kind": {
        "type": "string",
        "enum": ["video", "audio"],
        "description": "Track kind.",
    },
    "name": {"type": "string", "description": "Human-readable name."},
    "track": {
        "type": "string",
        "description": "Track name or id from inspect_project.",
    },
    "before": {
        "type": "string",
        "description": "Track name or id that should follow the moved track.",
    },
    "locked": {
        "type": "boolean",
        "description": "Whether the track is locked in Shotcut.",
    },
    "hidden": {
        "type": "boolean",
        "description": "Whether video on the track is hidden.",
    },
    "muted": {"type": "boolean", "description": "Whether audio on the track is muted."},
    "composite": {
        "type": "boolean",
        "description": "Whether video compositing is enabled.",
    },
    "path": {"type": "string", "description": "Authorized local media path."},
    "position_frame": {
        "type": "integer",
        "minimum": 0,
        "description": "Zero-based timeline frame.",
    },
    "mode": {
        "type": "string",
        "enum": ["insert", "overwrite"],
        "description": "Timeline placement mode.",
    },
    "in_frame": {
        "type": "integer",
        "minimum": 0,
        "description": "Inclusive source or filter in frame.",
    },
    "out_frame": {
        "type": "integer",
        "minimum": 0,
        "description": "Inclusive source or filter out frame.",
    },
    "in_seconds": {
        "type": "number",
        "minimum": 0,
        "description": "Inclusive source in point in seconds.",
    },
    "out_seconds": {
        "type": "number",
        "minimum": 0.001,
        "description": "Exclusive source end in seconds. At 30 fps, 1 ends on frame 29. Use out_frame for an inclusive end.",
    },
    "caption": {"type": "string", "description": "Shotcut clip caption."},
    "image_duration_seconds": {
        "type": "number",
        "minimum": 0.04,
        "description": "Still-image duration in seconds.",
    },
    "generator": {
        "type": "string",
        "enum": ["color", "text", "tone", "noise"],
        "description": "Generator kind.",
    },
    "duration_frames": {
        "type": "integer",
        "minimum": 1,
        "description": "Duration in timeline frames.",
    },
    "color": {
        "type": "string",
        "description": "Generator color or #RRGGBB marker color.",
    },
    "text": {"type": "string", "description": "Visible text or marker label."},
    "frequency": {
        "type": "number",
        "minimum": 1,
        "description": "Tone frequency in hertz.",
    },
    "level": {"type": "number", "description": "Generator audio level."},
    "properties": _mlt_properties(
        "Scalar MLT properties. Use strings for animations.", "mlt_service"
    ),
    "item_index": {
        "type": "integer",
        "minimum": 0,
        "description": "Zero-based item index from inspect_project.",
    },
    "item_ref": {
        "type": "string",
        "pattern": "^(?:item:[0-9a-f]{24}|@[A-Za-z][A-Za-z0-9_-]{0,63})$",
        "description": (
            "Opaque revision-scoped item_ref from inspect_project, or an @alias "
            "created earlier in the same operation batch."
        ),
    },
    "as": {
        "type": "string",
        "pattern": "^[A-Za-z][A-Za-z0-9_-]{0,63}$",
        "description": "Bind the created item for later operations as @name.",
    },
    "ripple": {
        "type": "boolean",
        "description": "Close or create timeline space after the edit.",
    },
    "ripple_scope": {
        "type": "string",
        "enum": ["track", "all_unlocked"],
        "default": "track",
        "description": (
            "For trim_item with edge+delta and ripple=true, change only the target "
            "track or every unlocked track; locked tracks remain unchanged."
        ),
    },
    "edge": {
        "type": "string",
        "enum": ["start", "end"],
        "description": "Clip edge adjusted by delta.",
    },
    "delta": {
        "type": "integer",
        "description": "Non-zero signed frame adjustment.",
        "anyOf": [{"maximum": -1}, {"minimum": 1}],
    },
    "ripple_subtitles": {
        "type": "boolean",
        "default": False,
        "description": "With a ripple removal, shift subtitle times, trim intersecting cues and drop fully removed cues.",
    },
    "ripple_markers": {
        "type": "boolean",
        "description": "Move affected markers with a ripple trim or removal. Defaults to false.",
    },
    "left_item_index": {
        "type": "integer",
        "minimum": 0,
        "description": "Index of the item left of the edit point.",
    },
    "offset_frame": {
        "type": "integer",
        "minimum": 1,
        "description": "Frame offset inside the selected item.",
    },
    "target_track": {"type": "string", "description": "Destination track name or id."},
    "ripple_source": {
        "type": "boolean",
        "description": "Close the source gap after moving an item.",
    },
    "tracks": {
        "type": ["array", "string"],
        "pattern": "^all$",
        "minItems": 1,
        "items": {"type": "string", "minLength": 1},
        "description": "Track names/ids or the string 'all'.",
    },
    "service": {
        "type": "string",
        "pattern": "^[A-Za-z0-9_.:+-]+$",
        "description": "Installed MLT service name; query list_mlt_services when unfamiliar.",
    },
    "audio_crossfade": {
        "type": "boolean",
        "description": "Add the paired audio crossfade behavior.",
    },
    "target": {
        "type": "string",
        "enum": ["project", "track", "clip"],
        "description": "Filter host.",
    },
    "shotcut_filter": {
        "type": "string",
        "description": "Optional Shotcut filter identifier.",
    },
    "filter_id": {
        "type": "string",
        "description": "Filter id returned by inspect_project or add_filter.",
    },
    "enabled": {"type": "boolean", "description": "Enable or disable the filter."},
    "notes": {
        "type": "string",
        "description": "Project notes; an empty string clears them.",
    },
    "start_frame": {
        "type": "integer",
        "minimum": 0,
        "description": "Marker start frame.",
    },
    "end_frame": {
        "type": "integer",
        "minimum": 0,
        "description": (
            "Exclusive marker end frame. A value equal to start_frame creates a "
            "point marker; otherwise it must be greater than or equal to start_frame "
            "and the range covers start_frame through end_frame - 1."
        ),
    },
    "marker_id": {
        "type": "string",
        "description": "Marker id returned by inspect_project or add_marker.",
    },
    "language": {
        "type": "string",
        "description": "Subtitle language code, default por on new tracks. Omit to preserve the current language.",
    },
    "srt_path": {
        "type": "string",
        "description": "Authorized local UTF-8 .srt file up to 2 MiB. Replaces cues on the named track.",
    },
    "updates": {
        "type": "array",
        "minItems": 1,
        "maxItems": 500,
        "description": "Corrections by unique zero-based cue index in the current SRT from inspect_project.",
        "items": {
            "type": "object",
            "required": ["index"],
            "minProperties": 2,
            "additionalProperties": False,
            "properties": {
                "index": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Zero-based position in the track before these corrections.",
                },
                **CUE_FIELDS,
            },
        },
    },
    "items": {
        "type": "array",
        "description": "Replace the entire track with non-overlapping cues in milliseconds.",
        "items": {
            "type": "object",
            "properties": CUE_FIELDS,
            "required": ["start_ms", "end_ms", "text"],
            "additionalProperties": False,
        },
    },
    "burn_in": {
        "type": "boolean",
        "description": "Show subtitles in video output. Defaults to false on new tracks. Omit to preserve visibility.",
    },
    "style": _mlt_properties(
        "Visible subtitle style overrides such as family, size and fgcolour. Set burn_in=true for a new overlay.",
        "mlt_service",
        "feed",
        "shotcut:filter",
    ),
    "from": {
        "type": "string",
        "description": "Missing resource path or basename to replace.",
    },
    "to": {"type": "string", "description": "Authorized existing replacement path."},
    "expected_hash": {
        "type": "string",
        "pattern": "^[a-fA-F0-9]{32}$",
        "description": "Shotcut hash returned by diagnosis. Reject a changed replacement before applying the relink.",
    },
    "match_basename": {
        "type": "boolean",
        "description": "Match the from value as a basename instead of a full path.",
    },
    "allow_multiple": {
        "type": "boolean",
        "description": "Permit one basename to relink multiple resources.",
    },
    "preserve_frame_numbers": {
        "type": "boolean",
        "enum": [True],
        "description": "Must be true; existing timeline and marker frame numbers are preserved.",
    },
    "width": {
        "type": "integer",
        "minimum": 16,
        "description": "Profile width in pixels.",
    },
    "height": {
        "type": "integer",
        "minimum": 16,
        "description": "Profile height in pixels.",
    },
    "frame_rate_num": {
        "type": "integer",
        "minimum": 1,
        "description": "Frame-rate numerator.",
    },
    "frame_rate_den": {
        "type": "integer",
        "minimum": 1,
        "description": "Frame-rate denominator.",
    },
    "progressive": {
        "type": "boolean",
        "description": "Whether the profile is progressive.",
    },
    "sample_aspect_num": {
        "type": "integer",
        "minimum": 1,
        "description": "Sample-aspect numerator.",
    },
    "sample_aspect_den": {
        "type": "integer",
        "minimum": 1,
        "description": "Sample-aspect denominator.",
    },
    "display_aspect_num": {
        "type": "integer",
        "minimum": 1,
        "description": "Display-aspect numerator.",
    },
    "display_aspect_den": {
        "type": "integer",
        "minimum": 1,
        "description": "Display-aspect denominator.",
    },
    "colorspace": {
        "type": "integer",
        "enum": [601, 709, 2020],
        "description": "MLT colorspace code.",
    },
    "workflow": {
        "type": "string",
        "enum": ["sdr", "hlg", "pq"],
        "description": "Project color workflow.",
    },
    "processing_mode": {
        "type": "string",
        "enum": ["Native8Cpu", "Native10Cpu", "Linear10Cpu", "Linear10GpuCpu"],
        "description": "Shotcut processing mode compatible with the workflow.",
    },
    "speed": {
        "type": "number",
        "description": "Playback multiplier: -100..-0.05 or 0.05..100.",
        "anyOf": [
            {"minimum": -100, "maximum": -0.05},
            {"minimum": 0.05, "maximum": 100},
        ],
    },
    "pitch_compensation": {
        "type": "boolean",
        "description": "Preserve perceived audio pitch.",
    },
    "opacity_keyframes": {
        "type": "array",
        "minItems": 1,
        "maxItems": 64,
        "description": (
            "Strictly increasing clip-relative opacity points from 0 to 1; the "
            "first frame must be 0."
        ),
        "items": {
            "type": "object",
            "properties": {
                "frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Zero-based frame relative to the clip start.",
                },
                "opacity": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "description": "Opacity from transparent (0) to opaque (1).",
                },
            },
            "required": ["frame", "opacity"],
            "additionalProperties": False,
        },
    },
    "interpolation": {
        "type": "string",
        "enum": ["linear", "discrete", "smooth"],
        "default": "linear",
        "description": "MLT interpolation between clip-relative keyframes.",
    },
    "keyframes": {
        "type": "array",
        "minItems": 2,
        "maxItems": 64,
        "description": (
            "Strictly increasing speed points in one non-zero playback direction; "
            "the first frame must be 0."
        ),
        "items": {
            "type": "object",
            "properties": {
                "frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": (
                        "Zero-based output-clip-relative frame; the first point must be 0."
                    ),
                },
                "speed": {
                    "type": "number",
                    "description": (
                        "Signed playback multiplier; every point must have the same sign."
                    ),
                    "anyOf": [
                        {"minimum": -100, "maximum": -0.01},
                        {"minimum": 0.01, "maximum": 100},
                    ],
                },
            },
            "required": ["frame", "speed"],
            "additionalProperties": False,
        },
    },
    "image_mode": {
        "type": "string",
        "enum": ["blend", "nearest"],
        "description": "Timeremap frame interpolation mode.",
    },
    "before_filter_id": {
        "type": "string",
        "description": "Sibling filter id that should follow the moved filter; omit to move last.",
    },
}

ANIMATION_KEYFRAMES_SCHEMA: JsonSchema = {
    "type": "array",
    "minItems": 1,
    "maxItems": 64,
    "description": (
        "Strictly increasing clip-relative creative animation points. The first "
        "frame must be 0; every enabled channel must appear at every point."
    ),
    "items": {
        "type": "object",
        "properties": {
            "frame": {
                "type": "integer",
                "minimum": 0,
                "description": "Zero-based frame relative to the clip start.",
            },
            "center_x": {
                "type": "number",
                "minimum": -10,
                "maximum": 10,
                "description": "Horizontal center in output-frame units; 0.5 is centered.",
            },
            "center_y": {
                "type": "number",
                "minimum": -10,
                "maximum": 10,
                "description": "Vertical center in output-frame units; 0.5 is centered.",
            },
            "scale": {
                "type": "number",
                "minimum": 0.01,
                "maximum": 20,
                "description": "Output-frame scale multiplier; 1 fills the frame.",
            },
            "rotation_degrees": {
                "type": "number",
                "minimum": -3600,
                "maximum": 3600,
                "description": "Rotation in degrees. Zero keeps the original orientation.",
            },
            "opacity": {
                "type": "number",
                "minimum": 0,
                "maximum": 1,
                "description": "Opacity from transparent (0) to opaque (1).",
            },
            "volume_db": {
                "type": "number",
                "description": "Audio gain in dB. Zero preserves the original level.",
                "minimum": -70,
                "maximum": 24,
            },
        },
        "required": ["frame"],
        "anyOf": [
            {"required": ["center_x"]},
            {"required": ["center_y"]},
            {"required": ["scale"]},
            {"required": ["rotation_degrees"]},
            {"required": ["opacity"]},
            {"required": ["volume_db"]},
        ],
        "additionalProperties": False,
    },
}

OPERATION_EXAMPLES = {
    name: value["example"] for name, value in _OPERATION_CATALOG_BASE.items()
}
OP_NAMES = list(OPERATION_CATALOG)


def _any_field(*fields: str) -> JsonSchema:
    return {"anyOf": [{"required": [field]} for field in fields]}


def _omit(*fields: str) -> dict[str, JsonSchema]:
    return {field: {"not": {}} for field in fields}


def _generator_choices() -> list[JsonSchema]:
    return [
        {
            "properties": {"generator": {"enum": [kind]}, **_omit(*ignored)},
            "required": ["text"] if kind == "text" else [],
        }
        for kind, ignored in (
            ("text", ("frequency", "level")),
            ("color", ("text", "properties", "frequency", "level")),
            ("tone", ("text", "properties", "color")),
            ("noise", ("text", "properties", "color", "frequency", "level")),
        )
    ]


def _item_selectors(index: str, target: str | None) -> list[JsonSchema]:
    choices: list[JsonSchema] = [
        {"required": ["track", index], "properties": _omit("item_ref")},
        {"required": ["item_ref"], "properties": _omit("track", index)},
    ]
    if target is None:
        return choices
    return [
        {
            "properties": {
                "target": {"enum": ["project"]},
                **_omit("track", index, "item_ref"),
            },
        },
        {
            "properties": {"target": {"enum": ["track"]}, **_omit(index, "item_ref")},
            "required": ["track"],
        },
        {"properties": {"target": {"enum": [target]}}, "oneOf": choices},
    ]


def _ripple_conflict(name: str) -> JsonSchema:
    options: list[tuple[str, str | bool]] = [("ripple_markers", True)]
    if name == "trim_item":
        options.append(("ripple_scope", "all_unlocked"))
    else:
        options.append(("ripple_subtitles", True))
    return {
        "required": ["ripple"],
        "properties": {"ripple": {"enum": [False]}},
        "anyOf": [
            {"required": [field], "properties": {field: {"enum": [value]}}}
            for field, value in options
        ],
        "description": "requires ripple=true to shift markers, subtitles or other tracks.",
    }


def _property_conflict(option: str, key: str) -> JsonSchema:
    return {
        "required": [option, "properties"],
        "properties": {"properties": {"required": [key]}},
        "description": f"cannot combine {option} with properties.{key}.",
    }


def _operation_schema(name: str) -> JsonSchema:
    summary = OPERATION_CATALOG[name]
    fields = [*summary.get("required", []), *summary.get("optional", [])]
    schema: JsonSchema = {
        "type": "object",
        "properties": {
            "op": {
                "type": "string",
                "enum": [name],
                "description": "Exact edit operation name.",
            },
            **{field: OPERATION_FIELD_SCHEMAS[field] for field in fields},
        },
        "required": ["op", *summary.get("required", [])],
        "additionalProperties": False,
    }
    contract = EDIT_OPERATION_CONTRACTS[name]
    if contract.selector_field is not None:
        schema["oneOf"] = _item_selectors(
            contract.selector_field, contract.item_ref_target
        )
    if name in {"update_track", "update_marker", "set_profile"}:
        schema["minProperties"] = len(schema["required"]) + 1
    if name == "add_filter":
        schema["properties"]["properties"] = {
            **OPERATION_FIELD_SCHEMAS["properties"],
            "maxProperties": 200,
        }
        schema["not"] = _property_conflict("shotcut_filter", "shotcut:filter")
    if name == "update_filter":
        schema["properties"]["properties"] = _mlt_properties(
            "Scalar MLT properties. Set a value to null to remove it.",
            allow_removal=True,
        )
        schema["anyOf"] = [
            {"required": ["enabled"]},
            {"required": ["in_frame"]},
            {"required": ["out_frame"]},
            {
                "required": ["properties"],
                "properties": {"properties": {"minProperties": 1}},
            },
        ]
        schema["not"] = _property_conflict("enabled", "disable")
    if name in {"add_marker", "update_marker"}:
        schema["properties"]["color"] = {
            "type": "string",
            "pattern": "^#[0-9a-fA-F]{6}$",
            "description": "Marker color in #RRGGBB format.",
        }
    if name == "add_clip":
        schema["not"] = {
            "anyOf": [
                {"required": ["in_frame", "in_seconds"]},
                {"required": ["out_frame", "out_seconds"]},
            ],
            "description": "requires a single unit per endpoint. Choose frames or seconds.",
        }
    if name == "add_generator":
        schema["properties"]["properties"] = _mlt_properties(
            "Text generator styling. Use text for the displayed value.",
            "argument",
            "mlt_service",
            "shotcut:filter",
        )
        schema["properties"]["text"] = {
            **OPERATION_FIELD_SCHEMAS["text"],
            "minLength": 1,
        }
        schema["oneOf"] = _generator_choices()
    if name == "set_color_workflow":
        schema["oneOf"] = [
            {
                "properties": {
                    "workflow": {"enum": ["sdr"]},
                    "colorspace": {"enum": [601, 709]},
                }
            },
            {
                "properties": {
                    "workflow": {"enum": ["hlg", "pq"]},
                    "colorspace": {"enum": [2020]},
                    "processing_mode": {"not": {"enum": ["Native8Cpu"]}},
                }
            },
        ]
    if name == "set_subtitle_track":
        schema["oneOf"] = [
            {"required": [source]} for source in ("items", "srt_path", "updates")
        ]
        schema["not"] = {
            "required": ["burn_in", "style"],
            "properties": {"burn_in": {"enum": [False]}},
            "description": "cannot apply style when removing the subtitle overlay.",
        }
    if name in {"trim_item", "remove_range"}:
        schema["not"] = _ripple_conflict(name)
    if name == "trim_item":
        schema["anyOf"] = [
            {
                "required": ["edge", "delta"],
                "properties": _omit("in_frame", "out_frame"),
            },
            {
                **_any_field("in_frame", "out_frame"),
                "properties": {
                    "ripple_scope": {"enum": ["track"]},
                    **_omit("edge", "delta"),
                },
            },
        ]
    if name == "animate_clip":
        schema["properties"]["keyframes"] = ANIMATION_KEYFRAMES_SCHEMA
    return schema


_OPERATION_DETAILS: dict[str, OperationDetails] = {
    name: {
        **summary,
        "schema": _operation_schema(name),
        "example": OPERATION_EXAMPLES[name],
    }
    for name, summary in OPERATION_CATALOG.items()
}


def initial_item_schema(name: Literal["add_track", "add_clip"]) -> JsonSchema:
    schema = deepcopy(_OPERATION_DETAILS[name]["schema"])
    schema["properties"].pop("op")
    schema["properties"].pop("as", None)
    schema["required"] = [
        field for field in schema["required"] if field not in {"op", "track"}
    ]
    return schema


def operation_details(name: str) -> OperationDetails:
    return deepcopy(_OPERATION_DETAILS[name])


def validate_tool_arguments(name: str, arguments: dict[str, object]) -> list[str]:
    """Validate contracts that stay focused outside the compact tools/list schema."""

    if name == "create_project":
        tracks, clips = arguments.get("tracks", []), arguments.get("clips", [])
        if (
            isinstance(tracks, list)
            and isinstance(clips, list)
            and len(tracks) + len(clips) > MAX_OPERATIONS
        ):
            return [
                f"Supply at most {MAX_OPERATIONS} initial tracks and clips combined. Add more in edit_project batches."
            ]
        return []
    if name not in {"edit_project", "plan_project_edit"}:
        return []
    operations = arguments.get("operations")
    if not isinstance(operations, list):
        return []
    errors: list[str] = []
    for index, operation in enumerate(operations):
        if not isinstance(operation, dict):
            continue
        operation_name = operation.get("op")
        if (
            not isinstance(operation_name, str)
            or operation_name not in _OPERATION_DETAILS
        ):
            continue
        errors.extend(
            schema_errors(
                operation,
                _OPERATION_DETAILS[operation_name]["schema"],
                f"$.operations[{index}]",
            )
        )
    return errors
