"""Prepare registry metadata from a versioned MCPB release artifact."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def download_url(version: str) -> str:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise RuntimeError("MCPB release version must be X.Y.Z")
    return (
        "https://github.com/matrodrigs/shotcut-mcp/releases/download/"
        f"v{version}/shotcut-mcp-{version}.mcpb"
    )


class _DownloadLinks(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[tuple[str | None, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: V105
        attributes = dict(attrs)
        if tag == "a" and attributes.get("id") == "download-mcpb":
            self.links.append((attributes.get("href"), self.get_starttag_text() or ""))


def validate_download_link(site: str, version: str, identifier: str) -> str:
    if identifier != download_url(version):
        raise RuntimeError("server.json release URL does not match its version")
    parser = _DownloadLinks()
    parser.feed(site)
    parser.close()
    if len(parser.links) != 1 or parser.links[0][0] != identifier:
        raise RuntimeError("Expected one download-mcpb link matching server.json")
    tag = parser.links[0][1]
    if site.count(tag) != 1 or tag.count(identifier) != 1:
        raise RuntimeError("Ambiguous download-mcpb link in website HTML")
    return tag


def main() -> int:
    if len(sys.argv) != 3:
        raise SystemExit("usage: prepare_server_json.py VERSION ARTIFACT")
    version = sys.argv[1].removeprefix("v")
    artifact = Path(sys.argv[2]).resolve(strict=True)
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("version") != version:
        raise RuntimeError(
            f"release {version} does not match manifest {manifest.get('version')}"
        )
    url = download_url(version)
    if artifact.name != url.rsplit("/", 1)[1]:
        raise RuntimeError("MCPB artifact name does not match its release version")
    payload = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    package = payload["packages"][0]
    site_path = ROOT / "docs/index.html"
    site = site_path.read_bytes().decode("utf-8")
    previous = package["identifier"]
    link = validate_download_link(site, payload["version"], previous)
    payload["version"] = version
    package["identifier"] = url
    package["fileSha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
    site_path.write_bytes(
        site.replace(link, link.replace(previous, url)).encode("utf-8")
    )
    (ROOT / "server.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
