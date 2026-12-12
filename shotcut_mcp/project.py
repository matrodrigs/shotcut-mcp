"""Transactional interface for structure-preserving Shotcut project edits.

The public project workflow lives here. XML structure and edit semantics are hidden
behind :class:`ProjectDocument` in ``project_document`` so transaction safety can
evolve independently from the MLT domain model.
"""

from __future__ import annotations

import difflib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from .editing.edit_values import boolean as _boolean
from .editing.edit_values import integer as _int
from .editing.project_document import (
    BACKGROUND_ID,
    EDIT_OPERATION_CONTRACTS,
    MAIN_BIN_IDS,
    MAX_OPERATIONS,
    SEQUENCE_TAGS,
    EditOperationContract,
    TrackRef,
    project_revision,
)
from .editing.project_document import (
    ProjectDocument as MltProjectDocument,
)
from .editing.project_snapshot import (
    ProjectSnapshot,
    build_project_snapshot,
    project_markers,
    project_requirements,
    project_resources,
    project_snapshot_page,
    summarize_changes,
    timeline_timing,
)
from .errors import ConflictError, RequestCancelled, ToolError
from .infrastructure.storage import (
    OutputTransaction,
    file_revision,
    fsync_directory,
    is_project_backup,
    list_project_backups,
    managed_preview_path,
    preserve_posix_mode,
    project_lock,
    publish_new_file,
    staged_file,
    write_project_backup,
)
from .media.missing_media import MediaProbeError, diagnose_missing_resources
from .platform import (
    enforce_project_resource_policy,
    expand_path,
    is_managed_preview,
    list_services,
    render_media_contact_sheet,
    render_preview,
    summarize_media,
    validate_project_file,
)
from .platform import (
    render_contact_sheet as _render_contact_sheet,
)
from .protocol import (
    cancellation_requested,
    is_array,
    is_object,
    is_text_array,
    report_progress,
)
from .rendering import render
from .rendering.render import render_review_clip

if TYPE_CHECKING:
    from .media.analysis import MediaSummary


Chapter = TypedDict(
    "Chapter",
    {
        "timecode": str,
        "frame": int,
        "text": str,
        "marker_id": str | None,
    },
)


SavedProject = TypedDict(
    "SavedProject",
    {
        "path": str,
        "revision": str,
        "previous_revision": str | None,
        "backup_path": str | None,
        "validation": dict[str, object],
    },
)


__all__ = [
    "BACKGROUND_ID",
    "EDIT_OPERATION_CONTRACTS",
    "MAIN_BIN_IDS",
    "MAX_OPERATIONS",
    "SEQUENCE_TAGS",
    "EditCandidate",
    "EditOperationContract",
    "ProjectDocument",
    "TrackRef",
    "create_project",
    "diagnose_color_workflow",
    "diagnose_missing_media",
    "edit_project",
    "export_marker_chapters",
    "inspect_project",
    "list_backups",
    "plan_project_edit",
    "render_project_contact_sheet",
    "restore_backup",
    "validate_project",
]


class ProjectDocument(MltProjectDocument):
    """Public project model with the stable MCP inspection projection."""

    def snapshot(self) -> ProjectSnapshot:
        return build_project_snapshot(self)


def inspect_project(arguments: dict[str, object]) -> dict[str, object]:
    document = ProjectDocument.load(expand_path(arguments.get("path", "")))
    expected = arguments.get("expected_revision")
    if expected is not None and expected != document.revision:
        raise ConflictError(
            "The project changed between inspection pages. Restart inspection.",
            expected_revision=str(expected),
            current_revision=document.revision,
        )
    detail = arguments.get("detail", "full")
    if detail not in ("full", "summary"):
        raise ToolError("detail must be full or summary.")
    offset = _int(arguments.get("offset", 0), "offset", 0)
    limit = _int(arguments.get("limit", 100), "limit", 1)
    if limit > 500:
        raise ToolError("limit must be at most 500.")
    frame_in = (
        _int(arguments["in_frame"], "in_frame", 0) if "in_frame" in arguments else None
    )
    frame_out = (
        _int(arguments["out_frame"], "out_frame", 0)
        if "out_frame" in arguments
        else None
    )
    if frame_in is not None and frame_out is not None and frame_out < frame_in:
        raise ToolError("out_frame must be greater than or equal to in_frame.")
    track_id = (
        document.find_track(arguments["track"]).id if "track" in arguments else None
    )
    return project_snapshot_page(
        document,
        detail=str(detail),
        track_id=track_id,
        in_frame=frame_in,
        out_frame=frame_out,
        offset=offset,
        limit=limit,
    )


