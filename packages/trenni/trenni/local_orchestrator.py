"""Minimal bus-driven fork-join orchestrator (the agent unit's job layer).

This is the stripped-down job-scheduling layer: it reuses the REAL trenni pieces
(``SpawnHandler.expand`` for fan-out + join construction, ``Scheduler`` /
``evaluate_condition`` for conditional launch, ``RuntimeSpecBuilder`` for the job
spec, and an injected isolation backend) but drops everything in the full
Supervisor that the local "specific-task, run-it-once" experiment does not need
(control plane, webhooks, replay, bundle-repo management, observation aggregation,
podman). By NOT calling ``Supervisor._launch`` it also sidesteps the control-plane
bootstrap check and the workspace_manager clone path.

It is event-driven off the EventBus:

  * ``agent.job.spawn_request``  -> expand into child + join jobs, stamp edges,
                                    enqueue, launch the ready ones.
  * ``agent.job.completed/failed`` -> reap the handle, mark the child's task
                                    terminal so the join's AllCondition advances,
                                    launch whatever became ready.

Every launch publishes ``supervisor.job.launched`` (and ``supervisor.job.enqueued``)
to the same bus carrying ``parent_job_id`` -- the spawn-DAG edge, recorded the
instant the child id is known (the M3 "edge stamping" that makes the DAG readable
straight from the JSONL).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from pathlib import Path

from yoitsu_contracts.conditions import condition_to_data
from yoitsu_contracts.config import BundleSource

from palimpsest.job.event_bus import EventBus, Plane
from palimpsest.job.event_log import JsonlEventLog, collect_child_outcomes
from .runtime_builder import RuntimeSpecBuilder, build_runtime_defaults
from .scheduler import Scheduler
from .spawn_handler import SpawnHandler
from .state import SpawnedJob, SupervisorState

logger = logging.getLogger(__name__)

# The lineage events the orchestrator reacts to (registered as the bus control set).
CONTROL_EVENT_TYPES = frozenset({
    "agent.job.spawn_request",
    "agent.job.completed",
    "agent.job.failed",
})


@dataclass
class _EventLike:
    """The shape SpawnHandler.expand needs: an id (hash seed) + a data mapping."""

    id: str
    data: dict


class LocalOrchestrator:
    def __init__(
        self,
        *,
        config,
        backend,
        bus: EventBus,
        max_workers: int = 4,
        event_log_path: str | Path | None = None,
        bundle_workspace: str | Path | None = None,
    ) -> None:
        self.config = config
        self.defaults = build_runtime_defaults(config)
        self.builder = RuntimeSpecBuilder(config, self.defaults)
        self.backend = backend
        self.bus = bus
        # Host path of the evo checkout (roles/, prompts/, contexts/, tools/) that
        # the child runner loads code from. RuntimeSpecBuilder hardcodes the
        # container-internal mount point; the LocalProcessBackend rewrites it back
        # to this host path. The palimpsest runner *requires* bundle_source.workspace
        # (it raises missing_bundle_workspace otherwise), so the local light path
        # must supply it even though there is no real bundle repo to clone.
        self._bundle_workspace = str(bundle_workspace) if bundle_workspace else ""
        # Read half of the unit boundary: when set, a join job is rehydrated from
        # this persisted log just before launch (the job shell does the read; the
        # child never touches the store). Same file the bus's JsonlSink writes.
        self._event_log = JsonlEventLog(event_log_path) if event_log_path else None
        self.state = SupervisorState()
        self.scheduler = Scheduler(self.state, max_workers=max_workers)
        self.spawn_handler = SpawnHandler(self.state)

        self._handles: dict[str, object] = {}      # job_id -> JobHandle
        self._leaf_task_ids: set[str] = set()       # child subtasks (1 job == 1 task)
        self._spawn_seq = 0
        self._lock = asyncio.Lock()                 # serialize event handling
        self._done = asyncio.Event()

    # --- public API -------------------------------------------------------
    @property
    def control_types(self) -> frozenset[str]:
        return CONTROL_EVENT_TYPES

    async def run_round(
        self, *, task_id: str, goal: str, role: str, bundle: str = "", repo: str = "",
        budget: float = 1.0, timeout: float | None = None,
    ) -> None:
        """Launch the root job and drive the round to completion."""
        root = SpawnedJob(
            job_id=f"{task_id}-root",
            source_event_id="trigger",
            goal=goal,
            role=role,
            repo=repo,
            init_branch="main",
            bundle_sha=None,
            budget=budget,
            task_id=task_id,
            bundle=bundle,
            parent_job_id="",
        )
        self.state.jobs_by_id[root.job_id] = root
        async with self._lock:
            await self._launch_job(root)
        if timeout is not None:
            await asyncio.wait_for(self._done.wait(), timeout=timeout)
        else:
            await self._done.wait()

    async def on_event(self, event: dict) -> None:
        """Bus control_handler: dispatch lineage events that drive the round."""
        async with self._lock:
            etype = event.get("type", "")
            data = event.get("data", {}) or {}
            if etype == "agent.job.spawn_request":
                await self._handle_spawn(data)
            elif etype in ("agent.job.completed", "agent.job.failed"):
                term = "completed" if etype.endswith("completed") else "failed"
                await self._handle_terminal(data, term)
            self._check_done()

    # --- handlers ---------------------------------------------------------
    async def _handle_spawn(self, data: dict) -> None:
        parent_job_id = data.get("job_id", "")
        self._spawn_seq += 1
        ev = _EventLike(id=f"{parent_job_id}:spawn:{self._spawn_seq}", data=data)
        plan = self.spawn_handler.expand(ev)

        for task in plan.child_tasks:
            self.scheduler.record_task_submission(
                task_id=task.task_id, goal=task.goal,
                source_event_id=task.source_event_id, spec=task.spec,
            )
            self._leaf_task_ids.add(task.task_id)

        for job in plan.jobs:
            self.state.jobs_by_id[job.job_id] = job
            self._emit_lineage("supervisor.job.enqueued", job)
            await self.scheduler.enqueue(job)

        await self._launch_ready()

    async def _handle_terminal(self, data: dict, term_state: str) -> None:
        job_id = data.get("job_id", "")
        job = self.state.jobs_by_id.get(job_id)

        handle = self._handles.pop(job_id, None)
        if handle is not None:
            await self.backend.remove(handle)
        self.state.running_jobs.pop(job_id, None)

        await self.scheduler.record_job_terminal(job_id=job_id, failed=(term_state == "failed"))

        # Advance the join condition: only leaf child tasks (1 job == 1 task) are
        # marked terminal. The root task (planner + join share it) is settled by the
        # running/pending emptiness check, not by a task-terminal flag.
        task_id = job.task_id if job else data.get("task_id", "")
        if task_id in self._leaf_task_ids:
            await self.scheduler.mark_task_terminal(task_id=task_id, state=term_state)

        await self._launch_ready()

    # --- launch -----------------------------------------------------------
    async def _launch_ready(self) -> None:
        while not self.state.ready_queue.empty() and self.scheduler.has_capacity():
            job = self.state.ready_queue.get_nowait()
            self.state.pending_jobs.pop(job.job_id, None)
            if job.job_id in self._handles:  # idempotency guard
                continue
            await self._launch_job(job)

    def _rehydrate_join(self, job: SpawnedJob) -> None:
        """If this is a join job, inject its children's outcomes (read from the
        persisted log) so the in-process join_context loader renders without a
        live store read. No-op for non-join jobs or when no log is configured."""
        if self._event_log is None:
            return
        join = getattr(job.job_context, "join", None) if job.job_context else None
        if join is None or not join.child_task_ids:
            return
        join.child_states = collect_child_outcomes(self._event_log, list(join.child_task_ids))
        if not join.child_states:
            # All children were supposed to be terminal before the join launches
            # (record-then-act guarantees their events are on disk). Zero outcomes
            # means a broken premise -- typically child agent.job.* events missing
            # task_id, or a wrong log path. Surface it: otherwise the join silently
            # renders every child as "unknown".
            logger.warning(
                "join %s: rehydrated 0 outcomes for %d child task(s) %s -- check "
                "that child agent.job.* events carry task_id and the log path is right",
                job.job_id, len(join.child_task_ids), list(join.child_task_ids),
            )

    def _bundle_source_for(self, job: SpawnedJob):
        """Supply bundle_source so the child runner can locate its evo code.

        Repoless local jobs have no bundle repo, but the runner still requires a
        bundle_source.workspace to find roles/prompts/contexts. We point it at the
        host evo checkout; build() maps it to the container mount point and the
        LocalProcessBackend rewrites it back to this host path. None when no
        bundle_workspace is configured (e.g. a FakeBackend test that never runs
        a real subprocess)."""
        if not self._bundle_workspace:
            return None
        return BundleSource(
            name=job.bundle or "local",
            repo_uri="",
            selector="main",
            resolved_ref=job.bundle_sha or "",
            workspace=self._bundle_workspace,
        )

    async def _launch_job(self, job: SpawnedJob) -> None:
        self._rehydrate_join(job)
        spec = self.builder.build(
            job_id=job.job_id,
            task_id=job.task_id or job.job_id,
            source_event_id=job.source_event_id,
            goal=job.goal,
            role=job.role,
            role_params=job.role_params,
            bundle=job.bundle,
            repo=job.repo,
            init_branch=job.init_branch or "main",
            bundle_sha=job.bundle_sha,
            budget=job.budget,
            job_context=job.job_context,
            bundle_source=self._bundle_source_for(job),
        )
        await self.backend.ensure_ready(spec)
        handle = await self.backend.prepare(spec)
        await self.backend.start(handle)
        self._handles[job.job_id] = handle
        self.state.running_jobs[job.job_id] = handle
        self._emit_lineage("supervisor.job.launched", job)

    def _emit_lineage(self, event_type: str, job: SpawnedJob) -> None:
        self.bus.publish(
            {
                "source_id": "orchestrator",
                "type": event_type,
                "data": {
                    "job_id": job.job_id,
                    "parent_job_id": job.parent_job_id,  # the spawn-DAG edge
                    "role": job.role,
                    "task_id": job.task_id,
                    "goal": job.goal,
                    "condition": condition_to_data(job.condition),
                },
            },
            Plane.LINEAGE,
        )

    def _check_done(self) -> None:
        if (
            not self.state.running_jobs
            and not self.state.pending_jobs
            and self.state.ready_queue.empty()
        ):
            self._done.set()
