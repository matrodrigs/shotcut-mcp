"""Background render job management."""

from __future__ import annotations

import mimetypes
import os
import re
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

from ..editing.project_snapshot import MarkerSummary, load_project_render_input
from ..errors import ConflictError, RequestCancelled, ToolError
from ..infrastructure.storage import (
    OutputTransaction,
    RenderInputSnapshot,
    managed_preview_path,
    process_is_alive,
)
from ..platform import (
    available_encoders,
    discover_executables,
    enforce_project_resource_policy,
    expand_path,
    require_executable,
    require_ready_melt,
    run_capture,
    start_render_supervisor,
    terminate_process,
)
from ..protocol import cancellation_requested, is_object, report_progress
from .render_jobs import (
    TERMINAL_STATUSES,
    RenderJob,
    expected_streams,
    list_jobs,
    log_path,
    media_matches,
    read_job,
    read_progress,
    reconcile_promotion,
    release_gate,
    render_admission,
    render_input_snapshot,
    render_output,
    request_cancel,
    startup_log_path,
    validate_job_id,
    write_job,
)

RenderArtifact = TypedDict(
    "RenderArtifact",
    {
        "kind": Literal["rendered_media", "editable_project"],
        "path": str,
        "uri": str,
        "mime_type": str,
        "size_bytes": int,
        "revision": str,
    },
)
_RenderStatusFields = TypedDict(
    "_RenderStatusFields",
    {
        "output_exists": bool,
        "log_tail": str | None,
        "eta_seconds": float | None,
        "eta_confidence": str | None,
        "eta_basis": str | None,
        "editable_project_exists": bool,
        "artifacts": list[RenderArtifact],
        "delivery_complete": bool,
        "delivery_action": str | None,
    },
)
_CancellationStatus = TypedDict(
    "_CancellationStatus", {"cancellation_requested": Literal[True]}
)


class RenderStatus(RenderJob, _RenderStatusFields):
    """Live observations added to persisted metadata, including unknown extensions."""


class CancellationStatus(RenderStatus, _CancellationStatus):
    """Cancellation was requested but the worker has not yet finalized the job."""


RUNNING_JOBS: dict[str, subprocess.Popen[bytes]] = {}
_RUNNING_JOBS_LOCK = threading.Lock()

RENDER_PRESETS: dict[str, dict[str, str]] = {
    "h264-high": {
        "f": "mp4",
        "vcodec": "libx264",
        "crf": "18",
        "preset": "medium",
        "acodec": "aac",
        "ab": "192k",
        "movflags": "+faststart",
    },
    "h264-web": {
        "f": "mp4",
        "vcodec": "libx264",
        "crf": "23",
        "preset": "medium",
        "acodec": "aac",
        "ab": "160k",
        "movflags": "+faststart",
    },
    "hevc": {
        "f": "mp4",
        "vcodec": "libx265",
        "crf": "22",
        "preset": "medium",
        "acodec": "aac",
        "ab": "192k",
        "movflags": "+faststart",
    },
    "hdr-hlg-hevc": {
        "f": "mp4",
        "vcodec": "libx265",
        "crf": "20",
        "preset": "medium",
        "pix_fmt": "yuv420p10le",
        "color_primaries": "bt2020",
        "color_trc": "arib-std-b67",
        "colorspace": "bt2020nc",
        "acodec": "aac",
        "ab": "192k",
        "movflags": "+faststart",
    },
    "hdr-pq-hevc": {
        "f": "mp4",
        "vcodec": "libx265",
        "crf": "20",
        "preset": "medium",
        "pix_fmt": "yuv420p10le",
        "color_primaries": "bt2020",
        "color_trc": "smpte2084",
        "colorspace": "bt2020nc",
        "acodec": "aac",
        "ab": "192k",
        "movflags": "+faststart",
    },
    "av1": {
        "f": "mp4",
        "vcodec": "libsvtav1",
        "crf": "28",
        "preset": "8",
        "acodec": "aac",
        "ab": "192k",
        "movflags": "+faststart",
    },
    "prores": {
        "f": "mov",
        "vcodec": "prores_ks",
        "profile": "3",
        "acodec": "pcm_s24le",
    },
    "dnxhd": {"f": "mov", "vcodec": "dnxhd", "vb": "145M", "acodec": "pcm_s24le"},
    "audio-flac": {"f": "flac", "vn": "1", "acodec": "flac"},
    "audio-mp3": {"f": "mp3", "vn": "1", "acodec": "libmp3lame", "ab": "192k"},
}

