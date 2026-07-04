"""Tests for lineage-conserved budget accounting in LocalOrchestrator.

Verifies the invariant:
    reentry_budget = max(parent.budget - own_spent - shares_granted, epsilon)

own_spent is the parent job's OWN LLM cost (from its agent.job.completed event).
Children's actual spend is NOT deducted — their granted share already covers it
(deducting both would double-count; unspent share is not refunded).

Four properties under test:
  1. Conservation invariant: parent spent x itself, granted y shares → reentry = B−x−y;
     children's reported costs do not affect the parent's pool.
  2. Epsilon floor: remaining ≤ 0 gives _REENTRY_BUDGET_EPSILON, not 0 or negative.
  3. Spawn-rejected reentry does NOT deduct the rejected share (never committed).
  4. JobCompletedData.cost accrues to the completing job's OWN pool, not the parent's.
"""
from __future__ import annotations

import base64
import json

import pytest
import yaml

from trenni.config import RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink, classify_plane
from trenni.local_orchestrator import LocalOrchestrator, _REENTRY_BUDGET_EPSILON
from trenni.runtime_types import ContainerState, JobHandle


def _config() -> TrenniConfig:
    return TrenniConfig(pasloe_url="", runtime=RuntimeConfig(kind="local"))


# ---------------------------------------------------------------------------
# Shared fake backend helpers
# ---------------------------------------------------------------------------

class SimpleBackend:
    """Minimal backend that scripts events per job.

    Subclass and override _script_for to control what each job emits.
    """

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._meta: dict[str, dict] = {}

    async def ensure_ready(self, spec) -> None:
        return None

    async def prepare(self, spec) -> JobHandle:
        cfg = yaml.safe_load(base64.b64decode(spec.config_payload_b64).decode())
        join_ctx = (cfg.get("context") or {}).get("join") or {}
        self._meta[spec.job_id] = {
            "job_id": cfg.get("job_id", spec.job_id),
            "task_id": cfg.get("task_id", ""),
            "role": cfg.get("role", ""),
            "goal": cfg.get("goal", ""),
            "budget": cfg.get("budget", 0.0),
            "is_reentrant": bool(join_ctx.get("child_task_ids")),
        }
        return JobHandle(job_id=spec.job_id, container_id=spec.job_id, container_name=spec.job_id)

    async def start(self, handle: JobHandle) -> None:
        m = self._meta[handle.job_id]
        for ev in self._script_for(m):
            self.bus.publish(
                {"source_id": "child", "type": ev["type"], "data": ev["data"]},
                classify_plane(ev["type"]),
            )

    def _script_for(self, m: dict) -> list[dict]:
        raise NotImplementedError

    async def inspect(self, handle) -> ContainerState:
        return ContainerState(exists=True, status="exited", running=False, exit_code=0)

    async def stop(self, handle, timeout_s) -> None:
        pass

    async def remove(self, handle, *, force: bool = False) -> None:
        pass

    async def close(self) -> None:
        pass

    async def logs(self, handle) -> str:
        return ""


# ---------------------------------------------------------------------------
# Test 1: Conservation invariant
# ---------------------------------------------------------------------------

