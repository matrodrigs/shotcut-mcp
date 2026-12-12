from __future__ import annotations

import re
from dataclasses import dataclass
from itertools import pairwise

from ..errors import ToolError
from ..protocol import is_array, is_object

_CLOCK = re.compile(r"([0-9]{2,6}):([0-5][0-9]):([0-5][0-9]),([0-9]{3})")


@dataclass(frozen=True)
class Cue:
    start: int
    end: int
    text: str


def _milliseconds(value: str) -> int:
    match = _CLOCK.fullmatch(value)
    if not match:
        raise ToolError(f"Expected SRT time HH:MM:SS,mmm, got {value[:50]!r}.")
    hours, minutes, seconds, millis = map(int, match.groups())
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + millis


def _time(milliseconds: int) -> str:
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"


def _cue(start: object, end: object, text: object, index: int) -> Cue:
    if (
        isinstance(start, bool)
        or isinstance(end, bool)
        or not isinstance(start, int)
        or not isinstance(end, int)
        or not 0 <= start < end < 3_600_000_000_000
    ):
        raise ToolError(
            f"Invalid subtitle {index}. Expected integer milliseconds with 0 <= start_ms < end_ms."
        )
    if not isinstance(text, str) or not text.strip():
        raise ToolError(f"Subtitle {index} needs non-empty text.")
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if any(not line.strip() for line in text.split("\n")) or re.search(
        r"[\x00-\x08\x0b-\x1f]", text
    ):
        raise ToolError(
            f"Subtitle {index} contains a blank line or a control character."
        )
    for line in text.split("\n"):
        first, separator, last = line.partition("-->")
        if (
            separator
            and _CLOCK.fullmatch(first.strip())
            and _CLOCK.fullmatch(last.strip())
        ):
            raise ToolError(
                f"Unexpected time range inside subtitle {index}. Separate SRT cues with a blank line."
            )
    return Cue(start, end, text)


def _validate(cues: list[Cue]) -> list[Cue]:
    for index, (left, right) in enumerate(pairwise(cues), start=1):
        if left.end > right.start:
            raise ToolError(
                f"Subtitle cues {index - 1} and {index} overlap or are out of order."
            )
    return cues


def parse_srt(source: str) -> list[Cue]:
    normalized = source.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if not normalized:
        return []
    cues: list[Cue] = []
    for index, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", normalized)):
        lines = block.split("\n")
        if (
            len(lines) < 3
            or not lines[0].strip().isdecimal()
            or lines[1].count("-->") != 1
        ):
            raise ToolError(
                f"Invalid SRT cue {index}. Expected a number, time range and text."
            )
        start, end = (_milliseconds(t.strip()) for t in lines[1].split("-->"))
        cues.append(_cue(start, end, "\n".join(lines[2:]), index))
    return _validate(cues)


def serialize(cues: list[Cue]) -> str:
    return "\n".join(
        f"{i}\n{_time(c.start)} --> {_time(c.end)}\n{c.text}\n"
        for i, c in enumerate(cues, 1)
    )


def edit_cues(operation: dict[str, object], existing: str | None) -> list[Cue]:
    source = operation.get("_srt")
    if isinstance(source, str):
        parsed = parse_srt(source)
        if not parsed:
            raise ToolError("An imported SRT file must contain at least one cue.")
        return parsed
    items, updates = operation.get("items"), operation.get("updates")
    if is_array(items) and updates is None:
        cues = []
        for index, item in enumerate(items):
            if not is_object(item):
                raise ToolError("Each subtitle item must be an object.")
            cues.append(
                _cue(item.get("start_ms"), item.get("end_ms"), item.get("text"), index)
            )
        return _validate(sorted(cues, key=lambda cue: cue.start))
    if items is not None or not is_array(updates) or not 1 <= len(updates) <= 500:
        raise ToolError("Supply items, srt_path or 1 to 500 updates.")
    if existing is None:
        raise ToolError("Inspect the existing subtitle track before updating its cues.")
    cues = parse_srt(existing)
    seen: set[int] = set()
    for update in updates:
        if not is_object(update) or not (
            {"text", "start_ms", "end_ms"} & update.keys()
        ):
            raise ToolError("Each subtitle update needs text, start_ms or end_ms.")
        target = update.get("index")
        if (
            isinstance(target, bool)
            or not isinstance(target, int)
            or target in seen
            or not 0 <= target < len(cues)
        ):
            raise ToolError(
                "Use each zero-based subtitle index once and within the existing track."
            )
        seen.add(target)
        old = cues[target]
        cues[target] = _cue(
            update.get("start_ms", old.start),
            update.get("end_ms", old.end),
            update.get("text", old.text),
            target,
        )
    return _validate(cues)


def remove_interval(source: str, start_ms: int, end_ms: int) -> str:
    def shift(t: int) -> int:
        return t - max(0, min(t, end_ms) - start_ms)

    cues = parse_srt(source)
    shifted = [
        Cue(shift(c.start), shift(c.end), c.text)
        for c in cues
        if c.start < start_ms or c.end > end_ms
    ]
    return serialize(shifted) if shifted != cues else source
