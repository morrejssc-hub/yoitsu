"""Tests for:
- GOAL A: Capability.tools() wiring into UnifiedToolGateway (third source)
- GOAL C: KvCapability setup/tools/finalize + kv_get/kv_put execution
- Backward-compat: capabilities without tools() contribute nothing
- §11.1: YOITSU_KV_ROOT env var routes to KvCapability.setup() via runner
- Phase 2a: global-monotonic flush_seq, value in manifest, snapshot_flush_seq

These tests exercise the real code paths rather than mocking the gateways,
so they provide meaningful coverage of the new wiring.
"""

from __future__ import annotations

import multiprocessing
import os
from contextlib import ExitStack
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock, patch, call

import pytest

from palimpsest.config import JobConfig, ToolsConfig
from palimpsest.runtime.capability import (
    JobContext,
    KvCapability,
    CleanupCapability,
    GitWorkspaceCapability,
    get_capability_tools,
    _KV_RESOURCE_KEY,
    _KV_SHARED_ROOT_KEY,
    _KV_READ_LOG_KEY,
)
from palimpsest.runtime.roles import JobSpec
from palimpsest.runtime.tools import UnifiedToolGateway, ToolResult
from palimpsest.runner import _run_job_from_spec
from yoitsu_contracts import FinalizeResult
from yoitsu_contracts.kv_backend import LocalFsKvBackend, VersionedLocalFsKvBackend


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
        resources["kv_root"] = str(tmp_path / "kv")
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
# GOAL C: KvCapability end-to-end
# ---------------------------------------------------------------------------

