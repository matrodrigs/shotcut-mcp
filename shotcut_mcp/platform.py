"""Public Shotcut/MLT orchestration interface.

Path policy, process supervision, and media inspection are deep modules beneath
this seam. Keeping orchestration here preserves the stable imports used by MCP
handlers and allows tests to replace process functions at the public interface.
"""

from __future__ import annotations

import copy
import hashlib
import math
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

from . import MLT_VERSION, MLT_VERSION_FAMILY, SHOTCUT_VERSION, TESTED_RUNTIME_STACKS
from .editing.project_snapshot import ProjectRenderInput, load_project_render_input
from .errors import RequestCancelled, ToolError
from .infrastructure.path_policy import (
    PathPolicy,
    enforce_project_resource_policy,
    expand_path,
    is_network_resource,
    path_policy,
    project_network_resources,
)
from .infrastructure.processes import (
    MLT_ENVIRONMENT_KEYS,
    Executables,
    creation_flags,
    discover_executables,
    require_executable,
    run_capture,
    runtime_identity,
    start_background_process,
    start_render_supervisor,
    sys_platform,
    terminate_process,
)
from .infrastructure.storage import OutputTransaction, managed_preview_path, staged_file
from .media.analysis import (
    VISUAL_SOURCE_OPTIONS,
    QualityAnalyzerCapability,
    analyze_media_quality,
    is_interval_analysis,
    is_managed_preview,
    media_duration,
    probe_media_raw,
    quality_analyzer_capabilities,
    shotcut_file_hash,
    source_sample_times,
    summarize_media,
)
from .protocol import cancellation_requested, is_array, is_object, report_progress

ServiceList = TypedDict(
    "ServiceList", {"kind": str, "count": int, "services": list[str]}
)

ExecutableStatus = TypedDict(
    "ExecutableStatus",
    {
        "found": bool,
        "path": str | None,
        "version": str | None,
        "version_error": str | None,
    },
)
_RepositoryStatus = TypedDict(
    "_RepositoryStatus", {"repository_ready": bool, "repository_error": str | None}
)


class MeltStatus(ExecutableStatus, _RepositoryStatus):
    pass


RuntimeStatus = TypedDict(
    "RuntimeStatus",
    {
        "ready": bool,
        "shotcut": ExecutableStatus,
        "melt": MeltStatus,
        "ffprobe": ExecutableStatus,
        "ffmpeg": ExecutableStatus,
        "environment_overrides": dict[str, str | None],
        "path_policy": PathPolicy,
    },
)
ServiceDescription = TypedDict(
    "ServiceDescription",
    {"kind": str, "name": str, "available": bool, "metadata": str | None},
)
ServiceDescriptionError = TypedDict(
    "ServiceDescriptionError", {"available": bool, "error": str}
)
RepositoryCheck = TypedDict("RepositoryCheck", {"passed": bool, "error": str | None})
_VersionFields = TypedDict("_VersionFields", {"expected": str, "detected": str | None})


class VersionCheck(RepositoryCheck, _VersionFields):
    pass


RnnoiseCheck = TypedDict(
    "RnnoiseCheck",
    {
        "passed": bool,
        "preferred_service": str,
        "services": dict[str, ServiceDescription | ServiceDescriptionError],
        "note": str,
    },
)
CompatibilityIssue = TypedDict(
    "CompatibilityIssue",
    {
        "code": str,
        "severity": Literal["warning", "error"],
        "message": str,
        "recommended_action": str,
    },
)
CompatibilityReport = TypedDict(
    "CompatibilityReport",
    {
        "compatible": bool,
        "status": Literal["tested", "untested", "failed"],
        "runtime_ready": bool,
        "validated_stack": dict[str, str],
        "tested_stacks": list[dict[str, str]],
        "serialization": dict[str, str],
        "issues": list[CompatibilityIssue],
        "checks": dict[str, VersionCheck | RepositoryCheck | RnnoiseCheck],
        "quality_analyzers": dict[str, QualityAnalyzerCapability],
        "path_policy": PathPolicy,
    },
)

_SERVICE_CACHE: dict[tuple[object, ...], ServiceList] = {}
_SERVICE_LOCK = threading.Lock()
_MELT_READY_CACHE: set[tuple[object, ...]] = set()
_MELT_READY_LOCK = threading.Lock()
MLT_WARMUP_ATTEMPTS = 3
MLT_WARMUP_BASE_TIMEOUT_SECONDS = 5
_ENCODER_CACHE: dict[tuple[object, ...], dict[str, object]] = {}
_ENCODER_LOCK = threading.Lock()
_VERSION_CACHE: dict[tuple[object, ...], tuple[float, str]] = {}
_DESCRIPTION_CACHE: dict[tuple[object, ...], tuple[float, ServiceDescription]] = {}
_DIAGNOSTIC_LOCK = threading.Lock()
_STATUS_IN_FLIGHT: dict[Executables, Future[RuntimeStatus | None]] = {}
_VERSION_WORKERS = ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="shotcut-version"
)
DIAGNOSTIC_CACHE_SECONDS = 60
DIAGNOSTIC_CACHE_ENTRIES = 64

__all__ = [
    "MLT_ENVIRONMENT_KEYS",
    "Executables",
    "analyze_media_quality",
    "available_encoders",
    "compatibility_doctor",
    "creation_flags",
    "describe_service",
    "detect_hardware_encoders",
    "discover_executables",
    "discover_media",
    "enforce_project_resource_policy",
    "ensure_melt_ready",
    "expand_path",
    "is_managed_preview",
    "is_network_resource",
    "list_services",
    "media_duration",
    "open_in_shotcut",
    "path_policy",
    "probe_media_raw",
    "project_network_resources",
    "render_contact_sheet",
    "render_media_contact_sheet",
    "render_preview",
    "render_preview_batch",
    "render_source_contact_sheet",
    "require_executable",
    "require_ready_melt",
    "run_capture",
    "shotcut_file_hash",
    "start_background_process",
    "start_render_supervisor",
    "status",
    "summarize_media",
    "sys_platform",
    "terminate_process",
    "validate_project_file",
    "version_line",
]


_MEDIA_EXTENSIONS = {
    **dict.fromkeys(
        [
            ".3gp",
            ".avi",
            ".flv",
            ".m2t",
            ".m2ts",
            ".m4v",
            ".mkv",
            ".mov",
            ".mp4",
            ".mpeg",
            ".mpg",
            ".mts",
            ".mxf",
            ".ogv",
            ".ts",
            ".vob",
            ".webm",
            ".wmv",
        ],
        "video",
    ),
    **dict.fromkeys(
        [
            ".aac",
            ".aif",
            ".aiff",
            ".alac",
            ".flac",
            ".m4a",
            ".mp3",
            ".oga",
            ".ogg",
            ".opus",
            ".wav",
            ".wma",
        ],
        "audio",
    ),
    **dict.fromkeys(
        [
            ".avif",
            ".bmp",
            ".gif",
            ".heic",
            ".heif",
            ".jpeg",
            ".jpg",
            ".png",
            ".svg",
            ".tif",
            ".tiff",
            ".webp",
        ],
        "image",
    ),
}


