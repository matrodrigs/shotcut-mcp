from __future__ import annotations

import ast
import sys
import unittest
from graphlib import TopologicalSorter
from importlib.util import resolve_name
from pathlib import Path

import shotcut_mcp
from scripts.build_release import package_members
from shotcut_mcp import platform, project

ROOT = Path(__file__).resolve().parents[1]


def module_name(path: Path) -> str:
    module = path.parent if path.name == "__init__.py" else path.with_suffix("")
    return ".".join(module.relative_to(ROOT).parts)


MODULES = {
    module_name(path): path for path in sorted((ROOT / "shotcut_mcp").rglob("*.py"))
}
PACKAGES = {name for name, path in MODULES.items() if path.name == "__init__.py"}


class RuntimeImports(ast.NodeVisitor):
    def __init__(self, source: str, package: str) -> None:
        self.package = package
        self.modules: set[str] = set()
        self.guards = {"False": False, "True": True}
        self.loaders = {"__import__"}
        self.visit(ast.parse(source))

    def visit_If(self, node: ast.If) -> None:
        test = node.test
        negated = isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not)
        value = self.guards.get(ast.unparse(test.operand if negated else test))
        if value is None:
            self.generic_visit(node)
            return
        for statement in node.body if value != negated else node.orelse:
            self.visit(statement)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self.modules.add(alias.name)
            name = alias.asname or alias.name
            if alias.name == "typing":
                self.guards[f"{name}.TYPE_CHECKING"] = False
            elif alias.name == "importlib":
                self.loaders.add(f"{name}.import_module")

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        module = resolve_name("." * node.level + (node.module or ""), self.package)
        for alias in node.names:
            if module == "typing" and alias.name == "TYPE_CHECKING":
                self.guards[alias.asname or alias.name] = False
            elif module == "importlib" and alias.name == "import_module":
                self.loaders.add(alias.asname or alias.name)
            submodule = f"{module}.{alias.name}"
            if (
                module == "shotcut_mcp"
                and submodule not in MODULES
                and hasattr(shotcut_mcp, alias.name)
            ):
                continue
            self.modules.add(submodule if module in PACKAGES else module)

    def visit_Call(self, node: ast.Call) -> None:
        if ast.unparse(node.func) in self.loaders:
            target = node.args[0] if node.args else None
            if not isinstance(target, ast.Constant) or not isinstance(
                target.value, str
            ):
                raise AssertionError(
                    f"Cannot verify dynamic import on line {node.lineno}"
                )
            self.modules.add(target.value)
        self.generic_visit(node)

    def local_modules(self) -> set[str]:
        return {
            name.removeprefix("shotcut_mcp.")
            for name in self.modules
            if name.startswith("shotcut_mcp.")
        }


