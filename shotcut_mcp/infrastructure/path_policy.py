"""Canonical path and embedded-resource policy for all MCP operations."""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import TypedDict
from urllib.parse import unquote, urlparse

from ..errors import ToolError
from .mlt_xml import ResourceReference, resource_references

NETWORK_SCHEMES = frozenset(
    {
        "ftp",
        "ftps",
        "http",
        "https",
        "nfs",
        "rtmp",
        "rtp",
        "rtsp",
        "sftp",
        "smb",
        "srt",
        "tcp",
        "udp",
    }
)


PathPolicy = TypedDict(
    "PathPolicy",
    {
        "allowed_roots": list[str] | None,
        "require_absolute_paths": bool,
        "unsafe_consumer_properties": bool,
        "allow_network_resources": bool,
    },
)


def _enabled(name: str) -> bool:
    return os.environ.get(name, "").lower() in {"1", "true", "yes"}


def _resolve_path(path: Path) -> Path:
    resolved = path.resolve()
    if resolved.drive.startswith("\\\\?\\") and not path.drive.startswith("\\\\?\\"):
        # Windows can return a transient extended path if a missing parent appears
        # during resolution. Ask the filesystem again to preserve junction semantics.
        return path.resolve()
    return resolved


def expand_path(
    value: object,
    *,
    enforce_policy: bool = True,
    enforce_network_policy: bool = True,
) -> Path:
    """Resolve a user path and enforce the administrator's root policy."""

    if not isinstance(value, str) or not value.strip():
        raise ToolError(
            "The path must be a non-empty string.",
            code="invalid_path",
            recommended_action="provide_valid_path_and_retry",
        )
    expanded_value = os.path.expandvars(value)
    if enforce_policy and enforce_network_policy:
        _enforce_network_path_policy(os.path.expanduser(expanded_value))
    expanded = Path(expanded_value).expanduser()
    if (
        enforce_policy
        and _enabled("SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS")
        and not expanded.is_absolute()
    ):
        raise ToolError(
            "Relative paths are disabled by SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS.",
            code="path_policy_denied",
            recommended_action="provide_absolute_path_or_change_policy",
            recommended_tool="shotcut_doctor",
            details={"path": value},
        )
    if not enforce_policy:
        return _resolve_path(expanded)
    return authorize_path(expanded, enforce_network_policy=enforce_network_policy)


def authorize_path(path: Path, *, enforce_network_policy: bool = True) -> Path:
    if enforce_network_policy:
        _enforce_network_path_policy(str(path))
    resolved = _resolve_path(path)
    if enforce_network_policy:
        _enforce_network_path_policy(str(resolved))
    configured_roots = os.environ.get("SHOTCUT_MCP_ALLOWED_ROOTS", "").strip()
    if configured_roots:
        roots = [
            _resolve_path(Path(os.path.expandvars(item)).expanduser())
            for item in configured_roots.split(os.pathsep)
            if item.strip()
        ]
        candidate = os.path.normcase(str(resolved))
        allowed = False
        for root in roots:
            try:
                allowed = os.path.commonpath(
                    [candidate, os.path.normcase(str(root))]
                ) == os.path.normcase(str(root))
            except ValueError:
                allowed = False
            if allowed:
                break
        if not allowed:
            raise ToolError(
                f"Path is outside SHOTCUT_MCP_ALLOWED_ROOTS allowed roots: {resolved}",
                code="path_policy_denied",
                recommended_action="move_path_inside_allowed_roots_or_change_policy",
                recommended_tool="shotcut_doctor",
                details={"path": str(resolved)},
            )
    return resolved


def path_policy() -> PathPolicy:
    """Describe the effective path and resource policy without mutating it."""

    configured = os.environ.get("SHOTCUT_MCP_ALLOWED_ROOTS", "").strip()
    return {
        "allowed_roots": [item for item in configured.split(os.pathsep) if item]
        if configured
        else None,
        "require_absolute_paths": _enabled("SHOTCUT_MCP_REQUIRE_ABSOLUTE_PATHS"),
        "unsafe_consumer_properties": _enabled(
            "SHOTCUT_MCP_ALLOW_UNSAFE_CONSUMER_PROPERTIES"
        ),
        "allow_network_resources": _enabled("SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES"),
    }


def _decode_file_resource(value: str) -> str:
    """Normalize file URIs before either classifying or resolving their paths."""

    if value.partition(":")[0].lower() != "file":
        return value
    parsed = urlparse(value)
    path = unquote(parsed.path)
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        return f"//{unquote(parsed.netloc)}{path}"
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", path):
        path = path[1:]
    return path


def is_network_resource(value: str) -> bool:
    """Return whether an MLT resource points to a network location."""

    value = _decode_file_resource(value)
    if os.name == "nt" and re.match(r"^//\?/[A-Za-z]:/", value.replace("\\", "/")):
        return False
    return (
        value[:2].replace("\\", "/") == "//"
        or value.partition(":")[0].lower() in NETWORK_SCHEMES
    )


def _enforce_network_path_policy(value: str) -> None:
    if is_network_resource(value) and not _enabled(
        "SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES"
    ):
        raise ToolError(
            "Network data paths are disabled by the configured path policy.",
            code="network_resource_policy_denied",
            recommended_action="choose_local_path_or_change_policy",
            recommended_tool="shotcut_doctor",
        )


def resolve_project_resource(
    project_path: Path, xml_root: str | None, value: str
) -> Path | None:
    """Resolve one decoded local MLT resource against its project root."""

    if not value or is_network_resource(value):
        return None
    cleaned = _decode_file_resource(value)
    candidate = Path(cleaned)
    if not candidate.is_absolute():
        if xml_root:
            _enforce_network_path_policy(xml_root)
        base = project_path.parent / _decode_file_resource(xml_root or "")
        candidate = base / candidate
    return authorize_path(candidate)


def parsed_project_resources(
    project_path: Path,
) -> tuple[ET.Element, list[ResourceReference]]:
    """Parse an MLT document and return its shared resource-reference model."""

    try:
        root = ET.parse(project_path).getroot()
    except (ET.ParseError, OSError) as exc:
        raise ToolError(
            f"Invalid MLT XML while checking resources: {exc}",
            code="invalid_project_xml",
            recommended_action="restore_or_resave_project",
            recommended_tool="list_project_backups",
            details={"path": str(project_path)},
        ) from exc
    return root, resource_references(root)


def project_network_resources(project_path: Path) -> list[str]:
    """List unique network resources referenced by an MLT document."""

    try:
        _, references = parsed_project_resources(project_path)
    except ToolError:
        return []
    return sorted(
        {
            reference.decoded_value
            for reference in references
            if is_network_resource(reference.decoded_value)
        }
    )


def enforce_project_resource_policy(project_path: Path) -> None:
    """Apply network and allowed-root policy to every embedded MLT resource."""

    root, references = parsed_project_resources(project_path)
    network = sorted(
        {
            reference.decoded_value
            for reference in references
            if is_network_resource(reference.decoded_value)
        }
    )
    if network and not _enabled("SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES"):
        preview = ", ".join(network[:3])
        raise ToolError(
            "Project network resources are disabled by default: "
            f"{preview}. An administrator can opt in with "
            "SHOTCUT_MCP_ALLOW_NETWORK_RESOURCES=1.",
            code="network_resource_policy_denied",
            recommended_action="remove_network_resources_or_change_policy",
            recommended_tool="shotcut_doctor",
            details={"resource_count": len(network)},
        )
    for reference in references:
        resolve_project_resource(
            project_path, root.get("root"), reference.decoded_value
        )