def _discover_media_files(
    root: Path, recursive: bool, deadline: float
) -> tuple[list[tuple[str, Path, os.stat_result]], int, int]:
    pending = [(root, 0)]
    files: list[tuple[str, Path, os.stat_result]] = []
    scanned = 0
    skipped = 0
    include_previews = is_managed_preview(root)
    while pending:
        directory, depth = pending.pop()
        try:
            with os.scandir(
                expand_path(str(directory), enforce_network_policy=True)
            ) as entries:
                for entry in entries:
                    if cancellation_requested():
                        raise RequestCancelled("Media discovery cancelled.")
                    scanned += 1
                    if scanned > 20_000 or time.monotonic() >= deadline:
                        raise ToolError(
                            "Media discovery exceeded 20,000 entries or 30 seconds. "
                            "Choose a smaller folder or disable recursive discovery.",
                            code="media_discovery_limit_exceeded",
                            recommended_action="choose_narrower_folder_and_retry",
                            recommended_tool="discover_media",
                        )
                    candidate = Path(entry.path)
                    try:
                        authorized = expand_path(
                            str(candidate), enforce_network_policy=True
                        )
                        if not include_previews and is_managed_preview(authorized):
                            skipped += 1
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if authorized != candidate:
                                skipped += 1
                                continue
                            if recursive:
                                if depth >= 16:
                                    raise ToolError(
                                        "Recursive media discovery is limited to 16 levels.",
                                        code="media_discovery_limit_exceeded",
                                        recommended_action="choose_narrower_folder_and_retry",
                                        recommended_tool="discover_media",
                                    )
                                pending.append((candidate, depth + 1))
                        elif candidate.suffix.lower() in _MEDIA_EXTENSIONS:
                            if authorized.is_file():
                                files.append(
                                    (
                                        candidate.relative_to(root).as_posix(),
                                        authorized,
                                        authorized.stat(),
                                    )
                                )
                        elif entry.is_symlink():
                            skipped += 1
                    except ToolError as exc:
                        if exc.code == "media_discovery_limit_exceeded":
                            raise
                        skipped += 1
                    except OSError:
                        skipped += 1
        except OSError as exc:
            raise ToolError(
                f"Could not read media folder: {exc}",
                code="media_discovery_failed",
                recommended_action="check_folder_access_and_retry",
                recommended_tool="discover_media",
            ) from exc
    files.sort(key=lambda item: (item[0].casefold(), item[0]))
    return files, scanned, skipped


def discover_media(arguments: dict[str, object]) -> dict[str, object]:
    recursive = arguments.get("recursive", False)
    include_metadata = arguments.get("include_metadata", False)
    limit = arguments.get("limit", 50)
    cursor = arguments.get("cursor")
    if not isinstance(recursive, bool) or not isinstance(include_metadata, bool):
        raise ToolError("recursive and include_metadata must be booleans.")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        raise ToolError("limit must be an integer between 1 and 200.")
    if cursor is not None and (
        not isinstance(cursor, str)
        or re.fullmatch(r"[a-f0-9]{64}:[0-9]{1,5}", cursor) is None
    ):
        raise ToolError(
            "cursor must be a next_cursor returned by discover_media.",
            code="invalid_discovery_cursor",
            recommended_action="restart_discovery_without_cursor",
            recommended_tool="discover_media",
        )
    if cancellation_requested():
        raise RequestCancelled("Media discovery cancelled.")
    root = expand_path(arguments.get("folder_path"), enforce_network_policy=True)
    if not root.is_dir():
        raise ToolError(
            f"Media folder not found: {root}",
            code="media_folder_not_found",
            recommended_action="choose_existing_folder_and_retry",
            recommended_tool="discover_media",
        )
    deadline = time.monotonic() + 30
    files, scanned, skipped = _discover_media_files(root, recursive, deadline)
    digest = hashlib.sha256(f"{root}\0{recursive}\0".encode())
    for relative, path, stat in files:
        digest.update(
            f"{relative}\0{path}\0{stat.st_dev}\0{stat.st_ino}\0"
            f"{stat.st_size}\0{stat.st_mtime_ns}\0{stat.st_ctime_ns}\0".encode()
        )
    revision = digest.hexdigest()
    offset = 0
    if isinstance(cursor, str):
        previous_revision, _, previous_offset = cursor.partition(":")
        offset = int(previous_offset)
        if previous_revision != revision or not 0 < offset < len(files):
            raise ToolError(
                "The media listing changed or the cursor no longer identifies a page.",
                code="media_discovery_revision_conflict",
                recommended_action="restart_discovery_without_cursor",
                recommended_tool="discover_media",
                details={"current_revision": revision},
            )
    items: list[dict[str, object]] = []
    page = files[offset : offset + limit]
    for relative, path, stat in page:
        if cancellation_requested():
            raise RequestCancelled("Media discovery cancelled.")
        item: dict[str, object] = {
            "path": str(path),
            "relative_path": relative,
            "kind": _MEDIA_EXTENSIONS[Path(relative).suffix.lower()],
            "size_bytes": stat.st_size,
        }
        if is_managed_preview(path):
            item["managed_preview"] = True
        if include_metadata:
            try:
                remaining = int(deadline - time.monotonic())
                if remaining <= 0:
                    raise ToolError(
                        "Metadata was not probed within the 30-second discovery budget. "
                        "Use probe_media for this file.",
                        code="media_discovery_probe_timeout",
                    )
                media = summarize_media(
                    expand_path(str(path), enforce_network_policy=True),
                    timeout_seconds=remaining,
                )
                video = next(
                    (
                        stream
                        for stream in media["streams"]
                        if stream["type"] == "video"
                    ),
                    None,
                )
                audio = next(
                    (
                        stream
                        for stream in media["streams"]
                        if stream["type"] == "audio"
                    ),
                    None,
                )
                item["metadata"] = {
                    "duration_seconds": media["duration_seconds"],
                    "has_video": video is not None,
                    "has_audio": audio is not None,
                    "width": video.get("width") if video else None,
                    "height": video.get("height") if video else None,
                    "display_width": video.get("display_width") if video else None,
                    "display_height": video.get("display_height") if video else None,
                    "rotation_degrees": video.get("rotation_degrees")
                    if video
                    else None,
                    "frame_rate": video.get("frame_rate") if video else None,
                    "audio_channels": audio.get("channels") if audio else None,
                }
            except RequestCancelled:
                raise
            except (ToolError, OSError) as exc:
                item["probe_error"] = {
                    "code": exc.code
                    if isinstance(exc, ToolError)
                    else "media_probe_failed",
                    "message": str(exc)[-500:],
                }
        items.append(item)
    next_offset = offset + len(page)
    return {
        "folder_path": str(root),
        "recursive": recursive,
        "revision": revision,
        "items": items,
        "total": len(files),
        "offset": offset,
        "next_cursor": f"{revision}:{next_offset}"
        if next_offset < len(files)
        else None,
        "scanned_entries": scanned,
        "skipped_entries": skipped,
    }