class ArchitectureTests(unittest.TestCase):
    graph: dict[str, set[str]]
    imports: dict[Path, RuntimeImports]

    @classmethod
    def setUpClass(cls) -> None:
        cls.imports = {
            ROOT / member: RuntimeImports(
                (ROOT / member).read_text(encoding="utf-8"),
                ".".join(member.parent.parts),
            )
            for member in package_members()
            if member.suffix == ".py"
        }
        cls.graph = {
            name.removeprefix("shotcut_mcp."): cls.imports[path].local_modules()
            for name, path in MODULES.items()
        }

    def test_distributed_python_uses_only_the_package_and_standard_library(
        self,
    ) -> None:
        for path, imports in self.imports.items():
            with self.subTest(member=path.relative_to(ROOT)):
                roots = {name.partition(".")[0] for name in imports.modules}
                self.assertLessEqual(roots, sys.stdlib_module_names | {"shotcut_mcp"})

    def test_subpackages_have_empty_initializers(self) -> None:
        for folder in {path.parent for path in MODULES.values()} - {
            ROOT / "shotcut_mcp"
        }:
            with self.subTest(package=folder):
                source = (folder / "__init__.py").read_text(encoding="utf-8")
                self.assertFalse(ast.parse(source).body)

    def test_public_imports_remain_available(self) -> None:
        project_exports = """
            BACKGROUND_ID EDIT_OPERATION_CONTRACTS MAIN_BIN_IDS MAX_OPERATIONS
            SEQUENCE_TAGS EditCandidate EditOperationContract ProjectDocument TrackRef
            create_project diagnose_color_workflow diagnose_missing_media edit_project
            export_marker_chapters inspect_project list_backups plan_project_edit
            render_project_contact_sheet restore_backup validate_project
        """
        platform_exports = """
            MLT_ENVIRONMENT_KEYS Executables analyze_media_quality available_encoders
            compatibility_doctor creation_flags describe_service detect_hardware_encoders
            discover_executables discover_media enforce_project_resource_policy
            ensure_melt_ready expand_path is_managed_preview is_network_resource
            list_services media_duration open_in_shotcut path_policy probe_media_raw
            project_network_resources render_contact_sheet render_media_contact_sheet
            render_preview render_preview_batch render_source_contact_sheet
            require_executable require_ready_melt run_capture shotcut_file_hash
            start_background_process start_render_supervisor status summarize_media
            sys_platform terminate_process validate_project_file version_line
        """
        for module, names in ((project, project_exports), (platform, platform_exports)):
            with self.subTest(module=module.__name__):
                self.assertLessEqual(set(names.split()), set(module.__all__))
                self.assertLessEqual(set(module.__all__), vars(module).keys())
        self.assertIn("CompatibilityReport", vars(platform))

    def test_runtime_imports_match_the_documented_dependency_graph(self) -> None:
        architecture = (ROOT / "docs/architecture.md").read_text(encoding="utf-8")
        section = architecture.partition("## Runtime imports\n")[2]
        block = section.partition("```text\n")[2].partition("\n```")[0]
        self.assertTrue(block, "Missing runtime import graph")
        documented: dict[str, list[str]] = {}
        for row in block.splitlines():
            name, targets = (part.strip() for part in row.split("->"))
            self.assertIn(name, self.graph)
            self.assertNotIn(name, documented)
            documented[name] = [target.strip() for target in targets.split(",")]
        for name, dependencies in self.graph.items():
            with self.subTest(module=name):
                self.assertLessEqual(dependencies, self.graph.keys())
                self.assertCountEqual(
                    dependencies - {"errors"}, documented.get(name, [])
                )

    def test_runtime_imports_are_acyclic(self) -> None:
        tuple(TopologicalSorter(self.graph).static_order())

    def test_scan_exposes_third_party_runtime_imports(self) -> None:
        source = """
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    import type_only
def examine():
    from external_pkg.submodule import helper
    import other_pkg
"""
        self.assertEqual(
            RuntimeImports(source, "shotcut_mcp").modules,
            {"typing", "external_pkg.submodule", "other_pkg"},
        )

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
            RuntimeImports(source, "shotcut_mcp.rendering").local_modules(),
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
            RuntimeImports(source, "shotcut_mcp").local_modules(),
            {
                "contracts.edit_contracts",
                "contracts.result_schemas",
                "editing.markers",
                "editing.playlist",
                "editing.track_layout",
                "project",
            },
        )

    def test_scan_follows_runtime_branches_and_aliased_typing_guards(self) -> None:
        source = """
import typing as t
from typing import TYPE_CHECKING as TC
if TC:
    from .. import project
else:
    from .. import platform
if not t.TYPE_CHECKING:
    from .. import protocol
else:
    from .. import server
if False:
    from .. import tools
"""
        self.assertEqual(
            RuntimeImports(source, "shotcut_mcp.editing").local_modules(),
            {"platform", "protocol"},
        )

    def test_scan_keeps_unknown_submodules_and_literal_dynamic_imports(self) -> None:
        source = """
import importlib as loader
from .. import nonexistent
loader.import_module("shotcut_mcp.project")
"""
        self.assertEqual(
            RuntimeImports(source, "shotcut_mcp.editing").local_modules(),
            {"nonexistent", "project"},
        )
