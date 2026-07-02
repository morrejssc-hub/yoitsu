from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .artifact import ArtifactBinding


# === ADR-0015: Bundle Source and Target Source ===


class AnalyzerVersion(BaseModel):
    """Three-party SHA for observation reproducibility (ADR-0017).
    
    Each observation event carries this to identify which version of
    the analyzer components produced it.
    
    Attributes:
        bundle_sha: Bundle repo commit SHA (12-char prefix)
        trenni_sha: Trenni supervisor commit SHA (12-char prefix)
        palimpsest_sha: Palimpsest runtime commit SHA (12-char prefix)
    """
    bundle_sha: str = Field(default="", min_length=0, max_length=12)
    trenni_sha: str = Field(default="", min_length=0, max_length=12)
    palimpsest_sha: str = Field(default="", min_length=0, max_length=12)


class BundleSource(BaseModel):
    """Per-job runtime description of bundle origin.

    BundleSource describes where the bundle repo comes from and where
    it is materialized for this specific job execution.

    Attributes:
        name: Logical identity (e.g., "factorio", "default")
        repo_uri: Bundle repository remote address (git+file://, git+https://, etc.)
        selector: Branch or tag name declared in config (intent declaration)
        resolved_ref: Commit SHA resolved by Trenni (execution pin)
        workspace: Ephemeral directory path where bundle is cloned
    """
    name: str = Field(min_length=1)
    repo_uri: str = ""
    selector: str = "main"  # Branch or tag name (intent)
    resolved_ref: str = ""  # Commit SHA (execution pin)
    workspace: str = ""  # Ephemeral clone path


class TargetSource(BaseModel):
    """Per-job runtime description of target repository (optional).

    TargetSource describes where the task's target repository comes from.
    For repoless tasks (planner, root eval), this is None.

    Attributes:
        repo_uri: Target repository remote address
        selector: Initial branch or tag name
        resolved_ref: Commit SHA resolved by Trenni
        workspace: Ephemeral directory path where target repo is cloned
    """
    repo_uri: str = ""
    selector: str = "main"
    resolved_ref: str = ""
    workspace: str = ""


# === ADR-0016: FinalizeResult ===


class EventData(BaseModel):
    """Structured event data returned by capability.

    Capability returns EventData objects, runtime emits them.
    Capability has no knowledge of event system.
    """
    type: str = Field(min_length=1)  # Event type (e.g., "artifact.published")
    data: dict = Field(default_factory=dict)  # Event payload


# ADR-0021: Control-plane context views. Back-ported to match trenni 7afb87c.
# The local-process experiment never enters the control-plane path (roles use
# needs=[]), so these are constructed only in dead branches; minimal faithful
# fields are enough for import + type-checking.
class HostPathView(BaseModel):
    bundle_workspace: str = ""
    target_workspace: str = ""
    master_worktree: str = ""


class ContainerPathView(BaseModel):
    bundle_workspace: str = "/opt/yoitsu/palimpsest/bundle"
    target_workspace: str = "/opt/yoitsu/palimpsest/target"
    master_worktree: str = "/opt/yoitsu/palimpsest/master"


class ControlPlaneContext(BaseModel):
    job_id: str = ""
    task_id: str = ""
    bundle: str = ""
    role: str = ""
    goal: str = ""
    job_config: dict = Field(default_factory=dict)
    host_paths: HostPathView = Field(default_factory=HostPathView)
    container_paths: ContainerPathView = Field(default_factory=ContainerPathView)


class FinalizeResult(BaseModel):
    """Result returned by capability finalize.

    Finalize returns events (what happened) + success (did it work).
    Runtime uses success to determine job terminal state.

    Attributes:
        events: List of EventData describing what the finalize did
        success: True if capability succeeded, False if failed
    """
    events: list[EventData] = Field(default_factory=list)
    success: bool = True


class WorkspaceConfig(BaseModel):
    """Configuration for job preparation (legacy, being phased out).
    
    This class is retained for backward compatibility during migration.
    New code should use TargetSource instead.
    
    DEPRECATED per ADR-0015: Use TargetSource for target repo configuration.
    The `workspace_override` field is DELETED — workspace is always ephemeral.
    """
    repo: str = ""
    init_branch: str = "main"
    new_branch: bool = True
    depth: int = 1
    git_token_env: str = ""
    input_artifacts: list[ArtifactBinding] = Field(default_factory=list)


# ADR-0009 D1: PreparationConfig is the new canonical name
# WorkspaceConfig retained as alias for backward compatibility
PreparationConfig = WorkspaceConfig


