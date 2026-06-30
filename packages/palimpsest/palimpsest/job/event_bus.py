"""In-process event bus for the agent unit's I/O boundary.

Why this exists (hard-won lesson): writing one event per emit, synchronously,
from several concurrent writers melts JSONL/SQLite even at a handful of agent-loop
instances -- the cost is the per-event fsync/lock, not the data volume. The fix is
structural, not a faster DB:

  * "All events through the pipe" => the parent module is the *only* writer to the
    store. No concurrent writers.
  * A single consumer drains the queue and writes in *batches* => the fsync cost is
    amortised across many events.

Producers call :meth:`EventBus.publish` (non-blocking). A single consumer task
(:meth:`EventBus.run`) drains, batches, and persists via a pluggable
:class:`Sink`. Each event carries a :class:`Plane` tag so the consumer can treat
the small ordered lineage stream (the spawn-DAG depends on it) differently from
the high-volume observation firehose (batchable / sampleable).

Seams kept so we can swap the in-process queue + JSONL sink for Redis Streams
later without touching emit sites: (1) emit goes through ``publish``; (2) events
are plane-tagged; (3) the sink is batched + pluggable; (4) readers read the
persisted log, never live process state.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
from enum import Enum
from pathlib import Path
from typing import Awaitable, Callable, Protocol

logger = logging.getLogger(__name__)


class Plane(str, Enum):
    """Durability/handling class for an event.

    LINEAGE: small, must be complete + ordered (spawn / job lifecycle / scores) --
             the spawn-DAG is reconstructed from these. fsynced per batch.
    OBSERVATION: high-volume telemetry (llm / tool / stage) -- batchable, loss- and
             lag-tolerant.
    """

    LINEAGE = "lineage"
    OBSERVATION = "observation"


# Event types the spawn-DAG reconstruction depends on (must be durable + ordered).
# Enumerated from a full sweep of palimpsest + contracts emit sites; the same set
# is the source of truth for DAG edge extraction. Everything not listed here is
# treated as OBSERVATION (telemetry: llm / tool / stage transitions / observations
# / capability publication+cleanup chatter).
LINEAGE_EVENT_TYPES: frozenset[str] = frozenset({
    # agent (palimpsest) job lifecycle + the spawn request itself
    "agent.job.started",
    "agent.job.completed",
    "agent.job.failed",
    "agent.job.cancelled",
    "agent.job.spawn_request",
    "artifact.published",
    # supervisor (job layer) lineage: launch / enqueue / failure
    "supervisor.job.launched",
    "supervisor.job.enqueued",
    "supervisor.job.failed",
    # supervisor task lifecycle (the multi-round task record)
    "supervisor.task.created",
    "supervisor.task.completed",
    "supervisor.task.failed",
    "supervisor.task.partial",
    "supervisor.task.cancelled",
    "supervisor.task.evaluating",
    "supervisor.task.eval_failed",
    # control-plane bundle pinning (not emitted on the local needs=[] path, but
    # classified for completeness / reproducibility)
    "bundle.control_plane.switched",
    "control_plane.launch_applied",
    # experiment scoring: the deterministic scalar reward (harness.scorer). A
    # synthesised carrier event -- yoitsu has no native score event -- ridden on
    # the lineage plane so the score is durable and lands in the JSONL next to
    # the spawn-DAG edges (M5 reads both from one log).
    "evaluation.score",
})


def classify_plane(event_type: str) -> Plane:
    """Map an event type to its durability/handling plane."""
    return Plane.LINEAGE if event_type in LINEAGE_EVENT_TYPES else Plane.OBSERVATION


class Sink(Protocol):
    async def write_batch(self, events: list[dict], *, durable: bool) -> None: ...
    async def close(self) -> None: ...


class JsonlSink:
    """Append events as JSON lines, one flush (+ optional fsync) per batch."""

    def __init__(self, path: str | os.PathLike) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        # Line-buffered text append; we control flushing explicitly per batch.
        self._fh = open(self._path, "a", encoding="utf-8")

    async def write_batch(self, events: list[dict], *, durable: bool) -> None:
        if not events:
            return
        blob = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in events)
        # Run the blocking write+flush+fsync off the event loop so a slow disk
        # never stalls event ingestion (the whole point of the bus).
        await asyncio.get_running_loop().run_in_executor(None, self._write_sync, blob, durable)

    def _write_sync(self, blob: str, durable: bool) -> None:
        # Single write() of the whole batch, then one flush -- the amortisation
        # that makes a plain file keep up with the loop firehose.
        self._fh.write(blob)
        self._fh.flush()
        if durable:
            os.fsync(self._fh.fileno())

    async def close(self) -> None:
        try:
            self._fh.flush()
            os.fsync(self._fh.fileno())
        finally:
            self._fh.close()


ControlHandler = Callable[[dict], Awaitable[None]]


class EventBus:
    """Single-consumer, batched event bus with prompt control-event dispatch.

    The queue is unbounded (v1 deliberate tradeoff): ``publish`` never blocks the
    producer, at the cost of unbounded growth if a runaway producer outpaces the
    sink. Acceptable here because the sink writes off-loop in batches and the
    experiment's volumes are bounded; the documented upgrade path (when scaling to
    Redis Streams) is a bounded queue that drops/sheds OBSERVATION-plane events
    under pressure while never dropping LINEAGE.
    """

    def __init__(
        self,
        sink: Sink,
        *,
        control_types: frozenset[str] = frozenset(),
        control_handler: ControlHandler | None = None,
        batch_max: int = 256,
    ) -> None:
        self._sink = sink
        self._control_types = control_types
        self._control_handler = control_handler
        self._batch_max = batch_max
        self._queue: asyncio.Queue[tuple[Plane, dict]] = asyncio.Queue()
        self._task: asyncio.Task | None = None

    def set_control(self, control_types: frozenset[str], control_handler: ControlHandler) -> None:
        """Late-bind the control set + handler (breaks the bus<->orchestrator cycle)."""
        self._control_types = control_types
        self._control_handler = control_handler

    # --- producer side (non-blocking) -------------------------------------
    def publish(self, event: dict, plane: Plane = Plane.OBSERVATION) -> None:
        """Enqueue an event. Never blocks the producer on storage."""
        self._queue.put_nowait((plane, event))

    # --- consumer side ----------------------------------------------------
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self.run())

    async def run(self) -> None:
        while True:
            first = await self._queue.get()
            batch: list[tuple[Plane, dict]] = [first]
            while len(batch) < self._batch_max:
                try:
                    batch.append(self._queue.get_nowait())
                except asyncio.QueueEmpty:
                    break
            try:
                await self._flush(batch)
            except asyncio.CancelledError:
                # Mark the in-flight batch done so a pending drain() does not hang,
                # then let cancellation (from stop()) propagate.
                for _ in batch:
                    self._queue.task_done()
                raise
            except Exception:
                # A sink failure must NOT kill the consumer loop -- otherwise every
                # later publish() accumulates forever and drain() deadlocks.
                logger.exception("EventBus flush failed; dropping batch of %d events", len(batch))
                for _ in batch:
                    self._queue.task_done()
            else:
                for _ in batch:
                    self._queue.task_done()

    async def _flush(self, batch: list[tuple[Plane, dict]]) -> None:
        events = [e for (_plane, e) in batch]
        # A batch containing any lineage event is fsynced (lineage must be durable).
        durable = any(plane is Plane.LINEAGE for (plane, _e) in batch)
        await self._sink.write_batch(events, durable=durable)

        # Dispatch control events only after they are persisted (record-then-act).
        # Each handler call is isolated so one failure does not skip the rest of
        # the batch or kill the loop.
        if self._control_handler and self._control_types:
            for _plane, e in batch:
                if e.get("type") in self._control_types:
                    try:
                        await self._control_handler(e)
                    except Exception:
                        logger.exception("control_handler failed for event type %s", e.get("type"))

    async def drain(self) -> None:
        """Wait until every published event has been processed (test/shutdown aid)."""
        await self._queue.join()

    async def stop(self) -> None:
        await self.drain()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self._sink.close()
