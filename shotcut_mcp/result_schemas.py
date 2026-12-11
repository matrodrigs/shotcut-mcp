from __future__ import annotations

import copy

from .edit_contracts import OP_NAMES
from .protocol import JsonSchema

PROJECT_COMMIT_FIELDS = {
    "create_project": "created",
    "edit_project": "edited",
    "restore_project_backup": "restored",
}


def clone_schema(schema: JsonSchema) -> JsonSchema:
    """Clone each child separately so reused schema fields cannot share mutations."""
    result = copy.deepcopy(schema)
    properties = schema.get("properties")
    if properties is not None:
        result["properties"] = {
            name: clone_schema(child) for name, child in properties.items()
        }
    items = schema.get("items")
    if items is not None:
        result["items"] = clone_schema(items)
    return result


def _result_schema(
    properties: dict[str, JsonSchema] | None = None,
    required: list[str] | None = None,
    *,
    additional_properties: bool = True,
) -> JsonSchema:
    result: JsonSchema = {
        "type": "object",
        "properties": properties or {},
        "additionalProperties": additional_properties,
    }
    stable_fields = list(properties or {}) if required is None else required
    if stable_fields:
        result["required"] = stable_fields
    return result


def _output_object(
    properties: dict[str, JsonSchema],
    required: list[str] | None = None,
    *,
    additional_properties: bool = False,
    description: str | None = None,
) -> JsonSchema:
    result = _result_schema(
        properties,
        required,
        additional_properties=additional_properties,
    )
    if description:
        result["description"] = description
    return result


def _output_array(items: JsonSchema, description: str) -> JsonSchema:
    return {"type": "array", "items": items, "description": description}


STRING: JsonSchema = {"type": "string"}
INTEGER: JsonSchema = {"type": "integer"}
BOOLEAN: JsonSchema = {"type": "boolean"}
NULLABLE_STRING: JsonSchema = {"type": ["string", "null"]}
NULLABLE_INTEGER: JsonSchema = {"type": ["integer", "null"]}
NULLABLE_NUMBER: JsonSchema = {"type": ["number", "null"]}

ERROR_OUTPUT_PROPERTIES: dict[str, JsonSchema] = {
    "error": {"type": "string", "description": "Human-readable failure summary."},
    "error_type": {
        "type": "string",
        "description": "Stable Python exception family retained for compatibility.",
    },
    "error_code": {
        "type": "string",
        "description": "Stable machine-readable Shotcut MCP error code.",
    },
    "recoverable": {
        "type": "boolean",
        "description": "Whether the caller can take a safe corrective action.",
    },
    "recommended_action": {
        "type": "string",
        "description": "Machine-readable next action for the caller.",
    },
    "recommended_tool": {
        "type": ["string", "null"],
        "description": "MCP tool to call next when one action is preferred.",
    },
    "details": {
        "type": "object",
        "description": "Bounded structured context specific to the error code.",
        "additionalProperties": {},
    },
    "expected_revision": NULLABLE_STRING,
    "current_revision": NULLABLE_STRING,
}
ERROR_OUTPUT_REQUIRED = [
    "error",
    "error_type",
    "error_code",
    "recoverable",
    "recommended_action",
    "recommended_tool",
    "details",
]


def structured_output_schema(
    success_schema: JsonSchema, tool_name: str = ""
) -> JsonSchema:
    """Publish one object contract that accepts either success or tool-error data."""

    result = clone_schema(success_schema)
    properties = result.setdefault("properties", {})
    if not isinstance(properties, dict):
        raise ValueError("Tool output schemas must publish object properties.")
    properties.update(
        {name: clone_schema(field) for name, field in ERROR_OUTPUT_PROPERTIES.items()}
    )
    success_required = result.pop("required", [])
    if not isinstance(success_required, list) or not success_required:
        raise ValueError("Tool success output schemas must require stable fields.")
    success: JsonSchema = {"required": success_required}
    result["oneOf"] = [success, {"required": list(ERROR_OUTPUT_REQUIRED)}]
    if "expected_revision" in success_required:
        success["properties"] = {"expected_revision": STRING.copy()}
    if tool_name == "render_status":
        success["oneOf"] = [
            {
                "properties": {
                    "delivery_complete": {"enum": [False]},
                    "artifacts": {"maxItems": 0},
                }
            },
            {
                "required": ["editable_project_path"],
                "properties": {
                    "delivery_complete": {"enum": [True]},
                    "status": {"enum": ["completed"]},
                    "output_exists": {"enum": [True]},
                    "editable_project_exists": {"enum": [True]},
                    "editable_project_path": STRING.copy(),
                    "rendered_project_revision": STRING.copy(),
                    "artifacts": {
                        "minItems": 2,
                        "maxItems": 2,
                        "not": {
                            "anyOf": [
                                {"items": {"properties": {"kind": {"enum": [kind]}}}}
                                for kind in RENDER_ARTIFACT_KINDS
                            ]
                        },
                    },
                },
            },
        ]
    if tool_name in {"plan_project_edit", "validate_project"}:
        properties["detail"] = {"type": "string", "enum": ["summary", "full"]}
        properties["result_truncated"] = {
            "type": "boolean",
            "description": "Full details exceeded the response budget. This read-only call did not change the saved project.",
        }
        success["properties"] = {"detail": {"enum": ["full"]}}
        required = (
            [
                "planned",
                "changed",
                "base_revision",
                "prospective_revision",
                "validation",
                "changes",
            ]
            if tool_name == "plan_project_edit"
            else [
                "revision",
                "valid",
                "ready",
                "resource_count",
                "missing_count",
                "duration_frames",
            ]
        )
        result["oneOf"].append(
            {
                "required": ["detail", *required],
                "properties": {"detail": {"enum": ["summary"]}},
            }
        )
        if tool_name == "validate_project":
            properties["export"] = EXPORT_CHECK_SCHEMA
    committed_field = PROJECT_COMMIT_FIELDS.get(tool_name)
    if committed_field:
        properties["result_truncated"] = {
            "type": "boolean",
            "description": "True means the project change committed but details were omitted to fit the MCP response budget. Do not retry the mutation; inspect the returned revision.",
        }
        success["properties"] = {"result_truncated": {"enum": [False]}}
        if "project" in success_required:
            success_required.remove("project")
            properties["detail"] = {"type": "string", "enum": ["summary"]}
            success["oneOf"] = [{"required": ["project"]}, {"required": ["detail"]}]
        result["oneOf"].append(
            {
                "required": [
                    committed_field,
                    "revision",
                    "result_truncated",
                    "recommended_tool",
                ],
                "properties": {
                    committed_field: {"enum": [True]},
                    "result_truncated": {"enum": [True]},
                },
            }
        )
    return result


