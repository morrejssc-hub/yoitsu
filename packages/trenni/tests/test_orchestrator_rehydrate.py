"""The job shell rehydrates the join from the persisted log (read half).

Drives a real planner-actor round with a scripted backend whose actors complete
with answer-bearing summaries, then asserts the join job is launched with its
children's outcomes injected into JobContextConfig.join.child_states -- i.e. the
parent read the JSONL and fed the child, without the child reading the store.
"""

from __future__ import annotations

import base64

import yaml

from trenni.config import RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink, classify_plane
from trenni.local_orchestrator import LocalOrchestrator
from trenni.runtime_types import ContainerState, JobHandle


class RehydrateBackend:
    """Scripts a planner-actor round; records the join's injected child_states."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self._meta: dict[str, dict] = {}
        self.join_child_states: list[dict] | None = None
        self.join_seen = False

    async def ensure_ready(self, spec) -> None:
        return None

    async def prepare(self, spec) -> JobHandle:
        cfg = yaml.safe_load(base64.b64decode(spec.config_payload_b64).decode())
        mode = (cfg.get("role_params") or {}).get("mode", "")
        if cfg.get("role") == "planner" and mode == "join":
            self.join_seen = True
            # The whole point: the join was launched with children injected by the
            # parent (read from the log), not by any in-child store read.
            self.join_child_states = (cfg.get("context") or {}).get("join", {}).get("child_states")
        self._meta[spec.job_id] = {
            "job_id": cfg.get("job_id", spec.job_id),
            "task_id": cfg.get("task_id", ""),
            "role": cfg.get("role", ""),
            "mode": mode,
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
                "tasks": [{"goal": "sub q1", "role": "actor"}, {"goal": "sub q2", "role": "actor"}],
                "wait_for": "all_complete", "on_fail": "continue",
            }})
        # Actors carry their answer in the completion summary; planner/join too.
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


async def test_join_is_rehydrated_from_log(tmp_path):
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

    assert backend.join_seen, "join job was never launched"
    states = backend.join_child_states
    assert states is not None and len(states) == 2, states
    # Both actor outcomes were injected, completed, with their answer summaries.
    assert all(s["status"] == "completed" for s in states)
    summaries = {s["summary"] for s in states}
    assert summaries == {"result:sub q1", "result:sub q2"}, summaries
    assert all(s["task_id"] and s["job_id"] for s in states)


async def test_no_log_means_no_injection(tmp_path):
    # Without event_log_path the orchestrator cannot rehydrate; child_states stays
    # empty (podman/control-plane path would fall back to an EventEmitter read).
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    backend = RehydrateBackend(bus)
    orch = LocalOrchestrator(config=_local_config(), backend=backend, bus=bus)  # no log
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    await orch.run_round(task_id="t2", goal="g", role="planner", timeout=10.0)
    await bus.stop()

    assert backend.join_seen
    assert backend.join_child_states == []
