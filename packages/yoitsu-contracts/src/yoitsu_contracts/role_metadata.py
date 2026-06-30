"""RoleMetadataReader — AST-based role metadata extraction without module execution."""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class RoleMetadata:
    """Metadata extracted from a @role decorator.

    Contains only the fields that can be parsed via ast.literal_eval.
    Execution-time metadata (e.g. computed defaults) is not included.
    
    Per ADR-0016: needs lists capabilities the role requires.
    Per architecture.md: contexts lists context providers the role uses.
    """

    name: str
    description: str
    teams: list[str] = field(default_factory=lambda: ["default"])  # DEPRECATED: ignored; team membership determined by directory location (ADR-0011 D3)
    role_type: str = "worker"
    min_cost: float = 0.0
    recommended_cost: float = 0.0
    max_cost: float = 10.0  # Per-job ceiling for spawn-time validation (ADR-0004 D1a)
    min_capability: str = ""
    # ADR-0016: Capability model
    needs: list[str] = field(default_factory=list)  # Capabilities required by this role
    contexts: list[str] = field(default_factory=list)  # Context providers for LLM prompt


class RoleMetadataReader:
    """Reads @role decorator metadata from evo/<bundle>/roles/*.py using AST scanning.

    Does not execute modules. Produces RoleMetadata instances.
    Importable by both Trenni and Palimpsest without triggering role module execution.

    Constraint: @role decorator arguments must be constant expressions (string/numeric literals).
    Non-literal expressions raise ValueError at scan time.

    Per Bundle MVP: roles are loaded from evo/<bundle>/roles/ only.
    """

    def __init__(self, evo_root: Path | str, bundle: str = "") -> None:
        self._root = Path(evo_root)
        self._bundle = bundle
        self._cache: list[RoleMetadata] | None = None

    def list_definitions(self) -> list[RoleMetadata]:
        """List all role definitions found in evo/<bundle>/roles/*.py.

        Results are cached. Call invalidate_cache() to force re-read.
        """
        if self._cache is not None:
            return list(self._cache)

        # Bundle MVP: roles are bundle-specific
        if not self._bundle:
            return []

        roles_dir = self._root / self._bundle / "roles"
        if not roles_dir.exists():
            return []

        result: list[RoleMetadata] = []
        for py_path in sorted(roles_dir.glob("*.py")):
            if py_path.name.startswith("_"):
                continue
            meta = self._read_role_file(py_path)
            if meta:
                result.append(meta)

        self._cache = result
        return result

    def get_definition(self, name: str) -> RoleMetadata | None:
        """Get a specific role definition by name, or None if not found."""
        for meta in self.list_definitions():
            if meta.name == name:
                return meta
        return None

    def invalidate_cache(self) -> None:
        """Clear the cache, forcing a fresh read on next list_definitions()."""
        self._cache = None

    def _read_role_file(self, py_path: Path) -> RoleMetadata | None:
        """Parse a single role file and extract @role decorator metadata."""
        source = py_path.read_text(encoding="utf-8")
        tree = ast.parse(source)

        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef):
                for decorator in node.decorator_list:
                    if isinstance(decorator, ast.Call):
                        if self._is_role_decorator(decorator):
                            return self._extract_metadata(decorator, py_path)
        return None

    def _is_role_decorator(self, decorator: ast.Call) -> bool:
        """Check if decorator call is @role(...)."""
        if isinstance(decorator.func, ast.Name):
            return decorator.func.id == "role"
        # Also handle @palimpsest.runtime.role(...) style
        if isinstance(decorator.func, ast.Attribute):
            if decorator.func.attr == "role":
                # Could be palimpsest.runtime.role or just runtime.role
                return True
        return False

    def _extract_metadata(self, decorator: ast.Call, py_path: Path) -> RoleMetadata:
        """Extract RoleMetadata from @role(...) decorator keywords."""
        kwargs: dict[str, Any] = {}

        for keyword in decorator.keywords:
            try:
                value = ast.literal_eval(keyword.value)
            except ValueError as e:
                raise ValueError(
                    f"Role decorator argument '{keyword.arg}' in {py_path} "
                    f"must be a literal expression. Got non-literal: {ast.unparse(keyword.value)}. "
                    f"Error: {e}"
                ) from e
            kwargs[keyword.arg] = value

        return RoleMetadata(
            name=str(kwargs.get("name", "")),
            description=str(kwargs.get("description", "")),
            teams=list(kwargs.get("teams", ["default"])),  # NOTE: teams field ignored; membership from directory (ADR-0011 D3)
            role_type=str(kwargs.get("role_type", "worker")),
            min_cost=float(kwargs.get("min_cost", 0.0)),
            recommended_cost=float(kwargs.get("recommended_cost", 0.0)),
            max_cost=float(kwargs.get("max_cost", 10.0)),  # ADR-0004 D1a
            min_capability=str(kwargs.get("min_capability", "")),
            # ADR-0016: Capability model
            needs=list(kwargs.get("needs", [])),
            contexts=list(kwargs.get("contexts", [])),
        )