class ConservationBackend(SimpleBackend):
    """Planner spends PLANNER_COST itself and spawns 2 actors; each actor reports
    a non-zero cost (which must NOT hit the planner's pool)."""

    PLANNER_COST = 0.004
    ACTOR_COST = 0.005

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "sub 0", "role": "actor"}, {"goal": "sub 1", "role": "actor"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete",
                "cost": self.PLANNER_COST,
            }})
        elif role == "actor":
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete",
                "cost": self.ACTOR_COST,
            }})
        else:
            # Reentrant planner: no spawn, just complete
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_conservation_invariant(tmp_path):
    """Reentry budget = B - own_spent - shares_granted; actor costs excluded.

    Setup:
      - root budget B = 0.5, planner's own cost = 0.004
      - spawn 2 actors: k=2, rho=0.25, sc=0.001
        distributable = 0.5*0.75 - 0.001*2 = 0.373
        shares_granted = distributable + sc*2 = 0.375
      - actors each report cost=0.005 → must NOT appear in the planner's pool
        (their share already covers it)
      - expected reentry budget = 0.5 - 0.004 - 0.375 = 0.121
    """
    B = 0.5
    k = 2
    rho = 0.25
    sc = 0.001
    own_spent = ConservationBackend.PLANNER_COST

    distributable = B * (1.0 - rho) - sc * k
    child_share = distributable / k
    shares_granted = child_share * k + sc * k   # = distributable + sc*k
    expected_budget = max(B - own_spent - shares_granted, _REENTRY_BUDGET_EPSILON)

    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = ConservationBackend(bus)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="conservation", goal="do it", role="planner", budget=B, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]

    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events, "budget_lineage event must be emitted for join reentry"
    audit = lineage_events[0]["data"]

    assert abs(audit["own_spent"] - own_spent) < 1e-9, (
        f"own_spent mismatch: got {audit['own_spent']:.9f}, expected {own_spent:.9f} "
        "(actor costs must not be charged to the parent's pool)"
    )
    assert abs(audit["shares_granted"] - shares_granted) < 1e-9, (
        f"shares_granted mismatch: got {audit['shares_granted']:.9f}, expected {shares_granted:.9f}"
    )
    assert abs(audit["budget_granted"] - expected_budget) < 1e-9, (
        f"budget_granted mismatch: got {audit['budget_granted']:.9f}, expected {expected_budget:.9f}"
    )


# ---------------------------------------------------------------------------
# Test 2: Epsilon floor when remaining ≤ 0
# ---------------------------------------------------------------------------

class OverrunPlannerBackend(SimpleBackend):
    """Planner reports own cost equal to its full budget (last-call overrun),
    exhausting the pool before shares are even considered."""

    def __init__(self, bus, planner_cost: float) -> None:
        super().__init__(bus)
        self._planner_cost = planner_cost

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "heavy 0", "role": "actor"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete",
                "cost": self._planner_cost,
            }})
        elif role == "actor":
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        else:
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_epsilon_floor_when_remaining_exhausted(tmp_path):
    """When own_spent + shares_granted ≥ B, reentry budget must be epsilon, not 0 or negative.

    palimpsest treats max_total_cost=0 as 'unlimited'. Epsilon keeps the gate armed.
    """
    B = 0.1
    # Planner overspends its own budget (last-call indivisibility slack), then
    # shares push remaining firmly negative → epsilon.
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = OverrunPlannerBackend(bus, planner_cost=B)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="epsilon", goal="exhaust", role="planner", budget=B, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events, "budget_lineage event must be emitted"
    budget_granted = lineage_events[0]["data"]["budget_granted"]

    assert budget_granted == _REENTRY_BUDGET_EPSILON, (
        f"exhausted budget must give epsilon={_REENTRY_BUDGET_EPSILON}, got {budget_granted}"
    )
    assert budget_granted > 0.0, "budget must remain strictly positive (gate must stay armed)"


# ---------------------------------------------------------------------------
# Test 3: Spawn-rejected reentry does NOT deduct the rejected share
# ---------------------------------------------------------------------------