SAFE_CONSUMER_PROPERTIES = {
    "ab",
    "acodec",
    "an",
    "ar",
    "aspect",
    "bf",
    "channels",
    "color_primaries",
    "color_range",
    "color_trc",
    "colorspace",
    "crf",
    "f",
    "g",
    "height",
    "movflags",
    "pix_fmt",
    "preset",
    "progressive",
    "r",
    "rescale",
    "strict",
    "threads",
    "top_field_first",
    "vb",
    "vcodec",
    "video_track_timescale",
    "vn",
    "width",
}
SAFE_SINGLE_FILE_FORMATS = {
    "avi": {".avi"},
    "flac": {".flac"},
    "matroska": {".mkv", ".mka", ".mk3d"},
    "mov": {".mov", ".qt"},
    "mp3": {".mp3"},
    "mp4": {".mp4", ".m4a", ".m4v", ".m4b"},
    "mpegts": {".ts", ".m2ts", ".mts", ".m2t"},
    "mxf": {".mxf"},
    "ogg": {".ogg", ".ogv", ".oga", ".opus"},
    "wav": {".wav", ".wave"},
    "webm": {".webm", ".weba"},
}


def _consumer_properties(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not is_object(value) or len(value) > 50:
        raise ToolError(
            "consumer_properties must be an object with at most 50 options."
        )
    result: dict[str, str] = {}
    unsafe_allowed = os.environ.get(
        "SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES", ""
    ).lower() in {"1", "true", "yes"}
    for key, raw in value.items():
        if not isinstance(key, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z0-9_.:-]*", key
        ):
            raise ToolError(f"Invalid MLT property name: {key!r}")
        if key in {"target", "resource"}:
            raise ToolError(f"The {key} property is controlled by the server.")
        if not unsafe_allowed and key not in SAFE_CONSUMER_PROPERTIES:
            raise ToolError(
                f"consumer_properties.{key} is not in the safe allowlist. "
                "An administrator can opt into arbitrary MLT properties with "
                "SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES=1."
            )
        if isinstance(raw, bool):
            text = "1" if raw else "0"
        elif isinstance(raw, (str, int, float)):
            text = str(raw)
        else:
            raise ToolError(f"Invalid value for consumer_properties.{key}.")
        if len(text) > 500:
            raise ToolError(f"consumer_properties.{key} exceeds 500 characters.")
        if (
            not unsafe_allowed
            and key == "f"
            and text.lower() not in SAFE_SINGLE_FILE_FORMATS
        ):
            raise ToolError(
                f"consumer_properties.f={text!r} may create sidecar files and is "
                "not in the safe allowlist."
            )
        result[key] = text
    return result


