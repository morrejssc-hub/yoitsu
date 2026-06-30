"""Tests for the agent-unit event bus: batching, ordering, plane handling,
and record-then-act control dispatch."""

from __future__ import annotations

import json

from palimpsest.job.event_bus import EventBus, JsonlSink, Plane, classify_plane


def _read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def test_classify_plane():
    # lineage: spawn + job/task lifecycle (DAG depends on these)
    for t in ["agent.job.spawn_request", "agent.job.started", "agent.job.completed",
              "agent.job.failed", "supervisor.job.launched", "supervisor.task.completed",
              "artifact.published"]:
        assert classify_plane(t) is Plane.LINEAGE, t
    # observation: telemetry
    for t in ["agent.llm.request", "agent.llm.response", "agent.tool.exec",
              "agent.tool.result", "agent.job.stage_transition", "observation.budget_variance",
              "", "unknown.type"]:
        assert classify_plane(t) is Plane.OBSERVATION, t


async def test_all_events_persisted_in_order(tmp_path):
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()

    for i in range(50):
        bus.publish({"type": "agent.llm.request", "seq": i}, Plane.OBSERVATION)
    await bus.stop()

    rows = _read_jsonl(log)
    assert [r["seq"] for r in rows] == list(range(50))  # FIFO, nothing dropped


async def test_mixed_planes_all_land(tmp_path):
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()

    bus.publish({"type": "agent.job.started", "job_id": "j0"}, Plane.LINEAGE)
    bus.publish({"type": "agent.llm.request"}, Plane.OBSERVATION)
    bus.publish({"type": "agent.job.completed", "job_id": "j0"}, Plane.LINEAGE)
    await bus.stop()

    types = [r["type"] for r in _read_jsonl(log)]
    assert types == ["agent.job.started", "agent.llm.request", "agent.job.completed"]


async def test_control_events_dispatched_after_persist(tmp_path):
    log = tmp_path / "events.jsonl"
    seen: list[dict] = []

    async def on_control(event: dict) -> None:
        # record-then-act: by the time we are called, the event is already on disk.
        persisted = {r.get("type") for r in _read_jsonl(log)}
        assert event["type"] in persisted
        seen.append(event)

    bus = EventBus(
        JsonlSink(log),
        control_types=frozenset({"agent.job.spawn_request"}),
        control_handler=on_control,
    )
    bus.start()

    bus.publish({"type": "agent.llm.request"}, Plane.OBSERVATION)
    bus.publish({"type": "agent.job.spawn_request", "tasks": ["a", "b"]}, Plane.LINEAGE)
    bus.publish({"type": "agent.tool.call"}, Plane.OBSERVATION)
    await bus.stop()

    # Only the spawn request triggers the handler; observation events do not.
    assert len(seen) == 1
    assert seen[0]["tasks"] == ["a", "b"]


async def test_bus_survives_sink_error(tmp_path):
    # A failing sink batch must NOT kill the consumer loop: later events still
    # persist and drain() never deadlocks.
    calls = {"n": 0}
    persisted: list[dict] = []

    class FlakySink:
        async def write_batch(self, events, *, durable):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("simulated disk full")
            persisted.extend(events)

        async def close(self):
            pass

    bus = EventBus(FlakySink())
    bus.start()
    bus.publish({"type": "agent.job.started", "seq": 0}, Plane.LINEAGE)
    await bus.drain()  # first batch raises, loop must survive (no hang)
    bus.publish({"type": "agent.llm.request", "seq": 1}, Plane.OBSERVATION)
    await bus.drain()  # would deadlock if the consumer had died
    await bus.stop()

    assert [e["seq"] for e in persisted] == [1]  # seq 0 dropped, loop kept going


async def test_control_handler_error_isolated(tmp_path):
    log = tmp_path / "events.jsonl"
    seen: list[str] = []

    async def flaky_handler(event: dict) -> None:
        seen.append(event["data"]["id"])
        if event["data"]["id"] == "x":
            raise RuntimeError("handler boom")

    bus = EventBus(
        JsonlSink(log),
        control_types=frozenset({"agent.job.spawn_request"}),
        control_handler=flaky_handler,
    )
    bus.start()
    # Two control events; first handler raises, second must still be dispatched.
    bus.publish({"type": "agent.job.spawn_request", "data": {"id": "x"}}, Plane.LINEAGE)
    bus.publish({"type": "agent.job.spawn_request", "data": {"id": "y"}}, Plane.LINEAGE)
    await bus.stop()

    assert seen == ["x", "y"]  # one failing handler did not skip the other
    assert len(_read_jsonl(log)) == 2  # both still persisted


async def test_publish_is_non_blocking_under_burst(tmp_path):
    # Producer publishes a burst synchronously without awaiting the consumer;
    # publish must never block, and every event must still be persisted.
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log), batch_max=16)
    bus.start()

    for i in range(1000):
        bus.publish({"type": "obs", "seq": i}, Plane.OBSERVATION)
    await bus.stop()

    rows = _read_jsonl(log)
    assert len(rows) == 1000
    assert rows[-1]["seq"] == 999
