from __future__ import annotations

import re
import unittest
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]


def markdown_text(source: str) -> str:
    return re.sub(r"(?ms)^ {0,3}(```+|~~~+)[^\n]*\n.*?^ {0,3}\1[ \t]*$", "", source)


def link_targets(text: str) -> list[str]:
    return re.findall(r"\]\(((?:[^()\s]|\([^()\s]*\))+)\)", text)


def heading_ids(text: str) -> set[str]:
    ids: set[str] = set()
    for heading in re.findall(r"^#{1,6} (.+)$", text, re.MULTILINE):
        base = re.sub(r"[^\w -]", "", heading.strip().lower()).replace(" ", "-")
        anchor = base
        suffix = 1
        while anchor in ids:
            anchor = f"{base}-{suffix}"
            suffix += 1
        ids.add(anchor)
    return ids


class DocumentationTests(unittest.TestCase):
    def test_fenced_examples_repeated_headings_and_parenthesized_links(self) -> None:
        text = markdown_text(
            "# Title\n```md\n# Example\n[demo](ignored.md)\n```\n"
            "# Title\n[details](guide(1).md#title-1)\n"
        )
        self.assertEqual(heading_ids(text), {"title", "title-1"})
        self.assertEqual(link_targets(text), ["guide(1).md#title-1"])

    def test_local_documentation_links_and_heading_targets_resolve(self) -> None:
        sources = [*ROOT.glob("*.md"), *(ROOT / "docs").rglob("*.md")]
        pages = {
            path: markdown_text(path.read_text(encoding="utf-8")) for path in sources
        }
        headings = {path: heading_ids(text) for path, text in pages.items()}
        for source, content in pages.items():
            for target in link_targets(content):
                url = urlsplit(target)
                if url.scheme or url.netloc:
                    continue
                path = (
                    (source.parent / unquote(url.path)).resolve()
                    if url.path
                    else source
                )
                with self.subTest(source=source.name, target=target):
                    self.assertTrue(path.is_relative_to(ROOT))
                    self.assertTrue(path.exists())
                    if url.fragment and path.suffix == ".md":
                        self.assertIn(unquote(url.fragment), headings[path])
