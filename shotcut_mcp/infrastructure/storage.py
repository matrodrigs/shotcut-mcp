"""Private filesystem storage for project locks and revision backups."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import sys
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..errors import ConflictError, ToolError
from .path_policy import authorize_path
from .processes import process_is_alive as process_is_alive


def _invalid_persistent_render_state(message: str, reason: str) -> ToolError:
    """Classify corrupt durable output state without blaming caller arguments."""

    return ToolError(
        message,
        code="invalid_persistent_render_state",
        recoverable=False,
        recommended_action="report_issue",
        details={"field": "output_transaction", "reason": reason},
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def file_revision(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _project_identity(project_path: Path) -> str:
    canonical = os.path.normcase(str(project_path.resolve(strict=False)))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _private_directory(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        path.chmod(0o700)


def fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def preserve_posix_mode(path: Path, mode: int | None) -> None:
    if os.name != "nt" and mode is not None:
        os.chmod(path, mode)


@contextmanager
def staged_file(target: Path, data: bytes, *, mode: int = 0o666) -> Iterator[Path]:
    temporary = target.with_name(
        f".{target.name}.{uuid.uuid4().hex}.tmp{target.suffix}"
    )
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def publish_new_file(temporary: Path, target: Path) -> None:
    """Atomically publish a complete sibling file only if its target is absent."""

    try:
        if os.name == "nt":
            # Windows rename refuses an existing destination, including on filesystems
            # without hardlinks. POSIX rename would silently replace it.
            os.rename(temporary, target)
        else:
            os.link(temporary, target)
    except FileExistsError as exc:
        raise ConflictError(
            f"The output was created by another writer and was not replaced: {target}",
            code="output_exists",
            recommended_action="choose_another_output_or_authorize_overwrite",
            details={"path": str(target)},
        ) from exc
    except OSError as exc:
        raise ToolError(
            f"The filesystem could not safely publish the new output: {exc}",
            code="output_publication_failed",
            recommended_action="choose_a_filesystem_supporting_atomic_publication",
            details={"path": str(target)},
        ) from exc
    if os.name != "nt":
        temporary.unlink()


def file_signature(path: Path) -> tuple[int, int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns)


def paths_refer_to_same_file(first: Path, second: Path) -> bool:
    if os.path.normcase(str(first.resolve(strict=False))) == os.path.normcase(
        str(second.resolve(strict=False))
    ):
        return True
    try:
        return first.samefile(second)
    except (FileNotFoundError, OSError):
        return False


@dataclass(frozen=True)
class OutputTransaction:
    """Render into a sibling temporary file and atomically promote it when safe."""

    target: Path
    temporary: Path
    initial_signature: tuple[int, int, int, int] | None
    initial_mode: int | None

    @staticmethod
    def check_destination(
        target: Path,
        *,
        overwrite: bool,
        protected_paths: tuple[Path, ...] = (),
    ) -> tuple[int, int, int, int] | None:
        for protected in protected_paths:
            if paths_refer_to_same_file(target, protected):
                raise ToolError(
                    f"Output must not refer to the protected input file: {protected}",
                    code="output_matches_protected_input",
                    recommended_action="choose_another_output_path",
                    details={"path": str(target), "protected_path": str(protected)},
                )
        signature = file_signature(target)
        if signature is not None and not target.is_file():
            raise ToolError(
                f"The existing output is not a file: {target}",
                code="output_not_file",
                recommended_action="choose_another_output_path",
                details={"path": str(target)},
            )
        if signature is not None and not overwrite:
            raise ToolError(
                f"The output already exists: {target}",
                code="output_exists",
                recommended_action="choose_another_output_or_authorize_overwrite",
                details={"path": str(target)},
            )
        return signature

    @classmethod
    def prepare(
        cls,
        target: Path,
        *,
        overwrite: bool,
        protected_paths: tuple[Path, ...] = (),
    ) -> OutputTransaction:
        signature = cls.check_destination(
            target, overwrite=overwrite, protected_paths=protected_paths
        )
        mode = target.stat().st_mode if signature is not None else None
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(
            f".{target.stem}.{uuid.uuid4().hex}.tmp{target.suffix}"
        )
        return cls(target, temporary, signature, mode)

    def commit(
        self, *, verified_signature: tuple[int, int, int, int] | None = None
    ) -> None:
        if not self.temporary.is_file():
            raise ToolError(
                "The renderer did not create its temporary output.",
                code="render_output_missing",
                recommended_action="inspect_render_diagnostics",
                details={"path": str(self.target)},
            )
        with self.temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        preserve_posix_mode(self.temporary, self.initial_mode)
        if (
            verified_signature is not None
            and file_signature(self.temporary) != verified_signature
        ):
            raise ConflictError(
                "The temporary output changed after verification.",
                code="render_output_changed",
                recommended_action="inspect_render_diagnostics",
                recommended_tool=None,
            )
        if file_signature(self.target) != self.initial_signature:
            raise ConflictError(
                f"The output changed while rendering and was not replaced: {self.target}",
                code="output_changed",
                recommended_action="choose_another_output_path_or_retry",
                recommended_tool=None,
                details={"path": str(self.target)},
            )
        if self.initial_signature is None:
            publish_new_file(self.temporary, self.target)
        else:
            os.replace(self.temporary, self.target)
        fsync_directory(self.target.parent)

    def cleanup(self) -> None:
        self.temporary.unlink(missing_ok=True)

    def serialize(self) -> dict[str, object]:
        return {
            "target": str(self.target),
            "temporary": str(self.temporary),
            "initial_signature": (
                list(self.initial_signature)
                if self.initial_signature is not None
                else None
            ),
            "initial_mode": self.initial_mode,
        }

    @classmethod
    def deserialize(cls, value: object) -> OutputTransaction:
        if not isinstance(value, dict):
            raise _invalid_persistent_render_state(
                "Invalid output transaction metadata.", "metadata_not_object"
            )
        target = value.get("target")
        temporary = value.get("temporary")
        signature = value.get("initial_signature")
        mode = value.get("initial_mode")
        if not isinstance(target, str) or not isinstance(temporary, str):
            raise _invalid_persistent_render_state(
                "Invalid output transaction paths.", "invalid_paths"
            )
        destination = Path(target)
        staged = Path(temporary)
        if (
            not destination.is_absolute()
            or staged.parent != destination.parent
            or not re.fullmatch(
                rf"\.{re.escape(destination.stem)}\.[0-9a-f]{{32}}\.tmp{re.escape(destination.suffix)}",
                staged.name,
            )
            or staged.is_symlink()
            or destination.is_symlink()
            or authorize_path(destination).parent != authorize_path(staged).parent
        ):
            raise _invalid_persistent_render_state(
                "Invalid output transaction paths.", "unexpected_sibling"
            )
        if signature is not None and (
            not isinstance(signature, list)
            or len(signature) != 4
            or not all(type(item) is int for item in signature)
        ):
            raise _invalid_persistent_render_state(
                "Invalid output transaction signature.", "invalid_signature"
            )
        if mode is not None and type(mode) is not int:
            raise _invalid_persistent_render_state(
                "Invalid output transaction mode.", "invalid_mode"
            )
        return cls(
            destination,
            staged,
            tuple(signature) if signature is not None else None,
            mode,
        )


@dataclass(frozen=True)
class RenderInputSnapshot:
    """Sibling project snapshot owned by one durable render job.

    Keeping the snapshot beside the source preserves Shotcut's relative ``root=.``
    resource resolution. Successful snapshots become user-facing editable artifacts;
    failed snapshots are removed only while their deterministic name and content hash
    still prove ownership.
    """

    source: Path
    path: Path
    job_id: str
    revision: str

    @classmethod
    def for_job(
        cls,
        source: Path,
        job_id: str,
        revision: str,
    ) -> RenderInputSnapshot:
        if re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            raise ValueError("Invalid render job id for project snapshot.")
        if re.fullmatch(r"[0-9a-f]{64}", revision) is None:
            raise ValueError("Invalid project revision for render snapshot.")
        path = source.with_name(f"{source.stem}.render-{job_id}{source.suffix}")
        return cls(source=source, path=path, job_id=job_id, revision=revision)

    @classmethod
    def create(
        cls,
        source: Path,
        job_id: str,
        data: bytes,
        revision: str,
    ) -> RenderInputSnapshot:
        snapshot = cls.for_job(source, job_id, revision)
        if _sha256(data) != revision:
            raise ToolError(
                "Render snapshot bytes do not match the captured project revision.",
                code="render_snapshot_revision_mismatch",
                recoverable=False,
                recommended_action="report_issue",
                details={"project_path": str(source)},
            )
        try:
            descriptor = os.open(
                snapshot.path,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                0o600,
            )
        except FileExistsError as exc:
            raise ToolError(
                f"Render project snapshot already exists: {snapshot.path}",
                code="render_snapshot_exists",
                recoverable=False,
                recommended_action="report_issue",
                details={"path": str(snapshot.path), "job_id": job_id},
            ) from exc
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            with suppress(OSError):
                preserve_posix_mode(snapshot.path, source.stat().st_mode)
            fsync_directory(snapshot.path.parent)
        except Exception:
            snapshot.path.unlink(missing_ok=True)
            raise
        return snapshot

    def is_exact(self) -> bool:
        if not self.path.is_file():
            return False
        try:
            return file_revision(self.path) == self.revision
        except OSError:
            return False

    def require_exact(self) -> None:
        if self.is_exact():
            return
        raise ToolError(
            "The immutable render project snapshot is missing or changed.",
            code="render_snapshot_changed",
            recoverable=False,
            recommended_action="report_issue",
            details={"path": str(self.path), "job_id": self.job_id},
        )

    def cleanup_if_owned(self) -> bool:
        if not self.is_exact():
            return False
        self.path.unlink(missing_ok=True)
        fsync_directory(self.path.parent)
        return True


@contextmanager
def exclusive_file_lock(path: Path) -> Iterator[None]:
    descriptor = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, "r+b") as handle:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise ConflictError(
                f"Another MCP process holds the lock: {path}",
                code="project_locked",
                recommended_action="wait_and_retry",
                recommended_tool=None,
                details={"lock_path": str(path)},
            ) from exc
        yield


@contextmanager
def project_lock(path: Path, stale_seconds: int = 600) -> Iterator[None]:
    """Hold an exclusive per-project lock without stealing it from a live process."""

    lock_path = path.with_suffix(path.suffix + ".shotcut-mcp.lock")
    guard_path = path.with_suffix(path.suffix + ".shotcut-mcp.guard")
    with exclusive_file_lock(guard_path):
        payload = json.dumps({"pid": os.getpid(), "created_at": time.time()})
        for attempt in range(2):
            try:
                descriptor = os.open(
                    lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600
                )
                break
            except FileExistsError:
                if attempt:
                    raise ConflictError(
                        f"Another MCP process is editing the project: {lock_path}",
                        code="project_locked",
                        recommended_action="wait_and_retry",
                        recommended_tool=None,
                        details={"lock_path": str(lock_path)},
                    ) from None
                try:
                    age = time.time() - lock_path.stat().st_mtime
                    owner = json.loads(lock_path.read_text(encoding="utf-8"))
                    owner_pid = int(owner.get("pid", 0))
                except (FileNotFoundError, OSError, ValueError, json.JSONDecodeError):
                    age = 0
                    owner_pid = 0
                if age > stale_seconds and not process_is_alive(owner_pid):
                    lock_path.unlink(missing_ok=True)
                    continue
                raise ConflictError(
                    f"Another MCP process is editing the project: {lock_path}",
                    code="project_locked",
                    recommended_action="wait_and_retry",
                    recommended_tool=None,
                    details={"lock_path": str(lock_path)},
                ) from None
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            yield
        finally:
            lock_path.unlink(missing_ok=True)


def backup_directory(project_path: Path) -> Path:
    root = legacy_backup_directory(project_path)
    path = root / f"{project_path.name}.{_project_identity(project_path)}"
    if authorize_path(path) != path:
        raise ToolError(
            "The project's backup directory has been redirected.",
            code="path_policy_denied",
            recommended_action="inspect_project_backup_policy",
            details={"project_path": str(project_path)},
        )
    return path


def managed_preview_path(project_path: Path, filename: str) -> Path:
    """Return a bounded server-owned preview target for a project.

    The caller supplies one of a small fixed set of filenames. Reusing those
    filenames keeps automatic review artifacts bounded while the canonical
    project identity prevents projects with the same basename from sharing
    output.
    """

    if filename not in {
        "preview.png",
        "contact-sheet.png",
        "source-sheet.png",
        "review.mp4",
        "plan.png",
        "plan.mp4",
    }:
        raise ValueError(f"Unsupported managed preview filename: {filename}")
    directory = (
        project_path.parent.resolve()
        / ".shotcut-mcp"
        / "previews"
        / f"{project_path.name}.{_project_identity(project_path)}"
    )
    target = directory / filename
    if authorize_path(target) != target:
        raise ToolError(
            "Managed preview storage must use the project's own preview directory.",
            code="managed_output_redirected",
        )
    _private_directory(directory)
    return target


def _legacy_backup_pattern(project_path: Path) -> re.Pattern[str]:
    return re.compile(
        rf"^{re.escape(project_path.stem)}\."
        r"\d{8}T\d{6}\.\d{6}Z\."
        rf"[0-9a-f]{{12}}{re.escape(project_path.suffix)}$"
    )


def _isolated_backup_pattern(project_path: Path) -> re.Pattern[str]:
    return re.compile(
        r"^\d{8}T\d{6}\.\d{6}Z\."
        rf"[0-9a-f]{{12}}{re.escape(project_path.suffix)}$"
    )


def legacy_backup_directory(project_path: Path) -> Path:
    directory = authorize_path(project_path.parent / ".shotcut-mcp" / "backups")
    if not directory.is_relative_to(project_path.parent.resolve()):
        raise ToolError(
            "The backup directory resolves outside the project directory.",
            code="path_policy_denied",
            recommended_action="inspect_project_backup_policy",
            details={"project_path": str(project_path)},
        )
    return directory


def _backup_files(directory: Path, pattern: re.Pattern[str]) -> Iterator[Path]:
    if directory.is_dir():
        for path in directory.iterdir():
            if (
                pattern.fullmatch(path.name)
                and not path.is_symlink()
                and path.is_file()
            ):
                yield path


def list_project_backups(project_path: Path) -> list[Path]:
    isolated = backup_directory(project_path)
    candidates = [
        *_backup_files(isolated, _isolated_backup_pattern(project_path)),
        *_backup_files(isolated.parent, _legacy_backup_pattern(project_path)),
    ]
    return sorted(candidates, reverse=True)


def is_project_backup(project_path: Path, candidate: Path) -> bool:
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    isolated = backup_directory(project_path)
    if resolved.parent == isolated:
        return (
            resolved.is_file()
            and _isolated_backup_pattern(project_path).fullmatch(resolved.name)
            is not None
        )
    return (
        resolved.parent == isolated.parent
        and resolved.is_file()
        and _legacy_backup_pattern(project_path).fullmatch(resolved.name) is not None
    )


def write_project_backup(project_path: Path, source: bytes, keep: int = 20) -> Path:
    directory = backup_directory(project_path)
    _private_directory(directory)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_path = directory / f"{stamp}.{_sha256(source)[:12]}{project_path.suffix}"
    with staged_file(backup_path, source, mode=0o600) as temporary:
        publish_new_file(temporary, backup_path)
    fsync_directory(directory)
    isolated_backups = sorted(
        _backup_files(directory, _isolated_backup_pattern(project_path)),
        reverse=True,
    )
    for old in isolated_backups[keep:]:
        old.unlink(missing_ok=True)
    return backup_path
