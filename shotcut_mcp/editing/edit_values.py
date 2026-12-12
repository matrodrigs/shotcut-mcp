from __future__ import annotations

import math
from typing import SupportsFloat, SupportsIndex

from ..errors import ToolError


def integer(value: object, label: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{label} must be an integer.")
    if minimum is not None and value < minimum:
        raise ToolError(f"{label} must be at least {minimum}.")
    return value


def number(value: object, label: str, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(
        value, (str, bytes, bytearray, SupportsFloat, SupportsIndex)
    ):
        raise ToolError(f"{label} must be numeric.")
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ToolError(f"{label} must be numeric.") from exc
    if not math.isfinite(result) or (minimum is not None and result < minimum):
        raise ToolError(f"{label} must be at least {minimum}.")
    return result


def boolean(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise ToolError(f"{label} must be a boolean.")
    return value
