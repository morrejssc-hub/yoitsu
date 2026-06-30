"""Tests for runner creating and passing RuntimeContext."""

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from palimpsest.config import JobConfig
from palimpsest.events import JobCompletedData
from palimpsest.runtime.context import RuntimeContext
from palimpsest.runtime.roles import JobSpec
from palimpsest.runner import _run_job_from_spec


class RecordingEmitter:
    def __init__(self):
        self.events = []

    def emit(self, event_data):
        self.events.append(event_data)
        return None

    def recent_events(self, limit=10, *, job_id=None):
        return []

    def close(self):
        return None


def _spec() -> JobSpec:
    """Create a test JobSpec with minimal fields (capability path)."""
    return JobSpec(
        context_fn=lambda **params: {"system": "sys", "sections": [], "task": params.get("goal") or params.get("task", "")},
        tools=[],
    )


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
        m = stack.enter_context(patch(target, mock_val))
        mocks[target] = m
    return stack, mocks


def test_runner_creates_runtime_context(tmp_path):
    """Runner creates RuntimeContext with correct job_id, task_id, and bundle."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-123", task="do work", role="test-role")
    config.bundle = "factorio"
    spec = _spec()

    captured = {}
    original_init = RuntimeContext.__init__

    def capturing_init(self, *, job_id, task_id, bundle, role, **kw):
        captured["job_id"] = job_id
        captured["task_id"] = task_id
        captured["bundle"] = bundle
        original_init(self, job_id=job_id, task_id=task_id, bundle=bundle, role=role, **kw)

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "complete", "summary": "ok", "messages": []}
    )

    with patch.object(RuntimeContext, "__init__", capturing_init):
        with _apply_patches(patches)[0]:
            _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    assert captured["job_id"] == "job-123"
    assert captured["task_id"] == "job-123"  # task_id defaults to job_id
    assert captured["bundle"] == "factorio"


def test_runner_calls_cleanup_on_success(tmp_path):
    """Runner calls RuntimeContext.cleanup() in finally block on success."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-cleanup-ok", task="test cleanup")
    spec = _spec()

    cleanup_called = []
    original_cleanup = RuntimeContext.cleanup

    def track_cleanup(self):
        cleanup_called.append(self)
        return original_cleanup(self)

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "complete", "summary": "ok", "messages": []}
    )

    with patch.object(RuntimeContext, "cleanup", track_cleanup):
        with _apply_patches(patches)[0]:
            _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    assert len(cleanup_called) == 1


def test_runner_calls_cleanup_on_failure(tmp_path):
    """Runner calls RuntimeContext.cleanup() in finally block on failure."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-cleanup-fail", task="test cleanup on fail")
    spec = _spec()

    cleanup_called = []
    original_cleanup = RuntimeContext.cleanup

    def track_cleanup(self):
        cleanup_called.append(self)
        return original_cleanup(self)

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        side_effect=RuntimeError("intentional test failure")
    )

    with patch.object(RuntimeContext, "cleanup", track_cleanup):
        with _apply_patches(patches)[0]:
            with pytest.raises(RuntimeError):
                _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    # Cleanup should still have been called
    assert len(cleanup_called) == 1


def test_runner_uses_task_id_from_config(tmp_path):
    """Runner uses task_id from config if provided, otherwise defaults to job_id."""
    emitter = RecordingEmitter()
    config = JobConfig(job_id="job-taskid", task="test task id")
    config.task_id = "custom-task-456"
    spec = _spec()

    captured = {}
    original_init = RuntimeContext.__init__

    def capturing_init(self, *, job_id, task_id, bundle, role, **kw):
        captured["task_id"] = task_id
        original_init(self, job_id=job_id, task_id=task_id, bundle=bundle, role=role, **kw)

    patches = _base_patches(emitter, tmp_path)
    patches["palimpsest.runner.run_interaction_loop"] = MagicMock(
        return_value={"status": "complete", "summary": "ok", "messages": []}
    )

    with patch.object(RuntimeContext, "__init__", capturing_init):
        with _apply_patches(patches)[0]:
            _run_job_from_spec(config, spec, tmp_path, bundle_workspace="", target_workspace="")

    assert captured["task_id"] == "custom-task-456"
