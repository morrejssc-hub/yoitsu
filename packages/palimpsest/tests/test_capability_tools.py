"""Tests for:
- GOAL A: Capability.tools() wiring into UnifiedToolGateway (third source)
- GOAL C: KvCapability setup/tools/finalize + kv_get/kv_put execution
- Backward-compat: capabilities without tools() contribute nothing

These tests exercise the real code paths rather than mocking the gateways,
so they provide meaningful coverage of the new wiring.
"""

from __future__ import annotations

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
)
from palimpsest.runtime.roles import JobSpec
from palimpsest.runtime.tools import UnifiedToolGateway, ToolResult
from palimpsest.runner import _run_job_from_spec
from yoitsu_contracts import FinalizeResult
from yoitsu_contracts.kv_backend import LocalFsKvBackend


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
        backend: LocalFsKvBackend = ctx.resources[_KV_RESOURCE_KEY]
        assert backend._root == custom_root


class TestKvCapabilityTools:
    """KvCapability.tools() returns kv_get and kv_put."""

    def _setup_cap(self, tmp_path: Path) -> tuple[KvCapability, JobContext]:
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        return cap, ctx

    def test_tools_returns_two_callables(self, tmp_path):
        cap, ctx = self._setup_cap(tmp_path)
        tools = cap.tools(ctx)
        assert len(tools) == 2
        names = {f.__name__ for f in tools}
        assert names == {"kv_get", "kv_put"}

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
    """KvCapability.finalize() is a no-op that always returns success=True."""

    def test_finalize_success(self, tmp_path):
        cap = KvCapability()
        ctx = _job_ctx(tmp_path=tmp_path)
        cap.setup(ctx)
        result = cap.finalize(ctx)
        assert result.success is True
        assert result.events == []

    def test_finalize_without_setup_success(self):
        cap = KvCapability()
        ctx = JobContext(
            job_id="j", task_id="t", bundle="b", role="r", goal="g"
        )
        result = cap.finalize(ctx)
        assert result.success is True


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
        workspace_fn=lambda **params: MagicMock(
            repo="", init_branch="main", new_branch=True, depth=1, git_token_env=""
        ),
        context_fn=lambda **params: {
            "system": "sys", "sections": [], "task": params.get("goal", "")
        },
        publication_fn=MagicMock(return_value=("branch:sha", [])),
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
            "palimpsest.runner.git.Repo": MagicMock(),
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
        assert len(cap_tools) == 2, f"Expected 2 tools, got {cap_tools}"
        tool_names = {getattr(f, "__name__", None) for f in cap_tools}
        assert "kv_get" in tool_names
        assert "kv_put" in tool_names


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
