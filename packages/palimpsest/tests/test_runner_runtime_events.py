from pathlib import Path
from types import SimpleNamespace

from unittest.mock import MagicMock, patch, call

import git

import pytest

from palimpsest.config import JobConfig

from palimpsest.events import (
    JobCompletedData,
    JobFailedData,
    RuntimeIssueData,
)

from palimpsest.runtime.roles import JobSpec

from palimpsest.runner import ControlledJobFailure, _run_job_from_spec, run_job


class RecordingEmitter:

    def __init__(self):
        self.events = []

    def emit(self, event_data):
        self.events.append(event_data)
        return None

    def emit_raw(self, event_type, data):
        self.events.append((event_type, data))
        return None

    def recent_events(self, limit=10, *, job_id=None):
        return []

    def close(self):
        return None


def _spec() -> JobSpec:
    return JobSpec(
        context_fn=lambda **params: {"system": "sys", "sections": [], "task": params.get("goal") or params.get("task", "")},
        tools=[],
    )


def test_run_job_requires_bundle_source_workspace():
    config = JobConfig(job_id="job-1", goal="x", role="optimizer", bundle="factorio")

    with patch("palimpsest.runner.RoleManager") as role_manager, \
         patch("palimpsest.runner._run_job_from_spec") as run_from_spec:
        with pytest.raises(ControlledJobFailure, match="Bundle workspace missing"):
            run_job(config)

    role_manager.assert_not_called()
    run_from_spec.assert_not_called()


def _base_patches(emitter, tmp_path, **overrides):
    """Return a dict of common patches for runner tests."""
    defaults = {
        "palimpsest.runner.EventEmitter": MagicMock(return_value=emitter),
        "palimpsest.runner._read_bundle_sha": MagicMock(return_value="abc123"),
        "palimpsest.runner.build_context": MagicMock(return_value={"system": "sys", "task": "task"}),
        "palimpsest.runner.UnifiedLLMGateway": MagicMock(),
        "palimpsest.runner.UnifiedToolGateway": MagicMock(),
        "palimpsest.runner.finalize_workspace_after_job": MagicMock(return_value=None),
    }
    defaults.update(overrides)
    return defaults


def _apply_patches(patches):
    """Create a nested context manager from a dict of patches."""
    from contextlib import ExitStack
    stack = ExitStack()
    mocks = {}
    for target, mock_val in patches.items():
        if isinstance(mock_val, MagicMock):
            m = stack.enter_context(patch(target, mock_val))
        else:
            m = stack.enter_context(patch(target, mock_val))
        mocks[target] = m
    return stack, mocks


def test_duplicate_tool_names_emit_runtime_issue_and_job_failed(tmp_path):
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    spec = _spec()

    # Make UnifiedToolGateway raise ValueError for duplicate tools
    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.UnifiedToolGateway"] = MagicMock(
        side_effect=ValueError("Duplicate tool names configured: dup_tool")
    )

    with _apply_patches(patches)[0]:
        with pytest.raises(Exception):
            _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    assert any(isinstance(event, JobFailedData) and "dup_tool" in event.error for event in emitter.events)


def test_cleanup_issue_calls_finalize_with_gateway(tmp_path):
    """Verify finalize_workspace_after_job is called with the gateway so it can emit events."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    spec = _spec()

    finalize_mock = MagicMock(return_value="cleanup boom")
    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "complete", "summary": "ok", "messages": []}
    )
    patches["palimpsest.runner.finalize_workspace_after_job"] = finalize_mock

    # needs=[] → scratch path → finalize_workspace_after_job is called
    with _apply_patches(patches)[0]:
        _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    assert any(isinstance(event, JobCompletedData) for event in emitter.events)
    # Verify finalize was called with gateway kwarg (stage handles event emission)
    finalize_mock.assert_called_once()
    _, kwargs = finalize_mock.call_args
    assert "gateway" in kwargs
    assert kwargs["gateway"] is not None


def test_runner_propagates_cost_tracking_degraded_flag(tmp_path):
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    config.llm.model = "unknown-model"
    config.llm.max_total_cost = 0.5
    spec = _spec()

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "partial", "code": "budget_exhausted", "budget_dim": "cost", "summary": "wip", "messages": []}
    )

    with _apply_patches(patches)[0]:
        _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    completed = [event for event in emitter.events if isinstance(event, JobCompletedData)]
    assert completed[-1].cost_tracking_degraded is True


def test_job_timeout_emits_failed_with_timeout_code(tmp_path):
    import time as _time
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x", timeout=1)
    spec = _spec()

    def slow_interaction(*args, **kwargs):
        _time.sleep(3)
        return {"summary": "ok", "messages": []}

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = slow_interaction

    with _apply_patches(patches)[0]:
        with pytest.raises(ControlledJobFailure) as exc_info:
            _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")
        assert exc_info.value.code == "timeout"

    assert any(
        isinstance(e, JobFailedData) and e.code == "timeout"
        for e in emitter.events
    )


def test_runner_emits_budget_exhausted_code_on_clean_partial_exit(tmp_path):
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    spec = _spec()

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "partial", "code": "budget_exhausted", "budget_dim": "cost", "summary": "wip", "messages": []}
    )

    with _apply_patches(patches)[0]:
        _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    completed = [event for event in emitter.events if isinstance(event, JobCompletedData)]
    assert completed
    assert completed[-1].code == "budget_exhausted"
    assert completed[-1].budget_dim == "cost"


def test_runner_no_needs_emits_completed_with_empty_git_ref(tmp_path):
    """needs=[] → scratch workspace, completes with empty git_ref."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    spec = _spec()

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "complete", "summary": "meta", "messages": []}
    )

    with _apply_patches(patches)[0]:
        _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    completed = [event for event in emitter.events if isinstance(event, JobCompletedData)]
    assert completed
    assert completed[-1].git_ref == ""


def test_runner_propagates_credit_exhausted_budget_dim(tmp_path):
    """A scriptio that exits because its delegated credit ran out must carry the
    typed budget_dim 'credit_exhausted' on JobCompletedData, so the WIP/partial
    reason is identifiable downstream (vs the operational cost/hard backstops)."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-1", task="x")
    spec = _spec()

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={
            "status": "partial",
            "code": "budget_exhausted",
            "budget_dim": "credit_exhausted",
            "summary": "wip",
            "messages": [],
        }
    )

    with _apply_patches(patches)[0]:
        _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    completed = [event for event in emitter.events if isinstance(event, JobCompletedData)]
    assert completed
    assert completed[-1].code == "budget_exhausted"
    assert completed[-1].budget_dim == "credit_exhausted"