class LLMConfig(BaseModel):
    model: str = "claude-sonnet-4-6"
    api_base: str = ""
    api_key_env: str = "ANTHROPIC_API_KEY"
    max_iterations: int = 50
    # Hard global backstop on iteration count (safety ceiling, not credit gate).
    # Credit = amount (§2.1): the dollar-denominated resource gate lives in
    # JobConfig.budget → max_total_cost. WRC / double-facet / iteration-conserved
    # credit was explicitly rejected 2026-07-01 (see architecture §7).
    max_iterations_hard: int = 200
    max_total_input_tokens: int = 0
    max_total_output_tokens: int = 0
    max_total_cost: float = 0.0
    # Endgame reserve fraction (§2.8): when total_cost reaches
    # max_total_cost * (1 - endgame_reserve_fraction), the interaction loop
    # enters the endgame round — inject "summarize" prompt, one final LLM call
    # with no tools, then exit. Reserve must be > 0 to enable endgame on cost;
    # 0.0 disables cost-based endgame (hard kill at exhaustion instead).
    endgame_reserve_fraction: float = 0.1
    # Watchdog timeout (seconds) for the single endgame LLM call; SIGKILL if exceeded.
    endgame_timeout_seconds: float = 30.0
    tool_timeout_seconds: float = 300.0
    temperature: float = 0.0
    max_tokens: int = 4096
    top_p: float | None = None
    frequency_penalty: float | None = None
    presence_penalty: float | None = None
    max_retries: int = 3
    retry_initial_delay: float = 1.0
    retry_max_delay: float = 60.0
    retry_backoff_factor: float = 2.0
    anthropic_cache_system: bool = True
    anthropic_cache_tools: bool = True


class ToolsConfig(BaseModel):
    builtin: dict[str, dict] = Field(default_factory=dict)
    disabled_builtins: list[str] = Field(default_factory=list)


class PublicationConfig(BaseModel):
    strategy: str = "branch"
    branch_prefix: str = "palimpsest/job"
    result_branch: str = ""
    create_pr: bool = True
    pr_base: str = "main"
    max_recovery_attempts: int = 1


class EventStoreConfig(BaseModel):
    url: str = ""
    api_key_env: str = ""
    source_id: str = "palimpsest-agent"


class JoinContextConfig(BaseModel):
    parent_job_id: str = ""
    parent_task_id: str = ""
    parent_summary: str = ""
    child_task_ids: list[str] = Field(default_factory=list)
    # Parent-injected child outcomes for the local light path. The one-shot child
    # process never reads the event store; instead the job shell (orchestrator)
    # rehydrates child results from the persisted log and injects them here, so
    # the in-process join_context loader renders without a live read. Empty on the
    # control-plane/podman path, where the loader falls back to an EventEmitter
    # fetch. Each item: {task_id, status, summary, job_id, ...}.
    child_states: list[dict] = Field(default_factory=list)


class EvalContextConfig(BaseModel):
    task_id: str = ""
    goal: str = ""
    deliverables: list[str] = Field(default_factory=list)
    criteria: list[str] = Field(default_factory=list)
    structural: dict = Field(default_factory=dict)
    child_task_ids: list[str] = Field(default_factory=list)


class JobContextConfig(BaseModel):
    join: JoinContextConfig | None = None
    eval: EvalContextConfig | None = None


class JobConfig(BaseModel):
    """Complete job configuration passed from Trenni to Palimpsest.

    Field categories per architecture.md §7.2:

    **Task semantics** (from trigger or spawn payload):
    - goal: Authoritative goal text
    - task_id: Reference to the task this job belongs to
    - bundle: Bundle name (inherited from parent or default)
    - budget: mapped to llm.max_total_cost

    **Execution config** (derived from bundle role definition):
    - role: Role selection key
    - llm.*: Model settings, token limits, cost limits
    - tools: Tool allowlist
    - publication.*: Git commit/push behavior

    **Runtime identity** (assigned by Trenni):
    - job_id: Unique identifier for this job
    - bundle_source: Bundle origin (name, repo_uri, resolved_ref, workspace)
    - target_source: Target repo origin (optional, None for repoless tasks)
    - eventstore.*: Pasloe connection settings

    **Role-internal behavior** (flags only):
    - role_params: Role-specific execution flags (e.g., mode="join")
    - context: Join/eval context for continuation jobs

    Migration notes (ADR-0015):
    - evo_sha: DEPRECATED, use bundle_source.resolved_ref
    - workspace: DEPRECATED, use target_source
    - bundle field is task semantics, not execution config
    """

    # Runtime identity
    job_id: str = ""
    timeout: int = 0
    eventstore: EventStoreConfig = Field(default_factory=EventStoreConfig)

    # NEW: Bundle and Target sources (ADR-0015)
    bundle_source: BundleSource | None = None
    target_source: TargetSource | None = None

    # Task semantics
    task_id: str = ""
    goal: str = ""
    bundle: str = ""  # Bundle name (task semantics)

    # Execution config
    role: str = "default"
    role_params: dict = Field(default_factory=dict)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    publication: PublicationConfig = Field(default_factory=PublicationConfig)
    context: JobContextConfig = Field(default_factory=JobContextConfig)

    # DEPRECATED: retained for backward compatibility during migration
    evo_sha: str = ""  # Use bundle_source.resolved_ref instead
    workspace: WorkspaceConfig = Field(default_factory=WorkspaceConfig)  # Use target_source instead
    
    # ADR-0017: analyzer version for observation reproducibility
    analyzer_version: AnalyzerVersion | None = None

    @classmethod
    def from_yaml(cls, path: str | Path) -> "JobConfig":
        with open(path, encoding="utf-8") as handle:
            data = yaml.safe_load(handle) or {}
        return cls.model_validate(data)

    # Convenience properties for migration
    @property
    def bundle_workspace(self) -> str:
        """Path to bundle repo ephemeral clone."""
        if self.bundle_source:
            return self.bundle_source.workspace
        return ""

    @property
    def target_workspace(self) -> str:
        """Path to target repo ephemeral clone (may be empty for repoless tasks)."""
        if self.target_source:
            return self.target_source.workspace
        return ""
