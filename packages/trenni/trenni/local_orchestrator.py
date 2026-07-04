"""Minimal bus-driven fork-join orchestrator (the agent unit's job layer).

This is the stripped-down job-scheduling layer: it reuses the REAL trenni pieces
(``SpawnHandler.expand`` for fan-out, ``Scheduler`` for dependency-ordered launch,
``RuntimeSpecBuilder`` for the job spec, and an injected
isolation backend) but drops everything in the full Supervisor that the local
"specific-task, run-it-once" experiment does not need (control plane, webhooks,
replay, bundle-repo management, observation aggregation, podman). By NOT calling
``Supervisor._launch`` it also sidesteps the control-plane bootstrap check and the
workspace_manager clone path.

It is event-driven off the EventBus:

  * ``agent.job.spawn_request``  -> expand into child jobs (no separate join job),
                                    stamp edges, enqueue, launch the ready ones.
                                    Records the parent->child task_id mapping.
  * ``agent.job.completed/failed`` -> reap the handle, mark the child's task
                                    terminal, check if all siblings are terminal;
                                    if yes, launch the PARENT's next scriptio
                                    (reentrant parent = join, §11.4).

Every launch publishes ``supervisor.job.launched`` (and ``supervisor.job.enqueued``)
to the same bus carrying ``parent_job_id`` -- the spawn-DAG edge, recorded the
instant the child id is known (the M3 "edge stamping" that makes the DAG readable
straight from the JSONL).

§11.4 reentrant-parent invariant: the orchestrator reads the log AFTER recording the
child terminal event, then checks all-terminal, then launches the parent's next
scriptio. This is the record-then-act ordering: the child's completion event is on
disk before the orchestrator acts on it, so when the parent's next scriptio reads
the log it sees all children's outcomes.
"""

from __future__ import annotations

import asyncio
import logging
import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from yoitsu_contracts.config import BundleSource

from yoitsu_contracts.config import JobContextConfig, JoinContextConfig

from palimpsest.job.event_bus import EventBus, Plane
from palimpsest.job.event_log import JsonlEventLog, collect_child_outcomes
from .runtime_builder import RuntimeSpecBuilder, build_runtime_defaults
from .scheduler import Scheduler
from .spawn_handler import SpawnHandler
from .state import SpawnedJob, SupervisorState

logger = logging.getLogger(__name__)

# Minimum budget granted to a reentrant continuation (epsilon floor).
# Rationale: palimpsest treats max_total_cost=0 as "unlimited" (no gate).
# A non-zero epsilon keeps the gate armed even when the parent is fully spent,
# so the continuation sees honest scarcity and can reach endgame cleanly.
_REENTRY_BUDGET_EPSILON = 0.0001

# Env-var name for the "grant unspent return" refund switch.
# When set to any non-empty, non-"0", non-"false" value, settled children's
# unspent allocations are returned to the parent's pool at join time.
# When unset or disabled: legacy behaviour (B − own_spent − shares_granted).
_SHARE_REFUND_ENV = "HARNESS_SHARE_REFUND"


