"""File-descriptor event emitter -- the write half of the agent unit's pipe.

Drop-in replacement for the write surface of ``yoitsu_contracts.client.EventEmitter``
used by the runner (``emit`` / ``emit_raw`` / ``close``). Instead of POSTing each
event to pasloe over HTTP, it serialises one JSON object per line to a dedicated
file descriptor that the parent (the trenni-side unit I/O boundary) reads.

Why a dedicated fd rather than stdout: loguru logs go to stderr, but evo/bundle
tools are user code that may ``print()`` to stdout -- a dedicated fd keeps the
event channel uncorruptible. The parent hands the fd number in via
``PALIMPSEST_EVENT_FD`` and selects this emitter at runner construction time.

The runner only ever writes; it never reads the store (the join/eval context
loaders construct their own read-only EventEmitter). So no read methods here.
"""

from __future__ import annotations

import json
import os
from typing import Any


class FdEventEmitter:
    """Write events as newline-delimited JSON frames to ``fd``.

    Frame shape matches ``EventEmitter``'s POST body so the parent can persist it
    unchanged: ``{"source_id": ..., "type": ..., "data": ...}``.

    Unlike ``EventEmitter``, ``emit``/``emit_raw`` always return ``None`` -- there
    is no server-assigned event id over the pipe. No caller uses the return value
    (the gateway discards it); a future consumer needing ids must assign them
    locally / parent-side.
    """

    def __init__(self, fd: int, *, source_id: str = "palimpsest-agent") -> None:
        self._fd = fd
        self._source_id = source_id
        self._closed = False

    # --- write surface mirrored from EventEmitter -------------------------
    def emit(self, event_data: Any) -> dict[str, Any] | None:
        event_type = getattr(event_data, "event_type", "")
        if not event_type:
            return None
        if hasattr(event_data, "model_dump"):
            payload = event_data.model_dump(mode="json")
        else:
            payload = dict(vars(event_data))
        self._write_frame(event_type, payload)
        return None

    def emit_raw(self, event_type: str, data: dict[str, Any]) -> dict[str, Any] | None:
        self._write_frame(event_type, data)
        return None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            os.close(self._fd)
        except OSError:
            pass

    # --- internals --------------------------------------------------------
    def _write_frame(self, event_type: str, data: dict[str, Any]) -> None:
        if self._closed:
            return
        frame = {"source_id": self._source_id, "type": event_type, "data": data}
        line = (json.dumps(frame, ensure_ascii=False) + "\n").encode("utf-8")
        # write-all loop: os.write may write fewer bytes than requested for
        # frames larger than PIPE_BUF; a single in-process writer means frames
        # never interleave, so writing the remainder in order is correct.
        view = memoryview(line)
        try:
            while view:
                written = os.write(self._fd, view)
                view = view[written:]
        except OSError:
            # Parent reader is gone (EPIPE / EBADF): the event channel is dead.
            # Drop silently and stop emitting -- this mirrors EventEmitter's no-op
            # behavior and prevents a broken pipe from crashing the job with a
            # traceback (which the parent could not receive anyway).
            self._closed = True