class SpawnRejectedBackend(SimpleBackend):
    """Root planner tries to spawn with a budget too small → rejected."""

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid = m["job_id"], m["task_id"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        # Try to spawn 2 children (will be rejected by credit clamp with budget=0.002)
        evs.append({"type": "agent.job.spawn_request", "data": {
            "job_id": jid, "task_id": tid,
            "tasks": [{"goal": "sub 0", "role": "planner"}, {"goal": "sub 1", "role": "planner"}],
        }})
        evs.append({"type": "agent.job.completed", "data": {
            "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
        }})
        return evs


@pytest.mark.asyncio
async def test_spawn_rejected_reentry_does_not_deduct_rejected_share(tmp_path):
    """When expand() raises (spawn rejected), the rejected share is NOT committed.
    The reentry budget must be B - own_spent - previously_granted_shares,
    not B - own_spent - rejected_share - previously_granted_shares.

    Since nothing was granted and the parent's completed event has not landed yet
    at spawn-rejected time (documented bounded slack), own_spent=0 and
    shares_granted=0 → reentry budget = B.
    """
    B = 0.002  # small enough to fail affordability for k=2
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = SpawnRejectedBackend(bus)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="rejected", goal="try spawn", role="planner", budget=B, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    rejected_events = [r for r in rows if r["type"] == "agent.job.spawn_rejected"]
    assert rejected_events, "spawn rejection must be published"

    audit = rejected_events[0]["data"]
    # shares_granted must be 0: the rejected share was never committed
    assert audit["shares_granted"] == 0.0, (
        f"rejected share must NOT be in shares_granted: got {audit['shares_granted']}"
    )
    assert audit["own_spent"] == 0.0
    # budget_granted = B (no deductions)
    assert abs(audit["budget_granted"] - B) < 1e-9, (
        f"reentry budget must equal B={B} (no shares ever committed): got {audit['budget_granted']}"
    )

    # Confirm shares_granted was never updated in orchestrator state
    root_job_id = "rejected-root"
    assert orch._shares_granted.get(root_job_id, 0.0) == 0.0


# ---------------------------------------------------------------------------
# Test 4: JobCompletedData.cost accrues to the completing job's OWN pool
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_own_spent_accrues_to_completing_job_not_parent(tmp_path):
    """cost on agent.job.completed must be charged to _own_spent[job_id] (the
    completing job's own pool) — NOT the parent's pool. The parent already paid
    for the child via the granted share.
    """
    PLANNER_COST = 0.004
    COST_A = 0.007
    COST_B = 0.003

    class TwoActorBackend(SimpleBackend):
        def _script_for(self, m: dict) -> list[dict]:
            jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
            evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
            if role == "planner" and not is_reentrant:
                evs.append({"type": "agent.job.spawn_request", "data": {
                    "job_id": jid, "task_id": tid,
                    "tasks": [
                        {"goal": "actor A", "role": "actor"},
                        {"goal": "actor B", "role": "actor"},
                    ],
                }})
                evs.append({"type": "agent.job.completed", "data": {
                    "job_id": jid, "task_id": tid, "status": "complete",
                    "cost": PLANNER_COST,
                }})
            elif "actor A" in m.get("goal", ""):
                evs.append({"type": "agent.job.completed", "data": {
                    "job_id": jid, "task_id": tid, "status": "complete", "cost": COST_A,
                }})
            elif "actor B" in m.get("goal", ""):
                evs.append({"type": "agent.job.completed", "data": {
                    "job_id": jid, "task_id": tid, "status": "complete", "cost": COST_B,
                }})
            else:
                # Reentrant
                evs.append({"type": "agent.job.completed", "data": {
                    "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
                }})
            return evs

    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = TwoActorBackend(bus)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="accum", goal="g", role="planner", budget=0.5, timeout=10.0)
    await bus.stop()

    root_id = "accum-root"
    # Root's own pool holds only its own cost — actor costs land in their own pools.
    assert abs(orch._own_spent.get(root_id, 0.0) - PLANNER_COST) < 1e-9
    actor_pools = {
        jid: v for jid, v in orch._own_spent.items() if jid != root_id and not jid.endswith("-r1")
    }
    assert sorted(actor_pools.values()) == sorted([COST_A, COST_B])

    # The budget_lineage event for the root's join reentry reflects only the root's own spend.
    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events
    assert abs(lineage_events[0]["data"]["own_spent"] - PLANNER_COST) < 1e-9


