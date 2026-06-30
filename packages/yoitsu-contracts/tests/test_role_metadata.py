"""Tests for RoleMetadataReader — AST-based role metadata extraction."""

import tempfile
from pathlib import Path

import pytest


def test_read_role_metadata():
    """RoleMetadataReader extracts @role decorator info without executing module."""
    from yoitsu_contracts.role_metadata import RoleMetadata, RoleMetadataReader

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        role_file = roles_dir / "worker.py"
        role_file.write_text('''
from palimpsest.runtime import role

@role(
    name="worker",
    description="Does work",
    teams=["default"],
    role_type="worker",
    min_cost=0.10,
    recommended_cost=0.50,
    min_capability="reasoning_low",
)
def worker_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        definitions = reader.list_definitions()
        assert len(definitions) == 1
        meta = definitions[0]
        assert meta.name == "worker"
        assert meta.min_cost == 0.10


def test_non_literal_decorator_raises():
    """Computed decorator expressions raise ValueError at scan time."""
    from yoitsu_contracts.role_metadata import RoleMetadataReader

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        role_file = roles_dir / "bad.py"
        role_file.write_text('''
BASE = 0.10
from palimpsest.runtime import role

@role(name="bad", description="bad", min_cost=BASE * 1.5)
def bad_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        with pytest.raises(ValueError) as exc_info:
            reader.list_definitions()
        assert "literal" in str(exc_info.value).lower() or "min_cost" in str(exc_info.value)


def test_get_definition_by_name():
    """get_definition returns the named role or None."""
    from yoitsu_contracts.role_metadata import RoleMetadataReader

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        (roles_dir / "worker.py").write_text('''
from palimpsest.runtime import role

@role(name="worker", description="Worker role")
def worker_role(**params):
    pass
''')
        (roles_dir / "planner.py").write_text('''
from palimpsest.runtime import role

@role(name="planner", description="Planner role")
def planner_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        worker = reader.get_definition("worker")
        assert worker is not None
        assert worker.name == "worker"
        assert reader.get_definition("nonexistent") is None


def test_role_metadata_has_max_cost():
    """RoleMetadata includes max_cost field for spawn-time validation."""
    from yoitsu_contracts.role_metadata import RoleMetadata

    meta = RoleMetadata(
        name="implementer",
        description="Implements tasks",
        max_cost=2.00,
    )
    assert meta.max_cost == 2.00


def test_role_metadata_reader_extracts_max_cost():
    """RoleMetadataReader extracts max_cost from @role decorator."""
    from yoitsu_contracts.role_metadata import RoleMetadataReader

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        role_file = roles_dir / "worker.py"
        role_file.write_text('''
from palimpsest.runtime import role

@role(
    name="worker",
    description="Does work",
    min_cost=0.10,
    recommended_cost=0.50,
    max_cost=2.00,
)
def worker_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        definitions = reader.list_definitions()
        assert len(definitions) == 1
        meta = definitions[0]
        assert meta.max_cost == 2.00


def test_max_cost_defaults_to_10():
    """max_cost has a reasonable default value."""
    from yoitsu_contracts.role_metadata import RoleMetadata, RoleMetadataReader

    meta = RoleMetadata(name="test", description="test")
    assert meta.max_cost == 10.0  # Default per ADR-0004

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        role_file = roles_dir / "nodefault.py"
        role_file.write_text('''
from palimpsest.runtime import role

@role(name="nodefault", description="No max_cost specified")
def nodefault_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        definitions = reader.list_definitions()
        assert definitions[0].max_cost == 10.0  # Default


def test_invalidate_cache():
    """invalidate_cache forces re-read on next list_definitions."""
    from yoitsu_contracts.role_metadata import RoleMetadataReader

    with tempfile.TemporaryDirectory() as tmpdir:
        # Bundle MVP structure: evo/<bundle>/roles/
        roles_dir = Path(tmpdir) / "factorio" / "roles"
        roles_dir.mkdir(parents=True)
        role_file = roles_dir / "worker.py"
        role_file.write_text('''
from palimpsest.runtime import role

@role(name="worker", description="Original")
def worker_role(**params):
    pass
''')
        reader = RoleMetadataReader(Path(tmpdir), bundle="factorio")
        definitions = reader.list_definitions()
        assert definitions[0].description == "Original"

        # Modify file
        role_file.write_text('''
from palimpsest.runtime import role

@role(name="worker", description="Updated")
def worker_role(**params):
    pass
''')

        # Without invalidation, cache returns old value
        cached_definitions = reader.list_definitions()
        assert cached_definitions[0].description == "Original"

        # With invalidation, fresh read
        reader.invalidate_cache()
        fresh_definitions = reader.list_definitions()
        assert fresh_definitions[0].description == "Updated"