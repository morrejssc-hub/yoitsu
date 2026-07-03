"""End-to-end orchestration: one round of planner-actor (fork-join) driven by the
EventBus, using a fake backend that scripts what a palimpsest child would emit.

Verifies that SpawnHandler.expand + Scheduler + the orchestrator produce the
expected spawn-DAG in the JSONL (root planner -> 2 actors -> reentrant parent),
with the reentrant parent launching only after both actors complete, and that
parent->child edges are stamped on the supervisor.job.launched lineage events.

§11.4: The join IS the parent's next scriptio (reentrant parent).  There is no
separate join job type or AllCondition scheduling primitive; the orchestrator checks
all-children-terminal from the programmatic lineage log and launches the parent's
next scriptio with child outcomes injected.
"""

from __future__ import annotations

import base64
import json

import yaml

from trenni.config import RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink, classify_plane
from trenni.local_orchestrator import LocalOrchestrator
from trenni.runtime_types import ContainerState, JobHandle


class FakeBackend:
    """Backend double: instead of running palimpsest, it publishes the scripted
    event stream a child of the given role would emit.

    §11.4: the reentrant parent is role='planner' with no mode='join'.  The
    FakeBackend detects it by the presence of join context (job_context.join is
    non-None and has child_task_ids) in the decoded config, and emits completed
    without spawning new children so the round terminates."""

    def __init__(self, bus: EventBus, *, n_children: int = 2, fail_goals: frozenset[str] = frozenset()) -> None:
        self.bus = bus
        self._meta: dict[str, dict] = {}
        self._n_children = n_children
        self._fail_goals = fail_goals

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
            # Detect reentrant parent: same role='planner' but has join context.
            "is_reentrant": bool(join_ctx.get("child_task_ids")),
        }
        return JobHandle(job_id=spec.job_id, container_id=spec.container_name, container_name=spec.container_name)

    async def start(self, handle: JobHandle) -> None:
        m = self._meta[handle.job_id]
        for ev in self._script(m):
            self.bus.publish(
                {"source_id": "child", "type": ev["type"], "data": ev["data"]},
                classify_plane(ev["type"]),
            )

    def _script(self, m: dict) -> list[dict]:
        jid, tid, role, goal, is_reentrant = (
            m["job_id"], m["task_id"], m["role"], m["goal"], m["is_reentrant"]
        )
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        # Initial planner (not reentrant): spawn N actors.
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": f"work {i}", "role": "actor"} for i in range(self._n_children)],
            }})
        # Reentrant planner: no spawn — just complete to let the round finish.
        if goal in self._fail_goals:
            evs.append({"type": "agent.job.failed", "data": {"job_id": jid, "task_id": tid, "error": "boom"}})
        else:
            evs.append({"type": "agent.job.completed", "data": {"job_id": jid, "task_id": tid, "status": "complete"}})
        return evs

    async def inspect(self, handle) -> ContainerState:
        return ContainerState(exists=True, status="exited", running=False, exit_code=0)

    async def stop(self, handle, timeout_s) -> None:
        return None

    async def remove(self, handle, *, force: bool = False) -> None:
        return None

    async def close(self) -> None:
        return None

    async def logs(self, handle) -> str:
        return ""


def _local_config() -> TrenniConfig:
    return TrenniConfig(pasloe_url="", runtime=RuntimeConfig(kind="local"))


def test_bundle_workspace_wires_role_reader_floor(tmp_path):
    """v1-roadmap §1.2: with a bundle_workspace, the local path enforces the role
    cost envelope — spawn_handler gets a role_reader reading the real agent floor."""
    from pathlib import Path

    evo = Path(__file__).resolve().parents[2] / "experiment-evo"
    bus = EventBus(JsonlSink(tmp_path / "e.jsonl"))
    orch = LocalOrchestrator(
        config=_local_config(), backend=FakeBackend(bus), bus=bus,
        bundle_workspace=str(evo),
    )
    reader = orch.spawn_handler._role_reader
    assert reader is not None, "bundle_workspace must wire a role_reader"
    meta = reader.get_definition("agent")
    assert meta is not None and meta.min_cost == 0.002 and meta.max_cost == 0.50  # 2026-07-03: restart-point floor (writer-layer starvation fix)


