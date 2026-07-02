"""The job shell rehydrates the reentrant parent scriptio from the persisted log.

Drives a real planner-actor round with a scripted backend whose actors complete
with answer-bearing summaries, then asserts the reentrant parent scriptio is
launched with its children's outcomes injected into
JobContextConfig.join.child_states -- i.e. the parent read the JSONL and fed
the child, without the child reading the store.

§11.4: The reentrant parent is the same role='planner' with no mode='join'.  We
detect it by the presence of join context (job_context.join.child_task_ids) in
the decoded config.
"""

from __future__ import annotations

import base64

import yaml

from trenni.config import RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink, classify_plane
from trenni.local_orchestrator import LocalOrchestrator
from trenni.runtime_types import ContainerState, JobHandle


class RehydrateBackend:
    """Scripts a planner-actor round; records the reentrant parent's injected child_states."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._meta: dict[str, dict] = {}
        self.reentrant_child_states: list[dict] | None = None
        self.reentrant_seen = False

    async def ensure_ready(self, spec) -> None:
        return None

    async def prepare(self, spec) -> JobHandle:
        cfg = yaml.safe_load(base64.b64decode(spec.config_payload_b64).decode())
        join_ctx = (cfg.get("context") or {}).get("join") or {}
        is_reentrant = cfg.get("role") == "planner" and bool(join_ctx.get("child_task_ids"))
        if is_reentrant:
            self.reentrant_seen = True
            # The whole point: the reentrant scriptio was launched with children
            # injected by the parent (read from the log), not by any in-child store
            # read.  child_states may be [] if no log was configured (no-log test).
            self.reentrant_child_states = join_ctx.get("child_states", [])
        self._meta[spec.job_id] = {
            "job_id": cfg.get("job_id", spec.job_id),
            "task_id": cfg.get("task_id", ""),
            "role": cfg.get("role", ""),
            "goal": cfg.get("goal", ""),
            "is_reentrant": is_reentrant,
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
        # Initial planner (not reentrant): spawn 2 actors.
        if role == "planner" and not is_reentrant:
            evs.append({"type": "agent.job.spawn_request", "data": {
                "job_id": jid, "task_id": tid,
                "tasks": [{"goal": "sub q1", "role": "actor"}, {"goal": "sub q2", "role": "actor"}],
            }})
        # Actors carry their answer in the completion summary; reentrant planner too.
        summary = f"result:{goal}" if role == "actor" else "ok"
        evs.append({"type": "agent.job.completed",
                    "data": {"job_id": jid, "task_id": tid, "status": "complete", "summary": summary}})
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


async def test_reentrant_parent_is_rehydrated_from_log(tmp_path):
    """§11.4: the reentrant parent scriptio is launched with child outcomes injected.

    The orchestrator reads the persisted log after all children are terminal
    (record-then-act), then launches the reentrant parent with child_states pre-
    populated -- no in-child store read required."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = RehydrateBackend(bus)
    orch = LocalOrchestrator(
        config=_local_config(), backend=backend, bus=bus, event_log_path=log
    )
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t1", goal="parent goal", role="planner", timeout=10.0)
    await bus.stop()

    assert backend.reentrant_seen, "reentrant parent scriptio was never launched"
    states = backend.reentrant_child_states
    assert states is not None and len(states) == 2, states
    # Both actor outcomes were injected, completed, with their answer summaries.
    assert all(s["status"] == "completed" for s in states)
    summaries = {s["summary"] for s in states}
    assert summaries == {"result:sub q1", "result:sub q2"}, summaries
    assert all(s["task_id"] and s["job_id"] for s in states)


async def test_no_log_means_no_injection(tmp_path):
    """Without event_log_path the orchestrator cannot rehydrate; child_states stays
    empty (control-plane path would fall back to an EventEmitter read)."""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = RehydrateBackend(bus)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)  # no log
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t2", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    assert backend.reentrant_seen
    assert backend.reentrant_child_states == []