def validate_project(arguments: dict[str, object]) -> dict[str, object]:
    """Validate one project and report whether its local runtime is ready for it."""

    path = expand_path(arguments.get("path", ""))
    timeout = arguments.get("timeout_seconds", 30)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, int)
        or not 1 <= timeout <= 300
    ):
        raise ToolError("timeout_seconds must be an integer between 1 and 300.")

    report_progress(0, 3, "Inspecting project requirements.")
    document = ProjectDocument.load(path)
    compact = arguments.get("detail") == "summary"
    snapshot = None if compact else document.snapshot()
    resources = snapshot["resources"] if snapshot else project_resources(document)
    required = project_requirements(document)
    validation = validate_project_file(path, timeout)
    report_progress(1, 3, "Project processed with MLT.")

    missing_services: dict[str, list[str]] = {}
    service_errors: dict[str, str] = {}
    for kind, names in required.items():
        if not names:
            continue
        try:
            installed = set(list_services(kind)["services"])
        except RequestCancelled:
            raise
        except ToolError as exc:
            service_errors[kind] = str(exc)
            continue
        missing = sorted(set(names) - installed)
        if missing:
            missing_services[kind] = missing
    report_progress(2, 3, "Project dependencies checked.")

    missing_resources = sorted(
        {
            r["resolved_path"]
            for r in resources
            if r["exists"] is False and r["resolved_path"] is not None
        }
    )
    resource_status = "failed" if missing_resources else "passed"
    service_status = (
        "failed" if missing_services else "unavailable" if service_errors else "passed"
    )
    ready = (
        bool(validation.get("valid"))
        and resource_status == "passed"
        and service_status == "passed"
    )
    duration = (
        snapshot["duration_frames"]
        if snapshot is not None
        else document.timeline_duration()
    )
    result: dict[str, object] = {
        "revision": document.revision,
        "duration_frames": duration,
        "resource_count": len(resources),
        "missing_count": len(missing_resources),
        **validation,
        "ready": ready,
        "checks": {
            "resources": {
                "status": resource_status,
                "checked_count": sum(
                    resource["exists"] is not None for resource in resources
                ),
                "missing_resources": missing_resources,
            },
            "mlt_services": {
                "status": service_status,
                "required": required,
                "missing": missing_services,
                "errors": service_errors,
            },
        },
    }
    if snapshot is not None:
        result["project"] = snapshot
    else:
        result["detail"] = "summary"
    export = arguments.get("export")
    if is_object(export):
        profile = document.profile()
        try:
            advice = render.export_preflight(
                path,
                export,
                duration_frames=duration,
                markers=snapshot["markers"]
                if snapshot is not None
                else project_markers(document),
                fps=document.fps,
                width=profile.get("width"),
                height=profile.get("height"),
            )
            result["export"] = {"ok": True, **advice}
        except RequestCancelled:
            raise
        except ToolError as exc:
            result["export"] = {
                "ok": False,
                "error": str(exc)[:1000],
                "error_code": exc.code,
                "recommended_action": exc.recommended_action,
            }
    check_project_revision(path, document.revision)
    report_progress(3, 3, "Project validation complete.")
    return result


@dataclass
class EditCandidate:
    """Validated in-memory edit awaiting preview or atomic commit."""

    path: Path
    document: ProjectDocument
    original: bytes
    original_revision: str
    changes: dict[str, object]
    timeout: int
    operation_results: list[dict[str, object]]


def check_project_revision(path: Path, expected: str | None) -> None:
    try:
        current = file_revision(path)
    except FileNotFoundError:
        current = None
    if current != expected:
        raise ConflictError(
            "The saved project changed during this operation. Inspect it again before continuing.",
            expected_revision=expected,
            current_revision=current,
        )


