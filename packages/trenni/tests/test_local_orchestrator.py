"""End-to-end orchestration: one round of planner-actor (fork-join) driven by the
EventBus, using a fake backend that scripts what a palimpsest child would emit.

Verifies that SpawnHandler.expand + Scheduler + the orchestrator produce the
expected spawn-DAG in the JSONL (root planner -> 2 actors -> join), with the join
launching only after both actors complete, and that parent->child edges are
stamped on the supervisor.job.launched lineage events.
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
    event stream a child of the given role/mode would emit."""

    def __init__(self, bus: EventBus, *, n_children: int = 2, fail_goals: frozenset[str] = frozenset()) -> None:
        self.bus = bus
        self._meta: dict[str, dict] = {}
        self._n_children = n_children
        self._fail_goals = fail_goals

    async def ensure_ready(self, spec) -> None:
        return None

    async def prepare(self, spec) -> JobHandle:
        cfg = yaml.safe_load(base64.b64decode(spec.config_payload_b64).decode())
        self._meta[spec.job_id] = {
            "job_id": cfg.get("job_id", spec.job_id),
            "task_id": cfg.get("task_id", ""),
            "role": cfg.get("role", ""),
            "mode": (cfg.get("role_params") or {}).get("mode", ""),
            "goal": cfg.get("goal", ""),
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
        jid, tid, role, mode, goal = m["job_id"], m["task_id"], m["role"], m["mode"], m["goal"]
        evs = [{"type": "agent.job.started", "data": {"job_id": jid, "task_id": tid}}]
        if role == "planner" and mode != "join":
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": f"work {i}", "role": "actor"} for i in range(self._n_children)],
                "wait_for": "all_complete", "on_fail": "continue",
            }})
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


async def test_planner_actor_round_builds_fork_join_dag(tmp_path):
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

    # 4 jobs launched: root planner + 2 actors + 1 join.
    assert len(launched) == 4
    roots = [d for d in launched if d["parent_job_id"] == ""]
    assert len(roots) == 1 and roots[0]["role"] == "planner"
    root_id = roots[0]["job_id"]

    children = [d for d in launched if d["parent_job_id"] == root_id]
    assert len(children) == 3  # 2 actors + 1 join, all parented to root
    actors = [d for d in children if d["role"] == "actor"]
    joins = [d for d in children if d["role"] == "planner"]
    assert len(actors) == 2
    assert len(joins) == 1
    # the join carries an AllCondition over the two actor task ids
    assert joins[0]["condition"] is not None and joins[0]["condition"]["kind"] == "all"

    # every job reported completion
    completed = {r["data"]["job_id"] for r in rows if r["type"] == "agent.job.completed"}
    assert {root_id, *(a["job_id"] for a in actors), joins[0]["job_id"]} <= completed


async def test_join_launches_after_both_actors_complete(tmp_path):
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

    join_id = next(d["job_id"] for r in rows if r["type"] == "supervisor.job.launched"
                   for d in [r["data"]] if d["role"] == "planner" and d["parent_job_id"] != "")
    actor_completions = [i for i, (t, _j, _r) in enumerate(seq) if t == "agent.job.completed"]
    join_launch_idx = next(i for i, (t, j, _r) in enumerate(seq)
                           if t == "supervisor.job.launched" and j == join_id)

    # the join is launched only after at least two actor completions precede it
    completions_before_join = [i for i in actor_completions if i < join_launch_idx]
    assert len(completions_before_join) >= 2


async def test_planner_with_no_children_terminates(tmp_path):
    # A planner that spawns nothing just completes; no join is created.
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
    assert len(launched) == 1  # only the root planner; no children, no join


async def test_failed_actor_still_triggers_join(tmp_path):
    # wait_for=all_complete => join condition is TaskIsCondition(state="terminal"),
    # and "failed" is terminal, so a failing actor must NOT block the join.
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
    # join still launched despite one actor failing
    joins = [d for d in launched if d["role"] == "planner" and d["parent_job_id"] != ""]
    assert len(joins) == 1
    # exactly one actor failed, one completed
    failed = [r for r in rows if r["type"] == "agent.job.failed"]
    assert len(failed) == 1
