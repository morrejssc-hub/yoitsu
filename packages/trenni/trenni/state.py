from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from yoitsu_contracts.artifact import ArtifactBinding
from yoitsu_contracts.config import JobContextConfig, AnalyzerVersion
from yoitsu_contracts.events import EvalSpec, TaskResult

from .runtime_types import JobHandle


def _queue_factory() -> asyncio.Queue["SpawnedJob"]:
    return asyncio.Queue()


@dataclass
class SpawnedJob:
    """Job specification passed from spawn_handler to runtime_builder.

    Contains only task semantics and runtime identity.
    Execution config (llm, workspace, publication) is derived from role definition.

    Fields:
        job_id: Unique identifier assigned by Trenni.
        source_event_id: The spawn event that created this job.
        goal: The goal text (authoritative task description).
        role: Role type to execute this task.
        repo: Repository URL.
        init_branch: Starting branch.
        bundle_sha: Bundle repo commit SHA (12-char prefix).
        budget: Maximum cost for this task (task semantics field).
        role_params: Role-internal behavior flags only (e.g. mode="fast").
        task_id: Reference to the task this job belongs to.
        job_context: Join/eval context configuration.
        parent_job_id: Job ID of the spawning parent.
        bundle: Bundle for this task (inherited, not overridable).
        input_artifacts: Artifacts to materialize in workspace (ADR-0013).
        shared_root: Shared directory root path for this job's spawn-tree (A2). All jobs
            in one spawn-tree carry the same value so they share one directory;
            "" (default) => SharedDirCapability falls back to per-job isolation.
        corpus_root: Forensic corpus directory path for this job's spawn-tree (A2). All jobs
            in one spawn-tree carry the same value so they read from one corpus;
            "" (default) => no corpus injected.
    """

    job_id: str
    source_event_id: str
    goal: str
    role: str
    repo: str
    init_branch: str
    bundle_sha: str | None
    budget: float = 0.0
    role_params: dict[str, Any] = field(default_factory=dict)
    task_id: str = ""
    job_context: JobContextConfig = field(default_factory=JobContextConfig)
    parent_job_id: str = ""
    bundle: str = ""
    input_artifacts: list[ArtifactBinding] = field(default_factory=list)
    analyzer_version: AnalyzerVersion | None = None  # ADR-0017: three-party SHA
    shared_root: str = ""  # A2: per-spawn-tree shared directory root ("" => per-job isolation)
    corpus_root: str = ""  # A2: per-spawn-tree forensic corpus root ("" => no corpus)


@dataclass
class TaskRecord:
    task_id: str
    goal: str
    state: str = "pending"
    terminal: bool = False
    terminal_state: str = ""
    source_event_id: str = ""
    spec: dict = field(default_factory=dict)
    bundle: str = ""
    eval_spec: EvalSpec | None = None
    eval_spawned: bool = False
    eval_job_id: str = ""
    result: TaskResult | None = None
    job_order: list[str] = field(default_factory=list)


@dataclass
class SupervisorState:
    running_jobs: dict[str, JobHandle] = field(default_factory=dict)
    ready_queue: asyncio.Queue[SpawnedJob] = field(default_factory=_queue_factory)
    pending_jobs: dict[str, SpawnedJob] = field(default_factory=dict)
    tasks: dict[str, TaskRecord] = field(default_factory=dict)
    jobs_by_id: dict[str, SpawnedJob] = field(default_factory=dict)
    completed_jobs: set[str] = field(default_factory=set)
    failed_jobs: set[str] = field(default_factory=set)
    cancelled_jobs: set[str] = field(default_factory=set)
    job_summaries: dict[str, str] = field(default_factory=dict)

    def task_states(self) -> dict[str, str]:
        return {
            task_id: (record.terminal_state if record.terminal else (record.state or "pending"))
            for task_id, record in self.tasks.items()
        }

    def ready_queue_snapshot(self) -> list[SpawnedJob]:
        items: list[SpawnedJob] = []
        while True:
            try:
                items.append(self.ready_queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        for item in items:
            self.ready_queue.put_nowait(item)
        return items

    def has_ready_job(self, job_id: str) -> bool:
        return any(job.job_id == job_id for job in self.ready_queue_snapshot())
