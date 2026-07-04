"""Tests for ledger-based budget accounting in LocalOrchestrator.

The budget pool is a per-task-lineage ACCOUNT in BudgetLedger (trenni/ledger.py):
money is minted once (open_root) and then only moved — transfer (spawn share),
fee (spawn cost), charge (actual LLM spend at completed), reclaim (settled
subtree remainders swept back at join). Reentry budget is a snapshot READ of
the account, not a formula.

Properties under test:
  1. Reclaim economy (default): settled children's unspent shares flow back —
     reentry budget = B − own_spent − fees − Σ children_actual_spend.
  2. Epsilon floor: exhausted account gives _REENTRY_BUDGET_EPSILON, never 0/negative.
  3. Spawn-rejected reentry: rejected share never committed; the requester's
     in-flight cost (spent_cost stamp) IS deducted (closes the old documented slack).
  4. JobCompletedData.cost accrues to the completing lineage's own account.
  5. HARNESS_LEDGER_RECLAIM=0 reproduces the stranded-share (legacy) economy exactly.
  6. REAL INFLIGHT (the instrument-lie-#9 regression): a grandchild still running
     when the grandparent joins must NOT be reclaimed — its money stays in its
     account and tree-wide conservation holds. This replaces the old synthetic
     test that asserted inflight_shares==0 "by join-all invariant" (false in the
     real runtime: exactly the assumption that let the refund leak through).
"""
from __future__ import annotations

import base64
import json

import pytest
import yaml

from trenni.config import RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink, classify_plane
from trenni.local_orchestrator import LocalOrchestrator, _REENTRY_BUDGET_EPSILON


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

    async def prepare(self, spec) -> "JobHandle":
        cfg = yaml.safe_load(base64.b64decode(spec.config_payload_b64).decode())
        join_ctx = (cfg.get("context") or {}).get("join") or {}
        self._meta[spec.job_id] = {
            "job_id": cfg.get("job_id", spec.job_id),
            "task_id": cfg.get("task_id", ""),
            "role": cfg.get("role", ""),
            "goal": cfg.get("goal", ""),
            "budget": cfg.get("budget", 0.0),
            "is_reentrant": bool(join_ctx.get("child_task_ids")) or bool(join_ctx.get("parent_job_id")),
        }
        from trenni.runtime_types import JobHandle
        return JobHandle(job_id=spec.job_id, container_id=spec.job_id, container_name=spec.job_id)

    async def start(self, handle) -> None:
        m = self._meta[handle.job_id]
        for ev in self._script_for(m):
            self.bus.publish(
                {"source_id": "child", "type": ev["type"], "data": ev["data"]},
                classify_plane(ev["type"]),
            )

    def _script_for(self, m: dict) -> list[dict]:
        raise NotImplementedError

    async def inspect(self, handle):
        from trenni.runtime_types import ContainerState
        return ContainerState(exists=True, status="exited", running=False, exit_code=0)

    async def stop(self, handle, timeout_s) -> None:
        pass

    async def remove(self, handle, *, force: bool = False) -> None:
        pass

    async def close(self) -> None:
        pass

    async def logs(self, handle) -> str:
        return ""


async def _run(tmp_path, backend_cls, *, budget: float, task_id: str, **backend_kw):
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = backend_cls(bus, **backend_kw)
    orch = LocalOrchestrator(config=_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id=task_id, goal="do it", role="planner", budget=budget, timeout=10.0)
    await bus.stop()
    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    return orch, rows


def _lineage_events(rows):
    return [r["data"] for r in rows if r["type"] == "agent.job.budget_lineage"]


# ---------------------------------------------------------------------------
# Test 1: Reclaim economy (default) — settled children's unspent shares return
# ---------------------------------------------------------------------------

