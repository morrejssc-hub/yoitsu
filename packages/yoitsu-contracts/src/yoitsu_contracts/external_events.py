"""External event types for triggering tasks from external systems.

These events are received from external sources like GitHub webhooks,
CI systems, or monitoring services, and converted to TriggerData.

Also includes ReviewProposal trigger for autonomous optimization loop.
"""
from __future__ import annotations

from pydantic import BaseModel, Field
from typing import Literal, Any

from .review_proposal import ReviewProposal


class CIFailureEvent(BaseModel):
    """Event triggered when CI build fails.

    Used to spawn tasks that investigate and fix CI failures.

    Example sources:
    - GitHub Actions workflow failure
    - CircleCI build failure
    - Jenkins job failure
    
    Bundle ownership: The event source (e.g., webhook handler) MUST specify
    which bundle owns this repo. Per Bundle MVP, tasks require explicit bundle.
    """

    source: str = "github_actions"  # Source system
    event_type: Literal["ci_failure"] = "ci_failure"
    repo: str  # Repository URL or slug (owner/repo)
    branch: str  # Branch where failure occurred
    commit_sha: str  # Commit that caused failure
    workflow: str = ""  # Workflow/job name
    run_id: str = ""  # CI run ID for reference
    message: str = ""  # Failure message or summary
    bundle: str = ""  # Team that owns this repo
    budget: float = 0.0  # Budget for investigation task


class IssueLabeledEvent(BaseModel):
    """Event triggered when an Issue receives a specific label.

    Used to spawn tasks that handle labeled issues:
    - "needs-review" -> spawn reviewer task
    - "bug" -> spawn fix task
    - "feature-request" -> spawn planning task
    
    Bundle ownership: The event source (e.g., webhook handler) MUST specify
    which bundle owns this repo. Per Bundle MVP, tasks require explicit bundle.
    """

    source: str = "github_issue"
    event_type: Literal["issue_labeled"] = "issue_labeled"
    repo: str  # Repository URL or slug
    issue_number: int  # Issue number
    label: str  # Label that triggered this event
    title: str = ""  # Issue title
    body: str = ""  # Issue body/description
    author: str = ""  # Issue author
    bundle: str = ""
    budget: float = 0.0


class PRLabeledEvent(BaseModel):
    """Event triggered when a PR receives a specific label.

    Used to spawn tasks that handle labeled PRs:
    - "ready-for-review" -> spawn reviewer task
    - "needs-rebase" -> spawn rebase task
    
    Bundle ownership: The event source (e.g., webhook handler) MUST specify
    which bundle owns this repo. Per Bundle MVP, tasks require explicit bundle.
    """

    source: str = "github_pr"
    event_type: Literal["pr_labeled"] = "pr_labeled"
    repo: str  # Repository URL or slug
    pr_number: int  # PR number
    label: str  # Label that triggered this event
    title: str = ""  # PR title
    body: str = ""  # PR body/description
    head_branch: str = ""  # Source branch
    base_branch: str = "main"  # Target branch
    author: str = ""  # PR author
    bundle: str = ""
    budget: float = 0.0


class ObservationThresholdEvent(BaseModel):
    """Event triggered when observation metrics exceed thresholds.

    Per ADR-0010: This enables automatic review task spawning when
    system observations indicate optimization opportunities.

    Example triggers:
    - budget_variance_ratio > 0.3 for a role
    - preparation_failure_rate > 0.1
    - tool_retry_rate > 0.2
    """

    source: str = "observation_threshold"
    event_type: Literal["observation_threshold"] = "observation_threshold"
    metric_type: Literal["budget_variance", "preparation_failure", "tool_retry"]  # Supported metric types
    threshold: float  # The threshold that was exceeded
    current_value: float  # The current metric value
    role: str | None = None  # Role that triggered threshold (if role-specific)
    bundle: str = ""
    budget: float = 0.5  # Default budget for review task
    window_hours: int = 24  # Observation window


# Label-to-role mapping for automatic task generation
DEFAULT_LABEL_ROLE_MAP: dict[str, str] = {
    "needs-review": "reviewer",
    "ready-for-review": "reviewer",
    "bug": "implementer",
    "ci-failed": "implementer",
}


def ci_failure_to_trigger(event: CIFailureEvent) -> dict:
    """Convert CI failure event to trigger data.

    Generates a goal that asks the agent to investigate and fix the CI failure.
    """
    goal = f"Investigate and fix CI failure on branch {event.branch}"

    if event.message:
        goal += f": {event.message}"

    if event.workflow:
        goal = f"Fix {event.workflow} failure on {event.branch}: {event.message}"

    return {
        "trigger_type": "ci_failure",
        "goal": goal,
        "role": "implementer",
        "repo": event.repo,
        "init_branch": event.branch,
        "bundle": event.bundle,
        "budget": event.budget,
        "sha": event.commit_sha,
    }