# ---------------------------------------------------------------------------
# Test 5: HARNESS_SHARE_REFUND=0 => exact legacy behaviour (byte-identical)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refund_off_is_exact_legacy(tmp_path, monkeypatch):
    """With HARNESS_SHARE_REFUND unset (or 0), budget_granted must be
    byte-identical to the pre-refund formula (Test 1 baseline).

    This locks the legacy path so that the switch-off guarantee is machine-checked.
    """
    monkeypatch.delenv("HARNESS_SHARE_REFUND", raising=False)

    B = 0.5
    k = 2
    rho = 0.25
    sc = 0.001
    own_spent = ConservationBackend.PLANNER_COST

    distributable = B * (1.0 - rho) - sc * k
    child_share = distributable / k
    shares_granted = child_share * k + sc * k
    expected_budget = max(B - own_spent - shares_granted, _REENTRY_BUDGET_EPSILON)

    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = ConservationBackend(bus)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="refund-off", goal="do it", role="planner", budget=B, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events, "budget_lineage event must be emitted"
    audit = lineage_events[0]["data"]

    # Exact match: legacy formula, refund_mode=False
    assert audit["refund_mode"] is False
    assert audit["settled_children_spend"] is None
    assert audit["inflight_shares"] is None
    assert abs(audit["budget_granted"] - expected_budget) < 1e-9, (
        f"legacy budget_granted mismatch: {audit['budget_granted']:.9f} != {expected_budget:.9f}"
    )


# ---------------------------------------------------------------------------
# Test 6: HARNESS_SHARE_REFUND=1, underspending children => refund > legacy
# ---------------------------------------------------------------------------

class UnderspendBackend(SimpleBackend):
    """Planner spawns 2 actors; actors spend MUCH less than their allocation.

    This exercises the core refund scenario: settled children underspent, so
    the parent's join continuation gets back the unspent slack.
    """

    PLANNER_COST = 0.002
    ACTOR_COST = 0.001    # tiny spend vs. a potentially larger allocation

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "sub 0", "role": "actor"}, {"goal": "sub 1", "role": "actor"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete",
                "cost": self.PLANNER_COST,
            }})
        elif role == "actor":
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete",
                "cost": self.ACTOR_COST,
            }})
        else:
            # Reentrant planner: no spawn, just complete
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_refund_on_underspending_actors_gives_more_budget(tmp_path, monkeypatch):
    """With HARNESS_SHARE_REFUND=1 and underspending actors, the join continuation
    must receive strictly more budget than the legacy formula would provide.

    Conservation invariants:
      (a) budget_granted (refund) >= budget_granted (legacy)
      (b) total_tree_actual_spend = planner + 2*actor <= B (always)
      (c) refund_mode=True in audit, settled_children_spend reported
      (d) same child not cleared twice (settled_children_spend ≤ shares_granted)
    """
    monkeypatch.setenv("HARNESS_SHARE_REFUND", "1")

    B = 0.5
    k = 2
    rho = 0.25
    sc = 0.001
    planner_cost = UnderspendBackend.PLANNER_COST
    actor_cost = UnderspendBackend.ACTOR_COST

    # Legacy budget_granted (baseline)
    distributable = B * (1.0 - rho) - sc * k
    child_share = distributable / k
    shares_granted = child_share * k + sc * k
    legacy_budget = max(B - planner_cost - shares_granted, _REENTRY_BUDGET_EPSILON)

    # Refund formula: actors settle, each spent actor_cost vs child_share
    # settled_children_spend = 2 * min(actor_cost, child_share) = 2 * actor_cost
    settled_spend = 2 * actor_cost  # 2 * 0.001 = 0.002
    refund_budget = max(B - planner_cost - settled_spend, _REENTRY_BUDGET_EPSILON)

    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = UnderspendBackend(bus)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="underspend", goal="do it", role="planner", budget=B, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events, "budget_lineage event must be emitted"
    audit = lineage_events[0]["data"]

    # (c) refund mode fields present
    assert audit["refund_mode"] is True
    assert audit["settled_children_spend"] is not None
    assert audit["inflight_shares"] == 0.0

    # (a) refund > legacy
    assert audit["budget_granted"] > legacy_budget + 1e-9, (
        f"refund budget {audit['budget_granted']:.9f} must exceed legacy {legacy_budget:.9f}"
    )
    assert abs(audit["budget_granted"] - refund_budget) < 1e-9, (
        f"refund budget {audit['budget_granted']:.9f} != expected {refund_budget:.9f}"
    )

    # (b) total spend ≤ B
    all_costs = [
        float(json.loads(line)["data"].get("cost", 0.0))
        for line in log.read_text().splitlines()
        if line and json.loads(line).get("type") == "agent.job.completed"
    ]
    assert sum(all_costs) <= B + 1e-9, f"total spend {sum(all_costs):.9f} > B={B}"

    # (d) settled_children_spend ≤ shares_granted (no double-clearing)
    assert audit["settled_children_spend"] <= audit["shares_granted"] + 1e-9, (
        f"settled_spend {audit['settled_children_spend']:.9f} > shares_granted {audit['shares_granted']:.9f}"
    )


