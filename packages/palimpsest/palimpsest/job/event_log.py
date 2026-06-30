"""Read half of the agent unit's I/O boundary: the parent-side event log.

The one-shot palimpsest child writes every event out through a pipe (see
``palimpsest.fd_emitter``) and *never reads* the store -- its only reader, the
context stage, is rehydrated by the parent instead. This module is that reader:
the job shell (the orchestrator) reads the persisted JSONL the bus wrote and
reconstructs the child outcomes a join needs.

Why the read lives here and not in the child: the LLM interaction loop needs no
read access at all; only the context/rehydration step does, and that is a job-
layer concern. Keeping reads parent-side means the child stays a pure compute
process (write-only via fd) and the module remains the unit's single reader of
the persisted log (event_bus.py seam 4). Because the bus dispatches control
events *after* persisting them (record-then-act), by the time the orchestrator
reacts to a child's completion that event is already on disk -- so reading the
log at join-launch is race-free.

Lines are the JSONL frames the bus persisted: ``{"source_id", "type", "data"}``
(no server-assigned id/ts over the local pipe), so ordering is the file order,
captured here as ``seq``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class LoggedEvent:
    """One persisted event. ``seq`` is the 0-based file position (the only
    available ordering, since local frames carry no id/ts)."""

    seq: int
    source_id: str
    type: str
    data: dict


class JsonlEventLog:
    """Read-only view over the bus's JSONL log.

    Tolerant of malformed/partial lines (skipped) so a half-written tail never
    crashes a reader; the bus writes whole batches, so this is belt-and-braces.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def read(self, *, type_: str | None = None, source: str | None = None) -> list[LoggedEvent]:
        if not self._path.is_file():
            return []
        events: list[LoggedEvent] = []
        with open(self._path, "r", encoding="utf-8") as fh:
            for seq, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    frame = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(frame, dict):
                    continue
                etype = frame.get("type", "")
                if type_ is not None and etype != type_:
                    continue
                src = frame.get("source_id", "")
                if source is not None and src != source:
                    continue
                data = frame.get("data", {})
                events.append(
                    LoggedEvent(
                        seq=seq,
                        source_id=src,
                        type=etype,
                        data=data if isinstance(data, dict) else {},
                    )
                )
        return events


# Terminal agent-job event types -> the status string the join_context loader
# renders. (The local orchestrator emits job-level terminal events; the original
# loader keyed off supervisor.task.* events, which the local light path does not
# produce -- so rehydration is rebuilt from the job level here.)
_TERMINAL_STATUS = {
    "agent.job.completed": "completed",
    "agent.job.failed": "failed",
    "agent.job.cancelled": "cancelled",
}


def collect_child_outcomes(
    log: JsonlEventLog, child_task_ids: list[str]
) -> list[dict]:
    """Rehydrate the latest terminal outcome for each child task from the log.

    Returns one dict per task that reached a terminal state, in ``child_task_ids``
    order, shaped for the ``join_context`` loader: ``{task_id, status, summary,
    job_id}``. Tasks with no terminal event yet are omitted (the loader renders
    them as ``unknown``). Events carry ``task_id``/``job_id`` because the palimpsest
    EventGateway stamps them on every emitted event.
    """
    wanted = set(child_task_ids)
    # Single ordered pass over the log: read() yields events in file order, so a
    # later terminal event for a task naturally overwrites an earlier one (last
    # write wins), regardless of event type.
    latest: dict[str, dict] = {}
    for ev in log.read():
        status = _TERMINAL_STATUS.get(ev.type)
        if status is None:
            continue
        task_id = ev.data.get("task_id", "")
        if task_id not in wanted:
            continue
        summary = (
            str(ev.data.get("summary") or ev.data.get("error") or "").strip()
            or "(no summary)"
        )
        latest[task_id] = {
            "task_id": task_id,
            "status": status,
            "summary": summary,
            "job_id": ev.data.get("job_id", ""),
        }
    return [latest[tid] for tid in child_task_ids if tid in latest]
