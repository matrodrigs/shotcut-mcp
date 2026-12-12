from __future__ import annotations

from dataclasses import dataclass

from ..errors import ToolError
from ..protocol import is_array, is_object
from .edit_values import integer, number


@dataclass(frozen=True)
class AnimationFilter:
    channel: str
    owner: str
    service: str
    properties: dict[str, str]
    shotcut_filter: str | None = None


@dataclass(frozen=True)
class Animation:
    filters: list[AnimationFilter]
    interpolation: str
    keyframe_count: int


@dataclass(frozen=True)
class _AnimationPoint:
    frame: int
    transform: tuple[float, float, float, float] | None = None
    opacity: float | None = None
    volume_db: float | None = None


def _parse_clip_animation(
    raw_keyframes: object, duration: int
) -> list[_AnimationPoint]:
    """Validate creative keyframes independently from their MLT encoding."""

    if not is_array(raw_keyframes) or not 1 <= len(raw_keyframes) <= 64:
        raise ToolError("keyframes must contain between 1 and 64 points.")
    transform_fields = ("center_x", "center_y", "scale", "rotation_degrees")
    object_points = [point for point in raw_keyframes if is_object(point)]
    has_transform = any(
        any(field in point for field in transform_fields) for point in object_points
    )
    has_opacity = any("opacity" in point for point in object_points)
    has_volume = any("volume_db" in point for point in object_points)
    if not any((has_transform, has_opacity, has_volume)):
        raise ToolError(
            "keyframes must animate transform, opacity, volume_db, or a combination."
        )

    points: list[_AnimationPoint] = []
    for index, raw in enumerate(raw_keyframes):
        if not is_object(raw):
            raise ToolError(f"keyframes[{index}] must be an object.")
        frame = integer(raw.get("frame"), f"keyframes[{index}].frame", 0)
        if points and frame <= points[-1].frame:
            raise ToolError("Animation keyframe frames must be strictly increasing.")
        if frame >= duration:
            raise ToolError(
                f"Animation keyframes must be within the clip duration ({duration} frames)."
            )
        if has_transform and not all(field in raw for field in transform_fields):
            raise ToolError(
                "Every transform keyframe requires center_x, center_y, scale, "
                "and rotation_degrees."
            )
        if has_opacity and "opacity" not in raw:
            raise ToolError("Every keyframe requires opacity when opacity is animated.")
        if has_volume and "volume_db" not in raw:
            raise ToolError(
                "Every keyframe requires volume_db when volume is animated."
            )

        transform: tuple[float, float, float, float] | None = None
        if has_transform:
            center_x = number(raw.get("center_x"), f"keyframes[{index}].center_x")
            center_y = number(raw.get("center_y"), f"keyframes[{index}].center_y")
            scale = number(raw.get("scale"), f"keyframes[{index}].scale")
            rotation = number(
                raw.get("rotation_degrees"),
                f"keyframes[{index}].rotation_degrees",
            )
            if not -10 <= center_x <= 10 or not -10 <= center_y <= 10:
                raise ToolError("center_x and center_y must be between -10 and 10.")
            if not 0.01 <= scale <= 20:
                raise ToolError("scale must be between 0.01 and 20.")
            if not -3600 <= rotation <= 3600:
                raise ToolError("rotation_degrees must be between -3600 and 3600.")
            transform = (center_x, center_y, scale, rotation)

        opacity: float | None = None
        if has_opacity:
            opacity = number(raw.get("opacity"), f"keyframes[{index}].opacity")
            if not 0 <= opacity <= 1:
                raise ToolError("opacity must be between 0 and 1.")

        volume_db: float | None = None
        if has_volume:
            volume_db = number(raw.get("volume_db"), f"keyframes[{index}].volume_db")
            if not -70 <= volume_db <= 24:
                raise ToolError("volume_db must be between -70 and 24.")

        points.append(
            _AnimationPoint(
                frame=frame,
                transform=transform,
                opacity=opacity,
                volume_db=volume_db,
            )
        )
    if points[0].frame != 0:
        raise ToolError("The first animation keyframe must be at frame 0.")
    return points


def _percent(value: float) -> str:
    rounded = round(value * 100, 10)
    if abs(rounded) < 1e-10:
        rounded = 0.0
    return f"{rounded:g}%"


def _transform_filter(points: list[_AnimationPoint], separator: str) -> AnimationFilter:
    rectangles: list[str] = []
    rotations: list[str] = []
    for point in points:
        if point.transform is None:
            raise AssertionError("validated transform animation lost its values")
        center_x, center_y, scale, rotation = point.transform
        left = center_x - scale / 2
        top = center_y - scale / 2
        rectangle = (
            f"{_percent(left)}/{_percent(top)}:{_percent(scale)}x{_percent(scale)}"
        )
        rectangles.append(f"{point.frame}{separator}{rectangle}")
        rotations.append(f"{point.frame}{separator}{rotation:g}")
    return AnimationFilter(
        channel="transform",
        owner="shotcut:mcpTransform",
        service="affine",
        shotcut_filter="affineSizePosition",
        properties={
            "background": "color:#00000000",
            "transition.threads": "0",
            "transition.fill": "1",
            "transition.distort": "0",
            "transition.rect": ";".join(rectangles),
            "transition.fix_rotate_x": ";".join(rotations),
        },
    )


def compile_animation(
    raw_keyframes: object, duration: int, interpolation: object, *, opacity_only: bool
) -> Animation:
    points = _parse_clip_animation(raw_keyframes, duration)
    first = points[0]
    if opacity_only and first.opacity is None:
        raise ToolError("Every opacity keyframe requires opacity.")
    separators = {"linear": "=", "discrete": "|=", "smooth": "~="}
    if not isinstance(interpolation, str) or interpolation not in separators:
        raise ToolError("interpolation must be linear, discrete, or smooth.")
    separator = separators[interpolation]
    filters = []
    if first.transform is not None and not opacity_only:
        filters.append(_transform_filter(points, separator))
    if first.opacity is not None:
        alpha = ";".join(
            f"{point.frame}{separator}{point.opacity:g}" for point in points
        )
        filters.append(
            AnimationFilter(
                channel="opacity",
                owner="shotcut:mcpOpacity",
                service="brightness",
                properties={"level": "1", "alpha": alpha},
            )
        )
    if first.volume_db is not None and not opacity_only:
        level = ";".join(
            f"{point.frame}{separator}{point.volume_db:g}" for point in points
        )
        filters.append(
            AnimationFilter(
                channel="volume",
                owner="shotcut:mcpVolume",
                service="volume",
                shotcut_filter="audioGain",
                properties={"level": level},
            )
        )
    return Animation(filters, interpolation, len(points))