def test_no_bundle_workspace_leaves_role_reader_none(tmp_path):
    """Bare orchestrator (no evo bundle) keeps floor=0.0 — unchanged behavior."""
    bus = EventBus(JsonlSink(tmp_path / "e.jsonl"))
    orch = LocalOrchestrator(config=_local_config(), backend=FakeBackend(bus), bus=bus)
    assert orch.spawn_handler._role_reader is None


async def test_planner_actor_round_builds_fork_join_dag(tmp_path):
    """§11.4: root planner -> N actors -> reentrant parent (4 jobs total for N=2).

    The declarative condition-gating subsystem is deleted, so lineage events carry
    no 'condition' field at all. The reentrant parent job_id differs from the root."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = FakeBackend(bus)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()

    await orch.run_round(task_id="t1", goal="do the thing", role="planner", timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    launched = [r["data"] for r in rows if r["type"] == "supervisor.job.launched"]
    by_id = {d["job_id"]: d for d in launched}

    # 4 jobs: root planner + 2 actors + 1 reentrant parent (continuation).
    assert len(launched) == 4, [d["job_id"] for d in launched]

    roots = [d for d in launched if d["parent_job_id"] == ""]
    assert len(roots) == 1 and roots[0]["role"] == "planner"
    root_id = roots[0]["job_id"]

    # 2 actors are direct children of the root
    actors = [d for d in launched if d["parent_job_id"] == root_id and d["role"] == "actor"]
    assert len(actors) == 2

    # 1 reentrant parent job is also a child of root (same parent_job_id)
    reentrant_planners = [d for d in launched if d["parent_job_id"] == root_id and d["role"] == "planner"]
    assert len(reentrant_planners) == 1

    # Reentrant parent has a different job_id from the root
    assert reentrant_planners[0]["job_id"] != root_id

    # The condition-gating subsystem is deleted: no lineage event carries a
    # 'condition' field (regression guard for the cut).
    for d in launched:
        assert "condition" not in d, (
            f"Job {d['job_id']} unexpectedly still carries a 'condition' field: {d.get('condition')}"
        )

    # Every job reported completion (root + actors + reentrant)
    completed = {r["data"]["job_id"] for r in rows if r["type"] == "agent.job.completed"}
    assert root_id in completed
    assert all(a["job_id"] in completed for a in actors)
    assert reentrant_planners[0]["job_id"] in completed


async def test_parent_relaunches_after_both_actors_complete(tmp_path):
    """§11.4: the reentrant parent is launched only after both actor completions."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = FakeBackend(bus)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t2", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    seq = [(r["type"], r["data"].get("job_id", ""), r["data"].get("role", "")) for r in rows]

    # Find the reentrant parent (planner with non-empty parent_job_id)
    reentrant_id = next(
        d["job_id"] for r in rows if r["type"] == "supervisor.job.launched"
        for d in [r["data"]] if d["role"] == "planner" and d["parent_job_id"] != ""
    )
    actor_completion_indices = [i for i, (t, _j, _r) in enumerate(seq) if t == "agent.job.completed"]
    reentrant_launch_idx = next(
        i for i, (t, j, _r) in enumerate(seq)
        if t == "supervisor.job.launched" and j == reentrant_id
    )

    # The reentrant parent is launched only after at least 2 actor completions
    completions_before_reentrant = [i for i in actor_completion_indices if i < reentrant_launch_idx]
    assert len(completions_before_reentrant) >= 2


async def test_planner_with_no_children_terminates(tmp_path):
    """A planner that spawns nothing just completes; no reentrant parent is created."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = FakeBackend(bus, n_children=0)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t3", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    launched = [r["data"] for r in rows if r["type"] == "supervisor.job.launched"]
    assert len(launched) == 1  # only the root planner; no children, no reentrant parent


async def test_failed_actor_still_triggers_parent_relaunch(tmp_path):
    """§11.4: all-terminal includes failed; a failing actor must NOT block the relaunch."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = FakeBackend(bus, n_children=2, fail_goals=frozenset({"work 0"}))
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t4", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    launched = [r["data"] for r in rows if r["type"] == "supervisor.job.launched"]
    # Reentrant parent still launches despite one actor failing
    reentrant = [d for d in launched if d["role"] == "planner" and d["parent_job_id"] != ""]
    assert len(reentrant) == 1
    # Exactly one actor failed, one completed
    failed = [r for r in rows if r["type"] == "agent.job.failed"]
    assert len(failed) == 1