PROPERTY_BAG_SCHEMA: JsonSchema = {
    "type": "object",
    "description": "Decoded MLT properties keyed by property name.",
    "additionalProperties": {"type": ["string", "number", "boolean", "null"]},
}
FILTER_OUTPUT_SCHEMA = _output_object(
    {
        "filter_index": {
            "type": "integer",
            "minimum": 0,
            "description": "Zero-based filter index on its host.",
        },
        "filter_id": {
            "type": ["string", "null"],
            "description": "Stable MLT filter id, when present.",
        },
        "service": {
            "type": ["string", "null"],
            "description": "Native MLT filter service name.",
        },
        "shotcut_filter": {
            "type": ["string", "null"],
            "description": "Shotcut filter identifier, when present.",
        },
        "enabled": {"type": "boolean", "description": "Whether the filter is enabled."},
        "properties": PROPERTY_BAG_SCHEMA,
    },
    description="Filter summary returned by inspect_project.",
)
TIMELINE_ITEM_OUTPUT_SCHEMA = _output_object(
    {
        "item_index": {
            "type": "integer",
            "minimum": 0,
            "description": "Zero-based item index within the track.",
        },
        "item_ref": {
            "type": ["string", "null"],
            "description": (
                "Opaque occurrence reference scoped to this project revision; null for gaps."
            ),
        },
        "type": {
            "type": "string",
            "enum": ["clip", "gap", "transition"],
            "description": "Timeline item kind.",
        },
        "start_frame": {
            "type": "integer",
            "minimum": 0,
            "description": "Inclusive zero-based project start frame.",
        },
        "duration_frames": {
            "type": "integer",
            "minimum": 0,
            "description": "Timeline duration in frames.",
        },
        "end_frame": {
            "type": "integer",
            "minimum": -1,
            "description": "Inclusive zero-based project end frame.",
        },
        "producer_id": {
            "type": ["string", "null"],
            "description": "Referenced MLT producer id for an entry.",
        },
        "in_frame": {
            "type": "integer",
            "minimum": 0,
            "description": "Inclusive source in frame for an entry.",
        },
        "out_frame": {
            "type": ["integer", "null"],
            "minimum": 0,
            "description": "Inclusive source out frame for an entry.",
        },
        "resource": {
            "type": ["string", "null"],
            "description": "Stored media resource for an entry.",
        },
        "caption": {
            "type": ["string", "null"],
            "description": "Shotcut clip caption, when present.",
        },
        "filters": _output_array(
            FILTER_OUTPUT_SCHEMA,
            "Clip-local filters in host order.",
        ),
    },
    [
        "item_index",
        "item_ref",
        "type",
        "start_frame",
        "duration_frames",
        "end_frame",
    ],
    description="One gap, transition, or clip entry in a project track.",
)
TRACK_OUTPUT_SCHEMA = _output_object(
    {
        "track_id": {"type": "string", "description": "Stable MLT playlist id."},
        "name": {"type": "string", "description": "Shotcut track name."},
        "kind": {
            "type": "string",
            "enum": ["video", "audio"],
            "description": "Shotcut track kind.",
        },
        "xml_index": {
            "type": "integer",
            "minimum": 0,
            "description": "Zero-based track index in the main tractor.",
        },
        "duration_frames": {
            "type": "integer",
            "minimum": 0,
            "description": "Track duration in project frames.",
        },
        "properties": PROPERTY_BAG_SCHEMA,
        "filters": _output_array(
            FILTER_OUTPUT_SCHEMA,
            "Track-level filters in host order.",
        ),
        "items": _output_array(
            TIMELINE_ITEM_OUTPUT_SCHEMA,
            "Timeline items in playback order.",
        ),
    },
    description="Project track and its ordered timeline contents.",
)
MARKER_OUTPUT_SCHEMA = _output_object(
    {
        "marker_id": {
            "type": ["string", "null"],
            "description": "Marker id used by update, remove, chapter, and render tools.",
        },
        "text": {
            "type": ["string", "null"],
            "description": "Marker label.",
        },
        "start_frame": {
            "type": ["integer", "null"],
            "minimum": 0,
            "description": "Inclusive zero-based project start frame.",
        },
        "end_frame": {
            "type": ["integer", "null"],
            "minimum": 0,
            "description": (
                "Exclusive zero-based marker end frame. A value equal to start_frame "
                "identifies a point marker."
            ),
        },
        "color": {
            "type": ["string", "null"],
            "description": "Shotcut marker color in #RRGGBB form.",
        },
    },
    description="Shotcut point or range marker.",
)
SUBTITLE_OUTPUT_SCHEMA = _output_object(
    {
        "name": {"type": ["string", "null"], "description": "Subtitle track name."},
        "language": {
            "type": ["string", "null"],
            "description": "Subtitle language code, when present.",
        },
        "srt": {
            "type": ["string", "null"],
            "description": "Stored SRT subtitle text.",
        },
    },
    description="Editable Shotcut subtitle feed.",
)
EXPECTED_MEDIA_OUTPUT_SCHEMA = _output_object(
    {
        "duration_seconds": {
            "type": ["number", "null"],
            "minimum": 0,
            "description": "Expected media duration in seconds.",
        },
        "width": {
            "type": ["string", "null"],
            "description": "Expected media width from MLT metadata.",
        },
        "height": {
            "type": ["string", "null"],
            "description": "Expected media height from MLT metadata.",
        },
    },
    description="Media facts retained in the project for missing-resource matching.",
)
RESOURCE_OUTPUT_SCHEMA = _output_object(
    {
        "reference_id": {
            "type": "string",
            "description": "Stable owner-and-property reference identifier.",
        },
        "owner_id": {
            "type": ["string", "null"],
            "description": "MLT element id that owns the resource.",
        },
        "owner_tag": {"type": "string", "description": "Owning MLT element tag."},
        "property": {"type": "string", "description": "Resource property name."},
        "resource": {
            "type": "string",
            "description": "Resource value stored in the project.",
        },
        "decoded_resource": {
            "type": "string",
            "description": "Decoded resource value before path resolution.",
        },
        "resolved_path": {
            "type": ["string", "null"],
            "description": "Canonical local path when the resource is path-like.",
        },
        "exists": {
            "type": ["boolean", "null"],
            "description": "Whether the resolved local resource exists.",
        },
        "shotcut_hash": {
            "type": ["string", "null"],
            "description": "Shotcut media hash retained for relinking.",
        },
        "expected_media": EXPECTED_MEDIA_OUTPUT_SCHEMA,
    },
    description="One media or data resource referenced by the project.",
)
LINK_OUTPUT_SCHEMA = _output_object(
    {
        "link_id": {
            "type": ["string", "null"],
            "description": "Stable MLT link id, when present.",
        },
        "service": {
            "type": ["string", "null"],
            "description": "Native MLT link service.",
        },
        "properties": PROPERTY_BAG_SCHEMA,
    },
    description="MLT link summary.",
)
COLOR_WORKFLOW_OUTPUT_SCHEMA = _output_object(
    {
        "processing_mode": {
            "type": "string",
            "description": "Shotcut processing mode.",
        },
        "color_transfer": {
            "type": ["string", "null"],
            "description": "Project transfer characteristic.",
        },
        "colorspace": {
            "type": ["string", "null"],
            "description": "Project MLT colorspace value.",
        },
        "dynamic_range": {
            "type": "string",
            "enum": ["sdr", "hlg", "pq"],
            "description": "Normalized project dynamic range.",
        },
    },
    description="Normalized Shotcut project color workflow.",
)
COUNT_NAMES = [
    "producer",
    "chain",
    "playlist",
    "tractor",
    "filter",
    "transition",
    "link",
]
COUNTS_OUTPUT_SCHEMA = _output_object(
    {
        name: {
            "type": "integer",
            "minimum": 0,
            "description": f"Number of {name} elements in the project.",
        }
        for name in COUNT_NAMES
    },
    COUNT_NAMES,
    description="Counts of important MLT element kinds.",
)
PROFILE_OUTPUT_SCHEMA: JsonSchema = {
    "type": "object",
    "properties": {
        "fps": {
            "type": "number",
            "minimum": 0,
            "description": "Computed project frames per second.",
        }
    },
    "required": ["fps"],
    "additionalProperties": True,
    "description": "MLT profile attributes plus computed fps.",
}