def _write_validated(
    document: ProjectDocument,
    *,
    expected_revision: str | None,
    force: bool,
    timeout: int,
    require_absent: bool = False,
) -> SavedProject:
    path = document.path
    document.validate_structure()
    data = document.to_bytes()
    path.parent.mkdir(parents=True, exist_ok=True)
    with project_lock(path):
        current = path.read_bytes() if path.is_file() else None
        current_mode = path.stat().st_mode if current is not None else None
        current_revision = project_revision(current) if current is not None else None
        if require_absent and path.exists():
            raise ConflictError(
                "The project was created by another writer and was not replaced.",
                code="output_exists",
                recommended_action="choose_another_output_or_authorize_overwrite",
                details={"project_path": str(path)},
            )
        if not force:
            if current is not None and not expected_revision:
                raise ConflictError(
                    "expected_revision is required to edit an existing project.",
                    current_revision=current_revision,
                    code="expected_revision_required",
                    recommended_action="inspect_project_and_retry",
                    details={"project_path": str(path)},
                )
            if expected_revision != current_revision:
                raise ConflictError(
                    f"The project changed. Expected {expected_revision}, current "
                    f"{current_revision}.",
                    expected_revision=expected_revision,
                    current_revision=current_revision,
                )
        with staged_file(path, data) as temporary:
            validation = validate_project_file(temporary, timeout=timeout)
            if not validation.get("valid"):
                raise ToolError(
                    "MLT rejected the edit before the project was replaced: "
                    + str(
                        validation.get("diagnostic") or validation.get("return_code")
                    ),
                    code="project_validation_failed",
                    recommended_action="run_compatibility_diagnostics_and_reconsider_edit",
                    recommended_tool="shotcut_doctor",
                    details={
                        "project_path": str(path),
                        "return_code": validation.get("return_code"),
                    },
                )
            backup_path = None
            if current is None:
                publish_new_file(temporary, path)
            else:
                check_project_revision(path, current_revision)
                backup_path = write_project_backup(path, current)
                preserve_posix_mode(temporary, current_mode)
                check_project_revision(path, current_revision)
                os.replace(temporary, path)
            fsync_directory(path.parent)
    document.source = data
    document.revision = project_revision(data)
    return {
        "path": str(path),
        "revision": document.revision,
        "previous_revision": current_revision,
        "backup_path": str(backup_path) if backup_path else None,
        "validation": validation,
    }


def _saved_view(
    document: ProjectDocument, arguments: dict[str, object]
) -> dict[str, object]:
    if arguments.get("detail") == "summary":
        return {"detail": "summary"}
    return {"project": document.snapshot()}


def create_project(arguments: dict[str, object]) -> dict[str, object]:
    path = expand_path(arguments.get("project_path", ""))
    if path.suffix.lower() not in {".mlt", ".xml"}:
        raise ToolError(
            "The project must use the .mlt or .xml extension.",
            code="invalid_project_path",
            recommended_action="choose_mlt_or_xml_project_path",
            details={"path": str(path)},
        )
    overwrite = _boolean(arguments.get("overwrite", False), "overwrite")
    if path.exists() and not overwrite:
        raise ToolError(
            f"The project already exists: {path}",
            code="output_exists",
            recommended_action="choose_another_output_or_authorize_overwrite",
            details={"path": str(path)},
        )
    width = _int(arguments.get("width", 1920), "width", 16)
    height = _int(arguments.get("height", 1080), "height", 16)
    fps_num = _int(arguments.get("fps_num", 30), "fps_num", 1)
    fps_den = _int(arguments.get("fps_den", 1), "fps_den", 1)
    notes = arguments.get("notes", "")
    document = ProjectDocument.new(
        path,
        width=width,
        height=height,
        fps_num=fps_num,
        fps_den=fps_den,
        title=notes if isinstance(notes, str) else "",
    )
    tracks = arguments.get("tracks", [])
    if not is_array(tracks):
        raise ToolError("tracks must be a list.")
    clips = arguments.get("clips", [])
    if not is_array(clips):
        raise ToolError("clips must be a list.")
    if len(tracks) + len(clips) > MAX_OPERATIONS:
        raise ToolError(
            f"Creation accepts at most {MAX_OPERATIONS} tracks and clips combined. Add more in edit_project batches."
        )
    results: list[dict[str, object]] = []
    for track in tracks:
        if cancellation_requested():
            raise RequestCancelled()
        if not is_object(track):
            raise ToolError("Each track must be an object.")
        results.append(document.add_track({"op": "add_track", **track}))
    for clip in clips:
        if cancellation_requested():
            raise RequestCancelled()
        if not is_object(clip):
            raise ToolError("Each clip must be an object.")
        operation = _authorize_operation_paths(
            {"op": "add_clip", "track": "V1", **clip}
        )
        results.append(_media_result(operation, document.add_clip(operation)))
    document.update_main_duration()
    saved = _write_validated(
        document,
        expected_revision=None,
        force=overwrite,
        timeout=_int(arguments.get("timeout_seconds", 60), "timeout_seconds", 1),
        require_absent=not overwrite,
    )
    return {
        "created": True,
        **saved,
        "operation_results": results,
        **_saved_view(document, arguments),
    }