def _check_runtime_cancellation() -> None:
    if cancellation_requested():
        raise RequestCancelled("Runtime diagnostics cancelled.")


@contextmanager
def _melt_ready_guard() -> Iterator[None]:
    while not _MELT_READY_LOCK.acquire(timeout=0.05):
        _check_runtime_cancellation()
    try:
        _check_runtime_cancellation()
        yield
    finally:
        _MELT_READY_LOCK.release()


def ensure_melt_ready(
    melt: Path,
    *,
    attempts: int = MLT_WARMUP_ATTEMPTS,
    timeout: int = MLT_WARMUP_BASE_TIMEOUT_SECONDS,
) -> None:
    """Warm MLT's module repository and tolerate one-time cold starts.

    A newly installed or extracted Windows build can spend long enough loading
    its DLL-backed modules that an ordinary validation command times out. A
    short terminated attempt warms the operating-system loader. Later attempts
    receive progressively longer timeouts so initialization work that restarts
    in each process can still complete. Cache readiness by executable identity
    so normal operations pay no repeated startup probe.
    """

    cache_key = runtime_identity(melt)
    with _melt_ready_guard():
        if cache_key in _MELT_READY_CACHE:
            return

        last_timeout: ToolError | None = None
        command = [str(melt), "-query", "consumers"]
        attempt_timeouts = [timeout * (2**index) for index in range(attempts)]
        for attempt_timeout in attempt_timeouts:
            try:
                result = run_capture(command, timeout=attempt_timeout)
            except ToolError as exc:
                if not isinstance(exc.__cause__, subprocess.TimeoutExpired):
                    raise
                last_timeout = exc
                continue
            if result.returncode:
                detail = (result.stderr.strip() or result.stdout.strip())[-1200:]
                raise ToolError(
                    f"MLT repository initialization failed: {detail or 'unknown error'}",
                    code="mlt_repository_unavailable",
                    recommended_action="run_compatibility_diagnostics",
                    recommended_tool="shotcut_doctor",
                )
            if len(_MELT_READY_CACHE) > 16:
                _MELT_READY_CACHE.clear()
            _MELT_READY_CACHE.add(cache_key)
            return

        raise ToolError(
            f"MLT repository initialization timed out after {attempts} attempts.",
            code="mlt_repository_timeout",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
            details={
                "attempts": attempts,
                "attempt_timeouts_seconds": attempt_timeouts,
            },
        ) from last_timeout


def require_ready_melt() -> Path:
    melt = require_executable(discover_executables().melt, "melt", "SHOTCUT_MELT_PATH")
    ensure_melt_ready(melt)
    return melt


def version_line(executable: Path | None, args: list[str]) -> str | None:
    if executable is None:
        return None
    key = (*runtime_identity(executable), tuple(args))
    with _DIAGNOSTIC_LOCK:
        cached = _VERSION_CACHE.get(key)
        if (
            cached is not None
            and time.monotonic() - cached[0] < DIAGNOSTIC_CACHE_SECONDS
        ):
            return cached[1]
    result = run_capture([str(executable), *args], timeout=10)
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    version = output.splitlines()[0] if output else None
    if result.returncode:
        raise ToolError(
            f"{executable.name} version check exited with code {result.returncode}: {output[-500:]}"
        )
    if version:
        with _DIAGNOSTIC_LOCK:
            if len(_VERSION_CACHE) >= DIAGNOSTIC_CACHE_ENTRIES:
                _VERSION_CACHE.clear()
            _VERSION_CACHE[key] = (time.monotonic(), version)
    return version


def _executable_status(executable: Path | None, args: list[str]) -> ExecutableStatus:
    version = None
    error = None
    try:
        version = version_line(executable, args)
    except RequestCancelled:
        raise
    except ToolError as exc:
        error = str(exc)
    return {
        "found": executable is not None,
        "path": str(executable) if executable else None,
        "version": version,
        "version_error": error,
    }


def status() -> RuntimeStatus:
    executables = discover_executables()
    check: Future[RuntimeStatus | None] = Future()
    while True:
        with _DIAGNOSTIC_LOCK:
            active = _STATUS_IN_FLIGHT.setdefault(executables, check)
        if active is check:
            break
        while not active.done():
            _check_runtime_cancellation()
            wait([active], timeout=0.05)
        _check_runtime_cancellation()
        if (shared := active.result()) is not None:
            return copy.deepcopy(shared)

    result = None
    try:
        _check_runtime_cancellation()
        result = _runtime_status(executables)
        return result
    finally:
        with _DIAGNOSTIC_LOCK:
            del _STATUS_IN_FLIGHT[executables]
        # If the initiating request was cancelled, waiters can start their own check.
        check.set_result(copy.deepcopy(result))


def _runtime_status(executables: Executables) -> RuntimeStatus:
    versions = [
        _VERSION_WORKERS.submit(copy_context().run, _executable_status, path, [flag])
        for path, flag in (
            (executables.shotcut, "--version"),
            (executables.melt, "--version"),
            (executables.ffprobe, "-version"),
            (executables.ffmpeg, "-version"),
        )
    ]
    repository_ready = False
    repository_error = None
    try:
        if executables.melt is not None:
            ensure_melt_ready(executables.melt)
            repository_ready = True
    except RequestCancelled:
        raise
    except ToolError as exc:
        repository_error = str(exc)
    finally:
        wait(versions)
    shotcut, melt, ffprobe, ffmpeg = (probe.result() for probe in versions)
    _check_runtime_cancellation()
    return {
        "ready": all(
            tool["found"] and tool["version"]
            for tool in (shotcut, melt, ffprobe, ffmpeg)
        )
        and repository_ready,
        "shotcut": shotcut,
        "melt": {
            **melt,
            "repository_ready": repository_ready,
            "repository_error": repository_error,
        },
        "ffprobe": ffprobe,
        "ffmpeg": ffmpeg,
        "environment_overrides": {
            key: os.environ.get(key)
            for key in (
                "SHOTCUT_PATH",
                "SHOTCUT_MELT_PATH",
                "SHOTCUT_FFPROBE_PATH",
                "SHOTCUT_FFMPEG_PATH",
                "SHOTCUT_MCP_ALLOWED_ROOTS",
                "SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS",
                "SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES",
                "SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES",
                "SHOTCUT_MCP_MAX_WORKERS",
                "SHOTCUT_MCP_MAX_PENDING",
                "SHOTCUT_MCP_MAX_ACTIVE_RENDERS",
                "SHOTCUT_MCP_MAX_MESSAGE_BYTES",
                *MLT_ENVIRONMENT_KEYS,
            )
        },
        "path_policy": path_policy(),
    }


def validate_project_file(project_path: Path, timeout: int = 30) -> dict[str, object]:
    enforce_project_resource_policy(project_path)
    melt = require_ready_melt()
    result = run_capture(
        [
            str(melt),
            str(project_path),
            "in=0",
            "out=0",
            "-consumer",
            "null",
            "real_time=-1",
            "terminate_on_pause=1",
            "-silent",
        ],
        timeout=timeout,
    )
    diagnostic = "\n".join(
        part for part in (result.stdout, result.stderr) if part
    ).strip()
    return {
        "valid": result.returncode == 0,
        "return_code": result.returncode,
        "diagnostic": diagnostic[-4000:] or None,
    }


