"""End-to-end: child writes JSON-line events to its PALIMPSEST_EVENT_FD; the
LocalProcessBackend reads them off the pipe and forwards to the EventBus, with
spawn requests dispatched record-then-act."""

from __future__ import annotations

import asyncio
import json
import os
import sys

import pytest

from palimpsest.job.event_bus import EventBus, JsonlSink
from palimpsest.job.local_process_backend import LocalProcessBackend
from palimpsest.job.runtime_types import JobRuntimeSpec, RuntimeDefaults

# A child that emits four events to the inherited event fd, then exits.
CHILD = r"""
import os, json
fd = int(os.environ["PALIMPSEST_EVENT_FD"])
events = [
    {"source_id": "child", "type": "agent.job.started", "data": {"job_id": "c0"}},
    {"source_id": "child", "type": "agent.llm.request", "data": {"model": "mock"}},
    {"source_id": "child", "type": "agent.job.spawn_request", "data": {"tasks": ["w1", "w2"]}},
    {"source_id": "child", "type": "agent.job.completed", "data": {"job_id": "c0"}},
]
for e in events:
    os.write(fd, (json.dumps(e) + "\n").encode())
os.close(fd)
"""


def _defaults() -> RuntimeDefaults:
    return RuntimeDefaults(
        kind="local", socket_uri="", pod_name="", image="", pull_policy="never",
        stop_grace_seconds=2, cleanup_timeout_seconds=2, retain_on_failure=False,
        labels={}, env_allowlist=(), git_token_env="GIT_TOKEN",
    )


def _spec() -> JobRuntimeSpec:
    return JobRuntimeSpec(
        job_id="job-evt",
        source_event_id="evt-1",
        container_name="yoitsu-job-evt",
        image="",
        pod_name=None,
        labels={},
        env={},
        command=("palimpsest", "-c", CHILD),  # command[0] replaced by palimpsest_bin
        config_payload_b64="",
        volume_mounts=(),
    )


async def _wait_exit(backend, handle, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        state = await backend.inspect(handle)
        if state.exists and not state.running:
            return
        await asyncio.sleep(0.02)
    raise AssertionError("child did not exit")


async def test_events_flow_through_pipe_to_bus(tmp_path):
    log = tmp_path / "events.jsonl"
    spawns: list[dict] = []

    async def on_spawn(event: dict) -> None:
        spawns.append(event)

    bus = EventBus(
        JsonlSink(log),
        control_types=frozenset({"agent.job.spawn_request"}),
        control_handler=on_spawn,
    )
    bus.start()

    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin=sys.executable, work_root=str(tmp_path), bus=bus,
    )
    spec = _spec()
    handle = await backend.prepare(spec)
    await backend.start(handle)
    await _wait_exit(backend, handle)
    await backend.remove(handle)   # drains the event pipe to EOF
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    types = [r["type"] for r in rows]
    assert types == [
        "agent.job.started",
        "agent.llm.request",
        "agent.job.spawn_request",
        "agent.job.completed",
    ]
    # record-then-act: the spawn request reached the control handler, with payload.
    assert len(spawns) == 1
    assert spawns[0]["data"]["tasks"] == ["w1", "w2"]


async def test_oversized_frame_does_not_kill_drain(tmp_path, monkeypatch):
    # A single frame exceeding the StreamReader limit must NOT kill the drain task
    # nor crash remove(); frames before it still land.
    monkeypatch.setattr(LocalProcessBackend, "_EVENT_LINE_LIMIT", 4096)
    child = r"""
import os, json
fd = int(os.environ["PALIMPSEST_EVENT_FD"])
small = [
    {"source_id":"c","type":"agent.job.started","data":{"job_id":"c0"}},
    {"source_id":"c","type":"agent.llm.request","data":{"i":1}},
]
for e in small:
    os.write(fd, (json.dumps(e)+"\n").encode())
# One oversized frame (~8KB > 4096 limit) with no embedded newline.
big = {"source_id":"c","type":"agent.llm.response","data":{"blob":"Z"*8000}}
os.write(fd, (json.dumps(big)+"\n").encode())
os.close(fd)
"""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin=sys.executable, work_root=str(tmp_path), bus=bus,
    )
    spec = JobRuntimeSpec(
        job_id="job-big", source_event_id="e", container_name="yoitsu-job-big",
        image="", pod_name=None, labels={}, env={},
        command=("palimpsest", "-c", child), config_payload_b64="", volume_mounts=(),
    )
    handle = await backend.prepare(spec)
    await backend.start(handle)
    await _wait_exit(backend, handle)
    await backend.remove(handle)   # must not raise despite the oversized frame
    await bus.stop()

    types = [r["type"] for r in (json.loads(l) for l in log.read_text().splitlines() if l)]
    assert "agent.job.started" in types and "agent.llm.request" in types