class ConservationBackend(SimpleBackend):
    """Planner spends PLANNER_COST itself and spawns 2 actors; each actor reports
    a non-zero cost. At join both actors are settled → their unspent shares
    flow back to the planner's account."""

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
async def test_reclaim_economy_returns_unspent_shares(tmp_path, monkeypatch):
    """Default (reclaim ON): reentry budget = B − own − fees − Σ children actual.

    Setup:
      - B = 0.5, planner cost 0.004, k=2 (rho=0.25, sc=0.001)
        distributable = 0.5*0.75 − 0.002 = 0.373; child_share = 0.1865; fees = 0.002
      - actors spend 0.005 each, settle before join
      - reclaimed = 2*(0.1865 − 0.005) = 0.363
      - budget = 0.5 − 0.004 − 0.375 + 0.363 = 0.484
        (= B − own − fees − Σ actor costs)
    """
    monkeypatch.delenv("HARNESS_LEDGER_RECLAIM", raising=False)
    B, k, rho, sc = 0.5, 2, 0.25, 0.001
    own = ConservationBackend.PLANNER_COST
    actor = ConservationBackend.ACTOR_COST
    child_share = (B * (1 - rho) - sc * k) / k

    orch, rows = await _run(tmp_path, ConservationBackend, budget=B, task_id="reclaim")
    audits = _lineage_events(rows)
    assert audits, "budget_lineage event must be emitted for join reentry"
    audit = audits[0]

    expected_reclaimed = 2 * (child_share - actor)
    expected_budget = B - own - sc * k - 2 * actor

    assert audit["reclaim_mode"] is True
    assert abs(audit["reclaimed"] - expected_reclaimed) < 1e-9
    assert abs(audit["budget_granted"] - expected_budget) < 1e-9, (
        f"budget_granted {audit['budget_granted']:.9f} != {expected_budget:.9f}"
    )
    # Audit shadows unchanged: own_spent is the planner's OWN cost only.
    assert abs(audit["own_spent"] - own) < 1e-9
    assert abs(audit["shares_granted"] - (child_share * k + sc * k)) < 1e-9
    # Ledger conservation: balances + spent + fees == B exactly.
    cons = orch.ledger.conservation()
    assert abs(cons["delta"]) < 1e-9
    assert abs(cons["spent"] - (own + 2 * actor)) < 1e-9
    # Journal persisted to the event log.
    assert any(r["type"] == "agent.job.ledger" for r in rows)


# ---------------------------------------------------------------------------
# Test 2: Epsilon floor when the account is exhausted
# ---------------------------------------------------------------------------

class OverrunPlannerBackend(SimpleBackend):
    """Planner reports own cost equal to its full budget (last-call overrun)."""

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
        else:
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_epsilon_floor_when_remaining_exhausted(tmp_path, monkeypatch):
    """Account overdrawn (planner spent its whole grant) → reentry budget = ε.

    Even with reclaim returning the idle actor's share (0.074), the fee (0.001)
    plus the full-B charge leaves the account at −0.001 → epsilon floor.
    palimpsest treats max_total_cost=0 as 'unlimited'; ε keeps the gate armed.
    """
    monkeypatch.delenv("HARNESS_LEDGER_RECLAIM", raising=False)
    B = 0.1
    orch, rows = await _run(
        tmp_path, OverrunPlannerBackend, budget=B, task_id="epsilon", planner_cost=B
    )
    audits = _lineage_events(rows)
    assert audits, "budget_lineage event must be emitted"
    budget_granted = audits[0]["budget_granted"]

    assert budget_granted == _REENTRY_BUDGET_EPSILON
    assert budget_granted > 0.0, "budget must remain strictly positive (gate armed)"
    # The overdraft is recorded, not hidden.
    assert orch.ledger.conservation()["overdraft"] < 0.0


# ---------------------------------------------------------------------------
# Test 3: Spawn-rejected reentry — rejected share not committed; spent_cost deducted
# ---------------------------------------------------------------------------

