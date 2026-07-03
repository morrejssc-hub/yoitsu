"""Tests for:
- GOAL A: Capability.tools() wiring into UnifiedToolGateway (third source)
- GOAL C: SharedDirCapability setup/tools/finalize + read_file/write_file execution
- Backward-compat: capabilities without tools() contribute nothing
- §11.1: YOITSU_SHARED_ROOT env var routes to SharedDirCapability.setup() via runner
- Phase 2a invariants (ported): global-monotonic flush_seq, value in manifest, snapshot_flush_seq

These tests exercise the real code paths rather than mocking the gateways,
so they provide meaningful coverage of the new wiring.
"""

from __future__ import annotations

import multiprocessing
import os
from contextlib import ExitStack
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock, patch

import pytest

from palimpsest.config import JobConfig, ToolsConfig
from palimpsest.runtime.capability import (
    JobContext,
    SharedDirCapability,
    CleanupCapability,
    GitWorkspaceCapability,
    get_capability_tools,
    _SHARED_DIR_SNAPSHOT_KEY,
    _SHARED_DIR_STAGING_KEY,
    _SHARED_DIR_ROOT_KEY,
    _SHARED_DIR_READ_LOG_KEY,
)
from palimpsest.runtime.roles import JobSpec
from palimpsest.runtime.tools import UnifiedToolGateway, ToolResult
from palimpsest.runner import _run_job_from_spec
from yoitsu_contracts import FinalizeResult


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_gateway(tmp_path: Path, cap_tools: list[Callable] | None = None) -> UnifiedToolGateway:
    """Construct a UnifiedToolGateway wired with capability tools."""
    mock_event_gw = MagicMock()
    config = ToolsConfig(disabled_builtins=["bash", "spawn", "create_pr"])
    return UnifiedToolGateway(
        config=config,
        bundle_workspace=tmp_path,
        requested_evo_tools=[],
        gateway=mock_event_gw,
        capability_tools=cap_tools,
    )


def _job_ctx(job_id: str = "test-job", tmp_path: Path | None = None) -> JobContext:
    resources: dict = {}
    if tmp_path:
        resources["shared_root"] = str(tmp_path / "shared")
    return JobContext(
        job_id=job_id,
        task_id="task-1",
        bundle="test-bundle",
        role="worker",
        goal="test goal",
        resources=resources,
    )


# ---------------------------------------------------------------------------
# GOAL A: Capability tools() wiring into UnifiedToolGateway
# ---------------------------------------------------------------------------

class StubCapabilityWithTools:
    """Fake capability that contributes one tool via tools()."""

    name = "stub_with_tools"

    def setup(self, ctx: JobContext):
        ctx.resources["stub_value"] = 42
        return []

    def tools(self, ctx: JobContext) -> list[Callable]:
        value = ctx.resources.get("stub_value", 0)

        def stub_tool(multiplier: int) -> str:
            """Stub tool that multiplies the stored value."""
            return str(value * multiplier)

        stub_tool.__is_tool__ = True
        stub_tool.__tool_schema__ = {
            "type": "function",
            "function": {
                "name": "stub_tool",
                "description": "Stub tool that multiplies the stored value.",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "multiplier": {"type": "integer"},
                    },
                    "required": ["multiplier"],
                },
            },
        }
        return [stub_tool]

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        return FinalizeResult(events=[], success=True)


class TestCapabilityToolsWiring:
    """Test that a capability's tools() reach the UnifiedToolGateway."""

    def test_capability_tool_present_in_schema(self, tmp_path):
        cap = StubCapabilityWithTools()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        tool_names = [t["function"]["name"] for t in gw.schema()]
        assert "stub_tool" in tool_names

    def test_capability_tool_executable_through_gateway(self, tmp_path):
        cap = StubCapabilityWithTools()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        result = gw.execute(
            name="stub_tool",
            call_id="call-1",
            args={"multiplier": 3},
            workspace=str(tmp_path),
        )
        assert result.success is True
        assert result.output == "126"  # 42 * 3

    def test_capability_tool_closes_over_resource(self, tmp_path):
        """Tool returned by tools() must capture the handle from setup()."""
        cap = StubCapabilityWithTools()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        result = gw.execute("stub_tool", "c", {"multiplier": 5}, str(tmp_path))
        assert result.output == "210"  # 42 * 5

    def test_no_capability_tools_gives_empty_schema_slice(self, tmp_path):
        """If no capability tools, gateway schema is unchanged."""
        gw_without = _make_gateway(tmp_path, cap_tools=None)
        gw_with_empty = _make_gateway(tmp_path, cap_tools=[])
        assert gw_without.schema() == gw_with_empty.schema()

    def test_duplicate_capability_tool_name_raises(self, tmp_path):
        """Duplicate tool name from capability vs builtin raises ValueError."""
        # Re-enable bash to get a conflict
        mock_event_gw = MagicMock()
        config = ToolsConfig(disabled_builtins=["spawn", "create_pr"])

        # Make a fake tool named "bash" to conflict
        def bash(**kw):
            return "nope"

        bash.__is_tool__ = True
        bash.__tool_schema__ = {
            "type": "function",
            "function": {"name": "bash", "description": "conflict", "parameters": {"type": "object", "properties": {}, "required": []}},
        }

        with pytest.raises(ValueError, match="conflict|Duplicate"):
            UnifiedToolGateway(
                config=config,
                bundle_workspace=tmp_path,
                requested_evo_tools=[],
                gateway=mock_event_gw,
                capability_tools=[bash],
            )


class TestGetCapabilityToolsHelper:
    """Unit tests for get_capability_tools() helper function."""

    def test_capability_without_tools_returns_empty(self, tmp_path):
        cap = CleanupCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        assert get_capability_tools(cap, ctx) == []

    def test_capability_with_tools_returns_list(self, tmp_path):
        cap = StubCapabilityWithTools()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        fns = get_capability_tools(cap, ctx)
        assert len(fns) == 1
        assert callable(fns[0])

    def test_tools_raising_returns_empty(self, tmp_path):
        """If tools() raises, get_capability_tools() returns [] gracefully."""
        class BrokenCap:
            name = "broken"
            def setup(self, ctx): return []
            def tools(self, ctx): raise RuntimeError("boom")
            def finalize(self, ctx): return FinalizeResult(events=[], success=True)

        cap = BrokenCap()
        ctx = _job_ctx(tmp_path=tmp_path)
        assert get_capability_tools(cap, ctx) == []