PATH_POLICY_OUTPUT_SCHEMA = _output_object(
    {
        "allowed_roots": {
            "type": ["array", "null"],
            "items": STRING,
            "description": "Configured authorized data roots, or null when unrestricted.",
        },
        "require_absolute_paths": BOOLEAN,
        "unsafe_consumer_properties": BOOLEAN,
        "allow_network_resources": BOOLEAN,
    },
    description="Effective server path and resource policy.",
)
EXECUTABLE_OUTPUT_SCHEMA = _output_object(
    {
        "found": BOOLEAN,
        "path": NULLABLE_STRING,
        "version": NULLABLE_STRING,
        "version_error": NULLABLE_STRING,
    },
    description="Executable discovery and version result.",
)
MELT_OUTPUT_SCHEMA = _output_object(
    {
        **EXECUTABLE_OUTPUT_SCHEMA["properties"],
        "repository_ready": BOOLEAN,
        "repository_error": NULLABLE_STRING,
    },
    [
        "found",
        "path",
        "version",
        "version_error",
        "repository_ready",
        "repository_error",
    ],
    description="Melt discovery, version, and repository readiness.",
)
VALIDATION_OUTPUT_SCHEMA = _output_object(
    {
        "valid": {
            "type": "boolean",
            "description": (
                "Whether local Melt processed the first project frame successfully."
            ),
        },
        "return_code": {
            "type": "integer",
            "description": "Local Melt process exit code.",
        },
        "diagnostic": {
            "type": ["string", "null"],
            "description": "Bounded Melt diagnostic output, when present.",
        },
    },
    description="Result of processing the project with local Melt.",
)
PROJECT_RESOURCE_CHECK_OUTPUT_SCHEMA = _output_object(
    {
        "status": {"type": "string", "enum": ["passed", "failed"]},
        "checked_count": {"type": "integer", "minimum": 0},
        "missing_resources": _output_array(
            STRING, "Distinct unresolved local resource paths."
        ),
    },
    description="Local resource readiness for this project.",
)
SERVICE_NAME_MAP_OUTPUT_SCHEMA: JsonSchema = {
    "type": "object",
    "additionalProperties": _output_array(
        STRING, "MLT service names for one service kind."
    ),
}
PROJECT_SERVICE_CHECK_OUTPUT_SCHEMA = _output_object(
    {
        "status": {
            "type": "string",
            "enum": ["passed", "failed", "unavailable"],
        },
        "required": SERVICE_NAME_MAP_OUTPUT_SCHEMA,
        "missing": SERVICE_NAME_MAP_OUTPUT_SCHEMA,
        "errors": {"type": "object", "additionalProperties": STRING},
    },
    description="Installed MLT service readiness for this project.",
)
PROJECT_READINESS_CHECKS_OUTPUT_SCHEMA = _output_object(
    {
        "resources": PROJECT_RESOURCE_CHECK_OUTPUT_SCHEMA,
        "mlt_services": PROJECT_SERVICE_CHECK_OUTPUT_SCHEMA,
    },
    description="Independent project dependency checks.",
)
OPERATION_RESULT_OUTPUT_SCHEMA = _output_object(
    {
        "warnings": _output_array(STRING, "Temporary source warnings."),
        "op": {
            "type": "string",
            "enum": OP_NAMES,
            "description": "Operation that produced this result.",
        },
    },
    ["op"],
    additional_properties=True,
    description="Operation-specific result; identifiers are suitable for later edits.",
)
INITIAL_OPERATION_RESULT_OUTPUT_SCHEMA = _output_object(
    {
        "warnings": _output_array(STRING, "Temporary source warnings."),
        "track_id": STRING,
        "name": STRING,
        "kind": STRING,
        "producer_id": NULLABLE_STRING,
        "duration_frames": INTEGER,
    },
    ["track_id"],
    description="Result of one initial add_track or add_clip operation.",
)
PLAN_REVIEW_OUTPUT_SCHEMA: JsonSchema = {
    "type": ["object", "null"],
    "properties": {
        "created": BOOLEAN,
        "path": STRING,
        "uri": STRING,
        "size_bytes": INTEGER,
        "mime_type": STRING,
        "frame": INTEGER,
        "order": {"type": "array", "items": STRING},
        "in_frame": INTEGER,
        "out_frame": INTEGER,
    },
    "required": ["created", "path", "uri", "mime_type", "size_bytes"],
}


