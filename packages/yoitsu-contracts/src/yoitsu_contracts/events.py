from __future__ import annotations

from typing import ClassVar, Literal

from pydantic import BaseModel, Field

from .artifact import ArtifactBinding


class BaseEvent(BaseModel):
    event_type: ClassVar[str]
    job_id: str = ""
    task_id: str = ""


class LLMRequestData(BaseEvent):
    event_type: ClassVar[str] = "agent.llm.request"
    model: str
    messages_count: int
    tools_count: int
    iteration: int
    iter_hard_cap: int = 0  # hard iteration ceiling (0 = disabled); verifies fuel gauge active
    # Fuel-gauge audit trail: the cumulative cost the agent was last shown (the
    # gauge line appended to the previous turn's tool results) and its denominator.
    # Auditable invariant: gauge_spent_cost at request N == Σ cost(llm.response 1..N-1)
    # recomputed offline from per-call tokens × price. -1.0 = cost tracking inactive.
    gauge_spent_cost: float = -1.0
    gauge_budget_cost: float = -1.0


class LLMResponseData(BaseEvent):
    event_type: ClassVar[str] = "agent.llm.response"
    model: str
    finish_reason: str
    input_tokens: int
    output_tokens: int
    duration_ms: int
    # Provider context-cache split (observability only; 0 when unreported).
    # In-experiment cost stays deterministic total×price — these enable exact
    # real-wallet accounting post-hoc.
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0


class ToolExecData(BaseEvent):
    event_type: ClassVar[str] = "agent.tool.exec"
    tool_name: str
    tool_call_id: str
    arguments_preview: str


class ToolResultData(BaseEvent):
    event_type: ClassVar[str] = "agent.tool.result"
    tool_name: str
    tool_call_id: str
    success: bool
    duration_ms: int
    output_preview: str


class TriggerData(BaseModel):
    """Trigger payload: canonical fields only.

    Required fields:
        goal: The authoritative task description.

    Optional fields:
        role: The role type to execute this task.
        budget: Maximum cost for this task (must be >= 0, 0 means use default).
        repo: Repository URL.
        init_branch: Starting branch.
        bundle: Bundle for artifact loading (optional).
        params: Role-internal behavior flags only.
        eval_spec: How to evaluate this task's output.
        trigger_type: Source type (manual, external, etc.).
        sha: Optional git SHA to pin evo version.
        input_artifacts: Artifacts to materialize in workspace (ADR-0013).

    Legacy fields (prompt, task, repo_url, branch) are rejected.
    Use explicit canonical fields instead.
    """
    model_config = {"extra": "forbid"}  # Reject unknown fields

    trigger_type: str = "manual"
    goal: str = Field(..., min_length=1)  # Required: must be non-empty
    role: str = ""
    budget: float = Field(default=0.0, ge=0.0)  # Must be >= 0, 0 means use default
    repo: str = ""
    init_branch: str = ""
    bundle: str = ""  # Bundle for artifact loading
    params: dict = Field(default_factory=dict)  # role-internal flags only
    eval_spec: EvalSpec | None = None
    sha: str | None = None
    input_artifacts: list[ArtifactBinding] = Field(default_factory=list)  # ADR-0013

    def model_post_init(self, __context) -> None:
        """Validate params does not contain task semantics.

        Per TriggerData docstring: canonical fields (goal, role, budget, repo,
        init_branch, bundle) are top-level, not params. params is for role-internal
        behavior flags only.
        """
        forbidden = {"goal", "budget", "repo", "repo_url", "branch", "init_branch", "task", "prompt", "role", "bundle"}
        violations = forbidden & set(self.params.keys())
        if violations:
            raise ValueError(f"params contains forbidden task semantics: {violations}")


class EvalSpec(BaseModel):
    role: str = ""
    deliverables: list[str] = Field(default_factory=list)
    criteria: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)


class StructuralVerdict(BaseModel):
    success: int = 0
    failed: int = 0
    partial: int = 0
    cancelled: int = 0
    unknown: int = 0


class SemanticVerdict(BaseModel):
    verdict: Literal["pass", "fail", "unknown"] = "unknown"
    summary: str = ""
    criteria_results: list[dict] = Field(default_factory=list)