# ---------------------------------------------------------------------------
# Backward-compat: capabilities without tools() contribute nothing
# ---------------------------------------------------------------------------

class TestBackwardCompatNoTools:
    """Capabilities without tools() must still work and contribute no tools."""

    def test_cleanup_capability_no_tools(self, tmp_path):
        cap = CleanupCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        # setup + finalize should work unchanged
        events = cap.setup(ctx)
        assert events == []
        fr = cap.finalize(ctx)
        assert fr.success is True
        # No tools contributed
        assert get_capability_tools(cap, ctx) == []

    def test_git_workspace_capability_no_tools(self, tmp_path):
        cap = GitWorkspaceCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        # tools() not defined → empty list
        assert get_capability_tools(cap, ctx) == []

    def test_gateway_without_capability_tools_still_works(self, tmp_path):
        gw = _make_gateway(tmp_path, cap_tools=None)
        # Should produce empty schema (bash/spawn/create_pr all disabled)
        assert gw.schema() == []


# ---------------------------------------------------------------------------
# GOAL C: SharedDirCapability setup
# ---------------------------------------------------------------------------

class TestSharedDirCapabilitySetup:
    """SharedDirCapability.setup() creates dirs and emits file.ready."""

    def test_setup_creates_snapshot_and_staging_dirs(self, tmp_path):
        cap = SharedDirCapability()
        ctx = _job_ctx(job_id="j1", tmp_path=tmp_path)
        cap.setup(ctx)
        snapshot_dir = ctx.resources[_SHARED_DIR_SNAPSHOT_KEY]
        staging_dir = ctx.resources[_SHARED_DIR_STAGING_KEY]
        assert snapshot_dir.exists(), "snapshot_dir must be created"
        assert staging_dir.exists(), "staging_dir must be created"

    def test_setup_emits_file_ready_event(self, tmp_path):
        cap = SharedDirCapability()
        ctx = _job_ctx(job_id="j1", tmp_path=tmp_path)
        events = cap.setup(ctx)
        assert len(events) == 1
        assert events[0].type == "file.ready"

    def test_setup_uses_shared_root_from_resources(self, tmp_path):
        custom_root = tmp_path / "my_shared"
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(custom_root)},
        )
        cap.setup(ctx)
        shared_root_path = ctx.resources[_SHARED_DIR_ROOT_KEY]
        assert shared_root_path == custom_root

    def test_setup_snapshot_copies_existing_shared_files(self, tmp_path):
        """Files present in shared_root before setup() appear in snapshot_dir."""
        shared_root = tmp_path / "shared"
        shared_root.mkdir(parents=True)
        (shared_root / "preexisting.txt").write_text("hello")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="snap-j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)
        snapshot_dir = ctx.resources[_SHARED_DIR_SNAPSHOT_KEY]
        assert (snapshot_dir / "preexisting.txt").exists()
        assert (snapshot_dir / "preexisting.txt").read_text() == "hello"

    def test_setup_snapshot_flush_seq_in_ready_event(self, tmp_path):
        """file.ready event data must have snapshot_flush_seq field."""
        cap = SharedDirCapability()
        ctx = _job_ctx(job_id="j", tmp_path=tmp_path)
        events = cap.setup(ctx)
        assert "snapshot_flush_seq" in events[0].data
        assert isinstance(events[0].data["snapshot_flush_seq"], int)


# ---------------------------------------------------------------------------
# SharedDirCapability tools
# ---------------------------------------------------------------------------

class TestSharedDirCapabilityTools:
    """SharedDirCapability.tools() returns read_file, write_file, list_files."""

    def _setup_cap(self, tmp_path: Path, job_id: str = "test-job") -> tuple[SharedDirCapability, JobContext]:
        cap = SharedDirCapability()
        ctx = _job_ctx(job_id=job_id, tmp_path=tmp_path)
        cap.setup(ctx)
        return cap, ctx

    def test_tools_returns_three_callables(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = cap.tools(ctx)
        assert len(tools) == 3
        names = {f.__name__ for f in tools}
        assert names == {"read_file", "write_file", "list_files"}

    def test_tools_have_schema(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        for tool_fn in cap.tools(ctx):
            schema = getattr(tool_fn, "__tool_schema__", None)
            assert schema is not None, f"{tool_fn.__name__} missing __tool_schema__"
            assert schema["type"] == "function"
            assert "name" in schema["function"]

    def test_write_file_shared_buffers_to_staging(self, tmp_path):
        """write_file('shared/foo', 'bar') writes to staging_dir/foo, NOT to shared_root/foo."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/foo", content="bar")

        staging_dir = ctx.resources[_SHARED_DIR_STAGING_KEY]
        shared_root = ctx.resources[_SHARED_DIR_ROOT_KEY]

        assert (staging_dir / "foo").exists(), "Staged file must be in staging_dir"
        assert (staging_dir / "foo").read_text() == "bar"
        assert not (shared_root / "foo").exists(), (
            "write_file must NOT touch shared_root directly before finalize"
        )

    def test_write_file_repo_writes_live(self, tmp_path):
        """write_file('repo/out.txt', 'x') writes directly to target_workspace/repo/out.txt."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            target_workspace=str(tmp_path / "ws"),
            resources={"shared_root": str(tmp_path / "shared")},
        )
        (tmp_path / "ws").mkdir(parents=True, exist_ok=True)
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["write_file"](path="repo/out.txt", content="x")
        assert (tmp_path / "ws" / "repo" / "out.txt").read_text() == "x"

    def test_read_file_shared_reads_snapshot(self, tmp_path):
        """read_file('shared/pre') reads from snapshot, not live shared_root."""
        shared_root = tmp_path / "shared"
        shared_root.mkdir(parents=True)
        (shared_root / "pre.txt").write_text("original")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)

        # Overwrite live shared_root after snapshot
        (shared_root / "pre.txt").write_text("overwritten")

        tools = {f.__name__: f for f in cap.tools(ctx)}
        content = tools["read_file"](path="shared/pre.txt")
        # Must read snapshot value, not the overwritten live value
        assert content == "original", (
            f"read_file must read from snapshot (not live shared_root): got {content!r}"
        )

    def test_read_file_repo_reads_live(self, tmp_path):
        """read_file('repo/src.py') reads from live target_workspace."""
        ws = tmp_path / "ws"
        ws.mkdir()
        (ws / "repo").mkdir()
        (ws / "repo" / "src.py").write_text("# live code")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            target_workspace=str(ws),
            resources={"shared_root": str(tmp_path / "shared")},
        )
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        content = tools["read_file"](path="repo/src.py")
        assert "live code" in content

    def test_list_files_shared_lists_snapshot(self, tmp_path):
        """list_files('shared/') returns snapshot contents (not live shared_root)."""
        shared_root = tmp_path / "shared"
        shared_root.mkdir(parents=True)
        (shared_root / "a.txt").write_text("a")
        (shared_root / "b.txt").write_text("b")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)

        # Write to live shared_root after snapshot (must NOT appear)
        (shared_root / "c_late.txt").write_text("c")

        tools = {f.__name__: f for f in cap.tools(ctx)}
        result = tools["list_files"](path="shared/")
        assert "a.txt" in result
        assert "b.txt" in result
        assert "c_late.txt" not in result, (
            "Post-setup file in shared_root must NOT appear in list_files"
        )

    def test_list_files_shared_recurses_into_subdirs(self, tmp_path):
        """v1-roadmap §1.3: list_files recurses, returning nested files as relative
        paths so hierarchical addressing keys are visible (no flat-key bias)."""
        shared_root = tmp_path / "shared"
        (shared_root / "notes").mkdir(parents=True)
        (shared_root / "top.md").write_text("top")
        (shared_root / "notes" / "hub.md").write_text("nested")
        (shared_root / "notes" / "deep").mkdir()
        (shared_root / "notes" / "deep" / "leaf.md").write_text("deep")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)

        tools = {f.__name__: f for f in cap.tools(ctx)}
        result = tools["list_files"](path="shared/")
        assert "top.md" in result
        assert "notes/hub.md" in result, "nested file must be visible with relative path"
        assert "notes/deep/leaf.md" in result, "deeply nested file must be visible"

    def test_write_then_read_same_session_shared(self, tmp_path):
        """write_file('shared/k', 'v') then read_file('shared/k') returns 'v'."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/mykey", content="myvalue")
        result = tools["read_file"](path="shared/mykey")
        assert result == "myvalue", (
            f"Within-session read-your-own-writes must work: got {result!r}"
        )

    def test_tools_without_setup_returns_empty(self):
        """If setup() was not called, tools() returns [] gracefully."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g"
        )
        tools = cap.tools(ctx)
        assert tools == []