MEDIA_STREAM_OUTPUT_SCHEMA = _output_object(
    {
        "index": NULLABLE_INTEGER,
        "type": NULLABLE_STRING,
        "codec": NULLABLE_STRING,
        "duration_seconds": NULLABLE_NUMBER,
        "width": NULLABLE_INTEGER,
        "height": NULLABLE_INTEGER,
        "pixel_format": NULLABLE_STRING,
        "pixel_bit_depth": NULLABLE_INTEGER,
        "color_primaries": NULLABLE_STRING,
        "color_transfer": NULLABLE_STRING,
        "color_space": NULLABLE_STRING,
        "color_range": NULLABLE_STRING,
        "dynamic_range": NULLABLE_STRING,
        "display_width": NULLABLE_INTEGER,
        "display_height": NULLABLE_INTEGER,
        "rotation_degrees": NULLABLE_NUMBER,
        "frame_rate": NULLABLE_NUMBER,
        "sample_rate": NULLABLE_NUMBER,
        "channels": NULLABLE_INTEGER,
        "channel_layout": NULLABLE_STRING,
    },
    ["index", "type", "codec", "duration_seconds"],
    description="Normalized FFprobe stream facts; media-kind fields are optional.",
)
MEDIA_SUMMARY_PROPERTIES = {
    "warnings": _output_array(STRING, "Temporary source warnings."),
    "path": STRING,
    "size_bytes": INTEGER,
    "duration_seconds": NULLABLE_NUMBER,
    "format": NULLABLE_STRING,
    "bit_rate": NULLABLE_NUMBER,
    "streams": _output_array(
        MEDIA_STREAM_OUTPUT_SCHEMA,
        "Normalized audio, video, subtitle, and data streams.",
    ),
    "error": STRING,
}
MEDIA_SUMMARY_OUTPUT_SCHEMA = _output_object(
    MEDIA_SUMMARY_PROPERTIES,
    ["path", "size_bytes", "duration_seconds", "format", "bit_rate", "streams"],
    description="Normalized media summary.",
)
MEDIA_OR_ERROR_OUTPUT_SCHEMA = _output_object(
    MEDIA_SUMMARY_PROPERTIES,
    ["path"],
    description="Normalized media summary, or a bounded probe error.",
)
ISSUE_OUTPUT_SCHEMA = _output_object(
    {"severity": STRING, "code": STRING, "message": STRING},
    description="Actionable compatibility finding.",
)
PREVIEW_RESULT_OUTPUT_SCHEMA = _output_object(
    {
        "created": BOOLEAN,
        "path": STRING,
        "frame": INTEGER,
        "size_bytes": INTEGER,
        "managed_output": BOOLEAN,
        "error": STRING,
    },
    ["created", "path", "frame"],
    description="One requested preview result; failure details appear in error.",
)
CONTACT_CELL_OUTPUT_SCHEMA = _output_object(
    {"cell_index": INTEGER, "frame": INTEGER},
    description="Contact-sheet cell and its exact project frame.",
)
CHAPTER_OUTPUT_SCHEMA = _output_object(
    {
        "timecode": STRING,
        "frame": INTEGER,
        "text": STRING,
        "marker_id": NULLABLE_STRING,
    },
    description="One exported Shotcut-compatible chapter.",
)
BACKUP_OUTPUT_SCHEMA = _output_object(
    {
        "path": STRING,
        "size_bytes": INTEGER,
        "modified_at": {"type": "number"},
        "revision": STRING,
    },
    description="Project-owned backup returned by list_project_backups.",
)
RENDER_ARTIFACT_KINDS = ["rendered_media", "editable_project"]
RENDER_ARTIFACT_OUTPUT_SCHEMA = _output_object(
    {
        "kind": {
            "type": "string",
            "enum": RENDER_ARTIFACT_KINDS,
        },
        "path": STRING,
        "uri": {
            "type": "string",
            "description": "Canonical file URI for clients that support artifact links.",
        },
        "mime_type": STRING,
        "size_bytes": INTEGER,
        "revision": {
            "type": "string",
            "pattern": "^[0-9a-f]{64}$",
            "description": "Exact project revision used to create this delivery.",
        },
    },
    description="One completed render delivery artifact.",
)
RENDER_JOB_SUMMARY_OUTPUT_SCHEMA = _output_object(
    {
        "job_id": NULLABLE_STRING,
        "status": NULLABLE_STRING,
        "project_path": NULLABLE_STRING,
        "rendered_project_revision": NULLABLE_STRING,
        "editable_project_path": NULLABLE_STRING,
        "output_path": NULLABLE_STRING,
        "preset": NULLABLE_STRING,
        "in_frame": NULLABLE_INTEGER,
        "out_frame": NULLABLE_INTEGER,
        "marker_id": NULLABLE_STRING,
        "marker_text": NULLABLE_STRING,
        "total_frames": NULLABLE_INTEGER,
        "range_duration_frames": NULLABLE_INTEGER,
        "frames_completed": NULLABLE_INTEGER,
        "started_at": NULLABLE_NUMBER,
        "updated_at": NULLABLE_NUMBER,
        "finished_at": NULLABLE_NUMBER,
        "elapsed_seconds": NULLABLE_NUMBER,
        "progress_percent": NULLABLE_NUMBER,
        "current_frame": NULLABLE_INTEGER,
        "return_code": NULLABLE_INTEGER,
        "output_size_bytes": NULLABLE_INTEGER,
        "average_fps": NULLABLE_NUMBER,
        "status_note": NULLABLE_STRING,
    },
    description="Bounded durable render-job history summary.",
)
HARDWARE_CANDIDATE_OUTPUT_SCHEMA = _output_object(
    {
        "codec": STRING,
        "encoder": STRING,
        "state": STRING,
        "diagnostic": NULLABLE_STRING,
    },
    description="One advertised encoder and its smoke-test state.",
)
HARDWARE_SUGGESTION_OUTPUT_SCHEMA = _output_object(
    {
        "verified_hardware": _output_array(
            STRING, "Hardware encoders that passed the smoke test."
        ),
        "recommended": STRING,
        "software_fallback": STRING,
    },
    description="Recommendation for one codec family.",
)
RUNTIME_STACK_OUTPUT_SCHEMA = _output_object(
    {"shotcut": STRING, "mlt": STRING},
    description="An exact Shotcut and MLT version pair.",
)
TESTED_STACKS_OUTPUT_SCHEMA = _output_array(
    RUNTIME_STACK_OUTPUT_SCHEMA,
    "Exact runtime pairs covered by Windows / Python 3.10 integration tests; other pairs are untested.",
)
MLT_SERVICE_CHECK_OUTPUT_SCHEMA = _output_object(
    {
        "passed": BOOLEAN,
        "expected": STRING,
        "detected": NULLABLE_STRING,
        "error": NULLABLE_STRING,
        "preferred_service": STRING,
        "services": {
            "type": "object",
            "additionalProperties": {
                "type": "object",
                "properties": {
                    "kind": STRING,
                    "name": STRING,
                    "available": BOOLEAN,
                    "metadata": NULLABLE_STRING,
                    "error": STRING,
                },
                "required": ["available"],
                "additionalProperties": False,
            },
        },
        "note": STRING,
    },
    ["passed"],
    description=(
        "One compatibility check. Version passed means the individual version is listed; "
        "the overall status also requires a tested pair and passing runtime checks."
    ),
)
QUALITY_ANALYZER_CAPABILITY_OUTPUT_SCHEMA = _output_object(
    {
        "filter": STRING,
        "stream_type": {"type": "string", "enum": ["audio", "video"]},
        "available": BOOLEAN,
        "error": NULLABLE_STRING,
    },
    description="Availability of one FFmpeg-backed quality analyzer.",
)
OPERATION_DESCRIPTOR_OUTPUT_SCHEMA = _output_object(
    {
        "required": _output_array(STRING, "Required operation fields."),
        "optional": _output_array(STRING, "Optional operation fields."),
        "notes": STRING,
        "schema": {
            "type": "object",
            "properties": {
                "type": STRING,
                "properties": {
                    "type": "object",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {
                            "type": {
                                "type": ["string", "array"],
                                "items": STRING,
                            },
                            "description": STRING,
                            "enum": {"type": "array", "items": {}},
                            "minimum": {"type": "number"},
                            "maximum": {"type": "number"},
                            "items": {
                                "type": "object",
                                "properties": {},
                                "additionalProperties": True,
                            },
                        },
                        "additionalProperties": True,
                    },
                },
                "required": _output_array(STRING, "Required JSON object properties."),
                "additionalProperties": BOOLEAN,
            },
            "required": ["type", "properties", "required", "additionalProperties"],
            "additionalProperties": True,
        },
        "example": {
            "type": "object",
            "properties": {"op": STRING},
            "required": ["op"],
            "additionalProperties": True,
        },
    },
    ["required"],
    description="Edit-operation summary, with schema and example on focused queries.",
)
ANALYZER_STREAM_OUTPUT_SCHEMA = _output_object(
    {"stream_index": NULLABLE_INTEGER, "status": STRING, "error": STRING},
    ["stream_index", "status"],
    additional_properties=True,
    description="One analyzer result for one media stream.",
)
ANALYZER_OUTPUT_SCHEMA = _output_object(
    {
        "status": STRING,
        "filter": STRING,
        "streams": _output_array(
            ANALYZER_STREAM_OUTPUT_SCHEMA,
            "Per-stream analyzer measurements or failures.",
        ),
        "reason": STRING,
    },
    ["status", "filter", "streams"],
    description="One requested quality analyzer result.",
)
MISSING_CANDIDATE_OUTPUT_SCHEMA = _output_object(
    {
        "candidate_id": STRING,
        "path": STRING,
        "score": INTEGER,
        "match": STRING,
        "verified": BOOLEAN,
        "size_bytes": INTEGER,
        "media": {
            "type": ["object", "null"],
            "properties": MEDIA_SUMMARY_PROPERTIES,
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    description="Ranked replacement candidate.",
)
MISSING_RESOURCE_OUTPUT_SCHEMA = _output_object(
    {
        "reference_id": STRING,
        "missing_path": STRING,
        "stored_resource": STRING,
        "candidates": _output_array(
            MISSING_CANDIDATE_OUTPUT_SCHEMA,
            "Ranked authorized replacement candidates.",
        ),
        "candidate_count": INTEGER,
        "candidates_truncated": BOOLEAN,
    },
    description="One missing project resource and its candidates.",
)
PROJECT_RESULT_ITEM_OUTPUT_SCHEMA = _output_object(
    {
        "item_index": INTEGER,
        "item_ref": NULLABLE_STRING,
        "type": STRING,
        "start_frame": INTEGER,
        "duration_frames": INTEGER,
    },
    additional_properties=True,
    description="Compact timeline item identity and timing.",
)
PROJECT_RESULT_TRACK_OUTPUT_SCHEMA = _output_object(
    {
        "track_id": STRING,
        "name": STRING,
        "kind": STRING,
        "items": _output_array(
            PROJECT_RESULT_ITEM_OUTPUT_SCHEMA,
            "Timeline items with stable indexes and timing.",
        ),
    },
    additional_properties=True,
    description="Compact project track identity and contents.",
)
PROJECT_RESULT_OUTPUT_SCHEMA = _output_object(
    {
        "path": STRING,
        "revision": STRING,
        "duration_frames": INTEGER,
        "tracks": _output_array(
            PROJECT_RESULT_TRACK_OUTPUT_SCHEMA,
            "Tracks carrying identifiers used by later edit operations.",
        ),
        "filters": _output_array(
            FILTER_OUTPUT_SCHEMA,
            "Project-level filters with stable filter identifiers.",
        ),
        "markers": _output_array(
            MARKER_OUTPUT_SCHEMA,
            "Markers with identifiers and exclusive end frames.",
        ),
    },
    additional_properties=True,
    description="Project snapshot; inspect_project publishes its complete schema.",
)

EXPORT_CHECK_SCHEMA = _output_object(
    {
        "ok": BOOLEAN,
        "output_path": STRING,
        "preset": STRING,
        "overwrite": BOOLEAN,
        "output_exists": BOOLEAN,
        "in_frame": INTEGER,
        "out_frame": INTEGER,
        "duration_frames": INTEGER,
        "duration_seconds": {"type": "number"},
        "video": BOOLEAN,
        "audio": BOOLEAN,
        "consumer_properties": {"type": "object", "additionalProperties": STRING},
        "error": STRING,
        "error_code": STRING,
        "recommended_action": STRING,
    },
    ["ok"],
    description="Separate preflight for the proposed export. The project can be ready even if the proposed export fails.",
)

TRACK_CHANGES_SCHEMA = _result_schema(
    {
        "before_frames": INTEGER,
        "after_frames": INTEGER,
        "affected_track_count": INTEGER,
        "tracks": _output_array(
            _result_schema(
                {
                    "track_id": STRING,
                    "name": STRING,
                    "before_frames": INTEGER,
                    "after_frames": INTEGER,
                    "added": INTEGER,
                    "removed": INTEGER,
                    "shifted": INTEGER,
                    "changed": INTEGER,
                    "gap_delta_frames": INTEGER,
                }
            ),
            "Timing and entry counts for up to 50 affected tracks.",
        ),
        "warnings": _output_array(STRING, "Sync checks to perform before committing."),
    }
)

SOURCE_FRAME_FIELDS: dict[str, JsonSchema] = {
    "request_index": INTEGER,
    "path": STRING,
    "time_seconds": {"type": "number"},
}


OUTPUT_SCHEMAS: dict[str, JsonSchema] = {
    "shotcut_status": _result_schema(
        {
            "ready": BOOLEAN,
            "shotcut": EXECUTABLE_OUTPUT_SCHEMA,
            "melt": MELT_OUTPUT_SCHEMA,
            "ffmpeg": EXECUTABLE_OUTPUT_SCHEMA,
            "ffprobe": EXECUTABLE_OUTPUT_SCHEMA,
            "environment_overrides": {
                "type": "object",
                "additionalProperties": NULLABLE_STRING,
            },
            "path_policy": PATH_POLICY_OUTPUT_SCHEMA,
        }
    ),
    "shotcut_doctor": _result_schema(
        {
            "compatible": {
                "type": "boolean",
                "description": "True only for status=tested. False alone does not indicate a runtime failure; read status and issues.",
            },
            "status": {
                "type": "string",
                "enum": ["tested", "untested", "failed"],
                "description": "Tested pair with passing checks, untested pair with passing checks, or concrete runtime check failure.",
            },
            "runtime_ready": {
                "type": "boolean",
                "description": "Executable version queries, MLT repository and RNNoise checks passed, independently of version coverage; does not guarantee project readiness.",
            },
            "validated_stack": _output_object(
                {"shotcut": STRING, "mlt": STRING},
                description="Legacy project baseline retained for clients; use tested_stacks for runtime coverage.",
            ),
            "tested_stacks": TESTED_STACKS_OUTPUT_SCHEMA,
            "serialization": RUNTIME_STACK_OUTPUT_SCHEMA,
            "issues": _output_array(
                _output_object(
                    {
                        "code": STRING,
                        "severity": {"type": "string", "enum": ["warning", "error"]},
                        "message": STRING,
                        "recommended_action": STRING,
                    },
                    description="An actionable runtime failure or untested-version warning.",
                ),
                "Runtime errors take precedence over version warnings; empty when tested checks pass.",
            ),
            "checks": {
                "type": "object",
                "additionalProperties": MLT_SERVICE_CHECK_OUTPUT_SCHEMA,
            },
            "quality_analyzers": {
                "type": "object",
                "additionalProperties": QUALITY_ANALYZER_CAPABILITY_OUTPUT_SCHEMA,
            },
            "path_policy": PATH_POLICY_OUTPUT_SCHEMA,
        }
    ),
    "shotcut_capabilities": _result_schema(
        {
            "compatibility": _output_object(
                {
                    "shotcut": STRING,
                    "mlt": STRING,
                    "project_format": STRING,
                    "serialization": RUNTIME_STACK_OUTPUT_SCHEMA,
                    "tested_stacks": TESTED_STACKS_OUTPUT_SCHEMA,
                    "test_coverage": STRING,
                },
                description="Legacy shotcut/mlt project baseline, serialization, and independently tested runtime combinations.",
            ),
            "transaction_guarantees": _output_array(
                STRING,
                "Safety and transaction guarantees that apply to edit operations.",
            ),
            "operations": {
                "type": "object",
                "additionalProperties": OPERATION_DESCRIPTOR_OUTPUT_SCHEMA,
                "description": "Edit operations keyed by op name.",
            },
            "operation_query": STRING,
            "render_presets": {
                "type": "object",
                "additionalProperties": PROPERTY_BAG_SCHEMA,
            },
            "feature_guidance": {
                "type": "object",
                "additionalProperties": STRING,
            },
            "workflow": _output_array(STRING, "Recommended end-to-end workflow."),
        },
        ["transaction_guarantees", "operations"],
    ),
    "discover_media": _result_schema(
        {
            "folder_path": STRING,
            "recursive": BOOLEAN,
            "revision": STRING,
            "items": _output_array(
                _output_object(
                    {
                        "path": STRING,
                        "relative_path": STRING,
                        "managed_preview": BOOLEAN,
                        "kind": {"type": "string", "enum": ["video", "audio", "image"]},
                        "size_bytes": INTEGER,
                        "metadata": _output_object(
                            {
                                "duration_seconds": NULLABLE_NUMBER,
                                "has_video": BOOLEAN,
                                "has_audio": BOOLEAN,
                                "width": NULLABLE_INTEGER,
                                "height": NULLABLE_INTEGER,
                                "display_width": NULLABLE_INTEGER,
                                "display_height": NULLABLE_INTEGER,
                                "rotation_degrees": NULLABLE_NUMBER,
                                "frame_rate": NULLABLE_NUMBER,
                                "audio_channels": NULLABLE_INTEGER,
                            },
                            [
                                "duration_seconds",
                                "has_video",
                                "has_audio",
                                "width",
                                "height",
                                "frame_rate",
                                "audio_channels",
                            ],
                        ),
                        "probe_error": _output_object(
                            {"code": STRING, "message": STRING}
                        ),
                    },
                    ["path", "relative_path", "kind", "size_bytes"],
                ),
                "Media candidates on this page, with optional per-file metadata or probe errors.",
            ),
            "total": INTEGER,
            "offset": INTEGER,
            "next_cursor": NULLABLE_STRING,
            "scanned_entries": INTEGER,
            "skipped_entries": INTEGER,
        }
    ),
    "probe_media": MEDIA_SUMMARY_OUTPUT_SCHEMA,
    "analyze_media_quality": _result_schema(
        {
            "path": STRING,
            "media_duration_seconds": NULLABLE_NUMBER,
            "start_seconds": {"type": "number"},
            "duration_seconds": NULLABLE_NUMBER,
            "streams": _output_object(
                {
                    "audio_stream_index": NULLABLE_INTEGER,
                    "video_stream_index": NULLABLE_INTEGER,
                },
                description="Selected global FFprobe stream indexes.",
            ),
            "requested_analyzers": _output_array(
                STRING, "Analyzer names requested by the caller."
            ),
            "analyzers": {
                "type": "object",
                "additionalProperties": ANALYZER_OUTPUT_SCHEMA,
            },
        }
    ),
    "inspect_project": _result_schema(
        {
            "path": {
                "type": "string",
                "description": "Authorized project path that was inspected.",
            },
            "revision": {
                "type": "string",
                "pattern": "^[0-9a-f]{64}$",
                "description": "SHA-256 revision to pass as expected_revision.",
            },
            "shotcut_editable": {
                "type": "boolean",
                "description": "Whether the main tractor is marked as Shotcut-editable.",
            },
            "profile": PROFILE_OUTPUT_SCHEMA,
            "color_workflow": COLOR_WORKFLOW_OUTPUT_SCHEMA,
            "notes": {
                "type": ["string", "null"],
                "description": "Project notes, when present.",
            },
            "duration_frames": {
                "type": "integer",
                "minimum": 0,
                "description": "Project duration in frames.",
            },
            "tracks": _output_array(
                TRACK_OUTPUT_SCHEMA,
                "Project tracks in main-tractor order.",
            ),
            "filters": _output_array(
                FILTER_OUTPUT_SCHEMA,
                "Project-level filters in host order.",
            ),
            "links": _output_array(LINK_OUTPUT_SCHEMA, "MLT links in the project."),
            "markers": _output_array(
                MARKER_OUTPUT_SCHEMA,
                "Shotcut point and range markers.",
            ),
            "subtitles": _output_array(
                SUBTITLE_OUTPUT_SCHEMA,
                "Shotcut subtitle feeds.",
            ),
            "resources": _output_array(
                RESOURCE_OUTPUT_SCHEMA,
                "Media and data resources referenced by the project.",
            ),
            "network_resources": _output_array(
                STRING,
                "Network resource values embedded in the project.",
            ),
            "missing_resources": _output_array(
                STRING,
                "Resolved local resource paths that do not exist.",
            ),
            "counts": COUNTS_OUTPUT_SCHEMA,
            "pagination": _output_object(
                {
                    "detail": {"type": "string", "enum": ["full", "summary"]},
                    "offset": INTEGER,
                    "limit": INTEGER,
                    "totals": {"type": "object", "additionalProperties": INTEGER},
                    "next_offset": NULLABLE_INTEGER,
                    "track_id": NULLABLE_STRING,
                    "in_frame": NULLABLE_INTEGER,
                    "out_frame": NULLABLE_INTEGER,
                },
                description="Each top-level collection and the flattened timeline item sequence uses the same offset/limit. Track and frame filters scope timeline items; other collections remain project-wide. Continue while next_offset is non-null and pin expected_revision.",
            ),
        },
        additional_properties=False,
    ),
    "plan_silence_cuts": _result_schema(
        {
            "analysis_track": NULLABLE_STRING,
            "affected_tracks": _output_array(
                STRING, "Unlocked track IDs affected by the proposed cuts."
            ),
            "remaining_frames": INTEGER,
            "removed_frames": INTEGER,
            "skipped": {
                "type": "object",
                "additionalProperties": INTEGER,
                "description": "Skipped pause count by reason.",
            },
            "warnings": _output_array(
                STRING, "Sync checks to perform before committing."
            ),
            "project_path": STRING,
            "expected_revision": STRING,
            "operations": _output_array(
                _output_object(
                    {
                        "op": STRING,
                        "tracks": {"type": "array", "items": STRING},
                        "position_frame": INTEGER,
                        "duration_frames": INTEGER,
                        "ripple": BOOLEAN,
                        "ripple_markers": BOOLEAN,
                        "ripple_subtitles": BOOLEAN,
                    },
                    ["op", "tracks", "position_frame", "duration_frames", "ripple"],
                ),
                "Validated remove_range operations, latest first.",
            ),
            "cuts": _output_array(
                _output_object(
                    {"in_frame": INTEGER, "duration_frames": INTEGER},
                ),
                "Proposed cuts on the original timeline, in chronological order.",
            ),
            "review": PLAN_REVIEW_OUTPUT_SCHEMA,
        }
    ),
    "plan_project_edit": _result_schema(
        {
            "planned": BOOLEAN,
            "changes": TRACK_CHANGES_SCHEMA,
            "review": PLAN_REVIEW_OUTPUT_SCHEMA,
            "changed": BOOLEAN,
            "project_path": STRING,
            "base_revision": STRING,
            "prospective_revision": STRING,
            "operation_results": _output_array(
                OPERATION_RESULT_OUTPUT_SCHEMA,
                "Results in the same order as the requested operations.",
            ),
            "item_bindings": {
                "type": "object",
                "additionalProperties": STRING,
                "description": "Batch aliases mapped to item_ref values for the resulting revision.",
            },
            "validation": VALIDATION_OUTPUT_SCHEMA,
            "project": PROJECT_RESULT_OUTPUT_SCHEMA,
            "unified_diff": STRING,
            "diff_lines": INTEGER,
            "diff_truncated": BOOLEAN,
        }
    ),
    "create_project": _result_schema(
        {
            "created": BOOLEAN,
            "path": STRING,
            "revision": STRING,
            "previous_revision": NULLABLE_STRING,
            "backup_path": NULLABLE_STRING,
            "validation": VALIDATION_OUTPUT_SCHEMA,
            "operation_results": _output_array(
                INITIAL_OPERATION_RESULT_OUTPUT_SCHEMA,
                "Results for initial track and clip operations.",
            ),
            "project": PROJECT_RESULT_OUTPUT_SCHEMA,
        }
    ),
    "edit_project": _result_schema(
        {
            "edited": BOOLEAN,
            "path": STRING,
            "revision": STRING,
            "previous_revision": NULLABLE_STRING,
            "backup_path": NULLABLE_STRING,
            "validation": VALIDATION_OUTPUT_SCHEMA,
            "operation_results": _output_array(
                OPERATION_RESULT_OUTPUT_SCHEMA,
                "Results in the same order as the requested operations.",
            ),
            "item_bindings": {
                "type": "object",
                "additionalProperties": STRING,
                "description": "Batch aliases mapped to item_ref values for the committed revision.",
            },
            "project": PROJECT_RESULT_OUTPUT_SCHEMA,
        }
    ),
    "list_mlt_services": _result_schema(
        {
            "kind": STRING,
            "count": INTEGER,
            "services": _output_array(
                STRING, "Installed MLT service names in sorted order."
            ),
        }
    ),
    "describe_mlt_service": _result_schema(
        {
            "kind": STRING,
            "name": STRING,
            "available": BOOLEAN,
            "metadata": NULLABLE_STRING,
        }
    ),
    "validate_project": _result_schema(
        {
            "project": PROJECT_RESULT_OUTPUT_SCHEMA,
            **VALIDATION_OUTPUT_SCHEMA["properties"],
            "revision": STRING,
            "resource_count": INTEGER,
            "missing_count": INTEGER,
            "duration_frames": INTEGER,
            "ready": {
                "type": "boolean",
                "description": (
                    "Whether validation passed, local resources exist, and required MLT "
                    "services were verified."
                ),
            },
            "checks": PROJECT_READINESS_CHECKS_OUTPUT_SCHEMA,
        }
    ),
    "render_preview": _result_schema(
        {
            "revision": STRING,
            "created": BOOLEAN,
            "path": STRING,
            "frame": INTEGER,
            "size_bytes": INTEGER,
            "managed_output": BOOLEAN,
        }
    ),
    "render_review_clip": _result_schema(
        {
            "created": BOOLEAN,
            "path": STRING,
            "uri": STRING,
            "mime_type": STRING,
            "managed_output": BOOLEAN,
            "size_bytes": INTEGER,
            "revision": STRING,
            "in_frame": INTEGER,
            "out_frame": INTEGER,
            "duration_frames": INTEGER,
            "duration_seconds": {"type": "number"},
            "width": INTEGER,
            "height": INTEGER,
        }
    ),
    "diagnose_color_workflow": _result_schema(
        {
            "project_path": STRING,
            "compatible": BOOLEAN,
            "project_color_workflow": COLOR_WORKFLOW_OUTPUT_SCHEMA,
            "source_dynamic_ranges": _output_array(
                STRING, "Distinct detected source dynamic ranges."
            ),
            "media": _output_array(
                MEDIA_OR_ERROR_OUTPUT_SCHEMA,
                "Bounded source-media summaries or probe errors.",
            ),
            "issues": _output_array(
                ISSUE_OUTPUT_SCHEMA, "Color-workflow compatibility findings."
            ),
            "media_truncated": BOOLEAN,
        }
    ),
    "diagnose_missing_media": _result_schema(
        {
            "project_path": STRING,
            "missing_count": INTEGER,
            "resources": _output_array(
                MISSING_RESOURCE_OUTPUT_SCHEMA,
                "Missing resources and their ranked replacement candidates.",
            ),
            "search": _output_object(
                {
                    "roots": _output_array(STRING, "Authorized roots searched."),
                    "files_examined": INTEGER,
                    "files_limit_reached": BOOLEAN,
                    "hash_bytes_read": INTEGER,
                    "media_probes": INTEGER,
                    "timed_out": BOOLEAN,
                },
                description="Bounded search telemetry.",
            ),
            "expected_revision": STRING,
            "operations": _output_array(
                _output_object(
                    {
                        "op": STRING,
                        "from": STRING,
                        "to": STRING,
                        "expected_hash": STRING,
                    },
                ),
                "Reviewable exact-path relinks for unique verified matches; reuse with expected_revision.",
            ),
            "commit_workflow": STRING,
            "visual": {
                "type": ["object", "null"],
                "properties": {
                    "created": BOOLEAN,
                    **{
                        name: clone_schema(field)
                        for name, field in ERROR_OUTPUT_PROPERTIES.items()
                    },
                    "path": STRING,
                    "size_bytes": INTEGER,
                    "cells": _output_array(
                        _output_object(
                            {
                                "cell_index": INTEGER,
                                "candidate_id": STRING,
                                "path": STRING,
                            },
                        ),
                        "Visual candidate cells.",
                    ),
                    "skipped": _output_array(
                        _output_object(
                            {"candidate_id": STRING, "reason": STRING},
                        ),
                        "Candidates that could not produce a frame.",
                    ),
                },
                "required": ["created"],
                "additionalProperties": False,
            },
        }
    ),
    "render_preview_batch": _result_schema(
        {
            "revision": STRING,
            "requested": INTEGER,
            "created": INTEGER,
            "partial_completion_possible": BOOLEAN,
            "results": _output_array(
                PREVIEW_RESULT_OUTPUT_SCHEMA,
                "Per-frame successes and bounded failures.",
            ),
        }
    ),
    "render_source_contact_sheet": _result_schema(
        {
            "created": BOOLEAN,
            "path": STRING,
            "size_bytes": INTEGER,
            "managed_output": BOOLEAN,
            "columns": INTEGER,
            "rows": INTEGER,
            "cells": _output_array(
                _result_schema({**SOURCE_FRAME_FIELDS, "cell_index": INTEGER}),
                "Source frames in display order.",
            ),
            "skipped": _output_array(
                _result_schema({**SOURCE_FRAME_FIELDS, "reason": STRING}),
                "Sources or individual frames that could not be shown.",
            ),
        }
    ),
    "render_contact_sheet": _result_schema(
        {
            "revision": STRING,
            "created": BOOLEAN,
            "path": STRING,
            "size_bytes": INTEGER,
            "columns": INTEGER,
            "rows": INTEGER,
            "managed_output": BOOLEAN,
            "cells": _output_array(
                CONTACT_CELL_OUTPUT_SCHEMA,
                "Contact-sheet cells in display order.",
            ),
        }
    ),
    "detect_hardware_encoders": _result_schema(
        {
            "ffmpeg_path": STRING,
            "platform": STRING,
            "candidates": _output_array(
                HARDWARE_CANDIDATE_OUTPUT_SCHEMA,
                "OS-appropriate hardware encoder smoke tests.",
            ),
            "suggestions": {
                "type": "object",
                "additionalProperties": HARDWARE_SUGGESTION_OUTPUT_SCHEMA,
            },
            "note": STRING,
        }
    ),
    "open_in_shotcut": _result_schema(
        {"opened": BOOLEAN, "path": STRING, "pid": INTEGER}
    ),
    "start_render": _result_schema(
        {
            "job_id": STRING,
            "status": STRING,
            "project_path": STRING,
            "source_project_path": STRING,
            "render_project_path": STRING,
            "editable_project_path": STRING,
            "output_path": STRING,
            "preset": STRING,
            "in_frame": NULLABLE_INTEGER,
            "out_frame": NULLABLE_INTEGER,
            "total_frames": NULLABLE_INTEGER,
            "range_duration_frames": NULLABLE_INTEGER,
            "source_duration_frames": NULLABLE_INTEGER,
            "project_revision": NULLABLE_STRING,
            "rendered_project_revision": STRING,
            "marker_id": NULLABLE_STRING,
            "marker_text": NULLABLE_STRING,
        }
    ),
    "export_marker_chapters": _result_schema(
        {
            "created": BOOLEAN,
            "path": STRING,
            "project_path": STRING,
            "project_revision": STRING,
            "chapter_count": INTEGER,
            "marker_count": INTEGER,
            "include_range_markers": BOOLEAN,
            "colors": {
                "type": ["array", "null"],
                "items": STRING,
                "description": "Applied marker-color allowlist.",
            },
            "size_bytes": INTEGER,
            "chapters": _output_array(
                CHAPTER_OUTPUT_SCHEMA, "Exported chapters in playback order."
            ),
        }
    ),
    "render_status": _result_schema(
        {
            "detail": {"type": "string", "enum": ["summary"]},
            "job_id": STRING,
            "status": STRING,
            "project_path": STRING,
            "rendered_project_revision": NULLABLE_STRING,
            "progress_percent": NULLABLE_NUMBER,
            "frames_completed": NULLABLE_INTEGER,
            "in_frame": NULLABLE_INTEGER,
            "out_frame": NULLABLE_INTEGER,
            "range_duration_frames": NULLABLE_INTEGER,
            "output_path": STRING,
            "output_exists": BOOLEAN,
            "output_size_bytes": NULLABLE_INTEGER,
            "editable_project_path": NULLABLE_STRING,
            "editable_project_exists": BOOLEAN,
            "delivery_complete": BOOLEAN,
            "delivery_action": {
                **NULLABLE_STRING,
                "description": "Recommended recovery for a historical render that no longer has verified artifacts.",
            },
            "media_signature": {
                "type": "array",
                "minItems": 4,
                "maxItems": 4,
                "items": INTEGER,
                "description": "Identity recorded for the delivered media.",
            },
            "frame_rate": {"type": "number"},
            "status_note": NULLABLE_STRING,
            "artifacts": _output_array(
                RENDER_ARTIFACT_OUTPUT_SCHEMA,
                "Completed rendered media and exact editable project, otherwise empty.",
            ),
            "elapsed_seconds": {"type": "number"},
            "eta_seconds": NULLABLE_NUMBER,
            "eta_confidence": NULLABLE_STRING,
            "log_tail": NULLABLE_STRING,
        },
        [
            "job_id",
            "status",
            "rendered_project_revision",
            "progress_percent",
            "output_path",
            "output_exists",
            "output_size_bytes",
            "editable_project_exists",
            "delivery_complete",
            "artifacts",
            "elapsed_seconds",
            "eta_seconds",
            "eta_confidence",
            "log_tail",
        ],
    ),
    "list_render_jobs": _result_schema(
        {
            "jobs": _output_array(
                RENDER_JOB_SUMMARY_OUTPUT_SCHEMA,
                "Newest-first durable render summaries.",
            ),
            "count": INTEGER,
            "next_cursor": NULLABLE_STRING,
            "status_filter": NULLABLE_STRING,
        }
    ),
    "cancel_render": _result_schema(
        {
            "job_id": STRING,
            "status": STRING,
            "progress_percent": NULLABLE_NUMBER,
            "in_frame": NULLABLE_INTEGER,
            "out_frame": NULLABLE_INTEGER,
            "range_duration_frames": NULLABLE_INTEGER,
            "output_path": STRING,
            "output_exists": BOOLEAN,
            "output_size_bytes": NULLABLE_INTEGER,
            "elapsed_seconds": {"type": "number"},
            "eta_seconds": NULLABLE_NUMBER,
            "eta_confidence": NULLABLE_STRING,
            "log_tail": NULLABLE_STRING,
            "cancellation_requested": BOOLEAN,
        },
        [
            "job_id",
            "status",
            "progress_percent",
            "output_path",
            "output_exists",
            "output_size_bytes",
            "elapsed_seconds",
            "eta_seconds",
            "eta_confidence",
            "log_tail",
        ],
    ),
    "list_project_backups": _result_schema(
        {
            "project_path": STRING,
            "backup_count": INTEGER,
            "backups": _output_array(
                BACKUP_OUTPUT_SCHEMA,
                "Project-owned backups in newest-first order.",
            ),
        }
    ),
    "restore_project_backup": _result_schema(
        {
            "restored": BOOLEAN,
            "path": STRING,
            "revision": STRING,
            "previous_revision": NULLABLE_STRING,
            "backup_path": NULLABLE_STRING,
            "validation": VALIDATION_OUTPUT_SCHEMA,
        }
    ),
}
