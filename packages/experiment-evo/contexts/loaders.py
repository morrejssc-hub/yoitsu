"""Context loaders for the v1 experiment bundle.

Pure functions decorated with ``@context_provider``, dynamically loaded by the
runtime's context stage. Pruned to the local light path: only the two providers
the planner/actor/join actually use survive. The pasloe-coupled providers
(observation_context, github_context, job_trace, available_roles, eval_context)
and their httpx / EventEmitter dependencies were dropped in the monorepo
migration -- this bundle runs repoless with no event-store REST endpoint.
"""

from __future__ import annotations

from palimpsest.config import JobConfig
from palimpsest.runtime.contexts import context_provider


@context_provider("task_description")
def task_description(task: str, description: str = "Task Description") -> str:
    """Render the primary task description."""
    return f"## {description}\n\n{task}"


@context_provider("join_context")
def join_context(job_config: JobConfig, description: str = "Join Context") -> str:
    """Render the rehydrated child outcomes for a join scriptio.

    Local light path only: the job shell (orchestrator) rehydrates each child's
    outcome from the persisted event log and injects it into ``join.child_states``
    before this scriptio launches (see ``local_orchestrator._rehydrate_join``).
    We render those injected states directly -- there is no live event-store read
    (the EventEmitter fallback of the old control-plane/podman path was dropped in
    the monorepo migration; if nothing is injected we render an empty child list
    rather than reaching for pasloe).
    """
    join = job_config.context.join
    eval_ctx = job_config.context.eval
    if (join is None or not join.child_task_ids) and eval_ctx is None:
        return ""

    child_task_ids = list(join.child_task_ids if join else eval_ctx.child_task_ids)
    injected = list(join.child_states) if (join and getattr(join, "child_states", None)) else []
    latest_by_task = {s.get("task_id", ""): s for s in injected}

    lines = [
        f"## {description}",
        "",
        f"Parent job: {(join.parent_job_id if join else '')}",
    ]
    if join and join.parent_summary:
        lines.extend(["", "### Parent Summary", join.parent_summary])
    if eval_ctx is not None:
        if eval_ctx.goal:
            lines.extend(["", "### Eval Goal", eval_ctx.goal])
        if eval_ctx.deliverables:
            lines.extend(["", "### Expected Deliverables"])
            for item in eval_ctx.deliverables:
                lines.append(f"- {item}")
        if eval_ctx.criteria:
            lines.extend(["", "### Verification Criteria"])
            for item in eval_ctx.criteria:
                lines.append(f"- {item}")
        if eval_ctx.structural:
            lines.extend(["", "### Structural Verdict Snapshot", str(eval_ctx.structural)])

    lines.extend(["", "### Child Task States"])
    for task_id in child_task_ids:
        data = latest_by_task.get(task_id, {})
        status = data.get("status", "unknown")
        summary = data.get("summary") or data.get("reason") or "(no summary yet)"
        lines.append(f"- {task_id}: {status} - {summary}")

    return "\n".join(lines)