def list_services(kind: object) -> ServiceList:
    if not isinstance(kind, str) or kind not in {
        "filter",
        "transition",
        "producer",
        "consumer",
        "link",
    }:
        raise ToolError("kind must be filter, transition, producer, consumer, or link.")
    melt = require_ready_melt()
    cache_key = (*runtime_identity(melt), kind)
    with _SERVICE_LOCK:
        cached = _SERVICE_CACHE.get(cache_key)
    if cached is not None:
        return cached
    result = run_capture([str(melt), "-query", f"{kind}s"], timeout=30)
    if result.returncode:
        detail = (result.stderr.strip() or result.stdout.strip())[-1200:]
        raise ToolError(
            f"MLT service query failed: {detail or result.returncode}",
            code="mlt_service_query_failed",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
            details={"kind": kind, "return_code": result.returncode},
        )
    names = sorted(
        set(re.findall(r"^\s*-\s+([^\s#]+)\s*$", result.stdout, re.MULTILINE))
    )
    payload: ServiceList = {"kind": kind, "count": len(names), "services": names}
    with _SERVICE_LOCK:
        if len(_SERVICE_CACHE) > 64:
            _SERVICE_CACHE.clear()
        _SERVICE_CACHE[cache_key] = payload
    return payload


def describe_service(kind: object, name: object) -> ServiceDescription:
    if not isinstance(kind, str) or kind not in {
        "filter",
        "transition",
        "producer",
        "consumer",
        "link",
    }:
        raise ToolError("kind must be filter, transition, producer, consumer, or link.")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.:+-]+", name):
        raise ToolError("Invalid MLT service name.")
    melt = require_ready_melt()
    key = (*runtime_identity(melt), kind, name)
    with _DIAGNOSTIC_LOCK:
        cached = _DESCRIPTION_CACHE.get(key)
        if (
            cached is not None
            and time.monotonic() - cached[0] < DIAGNOSTIC_CACHE_SECONDS
        ):
            return cached[1].copy()
    result = run_capture([str(melt), "-query", f"{kind}={name}"], timeout=30)
    text = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    missing = bool(re.search(r"\bNo metadata for\b", text, re.I))
    description: ServiceDescription = {
        "kind": kind,
        "name": name,
        "available": result.returncode == 0 and bool(text) and not missing,
        "metadata": text[-20000:] or None,
    }
    if description["available"]:
        with _DIAGNOSTIC_LOCK:
            if len(_DESCRIPTION_CACHE) >= DIAGNOSTIC_CACHE_ENTRIES:
                _DESCRIPTION_CACHE.clear()
            _DESCRIPTION_CACHE[key] = (time.monotonic(), description.copy())
    return description