def _share_refund_enabled() -> bool:
    """Return True when HARNESS_SHARE_REFUND is set and truthy."""
    val = os.environ.get(_SHARE_REFUND_ENV, "").strip().lower()
    return bool(val) and val not in ("0", "false", "no", "off")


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
        # Pass config so expand() reads self_reserve_fraction and spawn_cost from
        # the live config. When a bundle_workspace is supplied (the real forensic
        # harness always passes EVO_WORKSPACE), wire a RoleManager over its flat
        # ADR-0015 roles/ dir so expand() enforces the child role's min_cost floor
        # (and max_cost ceiling) — the credit-clamp safety net against runaway
        # decomposition depth (v1-roadmap §1.2). Without a bundle_workspace (bare
        # orchestrator unit tests) role_reader stays None → floor=0.0, unchanged.
        role_reader = None
        if self._bundle_workspace:
            from palimpsest.runtime.roles import RoleManager

            role_reader = RoleManager(self._bundle_workspace)
        self.spawn_handler = SpawnHandler(self.state, role_reader=role_reader, config=config)

        self._handles: dict[str, object] = {}      # job_id -> JobHandle
        self._leaf_task_ids: set[str] = set()       # child subtasks (1 job == 1 task)
        self._spawn_seq = 0
        self._lock = asyncio.Lock()                 # serialize event handling
        self._done = asyncio.Event()
        self._tree_shared_root: str = ""            # per-spawn-tree shared directory root (§11.1)
        self._tree_corpus_root: str = ""            # per-spawn-tree forensic corpus root (§11.1)
        # §11.4: parent_job_id -> list of child task_ids for that fork.
        # Populated in _handle_spawn; used to check all-terminal on child exit.
        self._children_by_parent: dict[str, list[str]] = {}
        # §11.4: parent_job_id -> continuation sequence number (incremented each
        # time a reentrant scriptio is launched for that parent).
        self._parent_continuation_seq: dict[str, int] = {}
        # Spawn-rejection re-entries per parent (loop guard). When expand() rejects
        # a spawn (credit clamp: parent can't fund children at this depth), the
        # requester ALREADY got an optimistic "spawn emitted" tool response and
        # ended its turn — a silent kill (its would-be shared/ writers never run).
        # We re-enter the parent with the rejection surfaced so it can adapt (write
        # directly), capped so a parent that keeps re-spawning can't loop forever.
        self._spawn_rejections: dict[str, int] = {}

        # Lineage-conserved budget accounting (§ budget-lineage).
        # _shares_granted[job_id]: cumulative sum of child budgets + spawn_cost the
        #   named job committed across all its successful expand() calls.
        #   = Σ(child_share * k + spawn_cost * k) per fork event.
        # _own_spent[job_id]: the named job's OWN actual LLM cost, charged when its
        #   agent.job.completed event lands (JobCompletedData.cost). Children's
        #   actual spend is NOT charged here — their granted share already covers
        #   it (charging both would double-count; unspent share is not refunded).
        #   Reentry budget = max(job.budget - own_spent - shares_granted, epsilon).
        self._shares_granted: dict[str, float] = {}
        self._own_spent: dict[str, float] = {}

        # Refund-mode tracking (HARNESS_SHARE_REFUND).
        # _task_actual_spend[task_id]: cumulative actual LLM cost of ALL jobs
        #   that carry this task_id (own scriptio + all its re-entry continuations).
        #   Populated alongside _own_spent in _handle_terminal.
        # _child_allocations[parent_job_id][child_task_id] = allocated child_share
        #   (budget from expand(), NOT including the per-child spawn_cost).
        #   Used to cap the refund: settled_contribution ≤ allocated_share so that
        #   a child that overspent its budget (palimpsest enforcement slack) never
        #   pushes the parent's remaining budget below current-formula levels.
        self._task_actual_spend: dict[str, float] = {}
        self._child_allocations: dict[str, dict[str, float]] = {}

    # --- public API -------------------------------------------------------
    @property
    def control_types(self) -> frozenset[str]:
        return CONTROL_EVENT_TYPES

    async def run_round(
        self, *, task_id: str, goal: str, role: str, bundle: str = "", repo: str = "",
        budget: float = 1.0, timeout: float | None = None,
        work_root: str = "", corpus_root: str = "",
    ) -> None:
        """Launch the root job and drive the round to completion."""
        # §11.1: mint a fresh per-spawn-tree shared root at the root spawn.
        # All descendants inherit this same root so they share one directory.
        # Scoped under work_root/shared/<task_id>/ when a work_root is supplied;
        # falls back to /tmp/yoitsu-shared/<task_id>/<uuid> when not.
        shared_tree_id = uuid.uuid4().hex
        if work_root:
            self._tree_shared_root = str(Path(work_root) / "shared" / task_id / shared_tree_id)
        else:
            self._tree_shared_root = str(Path("/tmp") / "yoitsu-shared" / task_id / shared_tree_id)

        self._tree_corpus_root = corpus_root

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
            shared_root=self._tree_shared_root,
            corpus_root=self._tree_corpus_root,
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

    def _lineage_conserved_budget(
        self,
        parent_job_id: str,
        parent_budget: float,
        *,
        child_task_ids: list[str] | None = None,
    ) -> tuple[float, dict]:
        """Compute the remaining budget available for a reentrant continuation.

        Returns (budget, audit_fields) where audit_fields carries extra columns
        for the budget_lineage event (settled_children_spend, inflight_shares,
        refund_mode).

        Legacy formula (HARNESS_SHARE_REFUND unset or disabled):
            remaining = B − own_spent − shares_granted

        Refund formula (HARNESS_SHARE_REFUND set/truthy):
            remaining = B − own_spent
                          − Σ min(settled_subtree_spend, allocated_share)  [settled]
                          − Σ allocated_share                              [inflight/unknown]

            "settled" = all join-trigger child task_ids (and their subtrees) are
            terminal, which is guaranteed by the join-all invariant at join time.
            The min() cap ensures a child that overspent its allocation (palimpsest
            enforcement slack) never pushes the parent's remaining below the
            legacy-formula level (monotone improvement guarantee).

            When child_task_ids is None (spawn-rejected path), there are no direct
            children to account for, so the formula degrades to the legacy path.

        Known bounded slack: the spawn-rejected reentry launches before the
        parent's completed event lands, so that continuation misses the current
        scriptio's own cost (≤ one scriptio; the next hop is charged normally).
        """
        spent = self._own_spent.get(parent_job_id, 0.0)
        granted = self._shares_granted.get(parent_job_id, 0.0)
        refund_mode = _share_refund_enabled()

        audit_extra: dict = {"refund_mode": refund_mode}

        if refund_mode and child_task_ids is not None:
            # Refund formula: replace shares_granted with per-child settled accounting.
            # child_allocations[parent_job_id] maps child_task_id -> allocated_share.
            allocations = self._child_allocations.get(parent_job_id, {})
            settled_spend = 0.0
            inflight_shares = 0.0

            for child_tid in child_task_ids:
                allocated = allocations.get(child_tid, 0.0)
                # Compute the actual subtree spend for this child task_id:
                # sum _task_actual_spend for the child's own task_id and all
                # descendant task_ids (those whose task_id starts with child_tid/).
                subtree_spend = sum(
                    v for tid, v in self._task_actual_spend.items()
                    if tid == child_tid or tid.startswith(child_tid + "/")
                )
                # At join time the child IS terminal (join-all invariant), so it
                # is settled.  Cap at allocated share to prevent negative deltas
                # when palimpsest enforcement slack caused a child to overspend.
                settled_spend += min(subtree_spend, allocated)

            # At join time all registered children are terminal → inflight_shares = 0.
            # We record it explicitly for auditability (non-zero only on
            # spawn-rejected path or future partial-join extensions).
            inflight_shares = 0.0

            remaining = parent_budget - spent - settled_spend - inflight_shares
            audit_extra["settled_children_spend"] = settled_spend
            audit_extra["inflight_shares"] = inflight_shares
            logger.debug(
                "refund-mode budget for reentry of %s: B=%.6f spent=%.6f "
                "settled_spend=%.6f inflight=%.6f → %.6f",
                parent_job_id, parent_budget, spent, settled_spend, inflight_shares,
                max(remaining, _REENTRY_BUDGET_EPSILON),
            )
        else:
            # Legacy formula: B − own_spent − shares_granted.
            remaining = parent_budget - spent - granted
            audit_extra["settled_children_spend"] = None
            audit_extra["inflight_shares"] = None
            logger.debug(
                "lineage-conserved budget for reentry of %s: B=%.6f spent=%.6f granted=%.6f → %.6f",
                parent_job_id, parent_budget, spent, granted,
                max(remaining, _REENTRY_BUDGET_EPSILON),
            )

        budget = max(remaining, _REENTRY_BUDGET_EPSILON)
        return budget, audit_extra

    # --- handlers ---------------------------------------------------------
    async def _handle_spawn(self, data: dict) -> None:
        parent_job_id = data.get("job_id", "")
        self._spawn_seq += 1
        ev = _EventLike(id=f"{parent_job_id}:spawn:{self._spawn_seq}", data=data)
        try:
            plan = self.spawn_handler.expand(ev)
        except ValueError as exc:
            # Credit clamp rejected the spawn (can't fund children at this depth).
            # Surface it instead of silently dropping (the requester thinks it
            # succeeded) and re-enter the parent with the facts; how to proceed
            # is the agent's call (§6).
            tasks = data.get("tasks", []) or []
            await self._handle_spawn_rejected(parent_job_id, tasks, str(exc))
            return

        # Lineage-conserved budget accounting: record shares committed by this expand().
        # Σ child budgets = k * child_share (all children get the same share).
        # spawn_cost per child = sc from config (default 0.001).
        # Together this is what expand() has deducted from the parent's pool.
        sc = self.config.spawn_cost if self.config is not None else 0.001
        k_spawned = len(plan.jobs)
        shares_this_fork = sum(j.budget for j in plan.jobs) + sc * k_spawned
        prev = self._shares_granted.get(parent_job_id, 0.0)
        self._shares_granted[parent_job_id] = prev + shares_this_fork

        # Refund-mode tracking: record per-child allocated share keyed by child task_id.
        # Budget per job is the child_share from expand(); task_id pairs each job.
        child_alloc = self._child_allocations.setdefault(parent_job_id, {})
        for job in plan.jobs:
            child_alloc[job.task_id] = job.budget

        # §11.1: propagate the spawn-tree shared root to all jobs produced by this
        # spawn event.  The parent job's shared_root is the authoritative value; if
        # the parent is not found (shouldn't happen) fall back to _tree_shared_root.
        parent_job = self.state.jobs_by_id.get(parent_job_id)
        inherited_shared_root = (
            parent_job.shared_root if parent_job and parent_job.shared_root
            else self._tree_shared_root
        )
        inherited_corpus_root = (
            parent_job.corpus_root if parent_job and parent_job.corpus_root
            else self._tree_corpus_root
        )
        for job in plan.jobs:
            if not job.shared_root:
                job.shared_root = inherited_shared_root
            if not job.corpus_root:
                job.corpus_root = inherited_corpus_root

        # §11.4: record the parent -> child task_id mapping so that when a child
        # exits we can check whether all siblings are terminal.
        child_task_ids = [task.task_id for task in plan.child_tasks]
        if child_task_ids:
            self._children_by_parent[parent_job_id] = child_task_ids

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

    # Factual mechanism notice folded into the re-entered parent's goal: it states
    # ONLY what happened (spawn rejected, why, sub-tasks not created) and stops.
    # It must NOT prescribe a recovery ("continue with the tools you have", "solve
    # directly") — that is policy, and steering the agent's response would leak a
    # decomposition heuristic into the dependent variable (§6 mechanism-not-policy).
    # Like any tool-error, it reports the consequence; the agent decides what to do.
    #
    # The notice is now dynamic (includes the rejection reason verbatim and the
    # full list of rejected sub-task goals), so it is built by _build_spawn_rejected_notice()
    # rather than stored as a class constant.  _SPAWN_REJECTED_NOTICE_PREFIX is kept
    # as a stable marker string for tests that need to detect notice presence.
    _SPAWN_REJECTED_NOTICE_PREFIX = "\n\n[system] Spawn rejected:"

    # Per-goal character cap: large and mechanical (not a summarisation judgment).
    # Goals exceeding this are truncated with "(truncated)" appended so the model
    # still sees the bulk of the plan.
    _SPAWN_REJECTED_GOAL_CAP = 4000

    _MAX_SPAWN_REJECTION_REENTRIES = 2

    @classmethod
    def _build_spawn_rejected_notice(cls, reason: str, tasks: list) -> str:
        """Build the factual spawn-rejection notice (no advice, no policy).

        Includes:
          - the rejection reason verbatim (contains child_share/floor numbers)
          - the full goal text of every rejected sub-task (verbatim, up to the
            per-goal cap; truncated goals are marked "(truncated)" — no editorial
            selection is made)

        Tasks may be dicts (raw spawn_request data) or objects with a .goal attr.
        """
        reason_text = reason.rstrip()
        if not reason_text.endswith("."):
            reason_text += "."
        lines: list[str] = [
            f"{cls._SPAWN_REJECTED_NOTICE_PREFIX} {reason_text}"
            f" The requested sub-tasks were NOT created and will not run."
        ]
        if tasks:
            lines.append(" The rejected sub-task goals were:")
            for i, t in enumerate(tasks, 1):
                goal: str = (
                    t.get("goal", "") if isinstance(t, dict)
                    else str(getattr(t, "goal", t))
                )
                if len(goal) > cls._SPAWN_REJECTED_GOAL_CAP:
                    goal = goal[: cls._SPAWN_REJECTED_GOAL_CAP] + " (truncated)"
                lines.append(f" {i}. {goal}")
        return "\n".join(lines)

    async def _handle_spawn_rejected(self, parent_job_id: str, tasks: list, reason: str) -> None:
        """Surface a credit-clamp spawn rejection and re-enter the parent (bounded).

        expand() raised, so no child mapping was installed and (unlike a normal
        fork) no children will ever complete to trigger the parent's continuation.
        Without this the parent is silently orphaned. We publish a visible
        ``agent.job.spawn_rejected`` lineage event (so the log/analyzer sees the
        kill) and relaunch the parent's scriptio with the rejection folded into its
        goal, capped by ``_MAX_SPAWN_REJECTION_REENTRIES`` to bound re-spawn loops.
        """
        k = len(tasks)
        notice = self._build_spawn_rejected_notice(reason, tasks)
        parent_job = self.state.jobs_by_id.get(parent_job_id)
        # Compute lineage-conserved budget for the reentry BEFORE publishing the
        # event so we can include the audit fields (§ budget-lineage).
        # spawn-rejected: the share was NOT granted (expand() raised), so only
        # deduct own_spent (this job's prior scriptio cost, if landed) + previously
        # granted shares. Do NOT deduct the rejected spawn's share — never committed.
        # For spawn-rejected path, child_task_ids=None: no children to settle.
        _parent_b = parent_job.budget if parent_job is not None else 0.0
        budget_granted, _audit_extra = self._lineage_conserved_budget(
            parent_job_id, _parent_b, child_task_ids=None
        )
        _own_spent_val = self._own_spent.get(parent_job_id, 0.0)
        _shares_granted_val = self._shares_granted.get(parent_job_id, 0.0)
        self.bus.publish(
            {
                "source_id": "orchestrator",
                "type": "agent.job.spawn_rejected",
                "data": {
                    "job_id": parent_job_id,
                    "k": k,
                    "reason": reason,
                    # Audit trail for budget lineage (§ budget-lineage)
                    "budget_granted": budget_granted,
                    "own_spent": _own_spent_val,
                    "shares_granted": _shares_granted_val,
                    **_audit_extra,
                },
            },
            Plane.LINEAGE,
        )
        if parent_job is None:
            logger.warning("spawn-rejected parent %r not found in state", parent_job_id)
            return

        # Loop guard keyed on the TASK lineage, not the job_id: every re-entered
        # scriptio (`{parent}-r{seq}`) gets a fresh job_id but keeps the parent's
        # task_id, so a per-job_id cap would never trip (each re-entry re-spawns
        # under a new id). Cap per task lineage instead.
        lineage_key = parent_job.task_id or parent_job_id
        seen = self._spawn_rejections.get(lineage_key, 0)
        if seen >= self._MAX_SPAWN_REJECTION_REENTRIES:
            logger.warning(
                "task %s spawn rejected %d× (cap reached) — not re-entering again",
                lineage_key, seen + 1,
            )
            return
        self._spawn_rejections[lineage_key] = seen + 1

        # KNOWN RACE (best-effort re-entry): if the rejected parent is a LEAF child
        # in some grandparent's join set, the grandparent's continuation may already
        # have fired on this parent's first completion — so this re-entry (which does
        # the parent's real work, e.g. writing shared/) can run CONCURRENTLY with a
        # grandparent join that reads before we write. We do NOT register this
        # continuation into the grandparent's dependency set: making the join wait
        # for it would serialize the read-after-write, and enforced serialization is
        # exactly the coordination the experiment must observe emerge, not bake in
        # (§6). Consequence: the re-entered write to shared/ is best-effort w.r.t. a
        # racing reader. Whether to close this race is an open design decision.
        seq = self._parent_continuation_seq.get(parent_job_id, 0) + 1
        self._parent_continuation_seq[parent_job_id] = seq
        parent_join = getattr(parent_job.job_context, "join", None) if parent_job.job_context else None
        parent_summary = (
            str(getattr(parent_join, "parent_summary", "") or "").strip()
            or str(parent_job.goal or "")
        )
        continuation = SpawnedJob(
            job_id=f"{parent_job_id}-r{seq}",
            source_event_id=f"spawn_rejected:{parent_job_id}:r{seq}",
            goal=parent_summary + notice,
            role=parent_job.role,
            role_params={},
            repo=parent_job.repo,
            init_branch=parent_job.init_branch,
            bundle_sha=parent_job.bundle_sha,
            # Lineage-conserved: budget from _lineage_conserved_budget (legacy or
            # refund formula per HARNESS_SHARE_REFUND). Spawn-rejected path:
            # child_task_ids=None → legacy formula, i.e. B - own_spent - shares_granted.
            # The rejected share was NOT granted (expand raised), so it is NOT deducted.
            budget=budget_granted,
            task_id=parent_job.task_id or parent_job_id,
            job_context=JobContextConfig(
                join=JoinContextConfig(
                    parent_job_id=parent_job_id,
                    parent_task_id=parent_job.task_id or parent_job_id,
                    parent_summary=parent_summary,
                    child_task_ids=[],      # no children — nothing to rehydrate
                )
            ),
            parent_job_id=parent_job_id,
            bundle=parent_job.bundle,
            shared_root=parent_job.shared_root,
            corpus_root=parent_job.corpus_root,
        )
        self.state.jobs_by_id[continuation.job_id] = continuation
        self._emit_lineage("supervisor.job.enqueued", continuation)
        await self._launch_job(continuation)

    async def _handle_terminal(self, data: dict, term_state: str) -> None:
        job_id = data.get("job_id", "")
        job = self.state.jobs_by_id.get(job_id)

        handle = self._handles.pop(job_id, None)
        if handle is not None:
            await self.backend.remove(handle)
        self.state.running_jobs.pop(job_id, None)

        await self.scheduler.record_job_terminal(job_id=job_id, failed=(term_state == "failed"))

        # Only leaf child tasks (1 job == 1 task) are marked terminal. The root
        # task is settled by the running/pending emptiness check, not by a
        # task-terminal flag.
        task_id = job.task_id if job else data.get("task_id", "")
        if task_id in self._leaf_task_ids:
            await self.scheduler.mark_task_terminal(task_id=task_id, state=term_state)

        # Lineage-conserved budget accounting: charge the completing job's OWN
        # actual LLM cost to its OWN pool — this is what its reentrant continuation
        # (keyed by this job_id) must have deducted. Do NOT charge it to the
        # parent's pool: the parent already paid via the granted share.
        # Only agent.job.completed carries a cost field (failed jobs have no cost).
        if term_state == "completed" and job_id:
            own_cost = float(data.get("cost", 0.0))
            self._own_spent[job_id] = self._own_spent.get(job_id, 0.0) + own_cost
            # Refund-mode tracking: accumulate per-task actual spend so that at join
            # time we can compute the settled child subtree spend.
            if task_id:
                self._task_actual_spend[task_id] = (
                    self._task_actual_spend.get(task_id, 0.0) + own_cost
                )

        # §11.4: after recording the terminal event, check if all children of the
        # parent's fork are now terminal (record-then-act invariant: the event is
        # on disk before we react). If so, launch the parent's next scriptio.
        parent_job_id = job.parent_job_id if job else ""
        if parent_job_id and parent_job_id in self._children_by_parent:
            await self._maybe_launch_parent_continuation(parent_job_id)

        await self._launch_ready()

    # --- launch -----------------------------------------------------------
    async def _launch_ready(self) -> None:
        while not self.state.ready_queue.empty() and self.scheduler.has_capacity():
            job = self.state.ready_queue.get_nowait()
            self.state.pending_jobs.pop(job.job_id, None)
            if job.job_id in self._handles:  # idempotency guard
                continue
            await self._launch_job(job)

    def _rehydrate_continuation(self, job: SpawnedJob) -> None:
        """Inject children's outcomes into a reentrant-parent scriptio's join context.

        Called just before launching the parent's next scriptio.  The children's
        terminal events are already on disk (record-then-act invariant), so reading
        the log here is race-free.  No-op when no log is configured or the job
        carries no join context."""
        if self._event_log is None:
            return
        join = getattr(job.job_context, "join", None) if job.job_context else None
        if join is None or not join.child_task_ids:
            return
        join.child_states = collect_child_outcomes(self._event_log, list(join.child_task_ids))
        if not join.child_states:
            # All children should be terminal before the reentrant parent launches
            # (record-then-act guarantees their events are on disk). Zero outcomes
            # means a broken premise -- typically child agent.job.* events missing
            # task_id, or a wrong log path. Surface it: otherwise the context
            # renders every child as "unknown".
            logger.warning(
                "reentrant parent %s: rehydrated 0 outcomes for %d child task(s) %s -- "
                "check that child agent.job.* events carry task_id and the log path is right",
                job.job_id, len(join.child_task_ids), list(join.child_task_ids),
            )

    async def _maybe_launch_parent_continuation(self, parent_job_id: str) -> None:
        """§11.4: if all children of parent_job_id's fork are terminal, launch the
        parent's next scriptio.  v1 = join-all; no quorum or cancel.

        Must be called after the child's terminal event has been recorded (record-
        then-act invariant holds; we read the log only at launch time below).
        """
        child_task_ids = self._children_by_parent.get(parent_job_id, [])
        if not child_task_ids:
            return

        # Check whether all children are in a terminal task state.
        task_states = self.state.task_states()
        _TERMINAL = {"completed", "failed", "cancelled", "eval_failed", "partial"}
        all_terminal = all(
            task_states.get(tid, "") in _TERMINAL
            for tid in child_task_ids
        )
        if not all_terminal:
            return

        # All children are terminal.  Retrieve the parent job and compute a fresh
        # job_id for the reentrant scriptio (prevents collision with the original).
        parent_job = self.state.jobs_by_id.get(parent_job_id)
        if parent_job is None:
            logger.warning("reentrant parent: parent job %r not found in state", parent_job_id)
            return

        seq = self._parent_continuation_seq.get(parent_job_id, 0) + 1
        self._parent_continuation_seq[parent_job_id] = seq
        # Remove the mapping so a future fork from the reentrant scriptio can
        # install its own children without triggering an extra continuation.
        del self._children_by_parent[parent_job_id]

        continuation_job_id = f"{parent_job_id}-r{seq}"
        # Preserve the original parent goal: if the parent itself was a reentrant
        # scriptio its job_context.join.parent_summary holds the root goal.
        parent_join = getattr(parent_job.job_context, "join", None) if parent_job.job_context else None
        parent_summary = (
            str(getattr(parent_join, "parent_summary", "") or "").strip()
            or str(parent_job.goal or "")
        )

        # Lineage-conserved budget: pass child_task_ids so refund-mode can compute
        # settled subtree spend per direct child.
        join_budget_granted, _join_audit = self._lineage_conserved_budget(
            parent_job_id, parent_job.budget, child_task_ids=child_task_ids
        )
        join_own_spent = self._own_spent.get(parent_job_id, 0.0)
        join_shares_granted = self._shares_granted.get(parent_job_id, 0.0)
        logger.debug(
            "join reentry %s: B=%.6f spent=%.6f granted=%.6f → budget=%.6f",
            continuation_job_id, parent_job.budget, join_own_spent, join_shares_granted, join_budget_granted,
        )

        continuation = SpawnedJob(
            job_id=continuation_job_id,
            source_event_id=f"join:{parent_job_id}:r{seq}",
            goal=parent_summary,
            role=parent_job.role,
            role_params={},           # §2.5 single role: no mode='join'
            repo=parent_job.repo,
            init_branch=parent_job.init_branch,
            bundle_sha=parent_job.bundle_sha,
            # Lineage-conserved: remaining = max(B - own_spent - shares_granted, ε)
            # (legacy) or refund formula (HARNESS_SHARE_REFUND enabled).
            budget=join_budget_granted,
            task_id=parent_job.task_id or parent_job_id,
            job_context=JobContextConfig(
                join=JoinContextConfig(
                    parent_job_id=parent_job_id,
                    parent_task_id=parent_job.task_id or parent_job_id,
                    parent_summary=parent_summary,
                    child_task_ids=child_task_ids,
                )
            ),
            parent_job_id=parent_job_id,
            bundle=parent_job.bundle,
            shared_root=parent_job.shared_root,
            corpus_root=parent_job.corpus_root,
        )
        self.state.jobs_by_id[continuation.job_id] = continuation
        self._emit_lineage("supervisor.job.enqueued", continuation)
        # Emit budget audit trail for this join-reentry continuation (§ budget-lineage).
        # Separate event so the standard enqueued payload is not altered.
        # Extra audit fields (settled_children_spend, inflight_shares, refund_mode)
        # are appended from _join_audit without altering existing field semantics.
        self.bus.publish(
            {
                "source_id": "orchestrator",
                "type": "agent.job.budget_lineage",
                "data": {
                    "job_id": continuation.job_id,
                    "parent_job_id": parent_job_id,
                    "reentry_kind": "join",
                    "budget_granted": join_budget_granted,
                    "own_spent": join_own_spent,
                    "shares_granted": join_shares_granted,
                    "parent_budget": parent_job.budget,
                    **_join_audit,
                },
            },
            Plane.LINEAGE,
        )
        # Rehydrate before launch so child outcomes are in job_context.join.child_states
        self._rehydrate_continuation(continuation)
        await self._launch_job(continuation)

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
        # §11.1: inject the per-spawn-tree shared root as an env var so the child
        # runner can populate cap_ctx.resources['shared_root'] before capability setup.
        extra_env: dict[str, str] | None = None
        if job.shared_root or job.corpus_root:
            extra_env = {}
            if job.shared_root:
                extra_env["YOITSU_SHARED_ROOT"] = job.shared_root
            if job.corpus_root:
                extra_env["YOITSU_CORPUS_ROOT"] = job.corpus_root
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
            extra_env=extra_env,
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