def _media_result(
    operation: dict[str, object], result: dict[str, object]
) -> dict[str, object]:
    source = operation.get("path") or operation.get("to")
    if isinstance(source, str) and is_managed_preview(Path(source)):
        result["warnings"] = [
            "This source is a temporary managed preview. Save a permanent copy and relink it before the next preview."
        ]
    return result


def _authorize_operation_paths(operation: dict[str, object]) -> dict[str, object]:
    """Canonicalize every data path before it reaches the XML domain model."""

    result = dict(operation)
    name = result.get("op")
    if name == "set_subtitle_track" and "srt_path" in result:
        if "items" in result or "updates" in result:
            raise ToolError("Supply only one of srt_path, items or updates.")
        path = expand_path(result.pop("srt_path"))
        if path.suffix.lower() != ".srt" or not path.is_file():
            raise ToolError("srt_path must point to a readable .srt file.")
        limit = 2 * 1024 * 1024
        try:
            with path.open("rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit:
                raise ToolError("Select an SRT file up to 2 MiB.")
            result["_srt"] = data.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as exc:
            raise ToolError(
                "Cannot read captions. Check file access and save as UTF-8 SRT."
            ) from exc
    field = (
        "path"
        if name in {"add_clip", "replace_item_media"}
        else "to"
        if name == "relink_media"
        else None
    )
    if field is not None and field in result:
        value = result[field]
        if not isinstance(value, str):
            raise ToolError(f"{field} must be a string.")
        result[field] = str(expand_path(value))
    return result


def _build_edit_candidate(
    arguments: dict[str, object], *, summarize: bool = False
) -> EditCandidate:
    path = expand_path(arguments.get("project_path", ""))
    operations = arguments.get("operations")
    if not is_array(operations) or not operations:
        raise ToolError("operations must be a non-empty list.")
    if len(operations) > MAX_OPERATIONS:
        raise ToolError(f"A transaction accepts at most {MAX_OPERATIONS} operations.")
    force = _boolean(arguments.get("force", False), "force")
    expected_revision = arguments.get("expected_revision")
    if expected_revision is not None and not isinstance(expected_revision, str):
        raise ToolError("expected_revision must be a SHA-256 string.")
    document = ProjectDocument.load(path)
    original = document.source
    original_revision = document.revision
    if not force:
        if not expected_revision:
            raise ConflictError(
                "expected_revision is required to edit an existing project.",
                current_revision=original_revision,
                code="expected_revision_required",
                recommended_action="inspect_project_and_retry",
                details={"project_path": str(path)},
            )
        if expected_revision != original_revision:
            raise ConflictError(
                f"The project changed. Expected {expected_revision}, current "
                f"{original_revision}.",
                expected_revision=expected_revision,
                current_revision=original_revision,
            )
    before = timeline_timing(document) if summarize else None
    if any(is_object(o) and "item_ref" in o for o in operations):
        document.prepare_item_references()
    document.ensure_shotcut_structure()
    results: list[dict[str, object]] = []
    progress_total = len(operations) + 1
    report_progress(0, progress_total, "Preparing project edit.")
    for index, raw_operation in enumerate(operations):
        if cancellation_requested():
            raise RequestCancelled("Project edit cancelled by the MCP client.")
        try:
            if not is_object(raw_operation):
                raise ToolError("Each operation must be an object.")
            operation = _authorize_operation_paths(raw_operation)
            results.append(
                _media_result(operation, document.apply_operation(operation))
            )
            report_progress(
                index + 1,
                progress_total,
                f"Applied {index + 1} of {len(operations)} operations in memory.",
            )
        except RequestCancelled:
            raise
        except ToolError as exc:
            operation_name = (
                raw_operation.get("op") if is_object(raw_operation) else None
            )
            semantic_error = exc.code != "tool_error"
            raise ToolError(
                f"Operation {index} failed: {exc}",
                code=exc.code if semantic_error else "edit_operation_rejected",
                recoverable=exc.recoverable,
                recommended_action=(
                    exc.recommended_action
                    if semantic_error
                    else "inspect_operation_capabilities_and_retry"
                ),
                recommended_tool=(
                    exc.recommended_tool if semantic_error else "shotcut_capabilities"
                ),
                details={
                    **exc.details,
                    "operation_index": index,
                    "operation": operation_name,
                },
            ) from exc
    document.update_main_duration()
    return EditCandidate(
        path=path,
        document=document,
        original=original,
        original_revision=original_revision,
        changes=summarize_changes(document, before) if before is not None else {},
        timeout=_int(arguments.get("timeout_seconds", 60), "timeout_seconds", 1),
        operation_results=results,
    )


def _diff_range(start: int, stop: int) -> str:
    length = stop - start
    beginning = start + 1 if length else start
    return str(beginning) if length == 1 else f"{beginning},{length}"


def _bounded_project_diff(
    original: bytes, candidate: bytes, path: Path, maximum_lines: int
) -> tuple[str, int]:
    before = original.decode("utf-8", errors="replace").splitlines()
    after = candidate.decode("utf-8", errors="replace").splitlines()
    shown: list[str] = []
    count = 0

    def header(line: str) -> None:
        nonlocal count
        if len(shown) < maximum_lines:
            shown.append(line)
        count += 1

    for group in difflib.SequenceMatcher(None, before, after).get_grouped_opcodes(3):
        if cancellation_requested():
            raise RequestCancelled("Project diff cancelled by the MCP client.")
        if count == 0:
            header(f"--- {path}")
            header(f"+++ {path} (planned)")
        first, last = group[0], group[-1]
        header(
            f"@@ -{_diff_range(first[1], last[2])} +{_diff_range(first[3], last[4])} @@"
        )
        for tag, i1, i2, j1, j2 in group:
            sections = []
            if tag == "equal":
                sections.append((" ", before, i1, i2))
            else:
                if tag in {"replace", "delete"}:
                    sections.append(("-", before, i1, i2))
                if tag in {"replace", "insert"}:
                    sections.append(("+", after, j1, j2))
            for prefix, lines, start, stop in sections:
                remaining = maximum_lines - len(shown)
                shown.extend(
                    prefix + lines[index]
                    for index in range(start, min(stop, start + remaining))
                )
                count += stop - start
    return "\n".join(shown), count


def _compare_plan_frame(
    candidate: EditCandidate, temporary: Path, frame: int, destination: Path
) -> dict[str, object]:
    with (
        staged_file(candidate.path, candidate.original) as original,
        tempfile.TemporaryDirectory(dir=candidate.path.parent) as folder,
    ):
        before = Path(folder) / "before.png"
        after = Path(folder) / "after.png"
        try:
            render_preview(original, before, frame, False)
            render_preview(temporary, after, frame, False)
        except ToolError as exc:
            if exc.code != "preview_frame_out_of_range":
                raise
            raise ToolError(
                "The comparison frame must exist in both timelines."
            ) from exc
        render_media_contact_sheet(
            [("before", before), ("after", after)],
            destination,
            columns=2,
            cell_width=640,
            overwrite=True,
            require_all=True,
        )
    return {
        "created": True,
        "path": str(destination),
        "uri": destination.as_uri(),
        "mime_type": "image/png",
        "size_bytes": destination.stat().st_size,
        "frame": frame,
        "order": ["before", "after"],
    }


def _preview_plan(
    candidate: EditCandidate, temporary: Path, review: object
) -> dict[str, object]:
    if not is_object(review) or set(review) not in (
        {"frame"},
        {"in_frame", "out_frame"},
    ):
        raise ToolError("Select a comparison frame or an inclusive audiovisual range.")
    filename = "plan.png" if "frame" in review else "plan.mp4"
    destination = managed_preview_path(candidate.path, filename)
    output = OutputTransaction.prepare(
        destination, overwrite=True, protected_paths=(candidate.path, temporary)
    )
    try:
        if "frame" in review:
            details = _compare_plan_frame(
                candidate,
                temporary,
                _int(review["frame"], "frame", 0),
                output.temporary,
            )
        else:
            details = render_review_clip(
                {"project_path": str(temporary), **review},
                staged_output=output.temporary,
            )
        with project_lock(candidate.path):
            check_project_revision(candidate.path, candidate.original_revision)
            if cancellation_requested():
                raise RequestCancelled()
            if managed_preview_path(candidate.path, filename) != destination:
                raise ToolError("Managed preview destination changed during rendering.")
            output.commit()
        return {
            **details,
            "path": str(destination),
            "uri": destination.as_uri(),
            "managed_output": True,
        }
    finally:
        output.cleanup()


def _validate_plan(
    candidate: EditCandidate, data: bytes, request: object
) -> tuple[dict[str, object], dict[str, object] | None]:
    review = None
    with staged_file(candidate.path, data) as temporary:
        validation = validate_project_file(temporary, timeout=candidate.timeout)
        check_project_revision(candidate.path, candidate.original_revision)
        if request is not None:
            if not validation.get("valid"):
                raise ToolError(
                    "MLT rejected the proposed edit; no preview was published.",
                    code="project_validation_failed",
                    recommended_tool="shotcut_doctor",
                )
            review = _preview_plan(candidate, temporary, request)
    return validation, review


def preview_edit_operations(
    arguments: dict[str, object], review: dict[str, object]
) -> dict[str, object]:
    candidate = _build_edit_candidate(arguments)
    candidate.document.validate_structure()
    _, artifact = _validate_plan(candidate, candidate.document.to_bytes(), review)
    assert artifact is not None
    return artifact


def plan_project_edit(arguments: dict[str, object]) -> dict[str, object]:
    if arguments.get("force") not in (None, False):
        raise ToolError("force is not supported by plan_project_edit.")
    candidate = _build_edit_candidate(arguments, summarize=True)
    candidate.document.validate_structure()
    data = candidate.document.to_bytes()
    prospective_revision = project_revision(data)
    candidate.document.source = data
    candidate.document.revision = prospective_revision
    extras: dict[str, object] = {}
    if arguments.get("detail") == "summary":
        extras["detail"] = "summary"
    else:
        maximum_lines = min(
            _int(arguments.get("max_diff_lines", 2000), "max_diff_lines", 0), 5000
        )
        diff, lines = _bounded_project_diff(
            candidate.original, data, candidate.path, maximum_lines
        )
        extras.update(
            project=candidate.document.snapshot(),
            unified_diff=diff,
            diff_lines=lines,
            diff_truncated=lines > maximum_lines,
        )
    validation, review = _validate_plan(candidate, data, arguments.get("review"))
    report_progress(
        len(candidate.operation_results) + 1,
        len(candidate.operation_results) + 1,
        "Planned project edit validated.",
    )
    return {
        "planned": True,
        "review": review,
        "changed": data != candidate.original,
        "project_path": str(candidate.path),
        "base_revision": candidate.original_revision,
        "prospective_revision": prospective_revision,
        "operation_results": candidate.operation_results,
        "item_bindings": candidate.document.item_bindings(),
        "validation": validation,
        "changes": candidate.changes,
        **extras,
    }


def edit_project(arguments: dict[str, object]) -> dict[str, object]:
    candidate = _build_edit_candidate(arguments)
    saved = _write_validated(
        candidate.document,
        expected_revision=candidate.original_revision,
        force=False,
        timeout=candidate.timeout,
    )
    report_progress(
        len(candidate.operation_results) + 1,
        len(candidate.operation_results) + 1,
        "Project edit validated and committed.",
    )
    return {
        "edited": True,
        **saved,
        "operation_results": candidate.operation_results,
        "item_bindings": candidate.document.item_bindings(),
        **_saved_view(candidate.document, arguments),
    }


def _chapter_timecode(frame: int, fps: float) -> str:
    total_seconds = max(0, int(frame / fps))
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    return (
        f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        if hours
        else f"{minutes:02d}:{seconds:02d}"
    )


def export_marker_chapters(arguments: dict[str, object]) -> dict[str, object]:
    """Export Shotcut-compatible chapter text through a protected output transaction."""

    project_path = expand_path(arguments.get("project_path", ""))
    output_path = expand_path(arguments.get("output_path", ""))
    overwrite = _boolean(arguments.get("overwrite", False), "overwrite")
    include_ranges = _boolean(
        arguments.get("include_range_markers", False), "include_range_markers"
    )
    raw_colors = arguments.get("colors")
    if raw_colors is not None and (
        not is_text_array(raw_colors)
        or not 1 <= len(raw_colors) <= 16
        or any(
            not isinstance(item, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", item)
            for item in raw_colors
        )
    ):
        raise ToolError("colors must contain between 1 and 16 #RRGGBB values.")
    colors = (
        {item.upper() for item in raw_colors} if is_text_array(raw_colors) else None
    )
    expected_revision = arguments.get("expected_revision")
    if expected_revision is not None and not isinstance(expected_revision, str):
        raise ToolError("expected_revision must be a SHA-256 string.")
    document = ProjectDocument.load(project_path)
    if expected_revision is not None and expected_revision != document.revision:
        raise ConflictError(
            "The project changed before chapters were exported.",
            expected_revision=expected_revision,
            current_revision=document.revision,
        )
    selected: list[Chapter] = []
    for marker in project_markers(document):
        start = marker.get("start_frame")
        end = marker.get("end_frame")
        marker_color = marker.get("color")
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        if not include_ranges and end != start:
            continue
        if colors is not None and str(marker_color).upper() not in colors:
            continue
        selected.append(
            {
                "timecode": _chapter_timecode(start, document.fps),
                "frame": start,
                "text": " ".join(
                    str(marker.get("text") or "Chapter").splitlines()
                ).strip()
                or "Chapter",
                "marker_id": marker["marker_id"],
            }
        )
    # External MLT markers can lack a name; nullable IDs must still sort safely.
    selected.sort(key=lambda chapter: (chapter["frame"], chapter["marker_id"] or ""))
    chapters = list(selected)
    if not any(chapter["frame"] == 0 for chapter in chapters):
        chapters.insert(
            0,
            {"timecode": "00:00", "frame": 0, "text": "Intro", "marker_id": None},
        )
    data = "".join(
        f"{chapter['timecode']} {chapter['text']}\n" for chapter in chapters
    ).encode("utf-8")
    output = OutputTransaction.prepare(
        output_path, overwrite=overwrite, protected_paths=(project_path,)
    )
    try:
        with output.temporary.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with project_lock(project_path):
            latest_revision = ProjectDocument.load(project_path).revision
            if latest_revision != document.revision:
                raise ConflictError(
                    "The project changed while chapters were being exported.",
                    expected_revision=document.revision,
                    current_revision=latest_revision,
                )
            output.commit()
    finally:
        output.cleanup()
    return {
        "created": True,
        "path": str(output_path),
        "project_path": str(project_path),
        "project_revision": document.revision,
        "chapter_count": len(chapters),
        "marker_count": len(selected),
        "include_range_markers": include_ranges,
        "colors": sorted(colors) if colors is not None else None,
        "size_bytes": output_path.stat().st_size,
        "chapters": chapters,
    }


def list_backups(project_path: Path) -> dict[str, object]:
    backups = [
        {
            "path": str(path),
            "size_bytes": path.stat().st_size,
            "modified_at": path.stat().st_mtime,
            "revision": file_revision(path),
        }
        for path in list_project_backups(project_path)
    ]
    return {
        "project_path": str(project_path),
        "backup_count": len(backups),
        "backups": backups,
    }


def diagnose_color_workflow(arguments: dict[str, object]) -> dict[str, object]:
    """Report project/source color compatibility without changing the document."""

    project_path = expand_path(arguments.get("project_path", ""))
    enforce_project_resource_policy(project_path)
    document = ProjectDocument.load(project_path)
    snapshot = document.snapshot()
    media: list[MediaSummary | MediaProbeError] = []
    ranges: set[str] = set()
    seen: set[str] = set()
    for resource in snapshot["resources"]:
        resolved = resource.get("resolved_path")
        if not resolved or resource.get("exists") is not True or resolved in seen:
            continue
        seen.add(resolved)
        if len(media) >= 128:
            break
        try:
            summary = summarize_media(Path(resolved))
            media.append(summary)
            ranges.update(
                dynamic_range
                for stream in summary["streams"]
                if stream["type"] == "video"
                and (dynamic_range := stream.get("dynamic_range")) is not None
                and dynamic_range != "unknown"
            )
        except RequestCancelled:
            raise
        except ToolError as exc:
            media.append({"path": resolved, "error": str(exc)})
    color = snapshot["color_workflow"]
    mode = color["processing_mode"]
    issues: list[dict[str, str]] = []
    if {"hlg", "pq"}.issubset(ranges):
        issues.append(
            {
                "severity": "error",
                "code": "mixed_hdr_transfers",
                "message": "Shotcut 26.6 cannot combine HLG and PQ in one project.",
            }
        )
    if ranges.intersection({"hlg", "pq"}) and mode == "Native8Cpu":
        issues.append(
            {
                "severity": "error",
                "code": "hdr_requires_10bit_processing",
                "message": "HDR sources require a supported 10-bit processing mode.",
            }
        )
    requested_codec = arguments.get("output_codec")
    hdr_metadata = arguments.get("hdr10_metadata", False)
    if hdr_metadata and not isinstance(hdr_metadata, bool):
        raise ToolError("hdr10_metadata must be a boolean.")
    if requested_codec is not None and not isinstance(requested_codec, str):
        raise ToolError("output_codec must be a string.")
    hardware_tokens = ("_nvenc", "_qsv", "_amf", "_mf", "_vaapi", "videotoolbox")
    if (
        hdr_metadata
        and requested_codec
        and any(token in requested_codec for token in hardware_tokens)
    ):
        issues.append(
            {
                "severity": "error",
                "code": "hdr10_metadata_hardware_encoder",
                "message": "Shotcut 26.6 supports HDR10 metadata only with libx265 or libsvtav1.",
            }
        )
    if color["dynamic_range"] in {"hlg", "pq"}:
        unverified = sorted(
            {service for item in snapshot["filters"] if (service := item["service"])}
        )
        if unverified:
            issues.append(
                {
                    "severity": "warning",
                    "code": "filters_require_10bit_verification",
                    "message": "Project filters require #10bit/#gpu verification: "
                    + ", ".join(unverified[:20]),
                }
            )
    return {
        "project_path": str(project_path),
        "compatible": not any(item["severity"] == "error" for item in issues),
        "project_color_workflow": color,
        "source_dynamic_ranges": sorted(ranges),
        "media": media,
        "issues": issues,
        "media_truncated": len(seen) > len(media),
    }


def render_project_contact_sheet(arguments: dict[str, object]) -> dict[str, object]:
    """Render a single contact sheet from one revision of the saved project."""

    project_path = expand_path(arguments.get("project_path", ""))
    raw_frames = arguments.get("frames")
    frames = None
    if raw_frames is not None:
        if any(
            field in arguments
            for field in ("sampling", "sample_count", "in_frame", "out_frame")
        ):
            raise ToolError(
                "Explicit frames cannot be combined with timeline sampling."
            )
        if not is_array(raw_frames) or not 1 <= len(raw_frames) <= 64:
            raise ToolError("frames must contain between 1 and 64 entries.")
        frames = [
            _int(frame, f"frames[{index}]", 0) for index, frame in enumerate(raw_frames)
        ]
    revision = arguments.get("expected_revision")
    if revision is not None and not isinstance(revision, str):
        raise ToolError("expected_revision must be a SHA-256 string.")
    sampling = arguments.get("sampling", "even")
    if not isinstance(sampling, str):
        raise ToolError("sampling must be even, cuts, or markers.")
    columns = arguments.get("columns", 4)
    cell_width = arguments.get("cell_width", 320)
    overwrite = arguments.get("overwrite", False)
    if isinstance(columns, bool) or not isinstance(columns, int):
        raise ToolError("columns must be an integer.")
    if isinstance(cell_width, bool) or not isinstance(cell_width, int):
        raise ToolError("cell_width must be an integer.")
    if not isinstance(overwrite, bool):
        raise ToolError("overwrite must be a boolean.")
    raw_output = arguments.get("output_path")
    if raw_output is not None and not isinstance(raw_output, str):
        raise ToolError("output_path must be a string when provided.")
    return _render_contact_sheet(
        project_path,
        expand_path(raw_output) if isinstance(raw_output, str) else None,
        frames,
        columns=columns,
        cell_width=cell_width,
        overwrite=overwrite,
        expected_revision=revision,
        sampling=sampling,
        sample_count=_int(arguments.get("sample_count", 12), "sample_count", 1),
        in_frame=_int(arguments["in_frame"], "in_frame", 0)
        if "in_frame" in arguments
        else None,
        out_frame=_int(arguments["out_frame"], "out_frame", 0)
        if "out_frame" in arguments
        else None,
    )


def diagnose_missing_media(arguments: dict[str, object]) -> dict[str, object]:
    """Search authorized roots for bounded, scored missing-media candidates."""

    project_path = expand_path(arguments.get("project_path", ""))
    document = ProjectDocument.load(project_path)
    diagnosis = diagnose_missing_resources(project_resources(document), arguments)
    return {
        "project_path": str(project_path),
        **diagnosis,
        "expected_revision": document.revision,
        "commit_workflow": "Choose a candidate and call plan_project_edit/edit_project with relink_media and expected_revision.",
    }


def restore_backup(arguments: dict[str, object]) -> dict[str, object]:
    project_path = expand_path(arguments.get("project_path", ""))
    backup_path = expand_path(arguments.get("backup_path", ""))
    force = _boolean(arguments.get("force", False), "force")
    expected_revision = arguments.get("expected_revision")
    if expected_revision is not None and not isinstance(expected_revision, str):
        raise ToolError("expected_revision must be a SHA-256 string.")
    if not is_project_backup(project_path, backup_path):
        raise ToolError(
            "backup_path is not one of this project's backups.",
            code="backup_not_owned_by_project",
            recommended_action="list_project_backups_and_choose_backup",
            recommended_tool="list_project_backups",
            details={
                "project_path": str(project_path),
                "backup_path": str(backup_path),
            },
        )
    document = ProjectDocument.load(backup_path)
    document.path = project_path
    return {
        "restored": True,
        **_write_validated(
            document,
            expected_revision=expected_revision,
            force=force,
            timeout=60,
        ),
    }