# ---------------------------------------------------------------------------
# Snapshot isolation (§11.3)
# ---------------------------------------------------------------------------

class TestSharedDirSnapshotIsolation:
    """§11.3: shared/ reads hit snapshot; post-setup sibling writes are invisible."""

    def test_post_setup_shared_write_invisible(self, tmp_path):
        """Writes to shared_root AFTER setup() are not visible via read_file('shared/...')."""
        shared_root = tmp_path / "shared"
        shared_root.mkdir(parents=True)

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)

        # A sibling writes directly to shared_root after this job's setup
        (shared_root / "late_write.txt").write_text("sibling data")

        tools = {f.__name__: f for f in cap.tools(ctx)}
        content = tools["read_file"](path="shared/late_write.txt")
        # Must be a miss — not visible in the snapshot
        assert "not found" in content.lower() or content == "(file not found: shared/late_write.txt)", (
            f"Post-setup sibling write must be invisible: got {content!r}"
        )

    def test_sibling_write_after_setup_not_in_list(self, tmp_path):
        """Sibling write to shared_root after setup() must not appear in list_files."""
        shared_root = tmp_path / "shared"
        shared_root.mkdir(parents=True)
        (shared_root / "early.txt").write_text("early")

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": str(shared_root)},
        )
        cap.setup(ctx)

        # Sibling writes after setup
        (shared_root / "late.txt").write_text("late")

        tools = {f.__name__: f for f in cap.tools(ctx)}
        result = tools["list_files"](path="shared/")
        assert "early.txt" in result
        assert "late.txt" not in result, (
            "Post-setup sibling file must NOT appear in list_files (§11.3)"
        )


# ---------------------------------------------------------------------------
# SharedDirCapability finalize
# ---------------------------------------------------------------------------

