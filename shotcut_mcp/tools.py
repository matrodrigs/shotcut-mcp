"""MCP tool catalog and handlers."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TypedDict

from . import MLT_VERSION, MLT_VERSION_FAMILY, SHOTCUT_VERSION, TESTED_RUNTIME_STACKS
from .edit_contracts import (
    OP_NAMES,
    OPERATION_CATALOG,
    OPERATION_FIELD_SCHEMAS,
    operation_details,
)
from .edit_contracts import (
    OPERATION_EXAMPLES as OPERATION_EXAMPLES,
)
from .edit_contracts import (
    validate_tool_arguments as validate_tool_arguments,
)
from .errors import ToolError
from .platform import (
    analyze_media_quality,
    compatibility_doctor,
    describe_service,
    detect_hardware_encoders,
    discover_media,
    expand_path,
    list_services,
    open_in_shotcut,
    render_preview,
    render_preview_batch,
    render_source_contact_sheet,
    status,
    summarize_media,
)
from .project import (
    MAX_OPERATIONS,
    create_project,
    diagnose_color_workflow,
    diagnose_missing_media,
    edit_project,
    export_marker_chapters,
    inspect_project,
    list_backups,
    plan_project_edit,
    render_project_contact_sheet,
    restore_backup,
    validate_project,
)
from .protocol import JsonSchema, report_progress
from .render import (
    RENDER_PRESETS,
    cancel_render,
    list_render_jobs,
    render_review_clip,
    render_status,
    start_render,
)
from .result_schemas import (
    OUTPUT_SCHEMAS,
    clone_schema,
    structured_output_schema,
)
from .result_schemas import (
    PROJECT_COMMIT_FIELDS as PROJECT_COMMIT_FIELDS,
)
from .silence import plan_silence_cuts

_ToolRequired = TypedDict(
    "_ToolRequired",
    {
        "name": str,
        "description": str,
        "inputSchema": JsonSchema,
    },
)
_ToolOptional = TypedDict(
    "_ToolOptional",
    {
        "title": str,
        "outputSchema": JsonSchema,
        "annotations": dict[str, bool | str],
    },
    total=False,
)


class ToolDefinition(_ToolRequired, _ToolOptional):
    """Core fields survive negotiation; newer protocol fields may be omitted."""


TRANSACTION_GUARANTEES = [
    "optimistic concurrency using SHA-256 revision",
    "revision-scoped item_ref selectors and transaction-local item aliases",
    "single parse/write for up to 500 operations",
    "MCP lock file",
    "temporary-file MLT validation before replace",
    "atomic replace",
    "timestamped backup retention (20)",
    "unknown XML elements and properties preserved",
]


def capabilities(arguments: dict[str, object]) -> dict[str, object]:
    requested = arguments.get("operation")
    if requested is not None and (
        not isinstance(requested, str) or requested not in OPERATION_CATALOG
    ):
        raise ToolError(f"Unknown edit operation: {requested}")
    if isinstance(requested, str):
        return {
            "transaction_guarantees": TRANSACTION_GUARANTEES,
            "operations": {requested: operation_details(requested)},
        }
    return {
        "compatibility": {
            "shotcut": SHOTCUT_VERSION,
            "mlt": MLT_VERSION_FAMILY,
            "project_format": "MLT XML",
            "serialization": {"shotcut": SHOTCUT_VERSION, "mlt": MLT_VERSION},
            "tested_stacks": [
                {"shotcut": shotcut, "mlt": mlt}
                for shotcut, mlt in TESTED_RUNTIME_STACKS
            ],
            "test_coverage": "Windows / Python 3.10 real MLT integration, including packaged stdio rendering.",
        },
        "transaction_guarantees": TRANSACTION_GUARANTEES,
        "operations": OPERATION_CATALOG,
        "operation_query": (
            "Pass operation to shotcut_capabilities for its complete schema and example."
        ),
        "render_presets": RENDER_PRESETS,
        "feature_guidance": {
            "source_folders": "Use discover_media for source folders and follow next_cursor. Compare actual images with render_source_contact_sheet before choosing footage. Candidate kinds come from extensions; use display_width and display_height from representative files for the project profile and ground creative choices in inspected media and previews.",
            "inspection": "Use inspect_project with track/frame filters, detail=summary for smaller results, and pagination.next_offset with expected_revision to continue without mixing project revisions. Collection pages are independent; markers/resources remain project-wide.",
            "committed_receipts": "result_truncated=true on create/edit/restore is a successful commit with omitted details. Do not repeat it; inspect_project can retrieve the saved revision in pages.",
            "silence_cuts": "Use plan_silence_cuts to preview timeline pause removal, optionally isolating analysis_track and shifting markers or captions. Then pass the reviewed operations and expected_revision to edit_project.",
            "planned_review": "Use detail=summary on large plans or validations. Check validate_project.export before rendering. Request plan_project_edit.review with frame or inclusive in_frame/out_frame to show the candidate before saving.",
            "audiovisual_review": "Use render_review_clip for an inclusive range of at most 30 seconds when reviewing motion or sound. Show the returned MP4 resource/path. It is managed temporary review, separate from final export.",
            "render_capacity": "SHOTCUT_MCP_MAX_ACTIVE_RENDERS limits durable renders across server processes (default 2, administrator range 1..8). On render_capacity_reached, list_render_jobs and wait; do not cancel existing jobs without user authorization.",
            "compatibility": (
                "Read shotcut_doctor.status: tested confirms a tested version pair with "
                "passing runtime checks; untested is a warning, not a version-based block; "
                "failed requires addressing the reported issues. compatible is true only "
                "for tested. validated_stack and compatibility.shotcut/mlt retain the "
                "legacy project baseline; serialization is independent of tested_stacks. "
                "Continue normal project validation and previews on untested versions."
            ),
            "readiness": (
                "validate_project reports valid when local Melt processes the first "
                "project frame and ready when resources and required services also pass. "
                "edit_project already validates its candidate; avoid routine duplicate "
                "validation unless readiness or dependencies changed."
            ),
            "quality_analysis": (
                "Use analyze_media_quality for objective source measurements before "
                "proposing cleanup edits; unavailable filters are reported per analyzer."
            ),
            "range_delivery": (
                "start_render accepts either both inclusive in_frame/out_frame values "
                "or one non-empty range marker_id from inspect_project."
            ),
            "chapters": (
                "export_marker_chapters writes Shotcut chapter text from point markers; "
                "range markers and color filtering are opt-in."
            ),
            "edit_primitives": (
                "Use duplicate_item, split_item, trim_item, move_item, remove_item, "
                "set_clip_speed, set_clip_speed_map, replace_item_media, "
                "set_clip_opacity, animate_clip, and add_filter for timeline edits."
            ),
            "stable_item_selectors": (
                "Prefer item_ref from inspect_project over mutable item indexes. Use "
                "as on created items for later @alias references in the same batch."
            ),
            "creative_animation": (
                "Use animate_clip for structured pan, zoom, rotation, opacity, and "
                "volume animation; use add_filter only for native MLT effects without "
                "a semantic operation."
            ),
            "progress": (
                "Request progress is emitted only when the caller supplies a progress "
                "token; durable render progress continues through render_status. Poll "
                "until a terminal state and surface only meaningful status, progress, "
                "or ETA changes rather than unchanged polls or raw log spam."
            ),
            "export_approval": (
                "Never infer export from completed editing, validation, or visual review. "
                "Call start_render only after the user explicitly requested export in the "
                "active task or approved a summary of project, output, preset, range or "
                "duration, and overwrite behavior. An explicit export request is already "
                "approval; do not ask twice."
            ),
            "render_delivery": (
                "When render_status reports delivery_complete=true, present both returned artifacts, "
                "the rendered media and the exact revision-bound editable project. If completed but incomplete, explain status_note and verify both paths."
            ),
        },
        "workflow": [
            "run shotcut_doctor after installing or upgrading Shotcut",
            "use discover_media when sources are supplied as a folder; page with next_cursor",
            "use probe_media for stream facts and analyze_media_quality for source QC",
            "inspect_project to obtain revision and revision-scoped item_ref values; follow pagination.next_offset with expected_revision when needed",
            "optionally list_mlt_services/describe_mlt_service",
            "edit_project with expected_revision and one batch of operations",
            "when readiness is unknown or dependencies changed, use validate_project before preview/render; otherwise proceed from a successful edit_project to visual review",
            "optionally export_marker_chapters from point markers",
            "after explicit export intent or approval, start_render with expected_revision for a full project, inclusive frame range, or range marker; poll render_status to a terminal state and present both completed artifacts",
        ],
    }


def _preview_revision(arguments: dict[str, object]) -> str | None:
    revision = arguments.get("expected_revision")
    if revision is not None and not isinstance(revision, str):
        raise ToolError("expected_revision must be a SHA-256 string.")
    return revision


def render_preview_tool(arguments: dict[str, object]) -> dict[str, object]:
    frame = arguments.get("frame", 0)
    if isinstance(frame, bool) or not isinstance(frame, int):
        raise ToolError("frame must be an integer.")
    overwrite = arguments.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise ToolError("overwrite must be a boolean.")
    raw_output = arguments.get("output_path")
    if raw_output is not None and not isinstance(raw_output, str):
        raise ToolError("output_path must be a string when provided.")
    report_progress(0, 1, "Rendering preview frame.")
    result = render_preview(
        expand_path(arguments.get("project_path", "")),
        expand_path(raw_output) if isinstance(raw_output, str) else None,
        frame,
        overwrite,
        expected_revision=_preview_revision(arguments),
    )
    report_progress(1, 1, "Preview frame rendered.")
    return result


def render_preview_batch_tool(arguments: dict[str, object]) -> dict[str, object]:
    raw_requests = arguments.get("requests")
    if not isinstance(raw_requests, list) or not 1 <= len(raw_requests) <= 64:
        raise ToolError("requests must contain between 1 and 64 frame/output pairs.")
    requests: list[tuple[int, Path]] = []
    for index, item in enumerate(raw_requests):
        if not isinstance(item, dict):
            raise ToolError(f"requests[{index}] must be an object.")
        frame = item.get("frame")
        if isinstance(frame, bool) or not isinstance(frame, int) or frame < 0:
            raise ToolError(f"requests[{index}].frame must be a non-negative integer.")
        requests.append((frame, expand_path(item.get("output_path", ""))))
    overwrite = arguments.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise ToolError("overwrite must be a boolean.")
    return render_preview_batch(
        expand_path(arguments.get("project_path", "")),
        requests,
        overwrite,
        expected_revision=_preview_revision(arguments),
    )


def open_in_shotcut_tool(arguments: dict[str, object]) -> dict[str, object]:
    fullscreen = arguments.get("fullscreen", False)
    if not isinstance(fullscreen, bool):
        raise ToolError("fullscreen must be a boolean.")
    return open_in_shotcut(expand_path(arguments.get("path", "")), fullscreen)


def list_backups_tool(arguments: dict[str, object]) -> dict[str, object]:
    return list_backups(expand_path(arguments.get("project_path", "")))


def _object_schema(
    properties: dict[str, JsonSchema], required: list[str] | None = None
) -> JsonSchema:
    result: JsonSchema = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        result["required"] = required
    return result


PATH: JsonSchema = {"type": "string", "description": "Absolute or relative local path."}


def _operations_input_schema() -> JsonSchema:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": MAX_OPERATIONS,
        "items": {
            "type": "object",
            "properties": {"op": {"type": "string", "enum": OP_NAMES}},
            "required": ["op"],
            "additionalProperties": True,
        },
    }


def _revision_guarded_input_schema(
    properties: dict[str, JsonSchema], required: list[str]
) -> JsonSchema:
    schema = _object_schema(properties, required)
    schema["anyOf"] = [
        {"required": ["expected_revision"]},
        {
            "required": ["force"],
            "properties": {"force": {"enum": [True]}},
        },
    ]
    return schema


def _edit_project_input_schema() -> JsonSchema:
    return _revision_guarded_input_schema(
        {
            "project_path": PATH,
            "expected_revision": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
                "description": (
                    "SHA-256 revision returned by inspect_project. Required unless "
                    "force=true was explicitly authorized."
                ),
            },
            "operations": _operations_input_schema(),
            "force": {"type": "boolean", "default": False},
            "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
        },
        ["project_path", "operations"],
    )


def _start_render_input_schema() -> JsonSchema:
    schema = _object_schema(
        {
            "project_path": PATH,
            "output_path": PATH,
            "preset": {
                "type": "string",
                "enum": list(RENDER_PRESETS),
                "default": "h264-high",
            },
            "consumer_properties": {
                "type": "object",
                "maxProperties": 50,
                "propertyNames": {
                    "type": "string",
                    "pattern": "^[A-Za-z_][A-Za-z0-9_.:-]*$",
                },
                "additionalProperties": {
                    "anyOf": [
                        {"type": "string", "maxLength": 500},
                        {"type": "number"},
                        {"type": "boolean"},
                    ]
                },
            },
            "in_frame": {
                "type": "integer",
                "minimum": 0,
                "description": "Inclusive first project frame; requires out_frame.",
            },
            "out_frame": {
                "type": "integer",
                "minimum": 0,
                "description": "Inclusive last project frame; requires in_frame.",
            },
            "marker_id": {
                "type": "string",
                "description": (
                    "Range marker id from inspect_project; mutually exclusive with "
                    "explicit frames."
                ),
            },
            "expected_revision": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
                "description": (
                    "Optional SHA-256 revision returned by inspect_project. When "
                    "supplied, rendering fails before creating job or output state if "
                    "the saved project changed."
                ),
            },
            "overwrite": {"type": "boolean", "default": False},
        },
        ["project_path", "output_path"],
    )
    schema["oneOf"] = [
        {
            "properties": {
                "in_frame": {"enum": [None]},
                "out_frame": {"enum": [None]},
                "marker_id": {"enum": [None]},
            }
        },
        {
            "required": ["in_frame", "out_frame"],
            "properties": {"marker_id": {"enum": [None]}},
        },
        {
            "required": ["marker_id"],
            "properties": {
                "in_frame": {"enum": [None]},
                "out_frame": {"enum": [None]},
            },
        },
    ]
    return schema


def _export_input_schema() -> JsonSchema:
    schema = _start_render_input_schema()
    for name in ("project_path", "expected_revision"):
        del schema["properties"][name]
    schema["required"] = ["output_path"]
    schema["description"] = (
        "Check the proposed start_render settings, available encoders and destination without starting an export or writing output."
    )
    return schema


RESULT_DETAIL: JsonSchema = {
    "type": "string",
    "enum": ["full", "summary"],
    "default": "full",
    "description": "Summary omits the project snapshot and XML diff. Large full responses may automatically return a summary with result_truncated=true.",
}
PREVIEW_REVISION: JsonSchema = {
    "type": "string",
    "pattern": "^[0-9a-f]{64}$",
    "description": "Optional SHA-256 revision from inspect_project. Reject a stale preview before publishing it.",
}


_READ_ONLY_ANNOTATIONS: dict[str, bool | str] = {
    "readOnlyHint": True,
    "destructiveHint": False,
}

TOOLS: list[ToolDefinition] = [
    {
        "name": "shotcut_status",
        "title": "Check Shotcut status",
        "description": "Use for a quick readiness check. Locates Shotcut, Melt, FFprobe, and FFmpeg and reports their versions; use shotcut_doctor for compatibility diagnosis.",
        "inputSchema": _object_schema({}),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "shotcut_doctor",
        "title": "Check Shotcut compatibility",
        "description": (
            "Use after installation, upgrade, or a setup failure. Distinguishes tested "
            "Shotcut/MLT combinations, untested-version warnings, and runtime failures. "
            "Checks repository startup, RNNoise, FFmpeg quality-analyzer availability, "
            "and path policy. An untested version alone does not block project operations."
        ),
        "inputSchema": _object_schema({}),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "shotcut_capabilities",
        "title": "Get editing capabilities",
        "description": (
            "Use before an unfamiliar edit. Omit operation for the catalog, presets, "
            "compatibility, and workflow; pass operation for only its complete schema, "
            "example, and transaction guarantees enforced by plan and edit."
        ),
        "inputSchema": _object_schema(
            {
                "operation": {
                    "type": "string",
                    "enum": OP_NAMES,
                    "description": "Optional edit operation to describe in full.",
                }
            }
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "discover_media",
        "title": "Discover media in a folder",
        "description": "Use when the user supplies a source folder. Lists media candidates by extension in deterministic pages, with optional bounded stream metadata. Respects path policy and skips directory symlinks; use probe_media to inspect individual files and do not infer visual content from filenames.",
        "inputSchema": _object_schema(
            {
                "folder_path": {
                    **PATH,
                    "description": "Existing authorized local folder to scan; network folders require administrator opt-in.",
                },
                "recursive": {
                    "type": "boolean",
                    "default": False,
                    "description": "Include subfolders up to 16 levels; directory symlinks are not followed. Scans stop with guidance after 20,000 entries or 30 seconds.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "description": "Maximum media candidates returned on this page.",
                },
                "cursor": {
                    "type": "string",
                    "description": "Opaque next_cursor from the preceding page with the same folder and recursive option. Changed file listings invalidate it.",
                },
                "include_metadata": {
                    "type": "boolean",
                    "default": False,
                    "description": "Probe returned candidates for duration, video dimensions and audio. Probe failures are reported per file; remaining work shares a bounded time budget.",
                },
            },
            ["folder_path"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "probe_media",
        "title": "Probe media",
        "description": "Use to understand a source file before editing. Reads duration, codecs, resolution, frame rate, color, and audio with per-file caching.",
        "inputSchema": _object_schema({"path": PATH}, ["path"]),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "analyze_media_quality",
        "title": "Analyze media quality",
        "description": (
            "Use before proposing cleanup or delivery edits. Runs installed FFmpeg "
            "analyzers for silence, black frames, freezes, interlacing, and loudness "
            "and returns bounded structured measurements without changing the media."
        ),
        "inputSchema": _object_schema(
            {
                "path": PATH,
                "analyzers": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {
                        "type": "string",
                        "enum": ["silence", "black", "freeze", "interlace", "loudness"],
                    },
                },
                "start_seconds": {"type": "number", "minimum": 0, "default": 0},
                "duration_seconds": {"type": "number", "minimum": 0.001},
                "audio_stream_index": {"type": "integer", "minimum": 0},
                "video_stream_index": {"type": "integer", "minimum": 0},
                "silence_threshold_db": {
                    "type": "number",
                    "minimum": -120,
                    "maximum": 0,
                    "default": -60,
                },
                "silence_min_duration_seconds": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 3600,
                    "default": 2,
                },
                "black_min_duration_seconds": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 3600,
                    "default": 2,
                },
                "black_pixel_threshold": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "default": 0.1,
                },
                "black_picture_threshold": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 1,
                    "default": 0.98,
                },
                "freeze_min_duration_seconds": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 3600,
                    "default": 2,
                },
                "freeze_noise_db": {
                    "type": "number",
                    "minimum": -120,
                    "maximum": 0,
                    "default": -60,
                },
                "dual_mono": {"type": "boolean", "default": False},
                "max_intervals": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 1000,
                    "default": 256,
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3600,
                    "default": 300,
                },
            },
            ["path"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "inspect_project",
        "title": "Inspect project",
        "description": "Use first to understand a timeline or before planning, editing, or restoring. Returns SHA-256 revision, stable item_ref selectors, and paginated structural state. Use summary for less detail, track/frame filters to focus, and pagination.next_offset with expected_revision to continue. Use render_contact_sheet for visual review.",
        "inputSchema": _object_schema(
            {
                "path": PATH,
                "detail": {
                    "type": "string",
                    "enum": ["full", "summary"],
                    "default": "full",
                    "description": "Full includes properties and text; summary omits notes, captions, property bags and subtitle text, preserving identifiers and timing.",
                },
                "track": {
                    "type": "string",
                    "description": "Optional track name or track_id from an inspection; scopes timeline items and track metadata.",
                },
                "in_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Optional inclusive first timeline frame; returns items overlapping this range.",
                },
                "out_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Optional inclusive last timeline frame; must be at least in_frame when both are supplied.",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "default": 0,
                    "description": "Zero-based offset applied independently to timeline items, track metadata, and each top-level collection; use pagination.next_offset.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 500,
                    "default": 100,
                    "description": "Maximum entries per collection page. Track metadata also accompanies every returned item. Nested filter details are retained in full.",
                },
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": "Revision from the first inspection page; pass on later pages to reject a changed project instead of mixing revisions.",
                },
            },
            ["path"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "plan_silence_cuts",
        "title": "Plan silence cuts with an audiovisual review",
        "description": "Shorten pauses in the saved timeline mix or one analysis_track. Markers and captions stay fixed unless explicitly shifted. Returns reverse-ordered ripple operations for unlocked tracks plus an audiovisual preview around the longest cut. Review before applying with edit_project. A completely silent range or a cut across a transition is skipped.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": "Saved revision from inspect_project.",
                },
                "in_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "First timeline frame to analyze, default 0.",
                },
                "out_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Last frame inclusive, default end of selected track or timeline. Select at most 10 minutes.",
                },
                "analysis_track": {
                    "type": "string",
                    "description": "Name or ID from inspect_project to hear in isolation, even if muted. Defaults to the full mix. Cuts still affect all unlocked tracks.",
                },
                "ripple_markers": OPERATION_FIELD_SCHEMAS["ripple_markers"],
                "ripple_subtitles": OPERATION_FIELD_SCHEMAS["ripple_subtitles"],
                "silence_threshold_db": {
                    "type": "number",
                    "minimum": -120,
                    "maximum": 0,
                    "default": -60,
                    "description": "Audio levels below this dB threshold qualify as silence.",
                },
                "silence_min_duration_seconds": {
                    "type": "number",
                    "minimum": 0.05,
                    "maximum": 600,
                    "default": 2,
                    "description": "Shortest pause to consider, in seconds.",
                },
                "margin_seconds": {
                    "type": "number",
                    "minimum": 0,
                    "maximum": 60,
                    "default": 0.15,
                    "description": "Seconds of silence to retain at each edge of a pause.",
                },
            },
            ["project_path", "expected_revision"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "plan_project_edit",
        "title": "Plan project edit",
        "description": (
            "Use for a dry run, uncertain edit, or user review before committing. Applies "
            "operations in memory using stable item_ref selectors when supplied, "
            "validates with MLT, and summarizes timing changes by track. Full detail includes a snapshot and diff. Request review for a before/after frame or a short audiovisual preview of the proposed edit without saving."
        ),
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": (
                        "Required SHA-256 revision returned by inspect_project; force "
                        "is not supported by plan_project_edit."
                    ),
                },
                "operations": _operations_input_schema(),
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
                "detail": RESULT_DETAIL,
                "review": {
                    "type": "object",
                    "description": "Optional review of the unsaved plan: one common timeline frame for before/after, or an inclusive candidate range of up to 30 seconds with audio.",
                    "properties": {
                        "frame": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Zero-based frame present in both timelines.",
                        },
                        "in_frame": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "First candidate timeline frame.",
                        },
                        "out_frame": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "Last candidate timeline frame, inclusive.",
                        },
                    },
                    "oneOf": [
                        {"type": "object", "required": ["frame"], "maxProperties": 1},
                        {
                            "type": "object",
                            "required": ["in_frame", "out_frame"],
                            "maxProperties": 2,
                        },
                    ],
                    "additionalProperties": False,
                },
                "max_diff_lines": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 5000,
                    "default": 2000,
                },
            },
            ["project_path", "expected_revision", "operations"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "create_project",
        "title": "Create multitrack Shotcut project",
        "description": (
            f"Use to create a new editable Shotcut {SHOTCUT_VERSION} project. If dimensions or frame "
            "rate were not requested, probe representative source media before choosing "
            "the profile; do not treat defaults as user intent. Tracks and clips use the "
            "same shapes as add_track and add_clip."
        ),
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "width": {"type": "integer", "minimum": 16, "default": 1920},
                "height": {"type": "integer", "minimum": 16, "default": 1080},
                "fps_num": {"type": "integer", "minimum": 1, "default": 30},
                "fps_den": {"type": "integer", "minimum": 1, "default": 1},
                "notes": {"type": "string"},
                "tracks": {
                    "type": "array",
                    "maxItems": MAX_OPERATIONS,
                    "items": {
                        "type": "object",
                        "properties": {
                            field: OPERATION_FIELD_SCHEMAS[field]
                            for field in ("kind", "name")
                        },
                        "required": ["kind"],
                        "additionalProperties": False,
                    },
                },
                "clips": {
                    "type": "array",
                    "maxItems": MAX_OPERATIONS,
                    "items": {
                        "type": "object",
                        "properties": {
                            field: OPERATION_FIELD_SCHEMAS[field]
                            for field in (
                                "track",
                                "path",
                                "position_frame",
                                "mode",
                                "in_frame",
                                "out_frame",
                                "in_seconds",
                                "out_seconds",
                                "caption",
                                "image_duration_seconds",
                            )
                        },
                        "required": ["path"],
                        "additionalProperties": False,
                    },
                },
                "overwrite": {"type": "boolean", "default": False},
                "timeout_seconds": {"type": "integer", "minimum": 1, "maximum": 300},
            },
            ["project_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
    },
    {
        "name": "edit_project",
        "title": "Edit project transactionally",
        "description": (
            "Use only after inspect_project. Applies up to 500 related operations in one "
            "validated atomic write; prefer item_ref and animate_clip for robust creative "
            "batches. Pass expected_revision and re-inspect on conflicts instead of force. "
            "Summarize committed operation results, and after visual edits show a managed "
            "contact sheet or exact preview."
        ),
        "inputSchema": _edit_project_input_schema(),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
    },
    {
        "name": "list_mlt_services",
        "title": "List MLT services",
        "description": "Use when an edit needs an unfamiliar native MLT effect or transition. Lists services of one kind installed with Shotcut.",
        "inputSchema": _object_schema(
            {
                "kind": {
                    "type": "string",
                    "enum": ["filter", "transition", "producer", "consumer", "link"],
                }
            },
            ["kind"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "describe_mlt_service",
        "title": "Describe MLT service",
        "description": "Use after list_mlt_services to learn one installed service's accepted properties and local MLT metadata.",
        "inputSchema": _object_schema(
            {
                "kind": {
                    "type": "string",
                    "enum": ["filter", "transition", "producer", "consumer", "link"],
                },
                "name": {"type": "string"},
            },
            ["kind", "name"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "validate_project",
        "title": "Validate project with MLT",
        "description": (
            "Use when saved-project readiness is unknown or media/service dependencies "
            "changed before preview or render; edit_project already validates its "
            "candidate, so do not repeat this after every successful edit. Checks XML, "
            "local resources, required installed MLT services, and first-frame Melt "
            "processing. Include export to check proposed render settings without starting a job."
        ),
        "inputSchema": _object_schema(
            {
                "path": PATH,
                "detail": RESULT_DETAIL,
                "export": _export_input_schema(),
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 300,
                    "default": 30,
                },
            },
            ["path"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "render_preview",
        "title": "Render preview frame",
        "description": "Use to show or inspect one specific moment. Renders one PNG and returns its path; omit output_path for a bounded server-managed preview.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "expected_revision": PREVIEW_REVISION,
                "output_path": PATH,
                "frame": {"type": "integer", "minimum": 0, "default": 0},
                "overwrite": {"type": "boolean", "default": False},
            },
            ["project_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "diagnose_color_workflow",
        "title": "Diagnose project color workflow",
        "description": "Use for washed-out colors, HDR/SDR questions, or export compatibility. Reports normalized source color facts and supported color-workflow constraints.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "output_codec": {"type": "string"},
                "hdr10_metadata": {"type": "boolean", "default": False},
            },
            ["project_path"],
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "diagnose_missing_media",
        "title": "Find missing-media candidates",
        "description": "Use when media is missing or offline. Searches authorized roots and ranks candidates without changing the project. Apply a source mapping the user already specified; otherwise let the user choose before relinking.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "search_roots": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 8,
                    "items": PATH,
                },
                "max_depth": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 16,
                    "default": 6,
                },
                "max_files": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 20000,
                    "default": 5000,
                },
                "max_candidates_per_resource": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 10,
                },
                "max_hash_bytes": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 1073741824,
                    "default": 268435456,
                },
                "max_probe_candidates": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 256,
                    "default": 128,
                },
                "timeout_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 120,
                    "default": 30,
                },
                "visual_output_path": PATH,
                "visual_columns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 4,
                },
                "visual_cell_width": {
                    "type": "integer",
                    "minimum": 64,
                    "maximum": 1920,
                    "default": 320,
                },
                "overwrite_visual": {"type": "boolean", "default": False},
            },
            ["project_path", "search_roots"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "render_review_clip",
        "title": "Render a short audiovisual review",
        "description": "Use to review pacing, transitions, motion or sound. Renders at most 30 seconds to a managed H.264/AAC MP4 within 1280x720, preserving aspect ratio. This temporary review is separate from final export and replaces only the previous managed review for this project; surface the playable resource or path to the user.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "in_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Inclusive first timeline frame of the review.",
                },
                "out_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Inclusive last timeline frame, at least in_frame and within the project. Selected duration must not exceed 30 seconds.",
                },
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": "Optional inspected project revision; stale revisions are rejected before rendering.",
                },
            },
            ["project_path", "in_frame", "out_frame"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
        },
    },
    {
        "name": "render_preview_batch",
        "title": "Render preview frames in batch",
        "description": "Use when exact frames are needed as separate image files. Renders up to 64 requested frames; use render_contact_sheet for one overview image.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "expected_revision": PREVIEW_REVISION,
                "requests": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": _object_schema(
                        {
                            "frame": {"type": "integer", "minimum": 0},
                            "output_path": PATH,
                        },
                        ["frame", "output_path"],
                    ),
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["project_path", "requests"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "render_source_contact_sheet",
        "title": "Compare source footage",
        "description": "Compare local images and video moments before editing, without a project. Returns one managed sheet with paths, timestamps and skipped sources. Use render_contact_sheet to see the edited timeline.",
        "inputSchema": _object_schema(
            {
                "requests": {
                    "type": "array",
                    "description": "Up to 64 total source frames. Each request accepts a timestamp or a sample count. Default is the first frame.",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": {
                        "maxProperties": 2,
                        **_object_schema(
                            {
                                "path": {
                                    "type": "string",
                                    "description": "Authorized image or video file, for example from discover_media.",
                                },
                                "time_seconds": {
                                    "type": "number",
                                    "minimum": 0,
                                    "description": "Exact time in seconds from the source start. Omit with samples.",
                                },
                                "samples": {
                                    "type": "integer",
                                    "minimum": 1,
                                    "maximum": 12,
                                    "description": "Number of evenly distributed samples from this source. Omit with time_seconds.",
                                },
                            },
                            ["path"],
                        ),
                    },
                },
                "columns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 4,
                },
                "cell_width": {
                    "type": "integer",
                    "minimum": 64,
                    "maximum": 1920,
                    "default": 320,
                },
            },
            ["requests"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
        },
    },
    {
        "name": "render_contact_sheet",
        "title": "Render a contact sheet",
        "description": "Use for 'show me the edit', visual review, or a timeline overview. Sample the timeline, cuts or markers, or give exact frames for one image. The default is 12 evenly spaced frames. Omit output_path for managed output.",
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "expected_revision": PREVIEW_REVISION,
                "output_path": PATH,
                "sampling": {
                    "type": "string",
                    "enum": ["even", "cuts", "markers"],
                    "default": "even",
                    "description": "Sample evenly, at visual edit boundaries, or at marker starts. Includes the preceding frame when space allows. Omit with explicit frames.",
                },
                "in_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "First frame for sampling, inclusive. Defaults to 0. Omit with frames.",
                },
                "out_frame": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "Last frame for sampling, inclusive. Defaults to the timeline end. Omit with frames.",
                },
                "frames": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 64,
                    "items": {"type": "integer", "minimum": 0},
                },
                "sample_count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 64,
                    "default": 12,
                },
                "columns": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 8,
                    "default": 4,
                },
                "cell_width": {
                    "type": "integer",
                    "minimum": 64,
                    "maximum": 1920,
                    "default": 320,
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["project_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "detect_hardware_encoders",
        "title": "Detect usable hardware encoders",
        "description": "Use when choosing or troubleshooting hardware export. Lists advertised FFmpeg encoders and smoke-tests OS-appropriate candidates.",
        "inputSchema": _object_schema(
            {"refresh": {"type": "boolean", "default": False}}
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "open_in_shotcut",
        "title": "Open in Shotcut",
        "description": "Use only when the user asks to open the GUI. Opens a project, media file, or folder in Shotcut; MCP edits do not require this.",
        "inputSchema": _object_schema(
            {"path": PATH, "fullscreen": {"type": "boolean", "default": False}},
            ["path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
    },
    {
        "name": "start_render",
        "title": "Start render",
        "description": "Use only after the user explicitly requests export or approves a preflight summary of project, output, preset, range or duration, and overwrite behavior; never infer export from edit completion, and do not ask twice after an explicit request. Starts one revision-bound durable render and exact editable project snapshot; pass expected_revision when known and monitor job_id with render_status.",
        "inputSchema": _start_render_input_schema(),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
    },
    {
        "name": "export_marker_chapters",
        "title": "Export marker chapters",
        "description": (
            "Use to create Shotcut-compatible chapter text from point markers. "
            "Optionally includes range markers or selected marker colors and atomically "
            "protects an existing output."
        ),
        "inputSchema": _object_schema(
            {
                "project_path": PATH,
                "output_path": PATH,
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": (
                        "Optional SHA-256 revision returned by inspect_project. When "
                        "supplied, export fails if the project has changed."
                    ),
                },
                "include_range_markers": {"type": "boolean", "default": False},
                "colors": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 16,
                    "items": {"type": "string", "pattern": "^#[0-9A-Fa-f]{6}$"},
                },
                "overwrite": {"type": "boolean", "default": False},
            },
            ["project_path", "output_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "render_status",
        "title": "Get render status",
        "description": "Poll a known job_id until terminal and report meaningful status, progress or ETA changes. Present both artifacts only when delivery_complete=true. A completed job can lose its original output. Check status_note or use list_render_jobs for an unknown id.",
        "inputSchema": _object_schema({"job_id": {"type": "string"}}, ["job_id"]),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "list_render_jobs",
        "title": "List render history",
        "description": "Use for 'the latest render', render history, or when job_id is unknown. Returns bounded newest-first durable summaries.",
        "inputSchema": _object_schema(
            {
                "status": {
                    "type": "string",
                    "enum": [
                        "queued",
                        "running",
                        "cancelled",
                        "completed",
                        "failed",
                        "orphaned",
                        "promotion_failed",
                    ],
                },
                "cursor": {"type": "string", "pattern": "^[0-9a-f]{32}$"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                },
            }
        ),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "cancel_render",
        "title": "Cancel render",
        "description": "Use only when the user asks to stop an active render. Requests supervised cancellation, including after an MCP restart.",
        "inputSchema": _object_schema({"job_id": {"type": "string"}}, ["job_id"]),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": True,
        },
    },
    {
        "name": "list_project_backups",
        "title": "List project backups",
        "description": "Use before undo or recovery. Lists only backups owned by this project, including paths, revisions, sizes, and timestamps.",
        "inputSchema": _object_schema({"project_path": PATH}, ["project_path"]),
        "annotations": _READ_ONLY_ANNOTATIONS.copy(),
    },
    {
        "name": "restore_project_backup",
        "title": "Restore project backup",
        "description": "Use after list_project_backups and authorization to restore the selected backup; an explicit request identifying that backup is sufficient. Validates and atomically restores it while backing up the current project; pass the current expected_revision unless force=true was explicitly authorized.",
        "inputSchema": _revision_guarded_input_schema(
            {
                "project_path": PATH,
                "backup_path": PATH,
                "expected_revision": {
                    "type": "string",
                    "pattern": "^[0-9a-f]{64}$",
                    "description": (
                        "SHA-256 revision returned by inspect_project. Required unless "
                        "force=true was explicitly authorized."
                    ),
                },
                "force": {"type": "boolean", "default": False},
            },
            ["project_path", "backup_path"],
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
    },
]

PARAMETER_DESCRIPTIONS: dict[str, str] = {
    "path": "Existing authorized local project, media, folder, or backup path.",
    "project_path": "Existing authorized Shotcut .mlt or .xml project path, except when create_project creates it.",
    "output_path": "Authorized destination path. Omit only for single-frame or contact-sheet previews to use bounded managed output.",
    "operation": "Edit operation whose complete schema and example should be returned.",
    "expected_revision": "SHA-256 revision returned by inspect_project; the tool schema states whether it is required.",
    "operations": "One or more related edit operations. Query shotcut_capabilities for unfamiliar operation schemas.",
    "timeout_seconds": "Bounded timeout for local MLT processing.",
    "analyzers": "Quality checks to run; defaults to every analyzer supported by this tool.",
    "start_seconds": "Optional media offset in seconds where analysis begins.",
    "duration_seconds": "Optional bounded media duration in seconds to analyze.",
    "audio_stream_index": "Optional global FFprobe stream index for the audio checks.",
    "video_stream_index": "Optional global FFprobe stream index for the video checks.",
    "silence_threshold_db": "Audio level in dB at or below which a segment counts as silence.",
    "silence_min_duration_seconds": "Minimum continuous silence duration to report.",
    "black_min_duration_seconds": "Minimum continuous black-frame duration to report.",
    "black_pixel_threshold": "Per-pixel luminance threshold used by FFmpeg blackdetect.",
    "black_picture_threshold": "Fraction of qualifying dark pixels required for a black frame.",
    "freeze_min_duration_seconds": "Minimum continuous frozen-video duration to report.",
    "freeze_noise_db": "Frame-difference tolerance in dB used by FFmpeg freezedetect.",
    "dual_mono": "Measure mono input as dual-mono when computing EBU R128 loudness.",
    "max_intervals": "Maximum structured intervals retained per analyzer.",
    "max_diff_lines": "Maximum unified-diff lines returned by a dry run; zero suppresses diff text.",
    "width": "Project or contact-sheet width in pixels, depending on the tool.",
    "height": "Project height in pixels.",
    "fps_num": "Project frame-rate numerator.",
    "fps_den": "Project frame-rate denominator.",
    "notes": "Initial project notes.",
    "tracks": "Initial tracks using add_track fields. V1 already exists. Supply at most 500 tracks and clips combined.",
    "clips": "Initial clips using add_clip fields; track defaults to V1.",
    "overwrite": "Replace an existing destination only when the user explicitly authorized it.",
    "force": "Ignore the caller's expected_revision only with explicit authorization. Concurrent changes during the edit still cause a conflict.",
    "kind": "MLT service kind to list or describe.",
    "name": "Exact service name returned by list_mlt_services.",
    "frame": "Zero-based project frame to render.",
    "output_codec": "Optional intended export codec used to assess color compatibility.",
    "hdr10_metadata": "Whether the intended export requires HDR10 metadata.",
    "search_roots": "One to eight authorized roots searched for missing-media candidates.",
    "max_depth": "Maximum directory depth below each search root.",
    "max_files": "Maximum files examined across all search roots.",
    "max_candidates_per_resource": "Maximum ranked candidates returned for each missing resource.",
    "max_hash_bytes": "Total bytes available for Shotcut hash verification across all search roots. Zero disables hashing.",
    "max_probe_candidates": "Maximum candidates inspected with FFprobe.",
    "visual_output_path": "Optional PNG/JPEG destination for a sheet of up to 64 distinct missing-media candidates.",
    "visual_columns": "Columns in the optional missing-media candidate sheet.",
    "visual_cell_width": "Width of each optional missing-media candidate cell in pixels.",
    "overwrite_visual": "Replace an existing candidate sheet only with explicit authorization.",
    "requests": "Exact frame/output-path pairs; every output path must be unique.",
    "frames": "Exact frames for the contact sheet. When present, sample_count is ignored.",
    "sample_count": "Maximum cells to sample (default 12). Cuts and markers may yield fewer. Ignored with explicit frames.",
    "columns": "Number of contact-sheet columns.",
    "cell_width": "Width of each contact-sheet cell in pixels.",
    "refresh": "Ignore cached encoder results and run smoke tests again.",
    "fullscreen": "Ask Shotcut to open fullscreen.",
    "preset": "Named safe export preset returned by shotcut_capabilities.",
    "consumer_properties": "Up to 50 scalar MLT avformat properties. Safe names are allowlisted unless the administrator enables unsafe properties; prefer a named preset.",
    "include_range_markers": "Include Shotcut range markers as chapters; point markers are included by default.",
    "colors": "Optional marker-color allowlist using Shotcut #RRGGBB values.",
    "job_id": "Durable render identifier returned by start_render or list_render_jobs.",
    "status": "Optional render state filter.",
    "cursor": "Opaque cursor returned by the preceding render-history page.",
    "limit": "Maximum render summaries returned.",
    "backup_path": "Exact backup path returned by list_project_backups for this project.",
    "op": "Edit operation name.",
}


def _describe_input_schema(schema: JsonSchema) -> None:
    properties = schema.get("properties")
    if isinstance(properties, dict):
        for name, child in properties.items():
            description = PARAMETER_DESCRIPTIONS.get(name)
            if description and (
                "description" not in child
                or child.get("description") == PATH["description"]
            ):
                child["description"] = description
            _describe_input_schema(child)
    items = schema.get("items")
    if isinstance(items, dict):
        _describe_input_schema(items)


for tool in TOOLS:
    # Every operation is confined to local/private state. Even when an
    # administrator permits network media reads, these tools never publish or
    # mutate publicly visible internet state.
    tool["annotations"]["openWorldHint"] = False
    described_schema = clone_schema(tool["inputSchema"])
    _describe_input_schema(described_schema)
    tool["inputSchema"] = described_schema
    tool["outputSchema"] = structured_output_schema(
        OUTPUT_SCHEMAS[tool["name"]], tool["name"]
    )


HANDLERS: dict[str, Callable[[dict[str, object]], Mapping[str, object]]] = {
    "shotcut_status": lambda _: status(),
    "shotcut_doctor": lambda _: compatibility_doctor(),
    "shotcut_capabilities": capabilities,
    "discover_media": discover_media,
    "probe_media": lambda arguments: dict(
        summarize_media(expand_path(arguments.get("path", "")))
    ),
    "analyze_media_quality": lambda arguments: analyze_media_quality(
        expand_path(arguments.get("path", "")), arguments
    ),
    "inspect_project": inspect_project,
    "diagnose_color_workflow": diagnose_color_workflow,
    "diagnose_missing_media": diagnose_missing_media,
    "plan_silence_cuts": plan_silence_cuts,
    "plan_project_edit": plan_project_edit,
    "create_project": create_project,
    "edit_project": edit_project,
    "list_mlt_services": lambda arguments: list_services(arguments.get("kind", "")),
    "describe_mlt_service": lambda arguments: describe_service(
        arguments.get("kind", ""), arguments.get("name", "")
    ),
    "validate_project": validate_project,
    "render_preview": render_preview_tool,
    "render_review_clip": render_review_clip,
    "render_preview_batch": render_preview_batch_tool,
    "render_source_contact_sheet": render_source_contact_sheet,
    "render_contact_sheet": render_project_contact_sheet,
    "detect_hardware_encoders": lambda arguments: detect_hardware_encoders(
        arguments.get("refresh", False)
    ),
    "open_in_shotcut": open_in_shotcut_tool,
    "start_render": start_render,
    "export_marker_chapters": export_marker_chapters,
    "render_status": lambda arguments: render_status(arguments.get("job_id", "")),
    "list_render_jobs": list_render_jobs,
    "cancel_render": lambda arguments: cancel_render(arguments.get("job_id", "")),
    "list_project_backups": list_backups_tool,
    "restore_project_backup": restore_backup,
}