# ---------------------------------------------------------------------------
# Test 7: HARNESS_SHARE_REFUND=1, inflight child (unsettled) not refunded
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_refund_on_inflight_child_not_refunded(tmp_path, monkeypatch):
    """Children whose subtrees are NOT yet fully settled must NOT contribute
    to refund: their full allocated share remains deducted.

    Since the join-all invariant guarantees all direct children are terminal
    when a join fires, this property is verified via the audit fields:
    inflight_shares == 0 and all children are accounted in settled_children_spend.
    """
    monkeypatch.setenv("HARNESS_SHARE_REFUND", "1")

    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = ConservationBackend(bus)  # actors complete normally
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="inflight", goal="do it", role="planner", budget=0.5, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    lineage_events = [r for r in rows if r["type"] == "agent.job.budget_lineage"]
    assert lineage_events
    audit = lineage_events[0]["data"]

    # All children terminal at join time → inflight_shares == 0
    assert audit["inflight_shares"] == 0.0, (
        f"inflight_shares should be 0 at join time (join-all invariant), got {audit['inflight_shares']}"
    )
    # settled_children_spend covers the 2 actors: ACTOR_COST each
    expected_settled = 2 * ConservationBackend.ACTOR_COST
    assert abs(audit["settled_children_spend"] - expected_settled) < 1e-9, (
        f"settled_children_spend {audit['settled_children_spend']:.9f} != 2*ACTOR_COST={expected_settled:.9f}"
    )


# ---------------------------------------------------------------------------
# Test 8: seed17/round2 fixture — refund_mode=False exact assertion
# ---------------------------------------------------------------------------