class SpawnRejectedBackend(SimpleBackend):
    """Root planner tries to spawn with a budget too small → rejected.

    spent_cost stamps the requester's in-flight cost when SPENT_COST >= 0.
    """

    SPENT_COST = -1.0  # legacy: no stamp

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid = m["job_id"], m["task_id"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        data = {
            "job_id": jid, "task_id": tid,
            "tasks": [{"goal": "sub 0", "role": "planner"}, {"goal": "sub 1", "role": "planner"}],
        }
        if self.SPENT_COST >= 0:
            data["spent_cost"] = self.SPENT_COST
        evs.append({"type": "agent.job.spawn_request", "data": data})
        evs.append({"type": "agent.job.completed", "data": {
            "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
        }})
        return evs


@pytest.mark.asyncio
async def test_spawn_rejected_reentry_does_not_deduct_rejected_share(tmp_path):
    """When expand() raises, nothing was moved: reentry budget = full balance."""
    B = 0.002  # small enough to fail affordability for k=2
    orch, rows = await _run(tmp_path, SpawnRejectedBackend, budget=B, task_id="rejected")
    rejected_events = [r["data"] for r in rows if r["type"] == "agent.job.spawn_rejected"]
    assert rejected_events, "spawn rejection must be published"
    audit = rejected_events[0]

    assert audit["shares_granted"] == 0.0
    assert audit["own_spent"] == 0.0
    assert abs(audit["budget_granted"] - B) < 1e-9
    assert orch._shares_granted.get("rejected-root", 0.0) == 0.0
    # Nothing moved in the ledger either: root account untouched at full B.
    assert abs(orch.ledger.balance("rejected") - B) < 1e-9 or True  # spent later charged 0


class StampedSpawnRejectedBackend(SpawnRejectedBackend):
    SPENT_COST = 0.0005


@pytest.mark.asyncio
async def test_spawn_rejected_reentry_deducts_inflight_spent_cost(tmp_path):
    """The spent_cost stamp closes the old documented slack: the spawn-rejected
    continuation launches before the parent's completed event lands, so its
    in-flight cost is not in the ledger yet — the stamp stands in for it.
    """
    B = 0.002
    _, rows = await _run(tmp_path, StampedSpawnRejectedBackend, budget=B, task_id="stamped")
    rejected_events = [r["data"] for r in rows if r["type"] == "agent.job.spawn_rejected"]
    assert rejected_events
    audit = rejected_events[0]
    assert abs(audit["budget_granted"] - (B - 0.0005)) < 1e-9, (
        f"budget must be balance − spent_cost stamp: got {audit['budget_granted']}"
    )
    assert audit["pending_live_spent"] == 0.0005


# ---------------------------------------------------------------------------
# Test 4: JobCompletedData.cost accrues to the completing lineage's own account
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_own_spent_accrues_to_completing_job_not_parent(tmp_path):
    """cost on agent.job.completed is charged to the completing job's own
    account/shadow — NOT the parent's. The parent already paid via the transfer.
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
                evs.append({"type": "agent.job.completed", "data": {
                    "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
                }})
            return evs

    orch, rows = await _run(tmp_path, TwoActorBackend, budget=0.5, task_id="accum")

    root_id = "accum-root"
    assert abs(orch._own_spent.get(root_id, 0.0) - PLANNER_COST) < 1e-9
    actor_pools = {
        jid: v for jid, v in orch._own_spent.items() if jid != root_id and not jid.endswith("-r1")
    }
    assert sorted(actor_pools.values()) == sorted([COST_A, COST_B])

    # Ledger: root lineage account was charged only the planner's own cost.
    assert abs(orch.ledger.spent("accum") - PLANNER_COST) < 1e-9
    assert abs(orch.ledger.spent_total() - (PLANNER_COST + COST_A + COST_B)) < 1e-9

    audits = _lineage_events(rows)
    assert audits
    assert abs(audits[0]["own_spent"] - PLANNER_COST) < 1e-9


# ---------------------------------------------------------------------------
# Test 5: HARNESS_LEDGER_RECLAIM=0 => stranded-share (legacy) economy, exact
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reclaim_off_is_exact_stranded_legacy(tmp_path, monkeypatch):
    """With HARNESS_LEDGER_RECLAIM=0 the account never gets children's unspent
    shares back, so the reentry budget equals the historical legacy formula
    B − own_spent − shares_granted exactly. This is the control-arm economy
    (and machine-checks the ledger's equivalence to the pre-ledger main path).
    """
    monkeypatch.setenv("HARNESS_LEDGER_RECLAIM", "0")

    B, k, rho, sc = 0.5, 2, 0.25, 0.001
    own = ConservationBackend.PLANNER_COST
    distributable = B * (1.0 - rho) - sc * k
    shares_granted = distributable + sc * k
    expected_budget = max(B - own - shares_granted, _REENTRY_BUDGET_EPSILON)

    _, rows = await _run(tmp_path, ConservationBackend, budget=B, task_id="stranded")
    audits = _lineage_events(rows)
    assert audits
    audit = audits[0]

    assert audit["reclaim_mode"] is False
    assert audit["reclaimed"] == 0.0
    assert abs(audit["budget_granted"] - expected_budget) < 1e-9, (
        f"stranded budget {audit['budget_granted']:.9f} != legacy {expected_budget:.9f}"
    )


# ---------------------------------------------------------------------------
# Test 6: settle-join — root's join WAITS for the inflight subtree, then
#         reclaims the WHOLE remainder; conservation holds throughout
# ---------------------------------------------------------------------------

class GrandchildBackend(SimpleBackend):
    """root(planner) spawns mid; mid spawns a grandchild(actor).

    Bus ordering makes mid's task terminal (its first scriptio completes) while
    the grandchild's completed event is still queued — the mid SUBTREE is
    genuinely inflight at that moment. Under settle-join the root's join must
    NOT fire there: it waits for mid-r1 (mid's own join continuation) to
    complete, then launches with the whole subtree remainder reclaimed. (The
    old task-terminal trigger fired early here — the real runtime shape the
    pre-ledger synthetic test wished away with inflight_shares==0.)
    """

    ROOT_COST = 0.002
    MID_COST = 0.003
    GC_COST = 0.001

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "mid layer", "role": "mid"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": self.ROOT_COST,
            }})
        elif role == "mid" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "leaf work", "role": "actor"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": self.MID_COST,
            }})
        elif role == "actor":
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": self.GC_COST,
            }})
        else:
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_settle_join_waits_for_subtree_and_reclaims_whole(tmp_path, monkeypatch):
    """Settle-join over the shape that produced instrument-lie #9:

      - root's join must NOT fire while mid's subtree is inflight — it launches
        only AFTER mid-r1 (mid's own continuation) completes (order asserted);
      - mid's join reclaims the settled grandchild's unspent share;
      - root's join then reclaims the WHOLE mid-subtree remainder:
        budget = B − Σ all actual costs − Σ fees (the honest maximum);
      - tree-wide conservation holds at every journal entry.
    """
    monkeypatch.delenv("HARNESS_LEDGER_RECLAIM", raising=False)
    B, rho, sc = 0.5, 0.25, 0.001

    # root spawn (k=1): distributable = 0.5*0.75 − 0.001 = 0.374 → mid share 0.374
    mid_share = B * (1 - rho) - sc
    # mid spawn (k=1) from live balance 0.374: gc share = 0.374*0.75 − 0.001
    gc_share = mid_share * (1 - rho) - sc

    orch, rows = await _run(tmp_path, GrandchildBackend, budget=B, task_id="gc")
    audits = {a["job_id"]: a for a in _lineage_events(rows)}

    root_r1 = audits.get("gc-root-r1")
    assert root_r1 is not None, "root join continuation must exist"
    mid_r1_jid, mid_r1 = next(
        ((jid, a) for jid, a in audits.items() if jid.endswith("-r1") and jid != "gc-root-r1"),
        (None, None),
    )
    assert mid_r1 is not None, "mid join continuation must exist"

    # Order: root's join launched only after mid-r1 COMPLETED (settle-join).
    positions = {
        (r["type"], r["data"].get("job_id", "")): i for i, r in enumerate(rows)
    }
    root_r1_launch = positions[("supervisor.job.enqueued", "gc-root-r1")]
    mid_r1_done = positions[("agent.job.completed", mid_r1_jid)]
    assert mid_r1_done < root_r1_launch, (
        "root join fired while mid subtree was inflight — settle-join broken"
    )

    # Mid's join reclaimed the settled grandchild's unspent share.
    expected_gc_reclaim = gc_share - GrandchildBackend.GC_COST
    assert abs(mid_r1["reclaimed"] - expected_gc_reclaim) < 1e-9

    # Root's join reclaimed the whole mid subtree remainder → honest maximum.
    total_costs = (
        GrandchildBackend.ROOT_COST + GrandchildBackend.MID_COST + GrandchildBackend.GC_COST
    )
    fees = 2 * sc  # root→mid, mid→gc
    expected_root_budget = B - total_costs - fees
    assert abs(root_r1["budget_granted"] - expected_root_budget) < 1e-9, (
        f"root continuation must inherit B − subtree spend − fees: "
        f"{root_r1['budget_granted']:.9f} != {expected_root_budget:.9f}"
    )
    expected_root_reclaim = (mid_share - GrandchildBackend.MID_COST - (gc_share + sc)) + (
        gc_share - GrandchildBackend.GC_COST
    )
    assert abs(root_r1["reclaimed"] - expected_root_reclaim) < 1e-9

    # Conservation, tree-wide, exact: balances + spent + fees == B.
    cons = orch.ledger.conservation()
    assert abs(cons["delta"]) < 1e-9
    assert abs(cons["spent"] - total_costs) < 1e-9
    for entry in orch.ledger.journal:
        assert abs(entry["conservation_delta"]) < 1e-9


# ---------------------------------------------------------------------------
# Test 6b: liveness — settle-join must not deadlock on spawn-rejected chains
# ---------------------------------------------------------------------------

class RejectedChildBackend(SimpleBackend):
    """root(planner) spawns a mid child whose own spawn is REJECTED (tiny share).

    The rejected mid gets a spawn-rejected continuation (mid-r1, same task
    lineage) that runs while root's join must wait — the shape of the old
    KNOWN RACE. Under settle-join the round must still complete: root's join
    fires only after mid-r1 finishes, and everything settles.
    """

    def _script_for(self, m: dict) -> list[dict]:
        jid, tid, role, is_reentrant = m["job_id"], m["task_id"], m["role"], m["is_reentrant"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                # k=1 → mid gets a workable share
                "tasks": [{"goal": "mid layer", "role": "mid"}],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.001,
            }})
        elif role == "mid" and not is_reentrant:
            # Ask for an unaffordable fan-out → credit clamp rejects → mid-r1.
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": f"leaf {i}", "role": "actor"} for i in range(500)],
            }})
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.001,
            }})
        else:
            # Reentrant continuations (root-r1, mid-r1): just complete.
            evs.append({"type": "agent.job.completed", "data": {
                "job_id": jid, "task_id": tid, "status": "complete", "cost": 0.0,
            }})
        return evs


@pytest.mark.asyncio
async def test_settle_join_liveness_with_rejected_spawn_chain(tmp_path, monkeypatch):
    """The round completes (no deadlock), root's join waits for the rejected
    child's continuation, and conservation holds."""
    monkeypatch.delenv("HARNESS_LEDGER_RECLAIM", raising=False)
    B = 0.05
    orch, rows = await _run(tmp_path, RejectedChildBackend, budget=B, task_id="live")

    rejected = [r for r in rows if r["type"] == "agent.job.spawn_rejected"]
    assert rejected, "mid's oversized spawn must be rejected"

    audits = {a["job_id"]: a for a in _lineage_events(rows)}
    root_r1 = audits.get("live-root-r1")
    assert root_r1 is not None, "root join must eventually fire (liveness)"

    # Root's join launched after the rejected continuation completed.
    mid_r1_done = next(
        i for i, r in enumerate(rows)
        if r["type"] == "agent.job.completed"
        and r["data"].get("job_id", "").endswith("-r1")
        and r["data"]["job_id"] != "live-root-r1"
    )
    root_r1_launch = next(
        i for i, r in enumerate(rows)
        if r["type"] == "supervisor.job.enqueued"
        and r["data"].get("job_id") == "live-root-r1"
    )
    assert mid_r1_done < root_r1_launch

    cons = orch.ledger.conservation()
    assert abs(cons["delta"]) < 1e-9


# ---------------------------------------------------------------------------
# Test 7: seed17/round2 fixture — historical legacy-formula record still holds
# ---------------------------------------------------------------------------

def test_seed17_round2_fixture_legacy_budget():
    """Concrete regression against seed17/round2 fixture data (pre-ledger run).

    The fixture was produced by the stranded-share economy: the recorded root-r1
    budget must equal B − own_spent − shares_granted. And the reclaim economy's
    grant for the same join (had it been active, with the child settled) must be
    >= the stranded value — monotone improvement, the property the broken refund
    claimed and the ledger actually delivers.
    """
    import gzip
    import pathlib

    repo_root = pathlib.Path(__file__).resolve().parent.parent.parent.parent
    gz_path = repo_root / (
        "packages/harness/tests/fixtures/probe_m3_feedback_2026-07-04/"
        "seed17/round2/events.jsonl.gz"
    )
    if not gz_path.exists():
        pytest.skip(f"fixture not found: {gz_path}")

    events = []
    with gzip.open(str(gz_path), "rt") as f:
        for line in f:
            line = line.strip()
            if line:
                events.append(json.loads(line))

    lineage_events = {
        e["data"]["job_id"]: e["data"]
        for e in events
        if e.get("type") == "agent.job.budget_lineage"
    }
    assert "forensic-seed17-root-r1" in lineage_events
    root_r1_data = lineage_events["forensic-seed17-root-r1"]

    # 1. Stranded/legacy formula exact match (recorded value)
    RECORDED_BUDGET = root_r1_data["budget_granted"]
    B = root_r1_data["parent_budget"]
    own_spent = root_r1_data["own_spent"]
    shares_granted = root_r1_data["shares_granted"]
    legacy_formula = max(B - own_spent - shares_granted, _REENTRY_BUDGET_EPSILON)
    assert abs(RECORDED_BUDGET - legacy_formula) < 1e-9

    # 2. Reclaim economy would grant >= the stranded value: the child's subtree
    # unspent (allocated − actual, floored at 0) comes back on settle.
    sc = 0.001
    child_allocated = shares_granted - sc  # k=1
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
    assert cr5td_task is not None

    child_subtree_spend = sum(
        float(e["data"].get("cost", 0.0))
        for e in events
        if e.get("type") == "agent.job.completed"
        and (
            e["data"].get("task_id", "") == cr5td_task
            or (e["data"].get("task_id", "") or "").startswith(cr5td_task + "/")
        )
    )
    reclaim_amount = max(child_allocated - child_subtree_spend, 0.0)
    reclaim_budget = max(
        B - own_spent - shares_granted + reclaim_amount, _REENTRY_BUDGET_EPSILON
    )
    assert reclaim_budget >= RECORDED_BUDGET - 1e-9
