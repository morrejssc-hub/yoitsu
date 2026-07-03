"""Phase 1 credit clamp tests.

Verifies the allocation formula in SpawnHandler.expand():
  distributable = parent_budget * (1 - rho) - spawn_cost * k
  child_share   = distributable / k
  FLOOR CHECK: child_share < floor  -> ValueError
  CEILING CHECK: child_share > role.max_cost  -> ValueError
  All children receive budget = child_share (system-computed, agent-supplied ignored).
"""
from __future__ import annotations

import pytest
from types import SimpleNamespace

from trenni.spawn_handler import SpawnHandler
from trenni.config import TrenniConfig
from trenni.state import SupervisorState, SpawnedJob
from yoitsu_contracts.events import SpawnRequestData
from yoitsu_contracts.role_metadata import RoleMetadata


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_config(rho: float = 0.25, sc: float = 0.01) -> TrenniConfig:
    return TrenniConfig(self_reserve_fraction=rho, spawn_cost=sc)


def _make_state_with_parent(budget: float = 1.0, role: str = "agent") -> tuple[SupervisorState, SpawnedJob]:
    state = SupervisorState()
    parent = SpawnedJob(
        job_id="parent-job",
        source_event_id="trigger",
        goal="parent goal",
        role=role,
        repo="",
        init_branch="main",
        bundle_sha=None,
        budget=budget,
        task_id="parent-task",
        bundle="default",
    )
    state.jobs_by_id[parent.job_id] = parent
    return state, parent


def _make_spawn_payload(k: int, role: str = "agent", budget: float | None = None) -> dict:
    """Build a SpawnRequestData dict for k children."""
    tasks = []
    for i in range(k):
        t: dict = {"goal": f"child goal {i}", "role": role}
        if budget is not None:
            t["budget"] = budget
        tasks.append(t)
    return SpawnRequestData(job_id="parent-job", tasks=tasks).model_dump()


def _event(data: dict) -> SimpleNamespace:
    return SimpleNamespace(id="test-event", data=data)


class _MockRoleReader:
    """Minimal role reader for tests; returns a fixed RoleMetadata by name."""

    def __init__(self, roles: dict[str, RoleMetadata]) -> None:
        self._roles = roles

    def get_definition(self, name: str) -> RoleMetadata | None:
        return self._roles.get(name)

    def list_definitions(self) -> list[RoleMetadata]:
        return list(self._roles.values())


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

def test_child_share_divides_equally_among_k_children():
    """k=4 children each receive (B*(1-rho) - sc*k) / k."""
    k = 4
    B = 1.0
    rho = 0.25
    sc = 0.01
    expected = (B * (1 - rho) - sc * k) / k  # (0.75 - 0.04) / 4 = 0.71 / 4 = 0.1775

    state, _ = _make_state_with_parent(budget=B)
    config = _make_config(rho=rho, sc=sc)
    handler = SpawnHandler(state, config=config)

    ev = _event(_make_spawn_payload(k))
    plan = handler.expand(ev)

    assert len(plan.jobs) == k
    for job in plan.jobs:
        assert job.budget == pytest.approx(expected)


def test_floor_rejection_when_share_below_min_cost():
    """Budget too small for k children -> ValueError with 'insufficient delegation budget' (no advice)."""
    # B=0.10, k=3, rho=0.25, sc=0.01:
    # child_share = (0.10*0.75 - 0.03)/3 = (0.075-0.03)/3 = 0.045/3 = 0.015 < 0.05
    B = 0.10
    k = 3
    role_name = "agent"
    role_meta = RoleMetadata(name=role_name, description="test", min_cost=0.05, max_cost=0.50)
    reader = _MockRoleReader({role_name: role_meta})

    state, _ = _make_state_with_parent(budget=B, role=role_name)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, role_reader=reader, config=config)

    ev = _event(_make_spawn_payload(k, role=role_name))
    with pytest.raises(ValueError, match="insufficient delegation budget") as exc_info:
        handler.expand(ev)
    # Must not contain policy advice
    assert "solve directly" not in str(exc_info.value)
    assert "Decompose" not in str(exc_info.value)


