"""FdEventEmitter writes the EventEmitter frame shape as JSON-lines to a fd."""

from __future__ import annotations

import json
import os

from palimpsest.fd_emitter import FdEventEmitter


class _Event:
    """Minimal BaseEvent-like object: has event_type + model_dump."""

    event_type = "agent.job.started"

    def model_dump(self, mode=None):
        return {"job_id": "j1", "workspace": "/tmp/x"}


def _read_all_frames(read_fd: int) -> list[dict]:
    with os.fdopen(read_fd, "rb") as fh:
        raw = fh.read()
    return [json.loads(line) for line in raw.splitlines() if line]


def test_emit_and_emit_raw_frames():
    r, w = os.pipe()
    emitter = FdEventEmitter(w, source_id="test-src")

    emitter.emit(_Event())
    emitter.emit_raw("agent.job.spawn_request", {"tasks": ["a", "b"]})
    emitter.close()  # closes w -> reader gets EOF

    frames = _read_all_frames(r)
    assert frames == [
        {"source_id": "test-src", "type": "agent.job.started", "data": {"job_id": "j1", "workspace": "/tmp/x"}},
        {"source_id": "test-src", "type": "agent.job.spawn_request", "data": {"tasks": ["a", "b"]}},
    ]


def test_emit_skips_objects_without_event_type():
    r, w = os.pipe()
    emitter = FdEventEmitter(w)

    class NoType:
        pass

    assert emitter.emit(NoType()) is None  # nothing written
    emitter.close()
    assert _read_all_frames(r) == []


def test_write_after_close_is_noop():
    r, w = os.pipe()
    emitter = FdEventEmitter(w)
    emitter.close()
    emitter.emit_raw("agent.job.completed", {"job_id": "j1"})  # must not raise
    assert _read_all_frames(r) == []


def test_write_to_broken_pipe_is_silent():
    # Parent reader gone -> os.write raises EPIPE. Must be swallowed (no traceback
    # crashing the job) and further emits become no-ops.
    r, w = os.pipe()
    os.close(r)  # reader is gone
    emitter = FdEventEmitter(w)
    emitter.emit_raw("agent.job.started", {"job_id": "j1"})  # must not raise
    assert emitter._closed is True
    emitter.emit_raw("agent.job.completed", {"job_id": "j1"})  # still a no-op
    emitter.close()
