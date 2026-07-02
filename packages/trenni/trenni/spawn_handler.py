from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

from yoitsu_contracts.events import EvalSpec, SpawnRequestData
from yoitsu_contracts.role_metadata import RoleMetadataReader

from .state import SpawnDefaults, SpawnedJob, TaskRecord, SupervisorState


@dataclass
class SpawnPlan:
    child_tasks: list[TaskRecord]
    jobs: list[SpawnedJob]


class SpawnHandler:
    def __init__(self, state: SupervisorState, role_reader: RoleMetadataReader | None = None) -> None:
        self.state = state
        self._role_reader = role_reader  # ADR-0004 D1a: for max_cost validation

    def expand(self, event) -> SpawnPlan:
        payload = SpawnRequestData.model_validate(event.data)
        parent_job_id = payload.job_id
        parent_job = self.state.jobs_by_id.get(parent_job_id)
        parent_defaults = self.state.spawn_defaults_by_job.get(parent_job_id)

        if parent_job is None and parent_defaults is None:
            raise ValueError(f"Unknown parent job {parent_job_id!r}")

        parent_task_id = parent_job.task_id if parent_job and parent_job.task_id else parent_job_id
        child_defs: list[
            tuple[str, str, str, str, dict, str, str, str | None, str, EvalSpec | None, float]
        ] = []

        for index, child in enumerate(payload.tasks):
            goal = child.goal.strip()
            if not goal:
                # This should not happen due to pydantic min_length=1 validation
                # but we keep this as a defensive check for whitespace-only goals
                continue

            token = self._id_hash(f"{parent_task_id}:{event.id}:{index}")
            task_id = f"{parent_task_id}/{token}"
            job_id = f"{parent_job_id}-c{token}"
            # §2.5 single role: an empty child role inherits the spawning parent's
            # role (the agent no longer chooses roles — there is one).
            role = child.role.strip() or self._inherit("role", parent_job, parent_defaults, "")

            # role_params contains only role-internal flags
            role_params = dict(child.params)

            # Canonical fields only; no fallback to params
            repo = child.repo or self._inherit("repo", parent_job, parent_defaults, "")
            init_branch = child.init_branch or self._inherit("init_branch", parent_job, parent_defaults, "main")
            bundle_sha = child.sha or self._inherit("bundle_sha", parent_job, parent_defaults, None)
            budget = child.budget

            # Validate budget against role's max_cost
            if budget and budget > 0 and self._role_reader:
                role_meta = self._role_reader.get_definition(role)
                if role_meta and budget > role_meta.max_cost:
                    raise ValueError(
                        f"Spawn budget ${budget:.2f} exceeds role '{role}' max_cost ${role_meta.max_cost:.2f}. "
                        f"Decompose into smaller tasks."
                    )

            bundle = child.bundle or self._inherit("bundle", parent_job, parent_defaults, "default")

            child_defs.append(
                (
                    task_id,
                    job_id,
                    goal,
                    role,
                    role_params,
                    repo,
                    init_branch,
                    bundle_sha,
                    bundle,
                    child.eval_spec,
                    budget,
                )
            )

        child_task_ids = [task_id for task_id, *_ in child_defs]
        child_tasks = [
            TaskRecord(
                task_id=task_id,
                goal=goal,
                source_event_id=event.id,
                spec={
                    "role": role,
                    "role_params": role_params,
                    "bundle": bundle,
                    "repo": repo,
                    "init_branch": init_branch,
                    "bundle_sha": bundle_sha,
                },
                bundle=bundle,
                eval_spec=eval_spec,
            )
            for task_id, _, goal, role, role_params, repo, init_branch, bundle_sha, bundle, eval_spec, _ in child_defs
        ]

        jobs: list[SpawnedJob] = []
        for task_id, job_id, goal, role, role_params, repo, init_branch, bundle_sha, bundle, _, budget in child_defs:
            jobs.append(
                SpawnedJob(
                    job_id=job_id,
                    source_event_id=event.id,
                    goal=goal,
                    role=role,
                    role_params=role_params,
                    repo=repo,
                    init_branch=init_branch,
                    bundle_sha=bundle_sha,
                    budget=budget or 0.0,
                    task_id=task_id,
                    parent_job_id=parent_job_id,
                    bundle=bundle,
                    input_artifacts=list(child.input_artifacts),  # ADR-0013
                )
            )

        return SpawnPlan(child_tasks=child_tasks, jobs=jobs)

    @staticmethod
    def _inherit(name: str, parent_job: SpawnedJob | None, defaults: SpawnDefaults | None, fallback):
        if parent_job is not None and hasattr(parent_job, name):
            return getattr(parent_job, name)
        if defaults is not None and hasattr(defaults, name):
            return getattr(defaults, name)
        return fallback

    @staticmethod
    def _id_hash(seed: str, *, length: int = 4) -> str:
        digest = hashlib.sha256(seed.encode("utf-8")).digest()
        token = base64.b32encode(digest).decode("ascii").lower().rstrip("=")
        return token[:length]