async def test_spawn_rejection_surfaces_and_reenters_parent(tmp_path):
    """A spawn the credit clamp can't fund must NOT be silently dropped: the
    orchestrator emits agent.job.spawn_rejected and re-enters the parent so it can
    solve directly (bounded by the re-entry cap)."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    # budget 0.002, k=2 children: distributable = 0.002*0.75 - 0.001*2 = -0.0005 <= 0
    # → expand() raises the affordability ValueError on every spawn.
    # (2026-07-03: spawn_cost lowered 0.01→0.001, budget lowered 0.02→0.002 to stay in reject zone)
    backend = FakeBackend(bus, n_children=2)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="tr", goal="g", role="planner", budget=0.002, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    rejected = [r for r in rows if r["type"] == "agent.job.spawn_rejected"]
    launched = [r["data"] for r in rows if r["type"] == "supervisor.job.launched"]

    # The rejection is visible (no silent kill) and carries the reason.
    assert rejected, "spawn rejection must be published, not swallowed"
    assert all("reason" in r["data"] and r["data"]["k"] == 2 for r in rejected)

    # The parent was re-entered — but the loop is bounded: the whole 'tr' lineage
    # re-enters at most _MAX_SPAWN_REJECTION_REENTRIES times.
    reentries = [d for d in launched if d["job_id"] != "tr-root"]
    assert 1 <= len(reentries) <= orch._MAX_SPAWN_REJECTION_REENTRIES
    # The re-entered goal carries the factual rejection notice.
    assert all("[system]" in d["goal"] and "rejected" in d["goal"] for d in reentries)

    # Round terminates (no hang) and doesn't loop forever.
    assert orch._done.is_set()


async def test_spawn_rejection_reentry_is_capped(tmp_path):
    """A parent that keeps re-spawning (FakeBackend always spawns) must stop at the
    cap, not loop forever — the guard keys on task lineage, not per-job_id."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    # 2026-07-03: spawn_cost lowered 0.01→0.001, budget lowered 0.02→0.002 to stay in reject zone
    backend = FakeBackend(bus, n_children=2)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="tc", goal="g", role="planner", budget=0.002, timeout=10.0)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    rejected = [r for r in rows if r["type"] == "agent.job.spawn_rejected"]
    # Root spawn + up to cap re-entries each re-spawn → at most cap+1 rejections.
    assert len(rejected) <= orch._MAX_SPAWN_REJECTION_REENTRIES + 1
    assert orch._spawn_rejections.get("tc") == orch._MAX_SPAWN_REJECTION_REENTRIES


async def test_all_jobs_carry_same_shared_root(tmp_path):
    """§11.1: every job in the spawn-tree (root, actors, reentrant parent) must carry the
    same non-empty shared_root, generated once at the root spawn."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))

    # Extend FakeBackend to capture each spec's env
    captured_envs: list[dict] = []

    class CapturingBackend(FakeBackend):
        async def prepare(self, spec):
            captured_envs.append(dict(spec.env))
            return await super().prepare(spec)

    backend = CapturingBackend(bus, n_children=2)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t5", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    # 4 jobs total (root + 2 actors + reentrant parent) — each must expose YOITSU_SHARED_ROOT
    assert len(captured_envs) == 4, f"Expected 4 job envs, got {len(captured_envs)}"
    shared_roots = [env.get("YOITSU_SHARED_ROOT", "") for env in captured_envs]
    assert all(r for r in shared_roots), f"Some jobs have empty YOITSU_SHARED_ROOT: {shared_roots}"
    assert len(set(shared_roots)) == 1, f"Jobs have different shared_root values: {shared_roots}"

    # The orchestrator's internal state must also reflect the same root
    all_jobs = list(orch.state.jobs_by_id.values())
    job_shared_roots = [j.shared_root for j in all_jobs]
    assert all(r for r in job_shared_roots), f"Some SpawnedJobs have empty shared_root: {job_shared_roots}"
    assert len(set(job_shared_roots)) == 1, f"SpawnedJobs have different shared_root: {job_shared_roots}"