def render_review_clip(
    arguments: dict[str, object], *, staged_output: Path | None = None
) -> dict[str, object]:
    project_path = expand_path(arguments.get("project_path", ""))
    in_frame, out_frame = arguments.get("in_frame"), arguments.get("out_frame")
    if (
        isinstance(in_frame, bool)
        or not isinstance(in_frame, int)
        or isinstance(out_frame, bool)
        or not isinstance(out_frame, int)
        or in_frame < 0
        or out_frame < in_frame
    ):
        raise ToolError(
            "Review range must use integers with 0 <= in_frame <= out_frame."
        )
    expected_revision = arguments.get("expected_revision")
    if expected_revision is not None and (
        not isinstance(expected_revision, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_revision) is None
    ):
        raise ToolError("expected_revision must be a lowercase SHA-256 digest.")
    render_input = load_project_render_input(project_path)
    if expected_revision is not None and expected_revision != render_input.revision:
        raise ConflictError(
            "The project changed before preparing the review clip.",
            expected_revision=expected_revision,
            current_revision=render_input.revision,
        )
    if out_frame >= render_input.duration_frames:
        raise ToolError(
            f"out_frame must be below the project duration ({render_input.duration_frames})."
        )
    profile = render_input.profile
    try:
        frame_rate_num = int(profile.get("frame_rate_num", "25"))
        frame_rate_den = int(profile.get("frame_rate_den", "1"))
        source_width = int(profile.get("width", "1920"))
        source_height = int(profile.get("height", "1080"))
        aspect_num = int(profile.get("display_aspect_num", "0"))
        aspect_den = int(profile.get("display_aspect_den", "0"))
        sample_num = int(profile.get("sample_aspect_num", "1"))
        sample_den = int(profile.get("sample_aspect_den", "1"))
        colorspace = int(profile.get("colorspace", "709"))
    except ValueError as exc:
        raise ToolError(
            "Review clips require a valid numeric project profile."
        ) from exc
    if min(frame_rate_num, frame_rate_den, sample_num, sample_den) <= 0:
        raise ToolError(
            "Review clips require positive frame rate and pixel aspect values."
        )
    if source_width < 2 or source_height < 2:
        raise ToolError("Review clips require project dimensions of at least 2 pixels.")
    duration_frames = out_frame - in_frame + 1
    duration_seconds = duration_frames * frame_rate_den / frame_rate_num
    if duration_seconds > 30:
        raise ToolError(
            "Review clips are limited to 30 seconds. Choose a shorter range.",
            code="review_clip_duration_exceeded",
            recommended_action="choose_a_shorter_review_range",
            details={
                "maximum_duration_seconds": 30,
                "duration_seconds": duration_seconds,
            },
        )
    aspect = (
        aspect_num / aspect_den
        if aspect_num > 0 and aspect_den > 0
        else source_width * sample_num / (source_height * sample_den)
    )
    height = min(source_height, 720, 1280 / aspect, source_width / aspect)
    width = max(2, int(height * aspect) // 2 * 2)
    height = max(2, int(height) // 2 * 2)
    report_progress(0, 3, "Preparing revision-bound audiovisual review.")
    melt = require_ready_melt()
    snapshot = RenderInputSnapshot.create(
        project_path, uuid.uuid4().hex, render_input.source, render_input.revision
    )
    output: OutputTransaction | None = None
    try:
        enforce_project_resource_policy(snapshot.path)
        output_path = staged_output or managed_preview_path(project_path, "review.mp4")
        output = OutputTransaction.prepare(
            output_path,
            overwrite=staged_output is None,
            protected_paths=(project_path, snapshot.path),
        )
        report_progress(1, 3, "Rendering the selected review range.")
        with tempfile.TemporaryDirectory(prefix="shotcut-mcp-review-") as directory:
            profile_path = Path(directory) / "profile"
            # Melt 7.42.0 crashes (SIGSEGV) when it loads a profile file that
            # has no description. Write one from numbers only, so that project
            # data cannot add lines or keys to the profile.
            profile_path.write_text(
                f"description=Shotcut MCP review {width}x{height}\n"
                f"frame_rate_num={frame_rate_num}\nframe_rate_den={frame_rate_den}\n"
                f"width={width}\nheight={height}\nprogressive=1\n"
                "sample_aspect_num=1\nsample_aspect_den=1\n"
                f"display_aspect_num={width}\ndisplay_aspect_den={height}\n"
                f"colorspace={colorspace}\n",
                encoding="utf-8",
            )
            result = run_capture(
                [
                    str(melt),
                    "-profile",
                    str(profile_path),
                    str(snapshot.path),
                    f"in={in_frame}",
                    f"out={out_frame}",
                    "-consumer",
                    f"avformat:{output.temporary}",
                    "f=mp4",
                    "vcodec=libx264",
                    "preset=veryfast",
                    "vb=2M",
                    "maxrate=3M",
                    "bufsize=6M",
                    "pix_fmt=yuv420p",
                    "acodec=aac",
                    "ab=128k",
                    "movflags=+faststart",
                    "real_time=-1",
                    "terminate_on_pause=1",
                    "-silent",
                ],
                timeout=180,
            )
        if (
            result.returncode
            or not output.temporary.is_file()
            or output.temporary.stat().st_size == 0
        ):
            detail = "\n".join(part for part in (result.stdout, result.stderr) if part)
            raise ToolError(
                "Failed to generate review clip: "
                + (detail[-2000:].strip() or "output was not created"),
                code="review_clip_failed",
                recommended_action="validate_project_and_retry",
                recommended_tool="validate_project",
                details={"project_path": str(project_path)},
            )
        if output.temporary.stat().st_size > 32 * 1024 * 1024:
            raise ToolError(
                "The review clip exceeded the 32 MiB managed output limit.",
                code="review_clip_size_exceeded",
                recommended_action="choose_a_shorter_review_range",
            )
        snapshot.require_exact()
        report_progress(2, 3, "Publishing the review clip.")
        if cancellation_requested():
            raise RequestCancelled()
        output.commit()
        report_progress(3, 3, "Review clip is ready.")
        return {
            "created": True,
            "path": str(output_path),
            "uri": output_path.as_uri(),
            "mime_type": "video/mp4",
            "managed_output": True,
            "size_bytes": output_path.stat().st_size,
            "revision": render_input.revision,
            "in_frame": in_frame,
            "out_frame": out_frame,
            "duration_frames": duration_frames,
            "duration_seconds": duration_seconds,
            "width": width,
            "height": height,
        }
    finally:
        if output is not None:
            output.cleanup()
        snapshot.cleanup_if_owned()


@dataclass(frozen=True)
class _ExportSettings:
    output_path: Path
    overwrite: bool
    preset: str
    properties: dict[str, str]
    streams: set[str]


@dataclass(frozen=True)
class _ExportRange:
    first: int | None
    last: int | None
    frames: int
    marker_id: str | None = None
    marker_text: str | None = None


def _export_settings(arguments: dict[str, object]) -> _ExportSettings:
    output_path = expand_path(arguments.get("output_path", ""))
    overwrite = arguments.get("overwrite", False)
    if not isinstance(overwrite, bool):
        raise ToolError("overwrite must be a boolean.")
    preset = arguments.get("preset", "h264-high")
    if not isinstance(preset, str) or preset not in RENDER_PRESETS:
        raise ToolError(f"Invalid preset. Options: {', '.join(RENDER_PRESETS)}")
    properties = dict(RENDER_PRESETS[preset])
    properties.update(_consumer_properties(arguments.get("consumer_properties")))
    streams = expected_streams(properties)
    fmt = properties["f"].lower()
    extensions = SAFE_SINGLE_FILE_FORMATS.get(fmt)
    if extensions and output_path.suffix.lower() not in extensions:
        raise ToolError(
            f"The {fmt} container requires a matching file extension ({', '.join(sorted(extensions))}).",
            code="render_container_mismatch",
            recommended_action="choose_matching_output_extension_or_format",
        )
    if fmt in {"mp3", "flac", "wav"} and "video" in streams:
        raise ToolError(
            f"The {fmt} container does not support video.",
            code="render_container_mismatch",
            recommended_action="choose_an_audio_preset_or_disable_video",
        )
    return _ExportSettings(output_path, overwrite, preset, properties, streams)


def _check_video_dimensions(
    settings: _ExportSettings, width: int | str | None, height: int | str | None
) -> None:
    if "video" not in settings.streams:
        return
    properties = settings.properties
    pixel_format = properties.get("pix_fmt", "yuv420p").lower()
    for key, default in (("width", width), ("height", height)):
        raw = properties.get(key, default)
        if raw is None:
            continue
        even = "420" in pixel_format or ("422" in pixel_format and key == "width")
        if (
            not re.fullmatch(r"[0-9]{1,10}", str(raw))
            or int(raw) < 2
            or (even and int(raw) % 2)
        ):
            raise ToolError(
                f"Invalid export {key} {raw!r} for {pixel_format}. "
                f"Use {'an even integer' if even else 'an integer'} of at least 2 pixels.",
                code="invalid_render_dimensions",
                recommended_action="correct_export_dimensions",
            )


def _export_range(
    arguments: dict[str, object],
    duration_frames: int,
    markers: list[MarkerSummary],
    project_path: Path,
) -> _ExportRange:
    if duration_frames <= 0:
        raise ToolError(
            "The project has no renderable frames.",
            code="project_has_no_renderable_frames",
            recommended_action="inspect_project_and_add_timeline_content",
            recommended_tool="inspect_project",
            details={"project_path": str(project_path)},
        )
    first, last = arguments.get("in_frame"), arguments.get("out_frame")
    marker_id = arguments.get("marker_id")
    marker_text = None
    if marker_id is not None:
        if not isinstance(marker_id, str):
            raise ToolError("marker_id must be a string.")
        if first is not None or last is not None:
            raise ToolError("marker_id cannot be combined with in_frame or out_frame.")
        matches = [marker for marker in markers if marker["marker_id"] == marker_id]
        if len(matches) != 1:
            raise ToolError(
                f"Marker not found uniquely: {marker_id}",
                code="range_marker_not_found",
                recommended_action="inspect_project_and_choose_range_marker",
                recommended_tool="inspect_project",
                details={"marker_id": marker_id},
            )
        marker = matches[0]
        marker_text = marker.get("text")
        first, end = marker["start_frame"], marker["end_frame"]
        if first is None or end is None or end <= first:
            raise ToolError("marker_id must identify a non-empty range marker.")
        last = end - 1
    if first is None and last is None:
        return _ExportRange(None, None, duration_frames)
    if first is None or last is None:
        raise ToolError("in_frame and out_frame must be provided together.")
    if type(first) is not int or type(last) is not int:
        raise ToolError("in_frame and out_frame must be integers.")
    if first < 0 or last < first:
        raise ToolError("Render range must satisfy 0 <= in_frame <= out_frame.")
    if last >= duration_frames:
        raise ToolError(
            f"out_frame must be below the project duration ({duration_frames})."
        )
    return _ExportRange(first, last, last - first + 1, marker_id, marker_text)


def _check_encoders(settings: _ExportSettings) -> None:
    ffmpeg = require_executable(
        discover_executables().ffmpeg, "ffmpeg", "SHOTCUT_FFMPEG_PATH"
    )
    encoders = available_encoders(ffmpeg)
    for kind in sorted(settings.streams):
        key = kind[0] + "codec"
        codec = settings.properties.get(key)
        if codec and (kind[0].upper(), codec) not in encoders:
            raise ToolError(
                f"The installed FFmpeg does not advertise {kind} encoder {codec!r}.",
                code="render_encoder_unavailable",
                recommended_action="choose_an_installed_encoder_or_another_preset",
                recommended_tool="detect_hardware_encoders",
                details={"encoder": codec, "stream_type": kind},
            )


def export_preflight(
    project_path: Path,
    arguments: dict[str, object],
    *,
    duration_frames: int,
    markers: list[MarkerSummary],
    fps: float,
    width: int | str | None = None,
    height: int | str | None = None,
) -> dict[str, object]:
    settings = _export_settings(arguments)
    selection = _export_range(arguments, duration_frames, markers, project_path)
    _check_video_dimensions(settings, width, height)
    signature = OutputTransaction.check_destination(
        settings.output_path,
        overwrite=settings.overwrite,
        protected_paths=(project_path,),
    )
    _check_encoders(settings)
    return {
        "output_path": str(settings.output_path),
        "preset": settings.preset,
        "overwrite": settings.overwrite,
        "output_exists": signature is not None,
        "in_frame": selection.first if selection.first is not None else 0,
        "out_frame": selection.last
        if selection.last is not None
        else duration_frames - 1,
        "duration_frames": selection.frames,
        "duration_seconds": selection.frames / fps,
        "video": "video" in settings.streams,
        "audio": "audio" in settings.streams,
        "consumer_properties": settings.properties,
    }


def start_render(arguments: dict[str, object]) -> RenderJob:
    project_path = expand_path(arguments.get("project_path", ""))
    if not project_path.is_file():
        raise ToolError(
            f"Project not found: {project_path}",
            code="project_not_found",
            recommended_action="check_project_path_and_retry",
            details={"path": str(project_path)},
        )
    settings = _export_settings(arguments)
    expected_revision = arguments.get("expected_revision")
    if expected_revision is not None and (
        not isinstance(expected_revision, str)
        or re.fullmatch(r"[0-9a-f]{64}", expected_revision) is None
    ):
        raise ToolError("expected_revision must be a lowercase SHA-256 digest.")

    render_input = load_project_render_input(project_path)
    project_revision = render_input.revision
    if expected_revision is not None and expected_revision != project_revision:
        raise ConflictError(
            f"The project changed. Expected {expected_revision}, current "
            f"{project_revision}.",
            expected_revision=expected_revision,
            current_revision=project_revision,
        )
    selection = _export_range(
        arguments, render_input.duration_frames, render_input.markers, project_path
    )
    _check_video_dimensions(
        settings, render_input.profile.get("width"), render_input.profile.get("height")
    )
    report_progress(0, 4, "Preparing revision-bound render job.")
    melt = require_ready_melt()
    report_progress(1, 4, "Render toolchain is ready.")
    with render_admission():
        job_id = uuid.uuid4().hex
        snapshot = RenderInputSnapshot.create(
            project_path,
            job_id,
            render_input.source,
            project_revision,
        )
        try:
            enforce_project_resource_policy(snapshot.path)
            output = OutputTransaction.prepare(
                settings.output_path,
                overwrite=settings.overwrite,
                protected_paths=(project_path, snapshot.path),
            )
        except Exception:
            snapshot.cleanup_if_owned()
            raise
        report_progress(2, 4, "Immutable project snapshot prepared.")
        metadata: RenderJob = {
            "job_id": job_id,
            "pid": None,
            "worker_pid": None,
            "renderer_pid": None,
            "status": "queued",
            "return_code": None,
            "project_path": str(project_path),
            "source_project_path": str(project_path),
            "render_project_path": str(snapshot.path),
            "editable_project_path": str(snapshot.path),
            "output_path": str(settings.output_path),
            "temporary_output_path": str(output.temporary),
            "output_transaction": output.serialize(),
            "overwrite": settings.overwrite,
            "preset": settings.preset,
            "consumer_properties": settings.properties,
            "in_frame": selection.first,
            "out_frame": selection.last,
            "total_frames": selection.frames,
            "frame_rate": render_input.fps,
            "range_duration_frames": selection.frames,
            "source_duration_frames": render_input.duration_frames,
            "project_revision": project_revision,
            "rendered_project_revision": project_revision,
            "marker_id": selection.marker_id,
            "marker_text": selection.marker_text,
            "melt_path": str(melt),
            "log_path": str(log_path(job_id)),
            "started_at": time.time(),
            "updated_at": time.time(),
            "finished_at": None,
            "progress_percent": 0,
            "current_frame": None,
            "progress_samples": [],
        }
        try:
            write_job(metadata)
        except Exception:
            output.cleanup()
            snapshot.cleanup_if_owned()
            raise
        report_progress(3, 4, "Render job metadata persisted.")
        process: subprocess.Popen[bytes] | None = None
        try:
            if cancellation_requested():
                raise RequestCancelled()
            process = start_render_supervisor(job_id, startup_log_path(job_id))
            metadata.update(
                {"pid": process.pid, "worker_pid": process.pid, "status": "running"}
            )
            write_job(metadata)
            with _RUNNING_JOBS_LOCK:
                RUNNING_JOBS[job_id] = process
            threading.Thread(
                target=_reap_supervisor, args=(job_id, process), daemon=True
            ).start()
            release_gate(job_id)
        except Exception as exc:
            if process is not None:
                request_cancel(job_id)
                terminate_process(process)
                with _RUNNING_JOBS_LOCK:
                    RUNNING_JOBS.pop(job_id, None)
            output.cleanup()
            snapshot.cleanup_if_owned()
            metadata.update(
                {
                    "status": "cancelled"
                    if isinstance(exc, RequestCancelled)
                    else "failed",
                    "status_note": f"Could not start the render supervisor: {exc}",
                    "finished_at": time.time(),
                }
            )
            write_job(metadata)
            if not isinstance(exc, OSError):
                raise
            raise ToolError(
                f"Could not start the render: {exc}",
                code="render_start_failed",
                recommended_action="run_compatibility_diagnostics",
                recommended_tool="shotcut_doctor",
                details={"job_id": job_id},
            ) from exc
        report_progress(4, 4, "Render supervisor started.")
        return metadata


def _reap_supervisor(job_id: str, process: subprocess.Popen[bytes]) -> None:
    """Release local process handles even when no client polls render status."""

    process.wait()
    # Preserve the short compatibility window used by callers that inspect an
    # immediately returned local process while still guaranteeing eventual cleanup.
    time.sleep(1)
    with _RUNNING_JOBS_LOCK:
        if RUNNING_JOBS.get(job_id) is process:
            RUNNING_JOBS.pop(job_id, None)


def _eta(metadata: RenderJob) -> tuple[float | None, str | None, str | None]:
    samples: list[tuple[float, float]] = []
    for item in metadata.get("progress_samples") or []:
        at, percent = item.get("at"), item.get("percent")
        if isinstance(at, (int, float)) and isinstance(percent, (int, float)):
            samples.append((float(at), float(percent)))
    advancing = [
        item
        for index, item in enumerate(samples)
        if index == 0 or item[1] > samples[index - 1][1]
    ]
    if len(advancing) < 2:
        return None, None, None
    first, last = advancing[0], advancing[-1]
    elapsed = last[0] - first[0]
    progress = last[1]
    gained = progress - first[1]
    if elapsed < 1 or gained <= 0 or progress <= 0 or progress >= 100:
        return None, None, None
    rate = gained / elapsed
    eta = (100 - progress) / rate
    confidence = "high" if progress >= 30 else "medium" if progress >= 10 else "low"
    return max(0.0, eta), confidence, "smoothed_progress_percent"


def _cleanup_render_input(metadata: RenderJob) -> None:
    try:
        render_input_snapshot(metadata).cleanup_if_owned()
    except (OSError, ToolError, TypeError, ValueError):
        return


def _artifact_mime_type(path: Path, *, editable: bool = False) -> str:
    if editable:
        return "application/xml"
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def _delivery_artifacts(
    metadata: RenderJob, output: Path | None, editable_exists: bool
) -> tuple[list[RenderArtifact], str | None]:
    if metadata.get("status") != "completed":
        return [], None
    snapshot = None
    if (
        output is not None
        and editable_exists
        and metadata.get("editable_project_verified")
        and metadata.get("rendered_project_revision") is not None
    ):
        snapshot = render_input_snapshot(metadata)
    if "media_signature" not in metadata:
        return (
            [],
            "This older job has no media signature. Its original output cannot be verified.",
        )
    if snapshot is not None and not snapshot.is_exact():
        snapshot = None
    output_issue = "The original export is missing or the destination now contains a different file."
    try:
        if output is None or not media_matches(metadata, output):
            return [], output_issue
        output_uri = output.resolve().as_uri()
    except OSError:
        return [], output_issue
    editable_issue = "The exact editable project is missing or no longer matches the rendered revision."
    if snapshot is None:
        return [], editable_issue
    editable = snapshot.path
    try:
        artifacts: list[RenderArtifact] = [
            {
                "kind": "rendered_media",
                "path": str(output),
                "uri": output_uri,
                "mime_type": _artifact_mime_type(output),
                "size_bytes": metadata["media_signature"][2],
                "revision": snapshot.revision,
            },
            {
                "kind": "editable_project",
                "path": str(editable),
                "uri": editable.resolve().as_uri(),
                "mime_type": _artifact_mime_type(editable, editable=True),
                "size_bytes": editable.stat().st_size,
                "revision": snapshot.revision,
            },
        ]
    except OSError:
        return [], editable_issue
    return artifacts, None


def render_status(job_id: object) -> RenderStatus:
    job_id = validate_job_id(job_id)
    metadata = read_job(job_id, for_status=True)
    with _RUNNING_JOBS_LOCK:
        process = RUNNING_JOBS.get(job_id)
    if process is not None and process.poll() is not None:
        with _RUNNING_JOBS_LOCK:
            RUNNING_JOBS.pop(job_id, None)
        metadata = read_job(job_id, for_status=True)
    if metadata.get("status") not in TERMINAL_STATUSES:
        worker_pid = metadata.get("worker_pid")
        if isinstance(worker_pid, int) and not process_is_alive(worker_pid):
            metadata = read_job(job_id, for_status=True)
            if metadata.get("status") not in TERMINAL_STATUSES:
                renderer_pid = metadata.get("renderer_pid")
                renderer_alive = isinstance(renderer_pid, int) and process_is_alive(
                    renderer_pid
                )
                if "media_signature" in metadata:
                    reconcile_promotion(metadata, render_output(metadata))
                elif renderer_alive:
                    metadata.update(
                        {
                            "status": "orphaned",
                            "status_note": "The render supervisor exited while Melt was still running; "
                            "the temporary output was retained.",
                            "finished_at": time.time(),
                        }
                    )
                else:
                    metadata.update(
                        {
                            "status": "failed",
                            "status_note": "The render supervisor exited before finalizing the job.",
                            "finished_at": time.time(),
                        }
                    )
                    render_output(metadata).cleanup()
                    _cleanup_render_input(metadata)
                write_job(metadata)
        elif (
            worker_pid is None
            and time.time() - float(metadata.get("started_at") or 0) > 10
        ):
            metadata.update(
                {
                    "status": "failed",
                    "status_note": "The render supervisor never started.",
                    "finished_at": time.time(),
                }
            )
            render_output(metadata).cleanup()
            _cleanup_render_input(metadata)
            write_job(metadata)
    # A typed copy keeps unknown persisted extensions in the public response.
    result = metadata.copy()
    output_path = Path(metadata["output_path"])
    progress, log_tail = read_progress(Path(metadata["log_path"]))
    result["progress_percent"] = (
        100
        if metadata.get("status") == "completed"
        else progress
        if progress is not None
        else metadata.get("progress_percent")
    )
    output_exists = output_path.is_file()
    if "media_signature" in metadata:
        result["output_size_bytes"] = metadata.get("output_size_bytes")
    else:
        result["output_size_bytes"] = (
            output_path.stat().st_size if output_exists else None
        )
    log_tail = log_tail or read_progress(startup_log_path(job_id))[1]
    now = float(metadata.get("finished_at") or time.time())
    result["elapsed_seconds"] = max(0.0, now - float(metadata.get("started_at") or now))
    eta_seconds, eta_confidence, eta_basis = (
        (None, None, None)
        if metadata.get("status") in TERMINAL_STATUSES
        else _eta(metadata)
    )
    editable_value = metadata.get("editable_project_path")
    editable_project_exists = (
        isinstance(editable_value, str) and Path(editable_value).is_file()
    )
    result["rendered_project_revision"] = metadata.get(
        "rendered_project_revision"
    ) or metadata.get("project_revision")
    artifacts, delivery_issue = _delivery_artifacts(
        result, output_path if output_exists else None, editable_project_exists
    )
    delivery_action = None
    if delivery_issue:
        result["status_note"] = delivery_issue
        delivery_action = "verify_paths_or_export_to_new_destination"
    return {
        **result,
        "output_exists": output_exists,
        "log_tail": log_tail,
        "eta_seconds": eta_seconds,
        "eta_confidence": eta_confidence,
        "eta_basis": eta_basis,
        "editable_project_exists": editable_project_exists,
        "artifacts": artifacts,
        "delivery_complete": len(artifacts) == 2,
        "delivery_action": delivery_action,
    }


def list_render_jobs(arguments: dict[str, object]) -> dict[str, object]:
    status = arguments.get("status")
    cursor = arguments.get("cursor")
    limit = arguments.get("limit", 20)
    if status is not None and not isinstance(status, str):
        raise ToolError("status must be a string.")
    if cursor is not None and not isinstance(cursor, str):
        raise ToolError("cursor must be a string.")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ToolError("limit must be an integer.")
    return list_jobs(status=status, cursor=cursor, limit=limit)


def cancel_render(job_id: object) -> RenderStatus | CancellationStatus:
    job_id = validate_job_id(job_id)
    metadata = read_job(job_id, for_status=True)
    if metadata.get("status") in TERMINAL_STATUSES:
        return render_status(job_id)
    request_cancel(job_id)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if cancellation_requested():
            raise RequestCancelled("Render cancellation request was itself cancelled.")
        metadata = read_job(job_id, for_status=True)
        if metadata.get("status") in TERMINAL_STATUSES:
            return render_status(job_id)
        time.sleep(0.05)
    result = render_status(job_id)
    pending: CancellationStatus = {**result, "cancellation_requested": True}
    return pending
