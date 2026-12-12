from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from collections.abc import Callable, Mapping

from ..errors import ToolError
from ..infrastructure.mlt_xml import property_value, remove_property, set_property
from ..protocol import is_object
from .clip_animation import AnimationFilter
from .edit_values import integer


def find(ids: Mapping[str, ET.Element], filter_id: object) -> ET.Element:
    element = ids.get(filter_id) if isinstance(filter_id, str) else None
    if element is None or element.tag != "filter":
        raise ToolError(f"Filter not found: {filter_id}")
    return element


def parent_of(root: ET.Element, element: ET.Element) -> ET.Element:
    for node in root.iter():
        if element in node:
            return node
    raise ToolError("The filter's XML parent was not found.")


def _set_bounds(element: ET.Element, operation: dict[str, object]) -> None:
    for attr, label in (("in_frame", "in"), ("out_frame", "out")):
        if attr in operation:
            element.set(label, str(integer(operation[attr], attr, 0)))


def create(operation: dict[str, object], new_id: Callable[[str], str]) -> ET.Element:
    service = operation.get("service")
    if not isinstance(service, str) or not re.fullmatch(r"[A-Za-z0-9_.:+-]+", service):
        raise ToolError("Invalid filter service.")
    element = ET.Element("filter", {"id": new_id("filter")})
    _set_bounds(element, operation)
    set_property(element, "mlt_service", service)
    shotcut_filter = operation.get("shotcut_filter")
    if shotcut_filter:
        set_property(element, "shotcut:filter", shotcut_filter)
    properties = operation.get("properties", {})
    if not is_object(properties) or len(properties) > 200:
        raise ToolError("properties must be an object with at most 200 properties.")
    for name, value in properties.items():
        if not isinstance(name, str) or not name:
            raise ToolError("Invalid filter property name.")
        if isinstance(value, (dict, list)):
            raise ToolError(
                f"properties.{name} must be a scalar; animations use MLT strings."
            )
        set_property(element, name, value)
    return element


def update(element: ET.Element, operation: dict[str, object]) -> None:
    if "enabled" in operation:
        enabled = operation["enabled"]
        if not isinstance(enabled, bool):
            raise ToolError("enabled must be a boolean.")
        set_property(element, "disable", 0 if enabled else 1)
    _set_bounds(element, operation)
    properties = operation.get("properties", {})
    if not is_object(properties):
        raise ToolError("properties must be an object.")
    for name, value in properties.items():
        if value is None:
            remove_property(element, name)
        elif isinstance(value, (str, int, float, bool)):
            set_property(
                element,
                name,
                1 if value is True else 0 if value is False else value,
            )
        else:
            raise ToolError(f"properties.{name} must be a scalar or null.")


def move(
    root: ET.Element,
    ids: Mapping[str, ET.Element],
    filter_id: object,
    before_filter_id: object,
) -> dict[str, object]:
    element = find(ids, filter_id)
    parent = parent_of(root, element)
    if parent.tag not in {"producer", "chain", "playlist", "tractor"}:
        raise ToolError("The filter is not attached to a supported filter host.")
    filters = parent.findall("filter")
    old_position = filters.index(element)
    if before_filter_id is not None and not isinstance(before_filter_id, str):
        raise ToolError("before_filter_id must be a string.")
    if before_filter_id == filter_id:
        return {
            "filter_id": filter_id,
            "moved": False,
            "old_position": old_position,
            "position": old_position,
        }
    before = find(ids, before_filter_id) if before_filter_id is not None else None
    if before is not None and before not in filters:
        raise ToolError("Both filters must belong to the same host.")
    parent.remove(element)
    remaining = parent.findall("filter")
    if before is not None:
        insertion_index = list(parent).index(before)
    elif remaining:
        insertion_index = list(parent).index(remaining[-1]) + 1
    else:
        insertion_index = next(
            (
                index
                for index, child in enumerate(parent)
                if child.tag not in {"property", "properties"}
            ),
            len(parent),
        )
    parent.insert(insertion_index, element)
    position = parent.findall("filter").index(element)
    return {
        "filter_id": filter_id,
        "moved": True,
        "old_position": old_position,
        "position": position,
        "host_id": parent.get("id"),
    }


def write_animation(
    service: ET.Element,
    spec: AnimationFilter,
    frame_in: int,
    frame_out: int,
    create_filter: Callable[[], ET.Element],
) -> str | None:
    owned = [
        element
        for element in service.findall("filter")
        if property_value(element, spec.owner) == "1"
    ]
    if len(owned) > 1:
        raise ToolError(f"The clip contains multiple MCP-owned {spec.service} filters.")
    element = owned[0] if owned else create_filter()
    element.set("in", str(frame_in))
    element.set("out", str(frame_out))
    set_property(element, "mlt_service", spec.service)
    set_property(element, spec.owner, 1)
    if spec.shotcut_filter is not None:
        set_property(element, "shotcut:filter", spec.shotcut_filter)
    remove_property(element, "disable")
    for key, value in spec.properties.items():
        set_property(element, key, value)
    return element.get("id")