class TestKvCapabilitySetup:
    """KvCapability.setup() places a usable backend in ctx.resources."""

    def test_setup_creates_kv_backend(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        events = cap.setup(ctx)
        assert _KV_RESOURCE_KEY in ctx.resources
        assert isinstance(ctx.resources[_KV_RESOURCE_KEY], LocalFsKvBackend)

    def test_setup_emits_kv_ready_event(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        events = cap.setup(ctx)
        assert len(events) == 1
        assert events[0].type == "kv.ready"

    def test_setup_uses_kv_root_from_resources(self, tmp_path):
        """When kv_root is in resources, shared root is there and local cache
        is a job-scoped subdirectory under it."""
        custom_root = tmp_path / "my_kv"
        cap = KvCapability()
        ctx = JobContext(
            job_id="j",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"kv_root": str(custom_root)},
        )
        cap.setup(ctx)
        # The local cache (tool-facing backend) is under <shared_root>/_local/<job_id>/
        local_cache: LocalFsKvBackend = ctx.resources[_KV_RESOURCE_KEY]
        expected_local = custom_root / "_local" / "j"
        assert local_cache._root == expected_local, (
            f"Expected local_cache._root={expected_local}, got {local_cache._root}"
        )
        # The shared root is a VersionedLocalFsKvBackend at the custom_root path
        shared_root: VersionedLocalFsKvBackend = ctx.resources[_KV_SHARED_ROOT_KEY]
        assert isinstance(shared_root, VersionedLocalFsKvBackend)
        assert shared_root._root == custom_root


class TestKvCapabilityTools:
    """KvCapability.tools() returns kv_get and kv_put."""

    def _setup_cap(self, tmp_path: Path) -> tuple[KvCapability, JobContext]:
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        return cap, ctx

    def test_tools_returns_three_callables(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = cap.tools(ctx)
        assert len(tools) == 3
        names = {f.__name__ for f in tools}
        assert names == {"kv_get", "kv_put", "kv_list"}

    def test_kv_put_then_kv_get_roundtrip(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="answer", value="42")
        result = tools["kv_get"](key="answer")
        assert result == "42"

    def test_kv_get_miss_returns_none(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        assert tools["kv_get"](key="nope") is None

    def test_kv_put_overwrite(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["kv_put"](key="k", value="first")
        tools["kv_put"](key="k", value="second")
        assert tools["kv_get"](key="k") == "second"

    def test_kv_put_returns_ok(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        result = tools["kv_put"](key="x", value="y")
        assert result == "ok"

    def test_tools_have_schema(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        for tool_fn in cap.tools(ctx):
            schema = getattr(tool_fn, "__tool_schema__", None)
            assert schema is not None, f"{tool_fn.__name__} missing __tool_schema__"
            assert schema["type"] == "function"
            assert "name" in schema["function"]

    def test_tools_without_setup_returns_empty(self):
        """If setup() was not called, tools() returns [] gracefully."""
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g"
        )
        # No setup → no backend in resources
        tools = cap.tools(ctx)
        assert tools == []


class TestKvCapabilityFinalize:
    """KvCapability.finalize() — buffer-and-flush model (§11.2).

    Tests:
    - kv_put writes only to local cache; shared root unchanged until finalize
    - finalize flushes local -> shared; emits kv.flushed event with write_manifest
    - IOError from shared_root.put() propagates (not swallowed)
    - finalize without prior setup is a no-op (success=True)
    """

    def _setup_cap_with_emit(
        self, tmp_path: Path, job_id: str = "test-job"
    ) -> tuple[KvCapability, JobContext, list]:
        """Setup KvCapability; third return value is unused (kept for call-site compat)."""
        cap = KvCapability()
        # Use a custom kv_root so we control shared root path
        kv_root = str(tmp_path / "shared")
        ctx = JobContext(
            job_id=job_id,
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"kv_root": kv_root},
        )
        cap.setup(ctx)
        # No _emit_fn injection: finalize() returns event in FinalizeResult.events;
        # the runner's emit loop handles it — finalize does NOT call emit directly.
        return cap, ctx, []

    def test_kv_put_writes_only_to_local_cache_not_shared_root(self, tmp_path):
        """kv_put must touch only local cache; shared root unchanged until finalize."""
        cap, ctx, _ = self._setup_cap_with_emit(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="memo:f(7)", value="result-7")

        # Shared root should NOT yet contain this key
        shared_root: VersionedLocalFsKvBackend = ctx.resources[_KV_SHARED_ROOT_KEY]
        assert shared_root.get("memo:f(7)") is None, (
            "kv_put must not write-through to shared root before finalize()"
        )

        # Local cache should have it
        local_cache: LocalFsKvBackend = ctx.resources[_KV_RESOURCE_KEY]
        assert local_cache.get("memo:f(7)") == b"result-7"

    def test_finalize_flushes_to_shared_root(self, tmp_path):
        """After finalize(), keys written by kv_put appear in shared root."""
        cap, ctx, _ = self._setup_cap_with_emit(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="a", value="va")
        tools["kv_put"](key="b", value="vb")

        result = cap.finalize(ctx)

        assert result.success is True
        shared_root: VersionedLocalFsKvBackend = ctx.resources[_KV_SHARED_ROOT_KEY]
        assert shared_root.get("a") == b"va"
        assert shared_root.get("b") == b"vb"

    def test_finalize_emits_kv_flushed_event(self, tmp_path):
        """finalize() returns EventData(type='kv.flushed') in FinalizeResult.events.

        The runner's existing emit loop (runner.py) calls gateway.emit_data() for
        each event in FinalizeResult.events — finalize() does NOT emit directly.
        This test mirrors what the runner does: inspect result.events.
        """
        cap, ctx, _ = self._setup_cap_with_emit(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="x", value="v")
        result = cap.finalize(ctx)

        assert result.success is True
        assert len(result.events) == 1
        evt = result.events[0]
        assert evt.type == "kv.flushed"
        assert evt.data["job_id"] == "test-job"
        assert "write_manifest" in evt.data
        manifest = evt.data["write_manifest"]
        assert len(manifest) == 1
        assert manifest[0]["key"] == "x"

    def test_finalize_returns_kv_flushed_even_with_no_writes(self, tmp_path):
        """finalize() returns kv.flushed in events even when write_manifest is empty."""
        cap, ctx, _ = self._setup_cap_with_emit(tmp_path)
        result = cap.finalize(ctx)
        assert result.success is True
        # Even with zero local writes, event is returned (empty write_manifest)
        assert len(result.events) == 1
        assert result.events[0].type == "kv.flushed"

    def test_finalize_ioerror_propagates(self, tmp_path):
        """When shared_root.put() raises IOError, finalize() must NOT swallow it."""
        cap, ctx, _ = self._setup_cap_with_emit(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["kv_put"](key="k", value="v")

        # Mock shared_root.put to raise
        shared_root = ctx.resources[_KV_SHARED_ROOT_KEY]
        original_put = shared_root.put
        shared_root.put = MagicMock(side_effect=IOError("disk full"))

        with pytest.raises(IOError, match="disk full"):
            cap.finalize(ctx)

    def test_finalize_without_setup_is_noop(self):
        """If setup() was never called, finalize() returns success=True (no crash)."""
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g"
        )
        result = cap.finalize(ctx)
        assert result.success is True

    def test_setup_snapshot_makes_shared_keys_readable_via_kv_get(self, tmp_path):
        """Keys present in shared_root before setup() must be readable via kv_get."""
        # Pre-populate the shared root before setup
        shared_kv_root = tmp_path / "shared"
        pre_populate = VersionedLocalFsKvBackend(shared_kv_root)
        pre_populate.set_flush_context(flush_seq=1, writer_id="sibling-job")
        pre_populate.put("preexisting", b"fromsibling")

        # Now run setup on a new job with the same kv_root
        cap = KvCapability()
        ctx = JobContext(
            job_id="new-job",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"kv_root": str(shared_kv_root)},
        )
        cap.setup(ctx)

        tools = {f.__name__: f for f in cap.tools(ctx)}
        assert tools["kv_get"](key="preexisting") == "fromsibling", (
            "Snapshot during setup() must make sibling's flushed keys readable via kv_get"
        )


class TestKvCapabilityThroughGateway:
    """kv_get/kv_put must be executable through UnifiedToolGateway."""

    def test_kv_tools_reachable_via_gateway(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)
        schema_names = {t["function"]["name"] for t in gw.schema()}
        assert "kv_put" in schema_names
        assert "kv_get" in schema_names
        assert "kv_list" in schema_names

    def test_kv_put_and_get_through_gateway_roundtrip(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)

        gw = _make_gateway(tmp_path, cap_tools=cap_fns)

        put_result = gw.execute(
            name="kv_put",
            call_id="c1",
            args={"key": "prime:7", "value": "true"},
            workspace=str(tmp_path),
        )
        assert put_result.success is True
        assert put_result.output == "ok"

        get_result = gw.execute(
            name="kv_get",
            call_id="c2",
            args={"key": "prime:7"},
            workspace=str(tmp_path),
        )
        assert get_result.success is True
        assert get_result.output == "true"

    def test_kv_get_miss_through_gateway(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        gw = _make_gateway(tmp_path, cap_tools=cap.tools(ctx))
        result = gw.execute("kv_get", "c", {"key": "missing"}, str(tmp_path))
        assert result.success is True
        # The gateway wraps the return value with str(); None miss → "None"
        assert result.output == "None"

    def test_kv_put_and_get_with_slash_key_through_gateway(self, tmp_path):
        """Keys containing slashes and newlines must round-trip through the gateway.

        LocalFsKvBackend uses sha256(key) as filename, so filesystem-unsafe
        characters are safe.  This test proves that the kv_get/kv_put wrappers
        do NOT transform the key before handing it to the backend.
        """
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        cap_fns = cap.tools(ctx)
        gw = _make_gateway(tmp_path, cap_tools=cap_fns)

        unsafe_key = "namespace/key:value\nnewline"
        put_result = gw.execute(
            name="kv_put",
            call_id="c1",
            args={"key": unsafe_key, "value": "special"},
            workspace=str(tmp_path),
        )
        assert put_result.success is True

        get_result = gw.execute(
            name="kv_get",
            call_id="c2",
            args={"key": unsafe_key},
            workspace=str(tmp_path),
        )
        assert get_result.success is True
        assert get_result.output == "special"


# ---------------------------------------------------------------------------
# Finding 3: Runner GOAL A wiring with a real KvCapability
# ---------------------------------------------------------------------------

def _spec_for_runner() -> JobSpec:
    return JobSpec(
        context_fn=lambda **params: {
            "system": "sys", "sections": [], "task": params.get("goal", "")
        },
        tools=[],
    )


class TestRunnerKvCapabilityToolsWiring:
    """Integration-level test: _run_job_from_spec wires real KvCapability tools into
    the UnifiedToolGateway.

    We patch the LLM/interaction so the job exits immediately, then capture the
    capability_tools kwarg passed to UnifiedToolGateway to assert it is non-empty
    and contains both kv_get and kv_put.
    """

    def _run_with_real_kv(self, tmp_path):
        """Run _run_job_from_spec with needs=['kv'] and a real KvCapability.

        Returns the captured capability_tools list passed to UnifiedToolGateway.

        kv_root is injected by patching JobContext so the runner creates a context
        with kv_root pre-populated in resources, which KvCapability.setup() then uses.
        """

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
        config = JobConfig(job_id="kv-runner-test", task="x")
        kv_root = str(tmp_path / "kv")

        captured_capability_tools = []

        def capturing_utg(*args, **kwargs):
            captured_capability_tools.extend(kwargs.get("capability_tools") or [])
            return MagicMock()

        real_kv_cap = KvCapability()

        def patched_get_capability(name):
            if name == "kv":
                return real_kv_cap
            return None

        # Patch JobContext so the runner builds it with kv_root already in resources.
        # The runner does: cap_ctx = JobContext(..., resources={})
        # We override resources to inject kv_root.
        _OrigJobContext = JobContext

        def patched_job_context(**kw):
            kw["resources"] = {"kv_root": kv_root}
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
                needs=["kv"],
            )

        return captured_capability_tools

    def test_kv_capability_tools_passed_to_gateway(self, tmp_path):
        """Real KvCapability's tools() must appear in capability_tools arg."""
        cap_tools = self._run_with_real_kv(tmp_path)
        assert len(cap_tools) == 3, f"Expected 3 tools, got {cap_tools}"
        tool_names = {getattr(f, "__name__", None) for f in cap_tools}
        assert "kv_get" in tool_names
        assert "kv_put" in tool_names
        assert "kv_list" in tool_names


# ---------------------------------------------------------------------------
# Finding 5: UnifiedToolGateway __tool_schema__ fallback (callable class)
# ---------------------------------------------------------------------------

class TestKvRootEnvInjection:
    """§11.1: YOITSU_KV_ROOT env var routes to KvCapability.setup() via runner.

    When the runner picks up YOITSU_KV_ROOT from os.environ, it pre-seeds
    cap_ctx.resources['kv_root'] so KvCapability.setup() uses that path
    rather than the per-job fallback (<bundle_workspace>/kv/<job_id>/).
    """

    def test_yoitsu_kv_root_env_routes_to_kv_capability(self, tmp_path, monkeypatch):
        """When YOITSU_KV_ROOT is set in env, KvCapability.setup() uses that path
        as the shared root; the local cache is a job-scoped subdirectory of it."""
        kv_root_path = str(tmp_path / "shared-kv-root")
        monkeypatch.setenv("YOITSU_KV_ROOT", kv_root_path)

        cap = KvCapability()
        # Simulate what the runner does after reading the env:
        # _initial_resources["kv_root"] = os.environ.get("YOITSU_KV_ROOT", "")
        ctx = JobContext(
            job_id="env-test-job",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            bundle_workspace=str(tmp_path / "bundle"),
            resources={"kv_root": kv_root_path},
        )
        cap.setup(ctx)
        # Shared root must be at the env-specified path
        shared_root: VersionedLocalFsKvBackend = ctx.resources[_KV_SHARED_ROOT_KEY]
        assert isinstance(shared_root, VersionedLocalFsKvBackend)
        assert shared_root._root == Path(kv_root_path), (
            f"Expected shared_root at {kv_root_path}, got {shared_root._root}"
        )
        # Local cache is under <shared_root>/_local/<job_id>/
        local_cache: LocalFsKvBackend = ctx.resources[_KV_RESOURCE_KEY]
        expected_local = Path(kv_root_path) / "_local" / "env-test-job"
        assert local_cache._root == expected_local, (
            f"Expected local_cache at {expected_local}, got {local_cache._root}"
        )

    def test_runner_reads_yoitsu_kv_root_env_into_resources(self, tmp_path, monkeypatch):
        """_run_job_from_spec() must read YOITSU_KV_ROOT and put it into
        cap_ctx.resources['kv_root'] before the capability setup loop."""
        kv_root_path = str(tmp_path / "tree-root")
        monkeypatch.setenv("YOITSU_KV_ROOT", kv_root_path)

        captured_resources: list[dict] = []

        class CapturingKvCapability(KvCapability):
            def setup(self, ctx: JobContext):
                captured_resources.append(dict(ctx.resources))
                return super().setup(ctx)

        def patched_get_capability(name):
            if name == "kv":
                return CapturingKvCapability()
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

        with stack:
            _run_job_from_spec(
                config, _spec_for_runner(), tmp_path,
                bundle_workspace=str(tmp_path),
                target_workspace=str(tmp_path),
                needs=["kv"],
            )

        assert len(captured_resources) == 1, (
            f"setup() should be called once, got {len(captured_resources)} calls"
        )
        resources_at_setup = captured_resources[0]
        assert "kv_root" in resources_at_setup, (
            f"kv_root not in resources at setup time: {resources_at_setup}"
        )
        assert resources_at_setup["kv_root"] == kv_root_path, (
            f"Expected kv_root={kv_root_path!r}, got {resources_at_setup['kv_root']!r}"
        )


# ---------------------------------------------------------------------------
# kv_list tool and read manifest (§11.2, §8)
# ---------------------------------------------------------------------------

class TestKvListTool:
    """kv_list tool: discovery affordance over local snapshot only (§11.2, §11.3)."""

    def _setup_cap(self, tmp_path: Path) -> tuple[KvCapability, JobContext]:
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        return cap, ctx

    def test_kv_list_in_tools(self, tmp_path):
        """cap.tools(ctx) must return 3 callables including kv_list."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = cap.tools(ctx)
        assert len(tools) == 3
        names = {f.__name__ for f in tools}
        assert "kv_list" in names

    def test_kv_list_has_schema(self, tmp_path):
        """kv_list must carry __tool_schema__ so UnifiedToolGateway can register it."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        schema = getattr(tools["kv_list"], "__tool_schema__", None)
        assert schema is not None
        assert schema["function"]["name"] == "kv_list"

    def test_kv_list_empty_returns_all_keys(self, tmp_path):
        """kv_list('') returns all keys that were put via kv_put in this session."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="a", value="va")
        tools["kv_put"](key="b", value="vb")
        tools["kv_put"](key="memo:c", value="vc")

        result = tools["kv_list"](prefix="")
        assert sorted(result) == ["a", "b", "memo:c"]

    def test_kv_list_prefix_filter(self, tmp_path):
        """kv_list('memo:') returns only keys starting with 'memo:'."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="memo:f(7)", value="r7")
        tools["kv_put"](key="memo:f(8)", value="r8")
        tools["kv_put"](key="other:x", value="x")

        result = tools["kv_list"](prefix="memo:")
        assert sorted(result) == ["memo:f(7)", "memo:f(8)"]
        assert "other:x" not in result

    def test_kv_list_snapshot_isolation(self, tmp_path):
        """kv_list does NOT see keys put into shared_root after setup() (§11.3).

        Only keys present in the shared root AT setup() time are in the snapshot.
        Keys written by a sibling to shared_root after setup() are invisible.
        """
        shared_root_path = tmp_path / "shared"

        # Pre-populate one key before setup
        pre_root = VersionedLocalFsKvBackend(shared_root_path)
        pre_root.set_flush_context(flush_seq=1, writer_id="sibling-early")
        pre_root.put("early:key", b"early-value")

        # Run setup (snapshots 'early:key')
        cap = KvCapability()
        ctx = JobContext(
            job_id="snap-test",
            task_id="t",
            bundle="b",
            role="r",
            goal="g",
            resources={"kv_root": str(shared_root_path)},
        )
        cap.setup(ctx)

        # A sibling writes to shared root AFTER setup (simulates concurrent sibling flush)
        late_root = VersionedLocalFsKvBackend(shared_root_path)
        late_root.set_flush_context(flush_seq=2, writer_id="sibling-late")
        late_root.put("late:key", b"late-value")

        # kv_list must see 'early:key' (in snapshot) but NOT 'late:key' (post-setup)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        result = tools["kv_list"](prefix="")
        assert "early:key" in result, "Pre-setup key must be in snapshot"
        assert "late:key" not in result, (
            "Post-setup key must NOT be visible — kv_list is snapshot-only (§11.3)"
        )

    def test_kv_list_through_gateway(self, tmp_path):
        """kv_list must be reachable through UnifiedToolGateway and return a JSON list."""
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        tools_fns = cap.tools(ctx)
        tool_map = {f.__name__: f for f in tools_fns}

        # kv_put via direct call (same backend)
        tool_map["kv_put"](key="doc:1", value="text1")
        tool_map["kv_put"](key="doc:2", value="text2")

        gw = _make_gateway(tmp_path, cap_tools=tools_fns)
        result = gw.execute(
            name="kv_list",
            call_id="c1",
            args={"prefix": "doc:"},
            workspace=str(tmp_path),
        )
        assert result.success is True
        # Gateway str-wraps the list — parse to check content
        import ast
        returned = ast.literal_eval(result.output)
        assert sorted(returned) == ["doc:1", "doc:2"]


class TestKvReadManifest:
    """Flush event read_manifest: get hit/miss records + list call records (§11.2, §8)."""

    def _setup_cap(self, tmp_path: Path) -> tuple[KvCapability, JobContext]:
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        return cap, ctx

    def test_read_log_stored_in_resources(self, tmp_path):
        """setup() must place a list in ctx.resources[kv_read_log]."""
        cap, ctx = self._setup_cap(tmp_path)
        assert _KV_READ_LOG_KEY in ctx.resources
        assert isinstance(ctx.resources[_KV_READ_LOG_KEY], list)

    def test_kv_get_hit_recorded_in_read_log(self, tmp_path):
        """kv_get on an existing key appends {type:'get', key:..., hit:True}."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="x", value="v")
        tools["kv_get"](key="x")  # hit

        log = ctx.resources[_KV_READ_LOG_KEY]
        get_records = [r for r in log if r["type"] == "get"]
        assert len(get_records) == 1
        assert get_records[0]["key"] == "x"
        assert get_records[0]["hit"] is True

    def test_kv_get_miss_recorded_in_read_log(self, tmp_path):
        """kv_get on a missing key appends {type:'get', key:..., hit:False}."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_get"](key="nonexistent")  # miss

        log = ctx.resources[_KV_READ_LOG_KEY]
        get_records = [r for r in log if r["type"] == "get"]
        assert len(get_records) == 1
        assert get_records[0]["key"] == "nonexistent"
        assert get_records[0]["hit"] is False

    def test_kv_list_recorded_in_read_log(self, tmp_path):
        """kv_list appends {type:'list', prefix:..., keys_returned:N} to read_log."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        tools["kv_put"](key="memo:a", value="va")
        tools["kv_put"](key="memo:b", value="vb")
        tools["kv_list"](prefix="memo:")

        log = ctx.resources[_KV_READ_LOG_KEY]
        list_records = [r for r in log if r["type"] == "list"]
        assert len(list_records) == 1
        assert list_records[0]["prefix"] == "memo:"
        assert list_records[0]["keys_returned"] == 2

    def test_flush_event_contains_read_manifest(self, tmp_path):
        """finalize() kv.flushed event must include read_manifest with all records."""
        cap, ctx = self._setup_cap(tmp_path)
        tools = {f.__name__: f for f in cap.tools(ctx)}

        # Produce some reads
        tools["kv_put"](key="k1", value="v1")
        tools["kv_get"](key="k1")        # hit
        tools["kv_get"](key="missing")   # miss
        tools["kv_list"](prefix="")      # list

        result = cap.finalize(ctx)

        assert result.success is True
        assert len(result.events) == 1
        evt = result.events[0]
        assert evt.type == "kv.flushed"
        assert "read_manifest" in evt.data

        rm = evt.data["read_manifest"]
        get_records = [r for r in rm if r["type"] == "get"]
        list_records = [r for r in rm if r["type"] == "list"]

        assert len(get_records) == 2
        hits = {r["key"]: r["hit"] for r in get_records}
        assert hits["k1"] is True
        assert hits["missing"] is False

        assert len(list_records) == 1
        assert list_records[0]["prefix"] == ""
        assert list_records[0]["keys_returned"] == 1  # only k1 in local cache

    def test_flush_event_read_manifest_empty_when_no_reads(self, tmp_path):
        """If no kv_get/kv_list calls, read_manifest is an empty list."""
        cap, ctx = self._setup_cap(tmp_path)
        # No reads at all
        result = cap.finalize(ctx)
        assert result.success is True
        evt = result.events[0]
        assert evt.data["read_manifest"] == []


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
        # (callable class instances don't have __name__ by default,
        # but double-check and delete if present)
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
# Phase 2a Fix 1: global-monotonic flush_seq
# ---------------------------------------------------------------------------

def _finalize_in_subprocess(shared_root_str: str, job_id: str, key: str, value: str, result_queue):
    """Worker function: setup + put + finalize one KvCapability in a subprocess."""
    from palimpsest.runtime.capability import KvCapability
    from palimpsest.runtime.capability import JobContext

    cap = KvCapability()
    ctx = JobContext(
        job_id=job_id,
        task_id="t",
        bundle="b",
        role="r",
        goal="g",
        resources={"kv_root": shared_root_str},
    )
    cap.setup(ctx)
    tools = {f.__name__: f for f in cap.tools(ctx)}
    tools["kv_put"](key=key, value=value)
    result = cap.finalize(ctx)
    # Extract the flush_seq from the manifest entry
    seqs = [e["flush_seq"] for e in result.events[0].data["write_manifest"]]
    result_queue.put(seqs)


class TestGlobalMonotonicFlushSeq:
    """Fix 1: Two concurrent finalize calls on the same shared_root must produce
    DISTINCT flush_seq values (no two keys share the same seq), both intra- and
    inter-process.
    """

    def test_sequential_finalizes_same_root_distinct_seqs(self, tmp_path):
        """Sequential finalize() calls on same shared_root produce distinct seqs."""
        shared_root = str(tmp_path / "shared")

        # Job A
        cap_a = KvCapability()
        ctx_a = JobContext(
            job_id="job-a", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": shared_root},
        )
        cap_a.setup(ctx_a)
        tools_a = {f.__name__: f for f in cap_a.tools(ctx_a)}
        tools_a["kv_put"](key="k1", value="v1")
        result_a = cap_a.finalize(ctx_a)
        seq_a = result_a.events[0].data["write_manifest"][0]["flush_seq"]

        # Job B — same shared_root
        cap_b = KvCapability()
        ctx_b = JobContext(
            job_id="job-b", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": shared_root},
        )
        cap_b.setup(ctx_b)
        tools_b = {f.__name__: f for f in cap_b.tools(ctx_b)}
        tools_b["kv_put"](key="k2", value="v2")
        result_b = cap_b.finalize(ctx_b)
        seq_b = result_b.events[0].data["write_manifest"][0]["flush_seq"]

        assert seq_a != seq_b, (
            f"M1 bug: both jobs got flush_seq={seq_a}; must be distinct global seqs"
        )
        assert seq_a >= 1
        assert seq_b >= 1

    def test_multiple_keys_same_finalize_each_get_unique_seq(self, tmp_path):
        """A single finalize() flushing N keys allocates N distinct seq numbers."""
        shared_root = str(tmp_path / "shared")
        cap = KvCapability()
        ctx = JobContext(
            job_id="job-x", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": shared_root},
        )
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["kv_put"](key="a", value="va")
        tools["kv_put"](key="b", value="vb")
        tools["kv_put"](key="c", value="vc")
        result = cap.finalize(ctx)
        seqs = [e["flush_seq"] for e in result.events[0].data["write_manifest"]]
        assert len(seqs) == 3
        assert len(set(seqs)) == 3, f"All seqs must be distinct: {seqs}"
        # Must be consecutive (per-key allocation)
        assert sorted(seqs) == list(range(min(seqs), min(seqs) + 3))

    def test_cross_process_distinct_flush_seqs(self, tmp_path):
        """Two real OS processes finalizing to the same shared_root must produce
        distinct flush_seq values — proves cross-process atomicity (Fix 1 M1 bug).
        """
        shared_root = str(tmp_path / "shared")
        q: multiprocessing.Queue = multiprocessing.Queue()

        # Launch two subprocesses that each flush one key
        p1 = multiprocessing.Process(
            target=_finalize_in_subprocess,
            args=(shared_root, "proc-1", "k1", "v1", q),
        )
        p2 = multiprocessing.Process(
            target=_finalize_in_subprocess,
            args=(shared_root, "proc-2", "k2", "v2", q),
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
        """Fix 1 crash-safety: the counter is rewritten via temp-file + os.replace,
        so allocation must leave a complete, correct counter file and NO leftover
        .flush_seq.tmp files (a truncated/empty counter would reset seqs to 0 and
        re-issue already-allocated numbers under an external mid-finalize kill).
        """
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
# Phase 2a Fix 2: value in kv.flushed write manifest
# ---------------------------------------------------------------------------

class TestKvFlushedManifestValue:
    """Fix 2: kv.flushed write_manifest must carry the value (inline or sha256+blob)."""

    def _setup_and_flush(self, tmp_path, key, value_str):
        """Helper: setup cap, put key=value, finalize, return manifest entry."""
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": str(tmp_path / "shared")},
        )
        cap.setup(ctx)
        tools = {f.__name__: f for f in cap.tools(ctx)}
        tools["kv_put"](key=key, value=value_str)
        result = cap.finalize(ctx)
        manifest = result.events[0].data["write_manifest"]
        assert len(manifest) == 1
        return manifest[0], tmp_path / "shared"

    def test_small_value_inlined_in_manifest(self, tmp_path):
        """Values <= 4096 bytes must appear inline as `value` in the manifest entry."""
        entry, _ = self._setup_and_flush(tmp_path, "k", "hello world")
        assert "value" in entry, f"Expected inline 'value' field, got: {entry}"
        assert entry["value"] == "hello world"
        assert "value_sha256" not in entry

    def test_large_value_sha256_and_blob(self, tmp_path):
        """Values > 4096 bytes must appear as value_sha256 + blob in .blobs/."""
        import hashlib
        big_value = "x" * 5000
        entry, shared_root = self._setup_and_flush(tmp_path, "big", big_value)

        assert "value_sha256" in entry, f"Expected value_sha256 field for large value: {entry}"
        assert "value" not in entry, "Large value must NOT be inlined"

        sha = entry["value_sha256"]
        blob_path = shared_root / ".blobs" / sha
        assert blob_path.exists(), f"Blob must be written to {blob_path}"
        assert blob_path.read_bytes() == big_value.encode("utf-8")

        # Verify sha256 matches
        expected_sha = hashlib.sha256(big_value.encode("utf-8")).hexdigest()
        assert sha == expected_sha

    def test_manifest_entry_always_has_key_and_flush_seq(self, tmp_path):
        """Manifest entries must always carry key and flush_seq regardless of value size."""
        entry, _ = self._setup_and_flush(tmp_path, "mykey", "myvalue")
        assert "key" in entry
        assert entry["key"] == "mykey"
        assert "flush_seq" in entry
        assert isinstance(entry["flush_seq"], int)
        assert entry["flush_seq"] >= 1

    def test_exactly_4096_bytes_is_inlined(self, tmp_path):
        """Value of exactly 4096 bytes is at the threshold and must be inlined."""
        boundary_value = "a" * 4096
        entry, _ = self._setup_and_flush(tmp_path, "boundary", boundary_value)
        assert "value" in entry
        assert "value_sha256" not in entry

    def test_4097_bytes_goes_to_blob(self, tmp_path):
        """Value of 4097 bytes (one over threshold) must use blob path."""
        over_value = "b" * 4097
        entry, _ = self._setup_and_flush(tmp_path, "over", over_value)
        assert "value_sha256" in entry
        assert "value" not in entry


# ---------------------------------------------------------------------------
# Phase 2a Fix 3: snapshot_flush_seq in kv.ready event
# ---------------------------------------------------------------------------

class TestSnapshotFlushSeq:
    """Fix 3: kv.ready event must carry snapshot_flush_seq = highest flush_seq
    visible at setup() time (0 when shared_root is empty/absent).
    """

    def test_snapshot_flush_seq_zero_when_no_prior_flushes(self, tmp_path):
        """When shared_root has no counter file, snapshot_flush_seq must be 0."""
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": str(tmp_path / "fresh")},
        )
        events = cap.setup(ctx)
        assert events[0].type == "kv.ready"
        assert "snapshot_flush_seq" in events[0].data
        assert events[0].data["snapshot_flush_seq"] == 0

    def test_snapshot_flush_seq_reflects_prior_flush(self, tmp_path):
        """After a prior job flushes, the next setup() must see the updated seq."""
        shared_root = str(tmp_path / "shared")

        # Job A flushes two keys → counter = 2 (per-key allocation)
        cap_a = KvCapability()
        ctx_a = JobContext(
            job_id="job-a", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": shared_root},
        )
        cap_a.setup(ctx_a)
        tools_a = {f.__name__: f for f in cap_a.tools(ctx_a)}
        tools_a["kv_put"](key="k1", value="v1")
        tools_a["kv_put"](key="k2", value="v2")
        cap_a.finalize(ctx_a)

        # Job B: setup after A's flush → snapshot_flush_seq must reflect A's writes
        cap_b = KvCapability()
        ctx_b = JobContext(
            job_id="job-b", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": shared_root},
        )
        events_b = cap_b.setup(ctx_b)
        assert events_b[0].type == "kv.ready"
        snap_seq = events_b[0].data["snapshot_flush_seq"]
        # A flushed 2 keys (seqs 1 and 2) plus the event seq (3 for zero-write
        # event boundary, but since A flushed 2 keys, counter=2 after A's finalize)
        # Actually: A puts 2 keys → allocates seqs [1,2] → counter=2 after finalize
        assert snap_seq >= 2, (
            f"snapshot_flush_seq must be >= 2 (A flushed 2 keys), got {snap_seq}"
        )

    def test_snapshot_flush_seq_in_ready_event_data(self, tmp_path):
        """kv.ready event data dict must contain snapshot_flush_seq key."""
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g",
            resources={"kv_root": str(tmp_path / "kv")},
        )
        events = cap.setup(ctx)
        ready_data = events[0].data
        assert "snapshot_flush_seq" in ready_data
        assert isinstance(ready_data["snapshot_flush_seq"], int)
