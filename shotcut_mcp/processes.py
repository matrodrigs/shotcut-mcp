"""Executable discovery and cancellable subprocess management."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from .errors import RequestCancelled, ToolError
from .path_policy import expand_path
from .protocol import cancellation_requested

MLT_ENVIRONMENT_KEYS = (
    "MLT_DATA",
    "MLT_PRESETS_PATH",
    "MLT_PROFILES_PATH",
    "MLT_REPOSITORY",
    "MLT_REPOSITORY_DENY",
)


@dataclass(frozen=True)
class Executables:
    shotcut: Path | None
    melt: Path | None
    ffprobe: Path | None
    ffmpeg: Path | None


def _which(name: str) -> Path | None:
    value = shutil.which(name)
    return Path(value).resolve() if value else None


def _first_existing(candidates: list[Path | None]) -> Path | None:
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate.resolve()
    return None


def sys_platform() -> str:
    import sys

    return sys.platform


def discover_executables() -> Executables:
    """Discover a coherent Shotcut/MLT/FFmpeg toolchain."""

    env_shotcut = os.environ.get("SHOTCUT_PATH")
    shotcut_candidates: list[Path | None] = [
        expand_path(env_shotcut, enforce_policy=False) if env_shotcut else None,
        _which("shotcut"),
        _which("shotcut.exe"),
    ]
    if os.name == "nt":
        program_files = Path(os.environ.get("PROGRAMFILES", r"C:\Program Files"))
        local_appdata = Path(os.environ.get("LOCALAPPDATA", ""))
        shotcut_candidates.extend(
            [
                program_files / "Shotcut" / "shotcut.exe",
                local_appdata / "Programs" / "Shotcut" / "shotcut.exe",
            ]
        )
    elif sys_platform() == "darwin":
        shotcut_candidates.append(
            Path("/Applications/Shotcut.app/Contents/MacOS/shotcut")
        )
    shotcut = _first_existing(shotcut_candidates)
    sibling = shotcut.parent if shotcut else None

    def sibling_candidate(name: str) -> Path | None:
        return sibling / name if sibling else None

    melt_env = os.environ.get("SHOTCUT_MELT_PATH")
    ffprobe_env = os.environ.get("SHOTCUT_FFPROBE_PATH")
    ffmpeg_env = os.environ.get("SHOTCUT_FFMPEG_PATH")
    melt = _first_existing(
        [
            expand_path(melt_env, enforce_policy=False) if melt_env else None,
            sibling_candidate("melt.exe" if os.name == "nt" else "melt"),
            _which("melt"),
            _which("shotcut.melt"),
            Path("/Applications/Shotcut.app/Contents/MacOS/melt")
            if sys_platform() == "darwin"
            else None,
        ]
    )
    ffprobe = _first_existing(
        [
            expand_path(ffprobe_env, enforce_policy=False) if ffprobe_env else None,
            sibling_candidate("ffprobe.exe" if os.name == "nt" else "ffprobe"),
            _which("ffprobe"),
        ]
    )
    ffmpeg = _first_existing(
        [
            expand_path(ffmpeg_env, enforce_policy=False) if ffmpeg_env else None,
            sibling_candidate("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
            _which("ffmpeg"),
        ]
    )
    return Executables(shotcut=shotcut, melt=melt, ffprobe=ffprobe, ffmpeg=ffmpeg)


def creation_flags() -> int:
    if os.name != "nt":
        return 0
    return int(getattr(subprocess, "CREATE_NO_WINDOW", 0)) | int(
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    )


def require_executable(path: Path | None, label: str, env_name: str) -> Path:
    if path is None:
        raise ToolError(
            f"{label} was not found. Install Shotcut or set {env_name}.",
            code="executable_not_found",
            recommended_action="install_dependency_or_configure_path",
            recommended_tool="shotcut_doctor",
            details={"executable": label, "environment_variable": env_name},
        )
    return path


def runtime_identity(executable: Path) -> tuple[object, ...]:
    """Identify an executable and the MLT environment that controls its behavior."""

    try:
        stat = executable.stat()
    except OSError as exc:
        raise ToolError(
            f"Could not inspect executable {executable}: {exc}",
            code="executable_unavailable",
            recommended_action="run_compatibility_diagnostics",
            recommended_tool="shotcut_doctor",
            details={"path": str(executable)},
        ) from exc
    environment = tuple((key, os.environ.get(key)) for key in MLT_ENVIRONMENT_KEYS)
    return (str(executable), stat.st_mtime_ns, stat.st_size, environment)


def run_capture(
    command: list[str], timeout: int = 30, max_output_bytes: int = 4 * 1024 * 1024
) -> subprocess.CompletedProcess[str]:
    """Run a child with bounded time, output, and cancellation propagation."""

    if cancellation_requested():
        raise RequestCancelled("Request cancelled before the command started.")
    if max_output_bytes < 1024:
        raise ValueError("max_output_bytes must be at least 1024.")
    with (
        tempfile.TemporaryFile("w+b") as stdout_file,
        tempfile.TemporaryFile("w+b") as stderr_file,
    ):
        try:
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=stdout_file,
                stderr=stderr_file,
                creationflags=creation_flags(),
                start_new_session=os.name != "nt",
            )
        except OSError as exc:
            raise ToolError(
                f"Could not run {command[0]}: {exc}",
                code="process_start_failed",
                recommended_action="run_compatibility_diagnostics",
                recommended_tool="shotcut_doctor",
                details={"executable": command[0]},
            ) from exc
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if cancellation_requested():
                terminate_process(process)
                raise RequestCancelled("Request cancelled by the MCP client.")
            if (
                os.fstat(stdout_file.fileno()).st_size > max_output_bytes
                or os.fstat(stderr_file.fileno()).st_size > max_output_bytes
            ):
                terminate_process(process)
                raise ToolError(
                    f"The command exceeded the {max_output_bytes}-byte output limit.",
                    code="process_output_limit_exceeded",
                    recommended_action="narrow_request_and_retry",
                    details={"maximum_output_bytes": max_output_bytes},
                )
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                terminate_process(process)
                expired = subprocess.TimeoutExpired(command, timeout)
                raise ToolError(
                    f"The command timed out after {timeout} seconds.",
                    code="process_timeout",
                    recommended_action="increase_timeout_or_narrow_request",
                    details={"timeout_seconds": timeout},
                ) from expired
            time.sleep(min(0.05, remaining))
        stdout_size = os.fstat(stdout_file.fileno()).st_size
        stderr_size = os.fstat(stderr_file.fileno()).st_size
        if stdout_size > max_output_bytes or stderr_size > max_output_bytes:
            raise ToolError(
                f"The command exceeded the {max_output_bytes}-byte output limit.",
                code="process_output_limit_exceeded",
                recommended_action="narrow_request_and_retry",
                details={"maximum_output_bytes": max_output_bytes},
            )
        stdout_file.seek(0)
        stderr_file.seek(0)
        stdout = stdout_file.read().decode("utf-8", errors="replace")
        stderr = stderr_file.read().decode("utf-8", errors="replace")
        return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)


@dataclass
class ClientDiagnostics:
    executable: str | None = None
    exit_code: int | None = None
    stderr: str | None = None


def _client_executable(name: str, cwd: Path) -> Path:
    if os.path.dirname(name):
        candidates = [cwd / name]
    else:
        candidates = [cwd / entry / name for entry in os.get_exec_path()]
    extensions = [""]
    if os.name == "nt" and not Path(name).suffix:
        extensions = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep)
    for path in candidates:
        for extension in extensions:
            candidate = Path(str(path) + extension)
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return candidate
    raise FileNotFoundError(
        f"Cannot find the configured executable {name!r}. Check its path and the client's PATH."
    )


def _diagnostic_text(tail: bytearray) -> str | None:
    value = tail.decode("utf-8", errors="replace")
    value = re.sub(r"\x1b\[[0-9;]*[A-Za-z]|[\x00-\x08\x0b-\x1f\x7f]", "", value)
    value = re.sub(
        r"(?i)(\b(?:authorization|token|api[_-]?key|password|secret)[ \t]*[:=][ \t]*)(?:bearer[ \t]+)?\S+",
        r"\1[redacted]",
        value,
    )
    return value.strip()[-4096:] or None


@contextmanager
def client_stdio(
    command: list[str], cwd: Path, diagnostics: ClientDiagnostics
) -> Iterator[subprocess.Popen[bytes]]:
    diagnostics.executable = str(_client_executable(command[0], cwd))
    with subprocess.Popen(
        [diagnostics.executable, *command[1:]],
        cwd=cwd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creation_flags(),
        start_new_session=os.name != "nt",
    ) as child:
        assert child.stderr is not None
        descriptor = child.stderr.fileno()
        tail = bytearray()

        def drain() -> None:
            with suppress(OSError):
                while block := os.read(descriptor, 4096):
                    tail.extend(block)
                    del tail[:-4096]

        reader = threading.Thread(target=drain, daemon=True)
        reader.start()
        try:
            yield child
        finally:
            if child.stdin and not child.stdin.closed:
                with suppress(BrokenPipeError):
                    child.stdin.close()
            try:
                child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                terminate_process(child)
            reader.join(timeout=1)
            diagnostics.exit_code = child.poll()
            diagnostics.stderr = _diagnostic_text(tail)


def start_render_supervisor(
    job_id: str, diagnostic_path: Path
) -> subprocess.Popen[bytes]:
    """Launch our bundled worker without changing cwd or the inherited environment."""

    launcher = (
        Path(__file__).resolve().parents[1] / "scripts/shotcut_mcp_render_worker.py"
    )
    return start_background_process(
        [sys.executable, str(launcher), job_id, str(diagnostic_path)]
    )


def start_background_process(
    command: list[str], *, capture_output: bool = False
) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture_output else subprocess.DEVNULL,
        stderr=subprocess.STDOUT if capture_output else subprocess.DEVNULL,
        bufsize=0,
        creationflags=creation_flags(),
        start_new_session=os.name != "nt",
    )


def process_is_alive(pid: int) -> bool:
    """Observe a process without signalling it; uncertainty never proves death."""

    if pid <= 0:
        return False
    if sys.platform == "win32":
        # os.kill(pid, 0) is not a harmless existence probe on Windows.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.CloseHandle.restype = wintypes.BOOL
        handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE only
        if not handle:
            error = ctypes.get_last_error()
            if error == 87:  # ERROR_INVALID_PARAMETER: no process with this PID
                return False
            if error == 5:  # ERROR_ACCESS_DENIED: cannot establish that it exited
                return True
            raise ctypes.WinError(error)
        try:
            state = kernel.WaitForSingleObject(handle, 0)
            if state == 0:  # WAIT_OBJECT_0: process has exited
                return False
            if state == 0x102:  # WAIT_TIMEOUT: process is still running
                return True
            raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True


def terminate_process(
    process: subprocess.Popen[str] | subprocess.Popen[bytes], grace_seconds: float = 2
) -> None:
    """Terminate a child process group, escalating after a grace period."""

    if process.poll() is not None:
        return
    try:
        if os.name != "nt":
            kill_group = getattr(os, "killpg", None)
            if not callable(kill_group):
                raise OSError("process-group signals are unavailable")
            kill_group(process.pid, signal.SIGTERM)
        else:
            taskkill = (
                Path(os.environ.get("SYSTEMROOT", r"C:\Windows"))
                / "System32"
                / "taskkill.exe"
            )
            subprocess.run(
                [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags(),
                timeout=grace_seconds,
                check=True,
            )
        process.wait(timeout=grace_seconds)
    except (OSError, subprocess.SubprocessError):
        try:
            if os.name != "nt":
                kill_group = getattr(os, "killpg", None)
                if not callable(kill_group):
                    raise OSError("process-group signals are unavailable")
                kill_group(process.pid, getattr(signal, "SIGKILL", signal.SIGTERM))
            else:
                process.kill()
            process.wait(timeout=grace_seconds)
        except (OSError, subprocess.TimeoutExpired):
            pass