async def test_spawn_failure_closes_pipe_fds(tmp_path, monkeypatch):
    # If create_subprocess_exec raises after the pipe is made, both ends must be
    # closed (no fd leak accumulating to the ulimit).
    created: list[tuple[int, int]] = []
    real_pipe2 = os.pipe2

    def spy_pipe2(flags):
        pair = real_pipe2(flags)
        created.append(pair)
        return pair

    monkeypatch.setattr(os, "pipe2", spy_pipe2)

    bus = EventBus(JsonlSink(tmp_path / "e.jsonl"))
    bus.start()
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin="/nonexistent/palimpsest-xyz",
        work_root=str(tmp_path), bus=bus,
    )
    spec = JobRuntimeSpec(
        job_id="job-fail", source_event_id="e", container_name="yoitsu-job-fail",
        image="", pod_name=None, labels={}, env={},
        command=("palimpsest", "-c", "x"), config_payload_b64="", volume_mounts=(),
    )
    handle = await backend.prepare(spec)
    with pytest.raises((FileNotFoundError, OSError)):
        await backend.start(handle)

    assert created, "pipe should have been created before the failed spawn"
    read_fd, write_fd = created[0]
    for fd in (read_fd, write_fd):
        with pytest.raises(OSError):
            os.fstat(fd)  # both ends closed -> EBADF
    await bus.stop()


async def test_silent_death_synthesizes_failed_event(tmp_path):
    # A child that exits WITHOUT emitting a terminal event (crash / unhandled
    # exception blowing through the runner) must produce a synthesized
    # agent.job.failed, so the orchestrator settles the subtree instead of
    # waiting forever (the "false-hang" class).
    child = r"""
import os, json, sys
fd = int(os.environ["PALIMPSEST_EVENT_FD"])
e = {"source_id": "child", "type": "agent.job.started", "data": {"job_id": "c0"}}
os.write(fd, (json.dumps(e) + "\n").encode())
sys.exit(3)
"""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin=sys.executable, work_root=str(tmp_path), bus=bus,
    )
    spec = JobRuntimeSpec(
        job_id="job-crash", source_event_id="e", container_name="yoitsu-job-crash",
        image="", pod_name=None, labels={"io.yoitsu.task-id": "root/t1"}, env={},
        command=("palimpsest", "-c", child), config_payload_b64="", volume_mounts=(),
    )
    handle = await backend.prepare(spec)
    await backend.start(handle)
    await _wait_exit(backend, handle)
    await backend.remove(handle)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    failed = [r for r in rows if r["type"] == "agent.job.failed"]
    assert len(failed) == 1
    data = failed[0]["data"]
    assert data["job_id"] == "job-crash"
    assert data["task_id"] == "root/t1"
    assert data["exit_code"] == 3
    assert data["synthetic"] is True


async def test_terminal_event_suppresses_synthesis(tmp_path):
    # A child that DID report its terminal event gets no synthesized double.
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin=sys.executable, work_root=str(tmp_path), bus=bus,
    )
    handle = await backend.prepare(_spec())
    await backend.start(handle)
    await _wait_exit(backend, handle)
    await backend.remove(handle)
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    assert [r["type"] for r in rows].count("agent.job.failed") == 0


async def test_close_teardown_kill_does_not_synthesize(tmp_path):
    # close() killing still-running children is round teardown, not silent
    # death: no failure events may appear post-hoc.
    child = r"""
import time
time.sleep(60)
"""
    log = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log))
    bus.start()
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin=sys.executable, work_root=str(tmp_path), bus=bus,
    )
    spec = JobRuntimeSpec(
        job_id="job-sleep", source_event_id="e", container_name="yoitsu-job-sleep",
        image="", pod_name=None, labels={}, env={},
        command=("palimpsest", "-c", child), config_payload_b64="", volume_mounts=(),
    )
    handle = await backend.prepare(spec)
    await backend.start(handle)
    await backend.close()
    await bus.stop()

    rows = [json.loads(line) for line in log.read_text().splitlines() if line]
    assert [r["type"] for r in rows].count("agent.job.failed") == 0


async def test_no_bus_means_no_pipe_regression(tmp_path):
    # Without a bus the backend stays a plain runner (no event fd, no drain task).
    backend = LocalProcessBackend(
        _defaults(), palimpsest_bin="/bin/sh", work_root=str(tmp_path),
    )
    spec = JobRuntimeSpec(
        job_id="job-plain", source_event_id="e", container_name="yoitsu-job-plain",
        image="", pod_name=None, labels={}, env={},
        command=("palimpsest", "-c", "exit 0"), config_payload_b64="", volume_mounts=(),
    )
    handle = await backend.prepare(spec)
    await backend.start(handle)
    await _wait_exit(backend, handle)
    launch = backend._launches[handle.job_id]
    assert launch.drain_task is None and launch.event_read_fd is None
    await backend.close()