class TaskTraceEntry(BaseModel):
    job_id: str
    role: str = ""
    outcome: Literal["success", "failed", "partial", "cancelled", "unknown"] = "unknown"
    summary: str = ""
    git_ref: str = ""


class TaskResult(BaseModel):
    structural: StructuralVerdict = Field(default_factory=StructuralVerdict)
    semantic: SemanticVerdict = Field(default_factory=SemanticVerdict)
    trace: list[TaskTraceEntry] = Field(default_factory=list)


class TaskCreatedData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.created"
    task_id: str
    parent_task_id: str = ""
    bundle: str = ""  # Bundle for artifact loading
    goal: str
    source_trigger_id: str = ""
    eval_spec: EvalSpec | None = None


class TaskEvaluatingData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.evaluating"
    task_id: str
    eval_job_id: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class TaskCompletedData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.completed"
    task_id: str
    summary: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class TaskFailedData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.failed"
    task_id: str
    reason: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class TaskPartialData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.partial"
    task_id: str
    reason: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class TaskEvalFailedData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.eval_failed"
    task_id: str
    reason: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class TaskCancelledData(BaseModel):
    event_type: ClassVar[str] = "supervisor.task.cancelled"
    task_id: str
    reason: str = ""
    result: TaskResult = Field(default_factory=TaskResult)


class JobStartedData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.started"
    workspace_path: str
    evo_sha: str = ""
    base_sha: str = ""
    cost_tracking_degraded: bool = False


class JobCompletedData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.completed"
    git_ref: str | None = None
    summary: str = ""
    status: str = "complete"
    code: str = ""
    budget_dim: str = ""
    cost_tracking_degraded: bool = False
    cost: float = 0.0  # ADR-0010: actual cost for budget_variance observation
    input_tokens: int = 0   # cumulative input tokens consumed by this job
    output_tokens: int = 0  # cumulative output tokens consumed by this job
    artifact_bindings: list[ArtifactBinding] = Field(default_factory=list)  # ADR-0013
    # ADR-0017: raw data for observation analysis
    tool_call_history: list[dict] = Field(default_factory=list)  # Tool call history for analyzer


class JobFailedData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.failed"
    error: str
    traceback: str | None = None
    code: str = ""


class SupervisorJobFailedData(BaseEvent):
    event_type: ClassVar[str] = "supervisor.job.failed"
    error: str
    traceback: str | None = None
    code: str = ""
    container_id: str = ""
    container_name: str = ""
    exit_code: int | None = None
    logs_tail: str = ""


class JobCancelledData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.cancelled"
    reason: str = ""
    code: str = "condition_unsatisfied"


class RuntimeIssueData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.runtime_issue"
    stage: str
    fatal: bool = False
    code: str = ""
    names: list[str] = Field(default_factory=list)
    violations: list[str] = Field(default_factory=list)
    error: str = ""


class StageTransitionData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.stage_transition"
    from_stage: str
    to_stage: str


class SpawnTaskData(BaseModel):
    """Spawn payload: canonical fields only.

    Required fields:
        goal: The authoritative task description (what to accomplish).
        role: The role type that should execute this task.

    Optional fields:
        budget: Maximum cost for this task's execution.
        repo: Repository URL (optional; omit for repoless jobs like eval).
        init_branch: Starting branch (optional; defaults to 'main' at runtime).
        sha: Optional git SHA to pin evo version.
        bundle: Bundle for artifact loading (optional; inherited at runtime).
        params: Role-internal behavior flags only (e.g. mode="join").
        eval_spec: How to evaluate this task's output.
        input_artifacts: Artifacts to materialize in workspace (ADR-0013).

    params must NOT contain task semantics (goal/budget/repo/init_branch).
    Legacy fields (prompt, task, repo_url, branch) are rejected.
    """

    model_config = {"extra": "forbid"}  # Reject unknown fields

    goal: str = Field(..., min_length=1)  # Required: must be non-empty
    role: str = ""  # optional; inherited from the spawning agent at runtime (§2.5 single role)
    budget: float = Field(default=0.0, ge=0.0)  # Must be >= 0, 0 means use default
    repo: str = ""  # optional; omit for repoless jobs
    init_branch: str = ""  # optional; defaults to 'main' at runtime
    sha: str | None = None
    bundle: str = ""  # optional; inherited at runtime
    params: dict = Field(default_factory=dict)  # role-internal flags only
    eval_spec: EvalSpec | None = None
    input_artifacts: list[ArtifactBinding] = Field(default_factory=list)  # ADR-0013

    def model_post_init(self, __context) -> None:
        """Validate that params does not contain task semantics.

        Per SpawnTaskData docstring: canonical fields (goal, role, budget, repo,
        init_branch, bundle) are top-level, not params. params is for role-internal
        behavior flags only.
        """
        forbidden = {"goal", "role", "bundle", "budget", "repo", "repo_url", "branch", "init_branch", "task", "prompt"}
        violations = forbidden & set(self.params.keys())
        if violations:
            raise ValueError(f"params contains forbidden task semantics: {violations}. Use top-level fields instead.")