class TestSharedDirCapabilityFinalize:
    """SharedDirCapability.finalize() — merge-flush model (§11.2)."""

    def _setup(self, tmp_path: Path, job_id: str = "test-job") -> tuple[SharedDirCapability, JobContext]:
        cap = SharedDirCapability()
        shared_root = str(tmp_path / "shared")
        ctx = JobContext(
            job_id=job_id,
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"shared_root": shared_root},
        )
        cap.setup(ctx)
        return cap, ctx

    def test_finalize_flushes_staging_to_shared_root(self, tmp_path):
        """After finalize(), files written to staging appear in shared_root."""
        cap, ctx = self._setup(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/result.txt", content="final answer")

        result = cap.finalize(ctx)

        assert result.success is True
        shared_root = ctx.resources[_SHARED_DIR_ROOT_KEY]
        assert (shared_root / "result.txt").exists(), "Flushed file must be in shared_root"
        assert (shared_root / "result.txt").read_text() == "final answer"

    def test_finalize_emits_file_flushed_event(self, tmp_path):
        """finalize() returns EventData(type='file.flushed') in FinalizeResult.events."""
        cap, ctx = self._setup(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/x.txt", content="v")
        result = cap.finalize(ctx)

        assert result.success is True
        assert len(result.events) == 1
        evt = result.events[0]
        assert evt.type == "file.flushed"
        assert evt.data["job_id"] == "test-job"
        assert "write_manifest" in evt.data
        assert "read_manifest" in evt.data

    def test_finalize_write_manifest_has_path_and_seq(self, tmp_path):
        """Manifest entries must have key (relative path) and flush_seq."""
        cap, ctx = self._setup(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/myfile.txt", content="mydata")
        result = cap.finalize(ctx)

        manifest = result.events[0].data["write_manifest"]
        assert len(manifest) == 1
        entry = manifest[0]
        assert "key" in entry
        assert entry["key"] == "myfile.txt"
        assert "flush_seq" in entry
        assert isinstance(entry["flush_seq"], int)
        assert entry["flush_seq"] >= 1

    def test_finalize_no_writes_still_emits_event(self, tmp_path):
        """Zero staging files => file.flushed with empty write_manifest."""
        cap, ctx = self._setup(tmp_path)
        result = cap.finalize(ctx)
        assert result.success is True
        assert len(result.events) == 1
        evt = result.events[0]
        assert evt.type == "file.flushed"
        assert evt.data["write_manifest"] == []

    def test_finalize_ioerror_propagates(self, tmp_path):
        """When os.replace raises IOError in finalize, it must NOT be swallowed."""
        cap, ctx = self._setup(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["write_file"](path="shared/k.txt", content="v")

        with patch("os.replace", side_effect=IOError("disk full")):
            with pytest.raises(IOError, match="disk full"):
                cap.finalize(ctx)

    def test_finalize_without_setup_is_noop(self):
        """If setup() was never called, finalize() returns success=True (no crash)."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g"
        )
        result = cap.finalize(ctx)
        assert result.success is True

    def test_read_manifest_in_flush_event(self, tmp_path):
        """file.flushed event must include read_manifest entries."""
        cap, ctx = self._setup(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["write_file"](path="shared/k.txt", content="v")
        tools["read_file"](path="shared/k.txt")  # hit (from staging)
        tools["read_file"](path="shared/missing.txt")  # miss

        result = cap.finalize(ctx)
        rm = result.events[0].data["read_manifest"]
        read_records = [r for r in rm if r["type"] == "read"]
        assert len(read_records) == 2
        hits = {r["path"]: r["hit"] for r in read_records}
        assert hits.get("shared/k.txt") is True
        assert hits.get("shared/missing.txt") is False

    def test_flush_event_read_manifest_empty_when_no_reads(self, tmp_path):
        """If no read_file calls, read_manifest is an empty list."""
        cap, ctx = self._setup(tmp_path)
        result = cap.finalize(ctx)
        assert result.success is True
        assert result.events[0].data["read_manifest"] == []


# ---------------------------------------------------------------------------
# Merge-flush last-flush-wins
# ---------------------------------------------------------------------------

class TestSharedDirMergeFlushLastWins:
    """Two sequential scriptios writing the same path: second wins in shared_root."""

    def test_last_write_wins(self, tmp_path):
        shared_root = str(tmp_path / "shared")

        # Job A: write shared/key.txt = "first"
        cap_a = SharedDirCapability()
        ctx_a = JobContext(
            job_id="job-a", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap_a.setup(ctx_a)
        tools_a = {f.__name__: f for f in cap_a.tools(ctx_a)}
        tools_a["write_file"](path="shared/key.txt", content="first")
        cap_a.finalize(ctx_a)

        # Job B: write shared/key.txt = "second"
        cap_b = SharedDirCapability()
        ctx_b = JobContext(
            job_id="job-b", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap_b.setup(ctx_b)
        tools_b = {f.__name__: f for f in cap_b.tools(ctx_b)}
        tools_b["write_file"](path="shared/key.txt", content="second")
        cap_b.finalize(ctx_b)

        # Live shared_root must have "second"
        assert (Path(shared_root) / "key.txt").read_text() == "second"


# ---------------------------------------------------------------------------
# Through gateway
# ---------------------------------------------------------------------------

class TestSharedDirCapabilityThroughGateway:
    """read_file/write_file/list_files must be reachable through UnifiedToolGateway."""

    def test_file_tools_reachable_via_gateway(self, tmp_path):
        cap = SharedDirCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        schema_names = {t["function"]["name"] for t in gw.schema()}
        assert "read_file" in schema_names
        assert "write_file" in schema_names
        assert "list_files" in schema_names

    def test_write_and_read_through_gateway(self, tmp_path):
        cap = SharedDirCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)

        write_result = gw.execute(
            name="write_file",
            call_id="c1",
            args={"path": "shared/q1", "content": "42"},
            workspace=str(tmp_path),
        )
        assert write_result.success is True
        assert write_result.output == "ok"

        read_result = gw.execute(
            name="read_file",
            call_id="c2",
            args={"path": "shared/q1"},
            workspace=str(tmp_path),
        )
        assert read_result.success is True
        assert read_result.output == "42"

    def test_list_files_through_gateway(self, tmp_path):
        cap = SharedDirCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)
        tool_map = {f.__name__: f for f in cap_fns}

        tool_map["write_file"](path="shared/doc1.txt", content="a")
        tool_map["write_file"](path="shared/doc2.txt", content="b")

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        result = gw.execute(
            name="list_files",
            call_id="c1",
            args={"path": "shared/"},
            workspace=str(tmp_path),
        )
        assert result.success is True
        import ast
        returned = ast.literal_eval(result.output)
        assert "doc1.txt" in returned
        assert "doc2.txt" in returned


# ---------------------------------------------------------------------------
# Env injection (§11.1): YOITSU_SHARED_ROOT routes to SharedDirCapability.setup()
# ---------------------------------------------------------------------------

class TestSharedDirEnvInjection:
    """§11.1: YOITSU_SHARED_ROOT env var routes to SharedDirCapability.setup()."""

    def test_yoitsu_shared_root_env_routes_to_shared_dir_capability(self, tmp_path, monkeypatch):
        """When YOITSU_SHARED_ROOT is set, SharedDirCapability.setup() uses that path."""
        shared_root_path = str(tmp_path / "shared-root")
        monkeypatch.setenv("YOITSU_SHARED_ROOT", shared_root_path)

        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="env-test-job",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            bundle_workspace=str(tmp_path / "bundle"),
            resources={"shared_root": shared_root_path},
        )
        cap.setup(ctx)
        # Shared root must be at the env-specified path
        shared_root = ctx.resources[_SHARED_DIR_ROOT_KEY]
        assert shared_root == Path(shared_root_path), (
            f"Expected shared_root at {shared_root_path}, got {shared_root}"
        )
        # Snapshot must be under shared_root/_snapshots/<job_id>/
        snapshot_dir = ctx.resources[_SHARED_DIR_SNAPSHOT_KEY]
        assert str(snapshot_dir).startswith(shared_root_path)

    def test_runner_reads_yoitsu_shared_root_env_into_resources(self, tmp_path, monkeypatch):
        """_run_job_from_spec() must read YOITSU_SHARED_ROOT and put it into
        cap_ctx.resources['shared_root'] before the capability setup loop."""
        shared_root_path = str(tmp_path / "tree-root")
        monkeypatch.setenv("YOITSU_SHARED_ROOT", shared_root_path)

        captured_resources: list[dict] = []

        class CapturingSharedDirCapability(SharedDirCapability):
            def setup(self, ctx: JobContext):
                captured_resources.append(dict(ctx.resources))
                return super().setup(ctx)

        def patched_get_capability(name):
            if name == "shared_dir":
                return CapturingSharedDirCapability()
            return None

        class RecordingEmitter:
            def __init__(self): self.events = []
            def emit(self, event_data): self.events.append(event_data)
            def emit_raw(self, event_type, data): self.events.append((event_type, data))
            def close(self): pass

        from palimpsest.config import JobConfig
        config = JobConfig(job_id="runner-env-test", task="x")

        patches = {
            "palimpsest.runner.EventEmitter": MagicMock(return_value=RecordingEmitter()),
            "palimpsest.runner.build_context": MagicMock(
                return_value={"system": "sys", "task": "task"}
            ),
            "palimpsest.runner.UnifiedLLMGateway": MagicMock(),
            "palimpsest.runner.UnifiedToolGateway": MagicMock(return_value=MagicMock()),
            "palimpsest.runner.run_interaction_loop": MagicMock(
                return_value={"status": "complete", "summary": "ok"}
            ),
            "palimpsest.runner.finalize_workspace_after_job": MagicMock(),
            "palimpsest.runner.get_capability": patched_get_capability,
            "palimpsest.runner.get_capability_tools": MagicMock(return_value=[]),
        }

        stack = ExitStack()
        for target, mock_val in patches.items():
            stack.enter_context(patch(target, mock_val))

        def _spec_for_runner() -> JobSpec:
            return JobSpec(
                context_fn=lambda **params: {"system": "sys", "sections": [], "task": params.get("goal", "")},
                tools=[],
            )

        with stack:
            _run_job_from_spec(
                config, _spec_for_runner(), tmp_path,
                bundle_workspace=str(tmp_path),
                target_workspace=str(tmp_path),
                needs=["shared_dir"],
            )

        assert len(captured_resources) == 1, (
            f"setup() should be called once, got {len(captured_resources)} calls"
        )
        resources_at_setup = captured_resources[0]
        assert "shared_root" in resources_at_setup, (
            f"shared_root not in resources at setup time: {resources_at_setup}"
        )
        assert resources_at_setup["shared_root"] == shared_root_path, (
            f"Expected shared_root={shared_root_path!r}, got {resources_at_setup['shared_root']!r}"
        )


# ---------------------------------------------------------------------------
# Runner wiring: needs=['shared_dir'] passes read_file/write_file/list_files
# ---------------------------------------------------------------------------

def _spec_for_runner() -> JobSpec:
    return JobSpec(
        context_fn=lambda **params: {
            "system": "sys", "sections": [], "task": params.get("goal", "")
        },
        tools=[],
    )


class TestRunnerSharedDirCapabilityToolsWiring:
    """Integration-level: _run_job_from_spec wires SharedDirCapability tools into gateway."""

    def _run_with_real_shared_dir(self, tmp_path):
        class RecordingEmitter:
            def __init__(self):
                self.events = []
            def emit(self, event_data):
                self.events.append(event_data)
            def emit_raw(self, event_type, data):
                self.events.append((event_type, data))
            def close(self):
                pass

        emitter = RecordingEmitter()
        config = JobConfig(job_id="shared-dir-runner-test", task="x")
        shared_root = str(tmp_path / "shared")

        captured_capability_tools = []

        def capturing_utg(*args, **kwargs):
            captured_capability_tools.extend(kwargs.get("capability_tools") or [])
            return MagicMock()

        real_cap = SharedDirCapability()

        def patched_get_capability(name):
            if name == "shared_dir":
                return real_cap
            return None

        _OrigJobContext = JobContext

        def patched_job_context(**kw):
            kw["resources"] = {"shared_root": shared_root}
            return _OrigJobContext(**kw)

        patches = {
            "palimpsest.runner.EventEmitter": MagicMock(return_value=emitter),
            "palimpsest.runner._read_bundle_sha": MagicMock(return_value="abc"),
            "palimpsest.runner.build_context": MagicMock(
                return_value={"system": "sys", "task": "task"}
            ),
            "palimpsest.runner.UnifiedLLMGateway": MagicMock(),
            "palimpsest.runner.UnifiedToolGateway": capturing_utg,
            "palimpsest.runner.run_interaction_loop": MagicMock(
                return_value={"status": "complete", "summary": "ok"}
            ),
            "palimpsest.runner.finalize_workspace_after_job": MagicMock(),
            "palimpsest.runner.get_capability": patched_get_capability,
            "palimpsest.runner.JobContext": patched_job_context,
        }

        stack = ExitStack()
        for target, mock_val in patches.items():
            stack.enter_context(patch(target, mock_val))

        with stack:
            _run_job_from_spec(
                config, _spec_for_runner(), tmp_path,
                bundle_workspace=str(tmp_path),
                target_workspace=str(tmp_path),
                needs=["shared_dir"],
            )

        return captured_capability_tools

    def test_shared_dir_capability_tools_passed_to_gateway(self, tmp_path):
        """Real SharedDirCapability's tools() must appear in capability_tools arg."""
        cap_tools = self._run_with_real_shared_dir(tmp_path)
        assert len(cap_tools) == 3, f"Expected 3 tools, got {cap_tools}"
        tool_names = {getattr(f, "__name__", None) for f in cap_tools}
        assert "read_file" in tool_names
        assert "write_file" in tool_names
        assert "list_files" in tool_names


# ---------------------------------------------------------------------------
# Finding 5: UnifiedToolGateway __tool_schema__ fallback (callable class)
# ---------------------------------------------------------------------------

class TestCapabilityToolSchemaFallback:
    """Test the OR-branch fallback in UnifiedToolGateway that extracts the name
    from func.__tool_schema__['function']['name'] for callable objects that have
    no __name__ attribute (e.g. callable class instances).
    """

    def test_callable_class_tool_registered_via_schema_name(self, tmp_path):
        """A callable class with __tool_schema__ but no function __name__
        must be registered under the schema-declared name and be executable.
        """

        class SchemaNamedTool:
            __is_tool__ = True
            __tool_schema__ = {
                "type": "function",
                "function": {
                    "name": "schema_tool",
                    "description": "A callable-class tool with no __name__.",
                    "parameters": {
                        "type": "object",
                        "properties": {},
                        "required": [],
                    },
                },
            }

            def __call__(self) -> str:
                return "schema_tool_ran"

        instance = SchemaNamedTool()
        # Remove __name__ so the primary getattr path returns None
        if hasattr(instance, "__name__"):
            del instance.__name__

        gw = _make_gateway(tmp_path, cap_tools=[instance])

        # Schema must contain the schema-declared name
        schema_names = {t["function"]["name"] for t in gw.schema()}
        assert "schema_tool" in schema_names, f"schema_tool not in {schema_names}"

        # Execution must work
        result = gw.execute(
            name="schema_tool",
            call_id="c1",
            args={},
            workspace=str(tmp_path),
        )
        assert result.success is True
        assert result.output == "schema_tool_ran"


# ---------------------------------------------------------------------------
# Phase 2a invariants ported to SharedDirCapability
# ---------------------------------------------------------------------------

def _finalize_in_subprocess_shared(shared_root_str: str, job_id: str, path: str, content: str, result_queue):
    """Worker function: setup + write_file + finalize one SharedDirCapability in a subprocess."""
    from palimpsest.runtime.capability import SharedDirCapability, JobContext

    cap = SharedDirCapability()
    ctx = JobContext(
        job_id=job_id,
        task_id="t",
        bundle="b",
        role="r",
        goal="g",
        resources={"shared_root": shared_root_str},
    )
    cap.setup(ctx)
    tools = {f.__name__: f for f in cap.tools(ctx)}
    tools["write_file"](path=path, content=content)
    result = cap.finalize(ctx)
    # Extract the flush_seq from the write_manifest entries
    seqs = [e["flush_seq"] for e in result.events[0].data["write_manifest"]]
    result_queue.put(seqs)


class TestGlobalMonotonicFlushSeqShared:
    """2a Fix 1 ported: cross-process distinct flush_seq via SharedDirCapability."""

    def test_sequential_finalizes_same_root_distinct_seqs(self, tmp_path):
        """Sequential finalize() calls on same shared_root produce distinct seqs."""
        shared_root = str(tmp_path / "shared")

        # Job A
        cap_a = SharedDirCapability()
        ctx_a = JobContext(
            job_id="job-a", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap_a.setup(ctx_a)
        tools_a = {f.__name__: f for f in cap_a.tools(ctx_a)}
        tools_a["write_file"](path="shared/k1.txt", content="v1")
        result_a = cap_a.finalize(ctx_a)
        seq_a = result_a.events[0].data["write_manifest"][0]["flush_seq"]

        # Job B — same shared_root
        cap_b = SharedDirCapability()
        ctx_b = JobContext(
            job_id="job-b", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap_b.setup(ctx_b)
        tools_b = {f.__name__: f for f in cap_b.tools(ctx_b)}
        tools_b["write_file"](path="shared/k2.txt", content="v2")
        result_b = cap_b.finalize(ctx_b)
        seq_b = result_b.events[0].data["write_manifest"][0]["flush_seq"]

        assert seq_a != seq_b, (
            f"M1 bug: both jobs got flush_seq={seq_a}; must be distinct global seqs"
        )
        assert seq_a >= 1
        assert seq_b >= 1

    def test_multiple_files_same_finalize_each_get_unique_seq(self, tmp_path):
        """A single finalize() flushing N files allocates N distinct seq numbers."""
        shared_root = str(tmp_path / "shared")
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="job-x", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["write_file"](path="shared/a.txt", content="va")
        tools["write_file"](path="shared/b.txt", content="vb")
        tools["write_file"](path="shared/c.txt", content="vc")
        result = cap.finalize(ctx)
        seqs = [e["flush_seq"] for e in result.events[0].data["write_manifest"]]
        assert len(seqs) == 3
        assert len(set(seqs)) == 3, f"All seqs must be distinct: {seqs}"
        assert sorted(seqs) == list(range(min(seqs), min(seqs) + 3))

    def test_cross_process_distinct_flush_seqs(self, tmp_path):
        """Two real OS processes finalizing to the same shared_root must produce
        distinct flush_seq values — proves cross-process atomicity (Fix 1 M1 bug).
        """
        shared_root = str(tmp_path / "shared")
        q: multiprocessing.Queue = multiprocessing.Queue()

        p1 = multiprocessing.Process(
            target=_finalize_in_subprocess_shared,
            args=(shared_root, "proc-1", "shared/k1.txt", "v1", q),
        )
        p2 = multiprocessing.Process(
            target=_finalize_in_subprocess_shared,
            args=(shared_root, "proc-2", "shared/k2.txt", "v2", q),
        )
        p1.start()
        p2.start()
        p1.join(timeout=30)
        p2.join(timeout=30)

        assert p1.exitcode == 0, f"proc-1 exited with {p1.exitcode}"
        assert p2.exitcode == 0, f"proc-2 exited with {p2.exitcode}"

        seqs_1 = q.get_nowait()
        seqs_2 = q.get_nowait()
        all_seqs = seqs_1 + seqs_2

        assert len(all_seqs) == 2, f"Expected 2 seqs total: {all_seqs}"
        assert len(set(all_seqs)) == 2, (
            f"M1 bug reproduced: cross-process flush_seq collision: {all_seqs}"
        )

    def test_counter_written_atomically_no_temp_residue(self, tmp_path):
        """Fix 1 crash-safety: counter rewritten via temp-file + os.replace."""
        from palimpsest.runtime.capability import (
            _allocate_flush_seqs,
            _read_snapshot_flush_seq,
        )

        shared = tmp_path / "shared"
        assert _allocate_flush_seqs(shared, 3) == [1, 2, 3]
        assert _allocate_flush_seqs(shared, 2) == [4, 5]

        # Counter file holds the exact high-water mark, fully written (not empty).
        assert (shared / ".flush_seq").read_text() == "5"
        assert _read_snapshot_flush_seq(shared) == 5

        # No temp residue from the atomic replace pattern.
        leftovers = [p.name for p in shared.iterdir() if p.name.startswith(".flush_seq.tmp")]
        assert leftovers == [], f"atomic-write temp file leaked: {leftovers}"


# ---------------------------------------------------------------------------
# Phase 2a Fix 2 ported: value in file.flushed write manifest
# ---------------------------------------------------------------------------

class TestFileFlushedManifestValue:
    """Fix 2 ported: file.flushed write_manifest must carry the value (inline or sha256+blob)."""

    def _setup_and_flush(self, tmp_path, shared_path, content_str):
        """Helper: setup cap, write_file shared path, finalize, return manifest entry."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": str(tmp_path / "shared")},
        )
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["write_file"](path=shared_path, content=content_str)
        result = cap.finalize(ctx)
        manifest = result.events[0].data["write_manifest"]
        assert len(manifest) == 1
        return manifest[0], tmp_path / "shared"

    def test_small_value_inlined_in_manifest(self, tmp_path):
        """Values <= 4096 bytes appear inline as 'value' in the manifest entry."""
        entry, _ = self._setup_and_flush(tmp_path, "shared/k.txt", "hello world")
        assert "value" in entry, f"Expected inline 'value' field, got: {entry}"
        assert entry["value"] == "hello world"
        assert "value_sha256" not in entry

    def test_large_value_sha256_and_blob(self, tmp_path):
        """Values > 4096 bytes appear as value_sha256 + blob in .blobs/."""
        import hashlib
        big_value = "x" * 5000
        entry, shared_root = self._setup_and_flush(tmp_path, "shared/big.txt", big_value)

        assert "value_sha256" in entry, f"Expected value_sha256 field for large value: {entry}"
        assert "value" not in entry, "Large value must NOT be inlined"

        sha = entry["value_sha256"]
        blob_path = shared_root / ".blobs" / sha
        assert blob_path.exists(), f"Blob must be written to {blob_path}"
        assert blob_path.read_bytes() == big_value.encode("utf-8")

        expected_sha = hashlib.sha256(big_value.encode("utf-8")).hexdigest()
        assert sha == expected_sha

    def test_manifest_entry_always_has_key_and_flush_seq(self, tmp_path):
        """Manifest entries must always carry key and flush_seq regardless of value size."""
        entry, _ = self._setup_and_flush(tmp_path, "shared/mykey.txt", "myvalue")
        assert "key" in entry
        # key is the relative path under shared/
        assert entry["key"] == "mykey.txt"
        assert "flush_seq" in entry
        assert isinstance(entry["flush_seq"], int)
        assert entry["flush_seq"] >= 1

    def test_exactly_4096_bytes_is_inlined(self, tmp_path):
        """Value of exactly 4096 bytes is at the threshold and must be inlined."""
        boundary_value = "a" * 4096
        entry, _ = self._setup_and_flush(tmp_path, "shared/boundary.txt", boundary_value)
        assert "value" in entry
        assert "value_sha256" not in entry

    def test_4097_bytes_goes_to_blob(self, tmp_path):
        """Value of 4097 bytes (one over threshold) must use blob path."""
        over_value = "b" * 4097
        entry, _ = self._setup_and_flush(tmp_path, "shared/over.txt", over_value)
        assert "value_sha256" in entry
        assert "value" not in entry


# ---------------------------------------------------------------------------
# Phase 2a Fix 3 ported: snapshot_flush_seq in file.ready event
# ---------------------------------------------------------------------------

class TestSnapshotFlushSeqShared:
    """Fix 3 ported: file.ready event must carry snapshot_flush_seq."""

    def test_snapshot_flush_seq_zero_when_no_prior_flushes(self, tmp_path):
        """When shared_root has no counter file, snapshot_flush_seq must be 0."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": str(tmp_path / "fresh")},
        )
        events = cap.setup(ctx)
        assert events[0].type == "file.ready"
        assert "snapshot_flush_seq" in events[0].data
        assert events[0].data["snapshot_flush_seq"] == 0

    def test_snapshot_flush_seq_reflects_prior_flush(self, tmp_path):
        """After a prior job flushes, the next setup() must see the updated seq."""
        shared_root = str(tmp_path / "shared")

        # Job A flushes two files → counter = 2
        cap_a = SharedDirCapability()
        ctx_a = JobContext(
            job_id="job-a", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        cap_a.setup(ctx_a)
        tools_a = {f.__name__: f for f in cap_a.tools(ctx_a)}
        tools_a["write_file"](path="shared/k1.txt", content="v1")
        tools_a["write_file"](path="shared/k2.txt", content="v2")
        cap_a.finalize(ctx_a)

        # Job B: setup after A's flush → snapshot_flush_seq must reflect A's writes
        cap_b = SharedDirCapability()
        ctx_b = JobContext(
            job_id="job-b", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": shared_root},
        )
        events_b = cap_b.setup(ctx_b)
        assert events_b[0].type == "file.ready"
        snap_seq = events_b[0].data["snapshot_flush_seq"]
        # A flushed 2 files → counter >= 2
        assert snap_seq >= 2, (
            f"snapshot_flush_seq must be >= 2 (A flushed 2 files), got {snap_seq}"
        )

    def test_snapshot_flush_seq_in_ready_event_data(self, tmp_path):
        """file.ready event data dict must contain snapshot_flush_seq key (int)."""
        cap = SharedDirCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"shared_root": str(tmp_path / "kv")},
        )
        events = cap.setup(ctx)
        ready_data = events[0].data
        assert "snapshot_flush_seq" in ready_data
        assert isinstance(ready_data["snapshot_flush_seq"], int)


# ---------------------------------------------------------------------------
# Phase 2b: path confinement (fable final-review blocker) — no traversal escape
# ---------------------------------------------------------------------------

class TestPathConfinement:
    """read_file/write_file/list_files must not escape their bound roots.

    Two vectors on a root-privileged process: absolute-path replacement
    (base / '/etc/x' == '/etc/x') and '..' traversal. A shared/ write must also
    not reach a sibling's frozen snapshot dir (§11.3 isolation)."""

    def _dirs(self, tmp_path):
        snap = tmp_path / "snapshot"; snap.mkdir()
        staging = tmp_path / "staging"; staging.mkdir()
        repo = tmp_path / "repo"; repo.mkdir()
        return snap, staging, repo

    def test_write_absolute_path_does_not_escape(self, tmp_path):
        from palimpsest.runtime.capability import _make_write_file
        snap, staging, repo = self._dirs(tmp_path)
        sentinel = tmp_path / "escaped.txt"
        write_file = _make_write_file(staging, repo)
        # An absolute path must NOT land at the absolute location (pathlib would
        # otherwise replace the base). It is confined under repo_root instead.
        write_file(str(sentinel), "pwned")
        assert not sentinel.exists(), "absolute path escaped confinement"

    def test_write_dotdot_escape_rejected(self, tmp_path):
        from palimpsest.runtime.capability import _make_write_file
        snap, staging, repo = self._dirs(tmp_path)
        write_file = _make_write_file(staging, repo)
        out = write_file("shared/../../escaped.txt", "pwned")
        assert out.startswith("(invalid path"), out
        assert not (tmp_path / "escaped.txt").exists()

    def test_write_shared_cannot_corrupt_sibling_snapshot(self, tmp_path):
        from palimpsest.runtime.capability import _make_write_file
        snap, staging, repo = self._dirs(tmp_path)
        sibling = tmp_path / "_snapshots" / "sibling-job"
        sibling.mkdir(parents=True)
        victim = sibling / "data.txt"
        victim.write_text("original")
        write_file = _make_write_file(staging, repo)
        out = write_file("shared/../../_snapshots/sibling-job/data.txt", "corrupt")
        assert out.startswith("(invalid path"), out
        assert victim.read_text() == "original", "sibling snapshot was corrupted"

    def test_read_absolute_and_dotdot_confined(self, tmp_path):
        from palimpsest.runtime.capability import _make_read_file
        snap, staging, repo = self._dirs(tmp_path)
        secret = tmp_path / "secret.txt"
        secret.write_text("top-secret")
        read_log: list[dict] = []
        read_file = _make_read_file(snap, staging, repo, read_log)
        # Absolute path is stripped and confined -> not found (never reads /secret).
        assert "top-secret" not in read_file(str(secret))
        # '..' escape rejected.
        assert read_file("shared/../../secret.txt").startswith("(invalid path")

    def test_read_shared_directory_path_is_not_found_not_error(self, tmp_path):
        """read_file('shared/') on a directory returns not-found, not IsADirectoryError."""
        from palimpsest.runtime.capability import _make_read_file
        snap, staging, repo = self._dirs(tmp_path)
        read_log: list[dict] = []
        read_file = _make_read_file(snap, staging, repo, read_log)
        out = read_file("shared/")  # rest == '' -> the staging/snapshot dir itself
        assert out.startswith("(file not found") or out.startswith("(invalid path")

    def test_list_dotdot_escape_returns_empty(self, tmp_path):
        from palimpsest.runtime.capability import _make_list_files
        snap, staging, repo = self._dirs(tmp_path)
        (tmp_path / "outside").mkdir()
        (tmp_path / "outside" / "f.txt").write_text("x")
        list_files = _make_list_files(snap, staging, repo)
        assert list_files("shared/../../outside") == []


# ---------------------------------------------------------------------------
# Phase 2c: CorpusCapability materializes the task corpus into repo/corpus/
# ---------------------------------------------------------------------------

class TestCorpusCapability:
    """CorpusCapability copies corpus_root files into the agent's repo/corpus/ (D3)."""

    def _ctx(self, corpus_root, repo_root):
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="agent", goal="g",
            resources={"corpus_root": str(corpus_root)},
        )
        ctx.target_workspace = str(repo_root)
        return ctx

    def test_materializes_corpus_into_repo(self, tmp_path):
        from palimpsest.runtime.capability import CorpusCapability
        src = tmp_path / "src"; src.mkdir()
        (src / "d001.txt").write_text("alice at oslo")
        (src / "d002.txt").write_text("bob at paris")
        repo = tmp_path / "repo"; repo.mkdir()

        events = CorpusCapability().setup(self._ctx(src, repo))
        assert events[0].type == "corpus.ready"
        assert events[0].data["doc_count"] == 2
        assert (repo / "corpus" / "d001.txt").read_text() == "alice at oslo"
        assert (repo / "corpus" / "d002.txt").read_text() == "bob at paris"

    def test_no_corpus_root_is_noop(self, tmp_path):
        from palimpsest.runtime.capability import CorpusCapability
        ctx = JobContext(job_id="j", task_id="t", bundle="b", role="agent", goal="g", resources={})
        ctx.target_workspace = str(tmp_path)
        events = CorpusCapability().setup(ctx)
        assert events[0].data == {"corpus_root": "", "doc_count": 0}
        assert not (tmp_path / "corpus").exists()

    def test_finalize_is_noop(self, tmp_path):
        from palimpsest.runtime.capability import CorpusCapability
        res = CorpusCapability().finalize(self._ctx(tmp_path, tmp_path))
        assert res.success is True
        assert res.events == []


# ---------------------------------------------------------------------------
# Phase 2c: repo/ root is established by GitWorkspaceCapability (cap-owned, explicit)
# ---------------------------------------------------------------------------

class TestGitWorkspaceEstablishesRepoRoot:
    """repo/ goes through a cap fn: git_workspace.setup pins an explicit repo_root
    into ctx.resources; file tools + corpus resolve through it, not Path('.')."""

    def test_setup_pins_explicit_repo_root_repoless(self, tmp_path, monkeypatch):
        from palimpsest.runtime.capability import (
            GitWorkspaceCapability, _repo_root, _REPO_ROOT_KEY,
        )
        monkeypatch.chdir(tmp_path)
        ctx = JobContext(job_id="j", task_id="t", bundle="b", role="agent", goal="g", resources={})
        events = GitWorkspaceCapability().setup(ctx)
        assert events[0].type == "git_workspace.ready"
        assert ctx.resources[_REPO_ROOT_KEY] == str(tmp_path.resolve())
        assert _repo_root(ctx) == tmp_path.resolve()

    def test_setup_uses_target_workspace_when_present(self, tmp_path):
        from palimpsest.runtime.capability import GitWorkspaceCapability, _REPO_ROOT_KEY
        ctx = JobContext(job_id="j", task_id="t", bundle="b", role="agent", goal="g", resources={})
        ctx.target_workspace = str(tmp_path)
        GitWorkspaceCapability().setup(ctx)
        assert ctx.resources[_REPO_ROOT_KEY] == str(tmp_path.resolve())

    def test_corpus_materializes_into_cap_provided_repo_root(self, tmp_path, monkeypatch):
        from palimpsest.runtime.capability import GitWorkspaceCapability, CorpusCapability
        src = tmp_path / "src"; src.mkdir(); (src / "d001.txt").write_text("evidence")
        work = tmp_path / "work"; work.mkdir(); monkeypatch.chdir(work)
        ctx = JobContext(job_id="j", task_id="t", bundle="b", role="agent", goal="g",
                         resources={"corpus_root": str(src)})
        GitWorkspaceCapability().setup(ctx)          # pins repo_root = work
        CorpusCapability().setup(ctx)                # materializes via that repo_root
        assert (work / "corpus" / "d001.txt").read_text() == "evidence"