def issue_labeled_to_trigger(
    event: IssueLabeledEvent,
    label_role_map: dict[str, str] | None = None,
) -> dict | None:
    """Convert issue labeled event to trigger data.

    Returns None if the label is not in the mapping.
    """
    role_map = label_role_map or DEFAULT_LABEL_ROLE_MAP
    role = role_map.get(event.label)
    if role is None:
        return None

    goal = event.title or f"Handle issue #{event.issue_number}"
    if event.body:
        goal += f": {event.body[:200]}"

    # Build GitHub context for the role
    parts = event.repo.split("/", 1)
    owner = parts[0] if len(parts) > 0 else ""
    repo_name = parts[1] if len(parts) > 1 else ""

    github_context = {
        "issue": {
            "number": event.issue_number,
            "owner": owner,
            "repo": repo_name,
            "url": f"https://github.com/{owner}/{repo_name}/issues/{event.issue_number}",
            "title": event.title,
            "body": event.body,
            "author": event.author,
            "state": "open",
            "labels": [event.label] if event.label else [],
        }
    }

    return {
        "trigger_type": "issue_labeled",
        "goal": goal,
        "role": role,
        "repo": event.repo,
        "bundle": event.bundle,
        "budget": event.budget,
        "params": {
            "issue_number": event.issue_number,
            "label": event.label,
            "github_context": github_context,
        },
    }


def pr_labeled_to_trigger(
    event: PRLabeledEvent,
    label_role_map: dict[str, str] | None = None,
) -> dict | None:
    """Convert PR labeled event to trigger data.

    Returns None if the label is not in the mapping.
    """
    role_map = label_role_map or DEFAULT_LABEL_ROLE_MAP
    role = role_map.get(event.label)
    if role is None:
        return None

    goal = event.title or f"Review PR #{event.pr_number}"

    # Build GitHub context for the reviewer
    parts = event.repo.split("/", 1)
    owner = parts[0] if len(parts) > 0 else ""
    repo_name = parts[1] if len(parts) > 1 else ""

    github_context = {
        "pr": {
            "number": event.pr_number,
            "owner": owner,
            "repo": repo_name,
            "url": f"https://github.com/{owner}/{repo_name}/pull/{event.pr_number}",
            "title": event.title,
            "body": event.body,
            "head_branch": event.head_branch,
            "base_branch": event.base_branch,
            "author": event.author,
            "state": "open",
        }
    }

    return {
        "trigger_type": "pr_labeled",
        "goal": goal,
        "role": role,
        "repo": event.repo,
        "init_branch": event.head_branch,
        "bundle": event.bundle,
        "budget": event.budget,
        "params": {
            "pr_number": event.pr_number,
            "label": event.label,
            "base_branch": event.base_branch,
            "github_context": github_context,
        },
    }


# Review proposal trigger for autonomous optimization loop (ADR-0010)

def observation_threshold_to_trigger(event: ObservationThresholdEvent) -> dict[str, Any]:
    """Convert observation threshold event to trigger data.

    This spawns an optimizer task to analyze the threshold violation
    and produce an optimization proposal (ADR-0010).
    """
    goal = f"Analyze {event.metric_type} threshold violation"
    if event.role:
        goal += f" for {event.role} role"
    goal += f" (current: {event.current_value:.2f}, threshold: {event.threshold:.2f})"

    return {
        "trigger_type": "observation_threshold",
        "goal": goal,
        "role": "optimizer",
        "bundle": event.bundle,
        "budget": event.budget,
        "params": {
            "metric_type": event.metric_type,
            "threshold": event.threshold,
            "current_value": event.current_value,
            "trigger_role": event.role,
            "window_hours": event.window_hours,
            "observation_context": {
                "metric_type": event.metric_type,
                "exceeded_threshold": True,
            },
        },
    }

def review_proposal_to_trigger(proposal: ReviewProposal) -> dict[str, Any]:
    """Convert ReviewProposal to trigger data for spawning optimization task.

    Per ADR-0010: Review Task outputs structured proposals that can be
    automatically converted to optimization tasks.
    """
    trigger = proposal.to_trigger_data(trigger_type="review_proposal")
    # Add evidence summary for context
    if proposal.evidence_events:
        trigger["params"]["evidence_summary"] = [
            {
                "event_type": e.event_type,
                "role": e.role,
                "key_metric": e.key_metric,
            }
            for e in proposal.evidence_events[:5]  # Limit to 5 evidence events
        ]
    return trigger