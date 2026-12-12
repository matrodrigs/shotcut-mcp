from __future__ import annotations

import xml.etree.ElementTree as ET
from collections.abc import Callable

SEQUENCE_TAGS = {"entry", "blank"}


def plain_blank(item: ET.Element) -> bool:
    return (
        item.tag == "blank"
        and set(item.attrib) == {"length"}
        and len(item) == 0
        and not (item.text or "").strip()
    )


def write_sequence(playlist: ET.Element, items: list[ET.Element]) -> None:
    start = next(
        (i for i, node in enumerate(playlist) if node.tag in SEQUENCE_TAGS),
        len(playlist),
    )
    stop = len(playlist)
    while stop > start and playlist[stop - 1].tag not in SEQUENCE_TAGS:
        stop -= 1
    middle = playlist[start:stop]
    if all(node.tag in SEQUENCE_TAGS for node in middle):
        playlist[start:stop] = items
        return

    # Keep interleaved extensions before the next surviving item.
    positions = {item: i for i, item in enumerate(items)}
    merged = []
    cursor = 0
    pending = []
    for node in middle:
        if node.tag not in SEQUENCE_TAGS:
            pending.append(node)
        elif pending and node in positions:
            index = positions[node]
            merged.extend(items[cursor:index])
            merged.extend(pending)
            pending.clear()
            cursor = index
    merged.extend(items[cursor:])
    merged.extend(pending)
    playlist[start:stop] = merged


def locate_cut(
    items: list[ET.Element],
    frame: int,
    total: int,
    duration: Callable[[ET.Element], int],
    *,
    start_index: int = 0,
    start_frame: int = 0,
) -> tuple[int, int]:
    if frame >= total:
        return len(items), frame - total
    if frame - start_frame <= total - frame:
        cursor = start_frame
        for i in range(start_index, len(items)):
            end = cursor + duration(items[i])
            if frame < end:
                return i, frame - cursor
            cursor = end
    else:
        cursor = total
        for i in range(len(items) - 1, start_index - 1, -1):
            cursor -= duration(items[i])
            if frame >= cursor:
                return i, frame - cursor
    raise ValueError("The cut is outside the measured playlist.")
