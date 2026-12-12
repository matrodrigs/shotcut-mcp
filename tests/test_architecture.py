from __future__ import annotations

import ast
import re
import unittest
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def module_name(path: Path) -> str:
    module = path.parent if path.name == "__init__.py" else path.with_suffix("")
    return ".".join(module.relative_to(ROOT).parts)


MODULES = {
    module_name(path): path for path in sorted((ROOT / "shotcut_mcp").rglob("*.py"))
}


def runtime_dependencies(source: str, package: str) -> set[str]:
    dependencies: set[str] = set()

    def visit(node: ast.AST) -> None:
        if isinstance(node, ast.If) and ast.unparse(node.test) in {
            "TYPE_CHECKING",
            "typing.TYPE_CHECKING",
        }:
            for statement in node.orelse:
                visit(statement)
            return
        if isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            for alias in node.names:
                submodule = f"{module}.{alias.name}"
                dependencies.add(submodule if submodule in MODULES else module)
        elif isinstance(node, ast.Import):
            dependencies.update(alias.name for alias in node.names)
        for child in ast.iter_child_nodes(node):
            visit(child)

    visit(ast.parse(source))
    return {
        name.removeprefix("shotcut_mcp.")
        for name in dependencies
        if name.startswith("shotcut_mcp.")
    }


class ArchitectureTests(unittest.TestCase):
    graph: dict[str, set[str]]

    @classmethod
    def setUpClass(cls) -> None:
        cls.graph = {
            name.removeprefix("shotcut_mcp."): runtime_dependencies(
                path.read_text(encoding="utf-8"), module_name(path.parent)
            )
            for name, path in MODULES.items()
        }

    def test_local_documentation_links_and_heading_targets_resolve(self) -> None:
        sources = [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md")]
        for source in sources:
            content = source.read_text(encoding="utf-8")
            for target in re.findall(r"\]\(([^()\s]+)\)", content):
                if ":" in target:
                    continue
                relative, _, anchor = target.partition("#")
                path = (source.parent / relative).resolve() if relative else source
                with self.subTest(source=source.name, target=target):
                    self.assertTrue(path.exists())
                    if anchor and path.suffix == ".md":
                        headings = re.findall(
                            r"^#{1,6} (.+)$",
                            path.read_text(encoding="utf-8"),
                            re.MULTILINE,
                        )
                        ids = {
                            re.sub(r"[^\w -]", "", heading.lower()).replace(" ", "-")
                            for heading in headings
                        }
                        self.assertIn(anchor, ids)

    def test_runtime_imports_match_the_documented_dependency_graph(self) -> None:
        actual = self.graph
        architecture = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
        rows = re.findall(r"^([\w.]+) -> ([\w., ]+)$", architecture, re.MULTILINE)
        self.assertEqual(len(rows), len({name for name, _ in rows}))
        documented = {name: set(targets.split(", ")) for name, targets in rows}
        self.assertLessEqual(documented.keys(), actual.keys())
        for name, dependencies in actual.items():
            with self.subTest(module=name):
                self.assertLessEqual(dependencies, actual.keys())
                self.assertEqual(dependencies - {"errors"}, documented.get(name, set()))

    def test_runtime_imports_are_acyclic(self) -> None:
        tuple(TopologicalSorter(self.graph).static_order())

    def test_nested_suites_are_discoverable_by_unittest(self) -> None:
        folders = {
            parent
            for test in (ROOT / "tests").rglob("test_*.py")
            for parent in test.relative_to(ROOT).parents
            if parent.parts
        }
        for folder in sorted(folders):
            with self.subTest(folder=folder):
                self.assertTrue((ROOT / folder / "__init__.py").is_file())

    def test_dependency_scan_separates_runtime_and_type_only_imports(self) -> None:
        source = """
from typing import TYPE_CHECKING
import typing
from .. import SHOTCUT_VERSION
from . import render_jobs as jobs
from shotcut_mcp import MLT_VERSION
from ..errors import ToolError
from ..infrastructure.storage import OutputTransaction
from shotcut_mcp.media.analysis import probe_media_raw
import shotcut_mcp.protocol
from shotcut_mcp.rendering import render
if TYPE_CHECKING:
    from ..editing.project_snapshot import ProjectSnapshot
else:
    from ..infrastructure import path_policy as paths
if typing.TYPE_CHECKING:
    import shotcut_mcp.editing.project_document
def inspect():
    from ..platform import status
"""
        self.assertEqual(
            runtime_dependencies(source, "shotcut_mcp.rendering"),
            {
                "errors",
                "infrastructure.storage",
                "media.analysis",
                "protocol",
                "rendering.render",
                "rendering.render_jobs",
                "infrastructure.path_policy",
                "platform",
            },
        )

    def test_dependency_scan_keeps_nested_module_paths_distinct(self) -> None:
        source = """
import shotcut_mcp.editing.playlist as items, shotcut_mcp.editing.markers
from .contracts import edit_contracts, result_schemas as schemas
from shotcut_mcp import project
from shotcut_mcp.editing.track_layout import TrackRef as Track
"""
        self.assertEqual(
            runtime_dependencies(source, "shotcut_mcp"),
            {
                "contracts.edit_contracts",
                "contracts.result_schemas",
                "editing.markers",
                "editing.playlist",
                "editing.track_layout",
                "project",
            },
        )