def test_floor_passes_when_share_above_min_cost():
    """child_share >= min_cost: no exception raised.

    With rho=0.25, sc=0.01, k=3, min_cost=0.05, B=0.25:
      child_share = (0.25*0.75 - 0.03)/3 = 0.1575/3 = 0.0525 >= 0.05 -> PASSES

    Note: the algebraically exact threshold B=0.24 gives child_share=0.05 in
    real arithmetic, but floating-point gives 0.04999... (below floor). We use
    B=0.25 to give child_share=0.0525, clearly above the floor without relying
    on exact floating-point equality.
    """
    B = 0.25
    k = 3
    min_cost = 0.05
    expected_share = (B * 0.75 - 0.01 * k) / k  # 0.0525

    role_name = "agent"
    role_meta = RoleMetadata(name=role_name, description="test", min_cost=min_cost, max_cost=0.50)
    reader = _MockRoleReader({role_name: role_meta})

    state, _ = _make_state_with_parent(budget=B, role=role_name)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, role_reader=reader, config=config)

    ev = _event(_make_spawn_payload(k, role=role_name))
    # Should NOT raise
    plan = handler.expand(ev)
    assert len(plan.jobs) == k
    for job in plan.jobs:
        assert job.budget == pytest.approx(expected_share)


def test_self_reserve_leaves_parent_a_share():
    """sum(child budgets) + rho*B <= B — parent keeps its self-reserve fraction."""
    k = 3
    B = 1.0
    rho = 0.25
    sc = 0.01

    state, _ = _make_state_with_parent(budget=B)
    config = _make_config(rho=rho, sc=sc)
    handler = SpawnHandler(state, config=config)

    ev = _event(_make_spawn_payload(k))
    plan = handler.expand(ev)

    sum_children = sum(job.budget for job in plan.jobs)
    assert sum_children + rho * B <= B + 1e-9  # <= B (with tiny float tolerance)


def test_conservation_invariant():
    """sum(child budgets) + rho*B == B - sc*k (allocation-of-ceiling invariant)."""
    k = 3
    B = 1.0
    rho = 0.25
    sc = 0.01

    state, _ = _make_state_with_parent(budget=B)
    config = _make_config(rho=rho, sc=sc)
    handler = SpawnHandler(state, config=config)

    ev = _event(_make_spawn_payload(k))
    plan = handler.expand(ev)

    sum_children = sum(job.budget for job in plan.jobs)
    # sum + rho*B = B - sc*k = 1.0 - 0.03 = 0.97
    assert sum_children + rho * B == pytest.approx(B - sc * k)


def test_max_cost_ceiling_still_honored():
    """child_share > role.max_cost -> ValueError containing 'max_cost' (no advice)."""
    # B=10.0, k=1, rho=0.25, sc=0.01:
    # child_share = (10.0 * 0.75 - 0.01) / 1 = 7.49 >> max_cost=0.10
    B = 10.0
    k = 1
    role_name = "agent"
    role_meta = RoleMetadata(name=role_name, description="test", min_cost=0.0, max_cost=0.10)
    reader = _MockRoleReader({role_name: role_meta})

    state, _ = _make_state_with_parent(budget=B, role=role_name)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, role_reader=reader, config=config)

    ev = _event(_make_spawn_payload(k, role=role_name))
    with pytest.raises(ValueError, match="max_cost") as exc_info:
        handler.expand(ev)
    # Must not contain policy advice
    assert "Decompose" not in str(exc_info.value)
    assert "solve directly" not in str(exc_info.value)


def test_shallow_mock_tree_survives_floor_check():
    """root->3 actors: the legitimate shallow tree must pass the floor check.

    B=1.0, k=3, rho=0.25, sc=0.01, agent min_cost=0.05:
      child_share = (0.75 - 0.03) / 3 = 0.72 / 3 = 0.24 >= 0.05 -> PASSES
    """
    k = 3
    B = 1.0
    expected = (B * 0.75 - 0.01 * k) / k  # 0.24

    role_name = "agent"
    role_meta = RoleMetadata(name=role_name, description="test", min_cost=0.05, max_cost=0.50)
    reader = _MockRoleReader({role_name: role_meta})

    state, _ = _make_state_with_parent(budget=B, role=role_name)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, role_reader=reader, config=config)

    ev = _event(_make_spawn_payload(k, role=role_name))
    plan = handler.expand(ev)

    assert len(plan.jobs) == k
    for job in plan.jobs:
        assert job.budget == pytest.approx(expected)
    # Verify expected >= min_cost (floor not triggered)
    assert expected >= 0.05


def test_affordability_rejects_negative_distributable_no_reader():
    """distributable < 0 is rejected unconditionally, even with floor=0 (no reader).

    B=0.02, k=3, rho=0.25, sc=0.01:
      distributable = 0.02*0.75 - 0.03 = 0.015 - 0.03 = -0.015 <= 0 -> reject.
    This is the local/mock path (role_reader=None, floor=0.0); the affordability
    check must fire independently of the floor.
    """
    state, _ = _make_state_with_parent(budget=0.02)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, config=config)  # no role_reader -> floor=0.0

    ev = _event(_make_spawn_payload(3))
    with pytest.raises(ValueError, match="cannot afford"):
        handler.expand(ev)