def _extract_version(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(r"\b\d+\.\d+(?:\.\d+)*(?:[-+][\w.-]+)?\b", value)
    return match.group(0) if match else None


def _safe_service_description(
    kind: str, name: str
) -> ServiceDescription | ServiceDescriptionError:
    try:
        return describe_service(kind, name)
    except RequestCancelled:
        raise
    except ToolError as exc:
        return {"available": False, "error": str(exc)}


def compatibility_doctor(runtime: RuntimeStatus | None = None) -> CompatibilityReport:
    if runtime is None:
        runtime = status()
    repository_error = runtime["melt"]["repository_error"]
    repository_ready = runtime["melt"]["repository_ready"]
    shotcut_version = runtime["shotcut"]["version"]
    mlt_version = runtime["melt"]["version"]
    detected_shotcut = _extract_version(shotcut_version)
    detected_mlt = _extract_version(mlt_version)
    tested = (detected_shotcut, detected_mlt) in TESTED_RUNTIME_STACKS
    issues: list[CompatibilityIssue] = []
    for name, tool in (
        ("shotcut", runtime["shotcut"]),
        ("mlt", runtime["melt"]),
        ("ffmpeg", runtime["ffmpeg"]),
        ("ffprobe", runtime["ffprobe"]),
    ):
        if not tool["found"] or not tool["version"]:
            issues.append(
                {
                    "code": f"{name}_unavailable",
                    "severity": "error",
                    "message": tool["version_error"]
                    or f"Could not read the {name} executable version.",
                    "recommended_action": (
                        "Check the executable path and installation, then rerun shotcut_doctor."
                    ),
                }
            )

    rnnoise = {
        kind: _safe_service_description(kind, "rnnoise") for kind in ("link", "filter")
    }
    rnnoise_available = any(bool(item.get("available")) for item in rnnoise.values())
    if not repository_ready:
        issues.append(
            {
                "code": "repository_unavailable",
                "severity": "error",
                "message": repository_error or "The MLT repository is unavailable.",
                "recommended_action": "Check the Melt installation and MLT environment overrides.",
            }
        )
    if not rnnoise_available:
        issues.append(
            {
                "code": "rnnoise_unavailable",
                "severity": "error",
                "message": "RNNoise is unavailable as both a link and a filter.",
                "recommended_action": "Check the Shotcut RNNoise module; inspect checks.rnnoise.services for details.",
            }
        )
    runtime_ready = not issues
    if not tested and runtime_ready:
        issues.append(
            {
                "code": "untested_runtime",
                "severity": "warning",
                "message": "This Shotcut/MLT combination has not been validated by integration tests.",
                "recommended_action": (
                    "Continue with normal project validation and preview checks. "
                    "Do not block solely on the version or claim confirmed compatibility."
                ),
            }
        )

    checks: dict[str, VersionCheck | RepositoryCheck | RnnoiseCheck] = {
        "shotcut": VersionCheck(
            {
                "passed": detected_shotcut
                in {shotcut for shotcut, _ in TESTED_RUNTIME_STACKS},
                "expected": ", ".join(shotcut for shotcut, _ in TESTED_RUNTIME_STACKS),
                "detected": shotcut_version,
                "error": runtime["shotcut"]["version_error"],
            }
        ),
        "mlt": VersionCheck(
            {
                "passed": detected_mlt in {mlt for _, mlt in TESTED_RUNTIME_STACKS},
                "expected": ", ".join(mlt for _, mlt in TESTED_RUNTIME_STACKS),
                "detected": mlt_version,
                "error": runtime["melt"]["version_error"],
            }
        ),
        "repository": {
            "passed": repository_ready,
            "error": repository_error,
        },
        "rnnoise": {
            "passed": rnnoise_available,
            "preferred_service": "link",
            "services": rnnoise,
            "note": (
                "RNNoise is checked independently because a successful consumers "
                "preflight does not prove that the RNNoise module loaded."
            ),
        },
    }
    return {
        "compatible": tested and runtime_ready,
        "status": "failed" if not runtime_ready else "tested" if tested else "untested",
        "runtime_ready": runtime_ready,
        "validated_stack": {
            "shotcut": SHOTCUT_VERSION,
            "mlt": MLT_VERSION_FAMILY,
        },
        "tested_stacks": [
            {"shotcut": shotcut, "mlt": mlt} for shotcut, mlt in TESTED_RUNTIME_STACKS
        ],
        "serialization": {"shotcut": SHOTCUT_VERSION, "mlt": MLT_VERSION},
        "issues": issues,
        "checks": checks,
        "quality_analyzers": quality_analyzer_capabilities(
            Path(ffmpeg_path) if (ffmpeg_path := runtime["ffmpeg"]["path"]) else None
        ),
        "path_policy": path_policy(),
    }


def open_in_shotcut(path: Path, fullscreen: bool = False) -> dict[str, object]:
    if not path.exists():
        raise ToolError(
            f"File or directory not found: {path}",
            code="path_not_found",
            recommended_action="check_path_and_retry",
            details={"path": str(path)},
        )
    if path.suffix.lower() in {".mlt", ".xml"} and path.is_file():
        enforce_project_resource_policy(path)
    shotcut = require_executable(
        discover_executables().shotcut, "Shotcut", "SHOTCUT_PATH"
    )
    command = [str(shotcut), *(["--fullscreen"] if fullscreen else []), str(path)]
    try:
        process = start_background_process(command)
    except OSError as exc:
        raise ToolError(
            f"Could not open Shotcut: {exc}",
            code="shotcut_open_failed",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
            details={"path": str(path)},
        ) from exc
    return {"opened": True, "path": str(path), "pid": process.pid}


def timeline_silences(
    project_path: Path, first: int, last: int, options: dict[str, object]
) -> list[tuple[float, float]]:
    enforce_project_resource_policy(project_path)
    melt = require_ready_melt()
    with tempfile.TemporaryDirectory(prefix="shotcut-mcp-audio-") as folder:
        audio = Path(folder) / "mix.wav"
        result = run_capture(
            [
                str(melt),
                str(project_path),
                f"in={first}",
                f"out={last}",
                "-consumer",
                f"avformat:{audio}",
                "f=wav",
                "vn=1",
                "acodec=pcm_s16le",
                "frequency=48000",
                "channels=2",
                "real_time=-1",
                "terminate_on_pause=1",
                "-silent",
            ],
            timeout=180,
        )
        if result.returncode or not audio.is_file():
            raise ToolError(
                "Could not render the timeline audio for analysis.",
                recommended_tool="validate_project",
            )
        analysis = analyze_media_quality(
            audio, {**options, "analyzers": ["silence"], "max_intervals": 500}
        )["analyzers"]["silence"]
    if analysis["status"] != "ok" or not analysis["streams"]:
        raise ToolError(
            "Timeline silence detection is unavailable.",
            recommended_tool="shotcut_doctor",
        )
    stream = analysis["streams"][0]
    if not is_interval_analysis(stream) or stream["intervals_truncated"]:
        raise ToolError(
            "Could not obtain complete silence intervals; choose a shorter range."
        )
    return [
        (item["start_seconds"], item["end_seconds"])
        for item in stream["intervals"]
        if item["start_seconds"] is not None and item["end_seconds"] is not None
    ]


def render_preview(
    project_path: Path,
    output_path: Path | None,
    frame: int,
    overwrite: bool,
    *,
    expected_revision: str | None = None,
) -> dict[str, object]:
    snapshot = load_project_render_input(
        project_path, expected_revision=expected_revision
    )
    snapshot.require_frame(frame)
    managed_output = output_path is None
    if managed_output:
        output_path = managed_preview_path(project_path, "preview.png")
        overwrite = True
    assert output_path is not None
    output = OutputTransaction.prepare(
        output_path, overwrite=overwrite, protected_paths=(project_path,)
    )
    try:
        # Explicit RGBA avoids codec-selected RGB conversion that shifts timeremap
        # colors in Windows builds. Keep the processing and PNG formats aligned.
        with staged_file(project_path, snapshot.source, mode=0o600) as source:
            enforce_project_resource_policy(source)
            melt = require_ready_melt()
            result = run_capture(
                [
                    str(melt),
                    str(source),
                    f"in={frame}",
                    f"out={frame}",
                    "-consumer",
                    f"avformat:{output.temporary}",
                    "f=image2",
                    "vcodec=png",
                    "mlt_image_format=rgba",
                    "pix_fmt=rgba",
                    "real_time=-1",
                    "terminate_on_pause=1",
                    "-silent",
                ],
                timeout=120,
            )
        if result.returncode or not output.temporary.is_file():
            detail = "\n".join(
                part for part in (result.stdout, result.stderr) if part
            ).strip()
            raise ToolError(
                "Failed to generate preview: "
                + (detail[-2000:] or "output was not created"),
                code="preview_failed",
                recommended_action="validate_project_and_retry",
                recommended_tool="validate_project",
                details={"project_path": str(project_path), "frame": frame},
            )
        if cancellation_requested():
            raise RequestCancelled("Preview publication cancelled by the MCP client.")
        output.commit()
    finally:
        output.cleanup()
    return {
        "created": True,
        "path": str(output_path),
        "frame": frame,
        "revision": snapshot.revision,
        "size_bytes": output_path.stat().st_size,
        "managed_output": managed_output,
    }


def _render_preview_frames(
    project_path: Path, snapshot: ProjectRenderInput, frames: list[int], directory: Path
) -> list[Path]:
    """Select exact source frames through one XML producer and one Melt process."""
    enforce_project_resource_policy(project_path)
    wrapper = ET.Element("mlt", {"producer": "frames"})
    ET.SubElement(wrapper, "profile", snapshot.profile)
    producer = ET.SubElement(wrapper, "producer", {"id": "source"})
    ET.SubElement(producer, "property", {"name": "mlt_service"}).text = "xml"
    ET.SubElement(producer, "property", {"name": "resource"}).text = str(
        project_path.resolve()
    )
    playlist = ET.SubElement(wrapper, "playlist", {"id": "frames"})
    for frame in frames:
        ET.SubElement(
            playlist,
            "entry",
            {"producer": "source", "in": str(frame), "out": str(frame)},
        )
    selection = directory / "frames.mlt"
    ET.ElementTree(wrapper).write(selection, encoding="utf-8", xml_declaration=True)
    melt = require_ready_melt()
    result = run_capture(
        [
            str(melt),
            str(selection),
            "-consumer",
            f"avformat:{directory / 'frame-%06d.png'}",
            "f=image2",
            "vcodec=png",
            "mlt_image_format=rgba",
            "pix_fmt=rgba",
            "start_number=0",
            "an=1",
            "real_time=-1",
            "terminate_on_pause=1",
            "-silent",
        ],
        timeout=120,
    )
    outputs = [directory / f"frame-{index:06d}.png" for index in range(len(frames))]
    if result.returncode or not all(path.is_file() for path in outputs):
        detail = (result.stderr.strip() or result.stdout.strip())[-2000:]
        raise ToolError(
            f"Failed to generate previews: {detail or 'missing frames'}",
            code="preview_failed",
            recommended_action="validate_project_and_retry",
            recommended_tool="validate_project",
            details={"project_path": str(project_path), "frames": frames},
        )
    if cancellation_requested():
        raise RequestCancelled("Preview rendering cancelled by the MCP client.")
    return outputs


def render_preview_batch(
    project_path: Path,
    requests: list[tuple[int, Path]],
    overwrite: bool = False,
    *,
    expected_revision: str | None = None,
) -> dict[str, object]:
    """Render a bounded deterministic set of project frames."""

    if not 1 <= len(requests) <= 64:
        raise ToolError("A preview batch must contain between 1 and 64 frames.")
    normalized = [os.path.normcase(str(path.resolve())) for _, path in requests]
    if len(set(normalized)) != len(normalized):
        raise ToolError("Every preview batch output path must be unique.")
    snapshot = load_project_render_input(
        project_path, expected_revision=expected_revision
    )
    report_progress(0, len(requests), "Starting preview batch.")
    results: list[dict[str, object]] = [{} for _ in requests]
    pending: list[tuple[int, int, OutputTransaction]] = []
    for index, (frame, output_path) in enumerate(requests):
        results[index] = {"created": False, "path": str(output_path), "frame": frame}
        try:
            snapshot.require_frame(frame)
            output = OutputTransaction.prepare(
                output_path, overwrite=overwrite, protected_paths=(project_path,)
            )
            pending.append((index, frame, output))
        except (ToolError, OSError) as exc:
            results[index]["error"] = str(exc)
    try:
        if pending:
            with tempfile.TemporaryDirectory(prefix="shotcut-mcp-frames-") as directory:
                try:
                    with staged_file(
                        project_path, snapshot.source, mode=0o600
                    ) as source:
                        rendered = _render_preview_frames(
                            source,
                            snapshot,
                            [frame for _, frame, _ in pending],
                            Path(directory),
                        )
                except RequestCancelled:
                    raise
                except (ToolError, OSError) as exc:
                    for index, _, _ in pending:
                        results[index]["error"] = str(exc)
                else:
                    for source, (index, _frame, output) in zip(
                        rendered, pending, strict=True
                    ):
                        if cancellation_requested():
                            raise RequestCancelled(
                                "Preview publication cancelled by the MCP client."
                            )
                        try:
                            shutil.copyfile(source, output.temporary)
                            output.commit()
                            results[index].update(
                                created=True,
                                size_bytes=output.target.stat().st_size,
                                managed_output=False,
                            )
                        except (ToolError, OSError) as exc:
                            results[index]["error"] = str(exc)
                        report_progress(
                            index + 1,
                            len(requests),
                            f"Processed preview {index + 1} of {len(requests)}.",
                        )
        report_progress(len(requests), len(requests), "Preview batch finished.")
    finally:
        for _, _, output in pending:
            output.cleanup()
    return {
        "requested": len(requests),
        "revision": snapshot.revision,
        "created": sum(bool(item.get("created")) for item in results),
        "partial_completion_possible": True,
        "results": results,
    }


def render_contact_sheet(
    project_path: Path,
    output_path: Path | None,
    frames: list[int] | None,
    *,
    columns: int,
    cell_width: int,
    overwrite: bool,
    expected_revision: str | None = None,
    sampling: str = "even",
    sample_count: int = 12,
    in_frame: int | None = None,
    out_frame: int | None = None,
) -> dict[str, object]:
    """Render exact frames privately and atomically assemble one contact sheet."""

    snapshot = load_project_render_input(
        project_path,
        expected_revision=expected_revision,
        include_cuts=sampling == "cuts",
    )
    if frames is None:
        frames = snapshot.sample_frames(sampling, sample_count, in_frame, out_frame)
    elif sampling != "even" or in_frame is not None or out_frame is not None:
        raise ToolError("Use explicit frames or timeline sampling, not both.")
    if not 1 <= len(frames) <= 64:
        raise ToolError("frames must contain between 1 and 64 entries.")
    for frame in frames:
        snapshot.require_frame(frame)
    if not 1 <= columns <= 8:
        raise ToolError("columns must be between 1 and 8.")
    if not 64 <= cell_width <= 1920:
        raise ToolError("cell_width must be between 64 and 1920.")
    managed_output = output_path is None
    if managed_output:
        output_path = managed_preview_path(project_path, "contact-sheet.png")
        overwrite = True
    assert output_path is not None
    if output_path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise ToolError("A contact sheet output must be PNG or JPEG.")
    ffmpeg = require_executable(
        discover_executables().ffmpeg, "ffmpeg", "SHOTCUT_FFMPEG_PATH"
    )
    output = OutputTransaction.prepare(
        output_path, overwrite=overwrite, protected_paths=(project_path,)
    )
    rows = (len(frames) + columns - 1) // columns
    progress_total = len(frames) + 1
    report_progress(0, progress_total, "Starting contact sheet.")
    try:
        with tempfile.TemporaryDirectory(prefix="shotcut-mcp-sheet-") as directory:
            temporary_dir = Path(directory)
            with staged_file(project_path, snapshot.source, mode=0o600) as source:
                _render_preview_frames(source, snapshot, frames, temporary_dir)
            report_progress(
                len(frames), progress_total, "Contact-sheet frames rendered."
            )
            _assemble_stills(
                ffmpeg,
                temporary_dir / "frame-%06d.png",
                output,
                frame_count=len(frames),
                columns=columns,
                cell_width=cell_width,
            )
            if cancellation_requested():
                raise RequestCancelled(
                    "Contact sheet publication cancelled by the MCP client."
                )
            output.commit()
            report_progress(progress_total, progress_total, "Contact sheet assembled.")
    finally:
        output.cleanup()
    return {
        "created": True,
        "path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "columns": columns,
        "rows": rows,
        "revision": snapshot.revision,
        "managed_output": managed_output,
        "cells": [
            {"cell_index": index, "frame": frame} for index, frame in enumerate(frames)
        ],
    }


def _assemble_stills(
    ffmpeg: Path,
    input_pattern: Path,
    output: OutputTransaction,
    *,
    frame_count: int,
    columns: int,
    cell_width: int,
    timeout: int = 180,
) -> None:
    rows = (frame_count + columns - 1) // columns
    codec = "png" if output.target.suffix.lower() == ".png" else "mjpeg"
    result = run_capture(
        [
            str(ffmpeg),
            "-v",
            "error",
            "-y",
            "-framerate",
            "1",
            "-start_number",
            "0",
            "-i",
            str(input_pattern),
            "-vf",
            (
                f"scale={cell_width}:-2:flags=lanczos,"
                f"tile={columns}x{rows}:nb_frames={frame_count}:padding=4:margin=4"
            ),
            "-frames:v",
            "1",
            "-c:v",
            codec,
            str(output.temporary),
        ],
        timeout=timeout,
    )
    if result.returncode or not output.temporary.is_file():
        detail = (result.stderr.strip() or result.stdout.strip())[-2000:]
        raise ToolError(
            f"Failed to assemble contact sheet: {detail or 'no output'}",
            code="contact_sheet_failed",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
        )


@dataclass(frozen=True)
class _MediaFrame:
    path: Path
    time_seconds: float = 0.0
    request_index: int | None = None
    candidate_id: str | None = None

    def identity(self) -> dict[str, object]:
        if self.request_index is None:
            return {"candidate_id": self.candidate_id}
        return {
            "path": str(self.path),
            "request_index": self.request_index,
            "time_seconds": self.time_seconds,
        }


def _source_timeout(deadline: float, *, assembling: bool = False) -> int:
    if cancellation_requested():
        raise RequestCancelled("Source review cancelled.")
    assembly_reserve = 0 if assembling else 15
    remaining = int(deadline - time.monotonic()) - assembly_reserve
    if remaining < 1:
        raise ToolError(
            "Source review exceeded its time budget. Select fewer samples.",
            code="source_review_timeout",
            recommended_action="request_fewer_source_samples",
            recommended_tool="render_source_contact_sheet",
        )
    return remaining if assembling else min(30, remaining)


def _no_frames(
    count: int, skipped: list[dict[str, object]], require_all: bool
) -> ToolError:
    return ToolError(
        "Could not render every requested comparison frame."
        if require_all
        else "None of the candidates produced a visual frame.",
        code="no_visual_frame",
        recommended_action="probe_candidates_or_skip_visualization",
        recommended_tool="probe_media",
        details={"candidate_count": count, "skipped": skipped[:16]},
    )


def _source_selections(requests: object) -> list[tuple[str, int, float]]:
    if not is_array(requests) or not 1 <= len(requests) <= 64:
        raise ToolError("requests must contain between 1 and 64 source selections.")
    selections: list[tuple[str, int, float]] = []
    total = 0
    for index, request in enumerate(requests):
        if not is_object(request) or not isinstance(
            raw_path := request.get("path"), str
        ):
            raise ToolError(f"requests[{index}] must supply a media path.")
        if "samples" in request and "time_seconds" in request:
            raise ToolError(
                f"requests[{index}] accepts time_seconds or samples, not both."
            )
        samples = request.get("samples", 1)
        at = request.get("time_seconds", 0)
        if (
            isinstance(samples, bool)
            or not isinstance(samples, int)
            or not 1 <= samples <= 12
        ):
            raise ToolError("samples must be between 1 and 12.")
        if (
            isinstance(at, bool)
            or not isinstance(at, (int, float))
            or at < 0
            or not math.isfinite(at)
        ):
            raise ToolError("time_seconds must be a finite, non-negative number.")
        total += samples
        selections.append((raw_path, samples if "samples" in request else 0, float(at)))
    if total > 64:
        raise ToolError(
            "A source contact sheet accepts at most 64 frames across all requests.",
            code="source_sample_limit_exceeded",
            recommended_action="request_fewer_source_samples",
            recommended_tool="render_source_contact_sheet",
        )
    return selections


def render_source_contact_sheet(arguments: dict[str, object]) -> dict[str, object]:
    selections = _source_selections(arguments.get("requests"))
    columns = arguments.get("columns", 4)
    width = arguments.get("cell_width", 320)
    if (
        isinstance(columns, bool)
        or not isinstance(columns, int)
        or not 1 <= columns <= 8
        or isinstance(width, bool)
        or not isinstance(width, int)
        or not 64 <= width <= 1920
    ):
        raise ToolError("Invalid contact-sheet grid dimensions.")
    deadline = time.monotonic() + 180
    frames: list[_MediaFrame] = []
    skipped: list[dict[str, object]] = []
    report_progress(0, 100, "Selecting source frames.")
    for index, (raw_path, count, seconds) in enumerate(selections):
        try:
            timeout = _source_timeout(deadline)
            path = expand_path(raw_path)
            if (
                _MEDIA_EXTENSIONS.get(path.suffix.lower()) not in {"video", "image"}
                or not path.is_file()
            ):
                raise ToolError("Choose an existing video or image file.")
            times = source_sample_times(path, count, timeout) if count else [seconds]
        except RequestCancelled:
            raise
        except (ToolError, OSError) as exc:
            skipped.append(
                {
                    "request_index": index,
                    "path": raw_path,
                    "time_seconds": seconds,
                    "reason": str(exc)[-500:],
                }
            )
            continue
        frames.extend(_MediaFrame(path, at, request_index=index) for at in times)
    if not frames:
        raise _no_frames(len(selections), skipped, False)
    destination = managed_preview_path(frames[0].path, "source-sheet.png")
    result = _compose_media_sheet(
        frames,
        destination,
        columns=columns,
        cell_width=width,
        overwrite=True,
        require_all=False,
        skipped=skipped,
        deadline=deadline,
    )
    report_progress(100, 100, "Source contact sheet assembled.")
    return result


def render_media_contact_sheet(
    candidates: list[tuple[str, Path]],
    output_path: Path,
    *,
    columns: int = 4,
    cell_width: int = 320,
    overwrite: bool = False,
    require_all: bool = False,
) -> dict[str, object]:
    """Build a visual candidate map without trying to render a broken project."""

    if not 1 <= len(candidates) <= 64:
        raise ToolError("A media contact sheet accepts between 1 and 64 candidates.")
    if output_path.suffix.lower() not in {".png", ".jpg", ".jpeg"}:
        raise ToolError("A contact sheet output must be PNG or JPEG.")
    if not 1 <= columns <= 8 or not 64 <= cell_width <= 1920:
        raise ToolError("Invalid contact-sheet grid dimensions.")
    return _compose_media_sheet(
        [_MediaFrame(path, candidate_id=name) for name, path in candidates],
        output_path,
        columns=columns,
        cell_width=cell_width,
        overwrite=overwrite,
        require_all=require_all,
        skipped=[],
    )


def _extract_media_frame(
    ffmpeg: Path, frame: _MediaFrame, target: Path, width: int, timeout: int
) -> None:
    result = run_capture(
        [
            str(ffmpeg),
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-ss",
            f"{frame.time_seconds:.9f}",
            *(VISUAL_SOURCE_OPTIONS if frame.request_index is not None else ()),
            "-i",
            str(frame.path),
            "-map",
            "0:v:0",
            "-frames:v",
            "1",
            "-vf",
            f"scale={width}:{width}:force_original_aspect_ratio=decrease:"
            f"reset_sar=1:flags=lanczos,pad={width}:{width}:(ow-iw)/2:(oh-ih)/2,format=rgb24",
            str(target),
        ],
        timeout=timeout,
        max_output_bytes=262_144,
    )
    if result.returncode or not target.is_file() or not target.stat().st_size:
        raise ToolError(result.stderr.strip() or "No video frame at this time.")


def _compose_media_sheet(
    frames: list[_MediaFrame],
    output_path: Path,
    *,
    columns: int,
    cell_width: int,
    overwrite: bool,
    require_all: bool,
    skipped: list[dict[str, object]],
    deadline: float | None = None,
) -> dict[str, object]:
    ffmpeg = require_executable(
        discover_executables().ffmpeg, "ffmpeg", "SHOTCUT_FFMPEG_PATH"
    )
    output = OutputTransaction.prepare(
        output_path,
        overwrite=overwrite,
        protected_paths=tuple(frame.path for frame in frames),
    )
    cells: list[dict[str, object]] = []
    try:
        with tempfile.TemporaryDirectory(
            prefix="shotcut-mcp-media-sheet-"
        ) as directory:
            temporary_dir = Path(directory)
            for index, frame in enumerate(frames):
                target = temporary_dir / f"frame-{len(cells):06d}.png"
                try:
                    timeout = 30 if deadline is None else _source_timeout(deadline)
                    _extract_media_frame(ffmpeg, frame, target, cell_width, timeout)
                except RequestCancelled:
                    raise
                except (ToolError, OSError) as exc:
                    skipped.append({**frame.identity(), "reason": str(exc)[-500:]})
                    target.unlink(missing_ok=True)
                    continue
                cells.append(
                    {
                        "cell_index": len(cells),
                        **frame.identity(),
                        "path": str(frame.path),
                    }
                )
                if frame.request_index is not None:
                    report_progress(
                        (index + 1) * 90 / len(frames), 100, "Rendered source frame."
                    )
            if not cells or (require_all and skipped):
                raise _no_frames(len(frames), skipped, require_all)
            columns = min(columns, len(cells))
            _assemble_stills(
                ffmpeg,
                temporary_dir / "frame-%06d.png",
                output,
                frame_count=len(cells),
                columns=columns,
                cell_width=cell_width,
                timeout=180
                if deadline is None
                else _source_timeout(deadline, assembling=True),
            )
            if cancellation_requested():
                raise RequestCancelled(
                    "Contact sheet publication cancelled by the MCP client."
                )
            output.commit()
    finally:
        output.cleanup()
    sheet: dict[str, object] = {
        "created": True,
        "path": str(output_path),
        "size_bytes": output_path.stat().st_size,
        "cells": cells,
        "skipped": skipped,
    }
    if frames[0].request_index is not None:
        sheet.update(
            managed_output=True,
            columns=columns,
            rows=(len(cells) + columns - 1) // columns,
        )
    return sheet


def _hardware_encoder_candidates() -> dict[str, list[str]]:
    common = {
        "h264": ["h264_nvenc", "h264_qsv"],
        "hevc": ["hevc_nvenc", "hevc_qsv"],
        "av1": ["av1_nvenc", "av1_qsv"],
    }
    if os.name == "nt":
        common["h264"].extend(["h264_amf", "h264_mf", "h264_d3d12va"])
        common["hevc"].extend(["hevc_amf", "hevc_mf", "hevc_d3d12va"])
        common["av1"].extend(["av1_amf", "av1_mf", "av1_d3d12va"])
    elif sys_platform() == "darwin":
        common["h264"].append("h264_videotoolbox")
        common["hevc"].append("hevc_videotoolbox")
    else:
        common["h264"].append("h264_vaapi")
        common["hevc"].append("hevc_vaapi")
        common["av1"].append("av1_vaapi")
    return common


def available_encoders(ffmpeg: Path) -> set[tuple[str, str]]:
    listed = run_capture([str(ffmpeg), "-hide_banner", "-encoders"], timeout=30)
    if listed.returncode:
        diagnostic = (
            listed.stderr.strip() or listed.stdout.strip() or "unknown error"
        )[-1200:]
        raise ToolError(
            f"FFmpeg encoder discovery failed: {diagnostic}",
            code="ffmpeg_capability_query_failed",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
            details={
                "query": "encoders",
                "ffmpeg_path": str(ffmpeg),
                "return_code": listed.returncode,
                "diagnostic": diagnostic,
            },
        )
    return {
        (match.group(1), match.group(2))
        for match in re.finditer(r"^\s*([AV])[A-Z.]{5}\s+(\S+)\s", listed.stdout, re.M)
        if match.group(2) != "="
    }


def detect_hardware_encoders(refresh: object = False) -> dict[str, object]:
    """Smoke-test OS-appropriate FFmpeg encoders without exposing probe files."""

    if not isinstance(refresh, bool):
        raise ToolError("refresh must be a boolean.")
    ffmpeg = require_executable(
        discover_executables().ffmpeg, "ffmpeg", "SHOTCUT_FFMPEG_PATH"
    )
    cache_key = (*runtime_identity(ffmpeg), sys_platform())
    with _ENCODER_LOCK:
        if not refresh and cache_key in _ENCODER_CACHE:
            return _ENCODER_CACHE[cache_key]
    advertised = {name for kind, name in available_encoders(ffmpeg) if kind == "V"}
    candidates: list[dict[str, object]] = []
    suggestions: dict[str, dict[str, object]] = {}
    software = {"h264": "libx264", "hevc": "libx265", "av1": "libsvtav1"}
    with tempfile.TemporaryDirectory(prefix="shotcut-mcp-encoder-") as directory:
        temporary_dir = Path(directory)
        for codec, names in _hardware_encoder_candidates().items():
            successful: list[str] = []
            for name in names:
                item: dict[str, object] = {
                    "codec": codec,
                    "encoder": name,
                    "state": "not_built",
                    "diagnostic": None,
                }
                if name in advertised:
                    item["state"] = "advertised"
                    output_path = temporary_dir / f"{name}.mp4"
                    command = [
                        str(ffmpeg),
                        "-v",
                        "error",
                        "-y",
                        "-f",
                        "lavfi",
                        "-i",
                        "color=c=black:s=128x72:d=0.1",
                    ]
                    if name.endswith("_vaapi"):
                        command.extend(["-vf", "format=nv12,hwupload"])
                    command.extend(
                        ["-frames:v", "1", "-an", "-c:v", name, str(output_path)]
                    )
                    try:
                        probe = run_capture(
                            command, timeout=15, max_output_bytes=262_144
                        )
                    except RequestCancelled:
                        raise
                    except ToolError as exc:
                        item["diagnostic"] = str(exc)[-1200:]
                    else:
                        if probe.returncode == 0 and output_path.is_file():
                            item["state"] = "smoke_tested"
                            successful.append(name)
                        else:
                            item["diagnostic"] = (
                                probe.stderr.strip()
                                or probe.stdout.strip()
                                or "probe failed"
                            )[-1200:]
                    finally:
                        output_path.unlink(missing_ok=True)
                candidates.append(item)
            suggestions[codec] = {
                "verified_hardware": successful,
                "recommended": successful[0] if successful else software[codec],
                "software_fallback": software[codec],
            }
    result: dict[str, object] = {
        "ffmpeg_path": str(ffmpeg),
        "platform": sys_platform(),
        "candidates": candidates,
        "suggestions": suggestions,
        "note": "Recommendations never replace an explicitly selected encoder.",
    }
    with _ENCODER_LOCK:
        if len(_ENCODER_CACHE) > 16:
            _ENCODER_CACHE.clear()
        _ENCODER_CACHE[cache_key] = result
    return result