class SpawnRequestData(BaseEvent):
    event_type: ClassVar[str] = "agent.job.spawn_request"
    tasks: list[SpawnTaskData]
    # No join barrier parameter: fork closure is join-all by nature (a fork fires
    # when its inputs arrive), derived from the log by the reentrant parent — not a
    # declarative wait_for/quorum knob (mechanism-not-policy; §11.4).
    # Requester's cumulative LLM cost at request time (live-spend affordability):
    # expand() distributes from (budget − spent_cost), not the static grant —
    # otherwise a job that spends then spawns overcommits and its own continuation
    # starves at epsilon (observed: run-04 assembly death). -1.0 = unknown/legacy.
    spent_cost: float = -1.0


class SupervisorJobLaunchedData(BaseEvent):
    event_type: ClassVar[str] = "supervisor.job.launched"
    source_event_id: str = ""
    goal: str = ""
    role: str = "default"
    role_params: dict = Field(default_factory=dict)
    bundle: str = ""  # Bundle for artifact loading
    repo: str = ""
    init_branch: str = "main"
    evo_sha: str = ""
    budget: float = Field(default=0.0, ge=0.0)  # ADR-0010: for budget_variance observation and replay fidelity
    runtime_kind: str = ""
    container_id: str = ""
    container_name: str = ""
    parent_job_id: str = ""
    input_artifacts: list[ArtifactBinding] = Field(default_factory=list)  # ADR-0013


class SupervisorJobEnqueuedData(BaseEvent):
    event_type: ClassVar[str] = "supervisor.job.enqueued"
    source_event_id: str = ""
    goal: str = ""
    role: str = "default"
    role_params: dict = Field(default_factory=dict)
    bundle: str = ""  # Bundle for artifact loading
    repo: str = ""
    init_branch: str = "main"
    evo_sha: str = ""
    budget: float = Field(default=0.0, ge=0.0)  # ADR-0010: for budget_variance observation and replay fidelity
    parent_job_id: str = ""
    job_context: dict = Field(default_factory=dict)
    queue_state: Literal["ready", "pending", "cancelled"] = "ready"
    input_artifacts: list[ArtifactBinding] = Field(default_factory=list)  # ADR-0013


class SupervisorCheckpointData(BaseModel):
    cursor: str | None = None
    running_jobs: list[str] = Field(default_factory=list)
    pending_jobs: list[str] = Field(default_factory=list)
    ready_queue_size: int = 0
    tasks: dict[str, str] = Field(default_factory=dict)


# ADR-0021: Control-plane bundle trust boundary events.
# Back-ported into this contracts checkout to match trenni 7afb87c, which imports
# them. The local-process experiment bypasses the control-plane capability path
# (roles declare needs=[]), so these models only need to (1) import cleanly and
# (2) validate the bootstrap "switched" event that seeds control_plane_shas.
class BundleControlPlaneSwitched(BaseEvent):
    event_type: ClassVar[str] = "bundle.control_plane.switched"
    bundle: str
    sha: str
    switched_by: str = ""
    reason: str = ""


class ControlPlaneLaunchApplied(BaseEvent):
    event_type: ClassVar[str] = "control_plane.launch_applied"
    bundle: str = ""
    master_sha: str = ""
    capabilities: list[str] = Field(default_factory=list)
