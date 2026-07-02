"""Tests for SpawnTaskData schema per canonical contract.

The canonical contract no longer supports legacy fields.
Use goal, role, budget, repo, init_branch, bundle, params, eval_spec, sha.
"""
import pytest
from yoitsu_contracts.events import SpawnTaskData, TriggerData


def test_spawn_task_data_has_first_class_fields():
    """goal, budget, repo are first-class fields, not in params."""
    task = SpawnTaskData(
        goal="Implement OAuth",
        role="implementer",
        budget=0.80,
        repo="https://github.com/org/repo",
    )
    assert task.goal == "Implement OAuth"
    assert task.budget == 0.80
    assert task.repo == "https://github.com/org/repo"
    assert task.params == {}


def test_spawn_task_data_repo_optional():
    """repo is optional for repoless jobs."""
    task = SpawnTaskData(
        goal="Evaluate results",
        role="evaluator",
    )
    assert task.repo == ""


def test_spawn_task_data_goal_required():
    """goal is required and cannot be empty."""
    with pytest.raises(Exception):  # ValidationError
        SpawnTaskData(role="worker")

    with pytest.raises(Exception):  # ValidationError
        SpawnTaskData(goal="", role="worker")


def test_spawn_task_data_role_optional_and_inherited():
    """§2.5 single role: role is optional and defaults to "" (inherited from the
    spawning agent at runtime by the SpawnHandler)."""
    assert SpawnTaskData(goal="Do something").role == ""
    assert SpawnTaskData(goal="Do something", role="").role == ""
    # An explicit role is still honoured when provided.
    assert SpawnTaskData(goal="Do something", role="agent").role == "agent"


def test_spawn_task_data_rejects_legacy_fields():
    """Legacy fields are rejected, not silently ignored."""
    with pytest.raises(Exception):  # ValidationError (extra='forbid')
        SpawnTaskData(goal="Test", role="worker", prompt="Legacy prompt")


def test_spawn_task_data_params_cannot_contain_task_semantics():
    """params must not contain task semantics like goal, budget, repo."""
    # This should raise ValueError in model_post_init
    with pytest.raises(ValueError, match="forbidden"):
        SpawnTaskData(goal="Test", role="worker", params={"goal": "shadow"})

    with pytest.raises(ValueError, match="forbidden"):
        SpawnTaskData(goal="Test", role="worker", params={"budget": 100})


def test_spawn_task_data_params_cannot_contain_role_or_bundle():
    """params must not contain canonical fields role or bundle.

    Per SpawnTaskData docstring: role and bundle are top-level canonical fields,
    not params. params is for role-internal behavior flags only.
    This prevents contradictory data like bundle="factorio" at top level but
    params["bundle"]="other".
    """
    # role in params should raise ValueError
    with pytest.raises(ValueError, match="forbidden"):
        SpawnTaskData(goal="Test", role="implementer", params={"role": "reviewer"})

    # bundle in params should raise ValueError
    with pytest.raises(ValueError, match="forbidden"):
        SpawnTaskData(goal="Test", role="worker", bundle="factorio", params={"bundle": "other"})

    # Both role and bundle in params
    with pytest.raises(ValueError, match="forbidden"):
        SpawnTaskData(
            goal="Test",
            role="implementer",
            bundle="factorio",
            params={"role": "reviewer", "bundle": "other"}
        )


def test_spawn_schema_does_not_expose_budget_to_agent():
    """Phase 1 credit clamp: budget is system-allocated and must not appear in the
    agent-facing spawn schema. The agent cannot see or set the budget field."""
    from palimpsest.runtime.tools import spawn

    schema = spawn.__tool_schema__
    task_item_props = (
        schema["function"]["parameters"]["properties"]["tasks"]["items"]["properties"]
    )
    assert "budget" not in task_item_props, (
        "budget must not be in the agent-facing spawn schema; it is system-allocated"
    )


def test_trigger_data_params_cannot_contain_role_or_bundle():
    """TriggerData also must not have role or bundle in params.

    Per TriggerData docstring: role and bundle are top-level canonical fields.
    This test ensures consistency between SpawnTaskData and TriggerData.
    """
    # role in params should raise ValueError
    with pytest.raises(ValueError, match="forbidden"):
        TriggerData(goal="Test", role="implementer", params={"role": "reviewer"})

    # bundle in params should raise ValueError
    with pytest.raises(ValueError, match="forbidden"):
        TriggerData(goal="Test", role="worker", bundle="factorio", params={"bundle": "other"})

    # Both role and bundle in params
    with pytest.raises(ValueError, match="forbidden"):
        TriggerData(
            goal="Test",
            role="implementer",
            bundle="factorio",
            params={"role": "reviewer", "bundle": "other"}
        )