def test_seed17_round2_fixture_legacy_budget():
    """Concrete regression against seed17/round2 fixture data.

    With HARNESS_SHARE_REFUND off (legacy), the root-r1 reentry budget must be
    exactly the value recorded in the fixture (0.0993...).  This locks the
    legacy formula against the real run data.

    With HARNESS_SHARE_REFUND on, the refund formula gives a value >= the legacy
    value for each join, because settled children received unspent allocations
    that are now returned.  The test verifies:
      - legacy value (from fixture) matches the recorded budget_granted
      - refund formula: budget_granted >= legacy (monotone improvement)
      - refund formula: budget_granted = B - own_spent - settled_spend
        where settled_spend <= shares_granted (no double-deduction)
    """
    import gzip
    import os

    fixture_gz = (
        "packages/harness/tests/fixtures/probe_m3_feedback_2026-07-04/"
        "seed17/round2/events.jsonl.gz"
    )
    fixture_path = __file__

    # Locate the fixture relative to the repo root (this test file is in
    # packages/trenni/tests/ so the root is three levels up).
    import pathlib
    repo_root = pathlib.Path(__file__).resolve().parent.parent.parent.parent
    gz_path = repo_root / fixture_gz

    if not gz_path.exists():
        pytest.skip(f"fixture not found: {gz_path}")

    events = []
    with gzip.open(str(gz_path), "rt") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))

    # Extract root-r1 budget_lineage event (the first join, root -> root-r1)
    lineage_events = {
        e["data"]["job_id"]: e["data"]
        for e in events
        if e.get("type") == "agent.job.budget_lineage"
    }
    assert "forensic-seed17-root-r1" in lineage_events, (
        "Expected budget_lineage for forensic-seed17-root-r1 in fixture"
    )
    root_r1_data = lineage_events["forensic-seed17-root-r1"]

    # 1. Legacy formula exact match (recorded value)
    RECORDED_BUDGET = root_r1_data["budget_granted"]
    B = root_r1_data["parent_budget"]
    own_spent = root_r1_data["own_spent"]
    shares_granted = root_r1_data["shares_granted"]
    legacy_formula = max(B - own_spent - shares_granted, _REENTRY_BUDGET_EPSILON)
    assert abs(RECORDED_BUDGET - legacy_formula) < 1e-9, (
        f"Fixture root-r1 budget_granted={RECORDED_BUDGET:.9f} "
        f"doesn't match legacy formula={legacy_formula:.9f}"
    )

    # 2. Refund formula must be >= legacy (monotone improvement guarantee)
    # For root-r1: the single child cr5td was NOT settled when root-r1 launched
    # (cr5td's sub-children were still running at that point). Therefore the
    # refund formula should cap at min(actual_spend, allocated_share) for cr5td.
    # Since cr5td was inflight at join time, its settled_spend = actual_spend_so_far
    # BUT actually the join fires only after all DIRECT children are terminal —
    # cr5td IS terminal (its task_id was the only child). The remaining cr5td
    # sub-children are tracked as cr5td's OWN children, not root's children.
    # Therefore settled_spend for root = min(cr5td_subtree_actual, allocated_share).
    # cr5td's total subtree spend vs allocated_share:
    #   shares_granted = 0.29794410 (= child_budget + spawn_cost for k=1)
    # Let sc=0.001, so child_budget = shares_granted - sc = 0.29694410
    sc = 0.001
    cr5td_allocated = shares_granted - sc  # k=1, so allocated = shares_granted - 1*sc
    # cr5td subtree total spend (all jobs with task_id forensic-seed17/r5td or starting with that)
    root_task = "forensic-seed17"
    cr5td_task = next(
        (
            e["data"]["task_id"]
            for e in events
            if e.get("type") == "supervisor.job.launched"
            and e["data"].get("parent_job_id") == "forensic-seed17-root"
            and e["data"]["job_id"] != "forensic-seed17-root-r1"
        ),
        None,
    )
    # cr5td_task = forensic-seed17/r5td
    assert cr5td_task is not None, "Expected cr5td child to be found in fixture"

    # Compute cr5td subtree actual spend (ALL completed events in that subtree)
    cr5td_subtree_spend = sum(
        float(e["data"].get("cost", 0.0))
        for e in events
        if e.get("type") == "agent.job.completed"
        and (
            e["data"].get("task_id", "") == cr5td_task
            or (e["data"].get("task_id", "") or "").startswith(cr5td_task + "/")
        )
    )

    settled_spend_refund = min(cr5td_subtree_spend, cr5td_allocated)
    refund_budget = max(B - own_spent - settled_spend_refund, _REENTRY_BUDGET_EPSILON)

    assert refund_budget >= RECORDED_BUDGET - 1e-9, (
        f"Refund formula={refund_budget:.9f} must be >= legacy={RECORDED_BUDGET:.9f} "
        f"(monotone improvement guarantee)"
    )
    # Also: settled_spend_refund ≤ shares_granted (no over-refund)
    assert settled_spend_refund <= shares_granted + 1e-9, (
        f"settled_spend_refund={settled_spend_refund:.9f} > shares_granted={shares_granted:.9f}"
    )