def test_affordability_rejects_zero_distributable_no_reader():
    """distributable == 0 is rejected — the case that previously leaked past floor=0.

    B=0.04, k=3, rho=0.25, sc=0.01:
      distributable = 0.04*0.75 - 0.03 = 0.03 - 0.03 = 0.0 exactly.
    Old behavior: child_share=0.0, floor check `0.0 < 0.0` is False -> children
    spawned with $0 budget. New behavior: `distributable <= 0` -> reject.
    """
    state, _ = _make_state_with_parent(budget=0.04)
    config = _make_config(rho=0.25, sc=0.01)
    handler = SpawnHandler(state, config=config)  # no role_reader -> floor=0.0

    ev = _event(_make_spawn_payload(3))
    with pytest.raises(ValueError, match="cannot afford"):
        handler.expand(ev)


def test_expand_ignores_agent_supplied_budget():
    """Even if agent supplies budget=99.0 in the task, expand() uses child_share."""
    k = 1
    B = 1.0
    rho = 0.25
    sc = 0.01
    expected_share = (B * (1 - rho) - sc * k) / k  # 0.74

    state, _ = _make_state_with_parent(budget=B)
    config = _make_config(rho=rho, sc=sc)
    handler = SpawnHandler(state, config=config)

    # Agent supplies budget=99.0 — system must ignore this
    payload = SpawnRequestData(
        job_id="parent-job",
        tasks=[{"goal": "child goal 0", "role": "agent", "budget": 99.0}]
    ).model_dump()
    ev = _event(payload)
    plan = handler.expand(ev)

    assert len(plan.jobs) == 1
    assert plan.jobs[0].budget != 99.0
    assert plan.jobs[0].budget == pytest.approx(expected_share)


# ---------------------------------------------------------------------------
# Live-spend affordability (spent_cost on SpawnRequestData, 2026-07-04)
# ---------------------------------------------------------------------------

def _make_spawn_payload_with_spent(k: int, spent_cost: float, role: str = "agent") -> dict:
    tasks = [{"goal": f"child goal {i}", "role": role} for i in range(k)]
    return SpawnRequestData(job_id="parent-job", tasks=tasks, spent_cost=spent_cost).model_dump()


def test_live_spend_shrinks_distributable():
    """child_share is computed from (B - spent), not the static grant."""
    k = 2
    B = 1.0
    spent = 0.4
    rho = 0.25
    sc = 0.01
    expected = ((B - spent) * (1 - rho) - sc * k) / k

    state, _ = _make_state_with_parent(budget=B)
    handler = SpawnHandler(state, config=_make_config(rho=rho, sc=sc))
    plan = handler.expand(_event(_make_spawn_payload_with_spent(k, spent)))

    assert len(plan.jobs) == k
    for job in plan.jobs:
        assert job.budget == pytest.approx(expected)


def test_live_spend_can_reject_what_static_grant_would_allow():
    """A job that already spent (nearly) its whole budget cannot overcommit.

    Regression for the run-04 assembly death: the join reentry had $0.0207,
    spent $0.008, then granted $0.0155 in shares — the static-base check
    approved it and the continuation starved at epsilon.
    """
    B = 0.0207
    spent = 0.0080
    k = 12

    state, _ = _make_state_with_parent(budget=B)
    handler = SpawnHandler(state, config=_make_config(rho=0.25, sc=0.001))

    with pytest.raises(ValueError, match="cannot afford"):
        handler.expand(_event(_make_spawn_payload_with_spent(k, spent)))
    # The rejection message states the live spend (fact, no advice).
    try:
        handler.expand(_event(_make_spawn_payload_with_spent(k, spent)))
    except ValueError as exc:
        assert "spent=$0.008000" in str(exc)


def test_legacy_spent_cost_unknown_uses_static_grant():
    """spent_cost=-1.0 (legacy/unknown) keeps the pre-2026-07-04 behavior."""
    k = 2
    B = 1.0
    rho = 0.25
    sc = 0.01
    expected = (B * (1 - rho) - sc * k) / k

    state, _ = _make_state_with_parent(budget=B)
    handler = SpawnHandler(state, config=_make_config(rho=rho, sc=sc))
    plan = handler.expand(_event(_make_spawn_payload_with_spent(k, -1.0)))

    for job in plan.jobs:
        assert job.budget == pytest.approx(expected)
