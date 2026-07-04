from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass

from yoitsu_contracts.events import EvalSpec, SpawnRequestData
from yoitsu_contracts.role_metadata import RoleMetadataReader

from .config import TrenniConfig
from .state import SpawnDefaults, SpawnedJob, TaskRecord, SupervisorState


@dataclass
class SpawnPlan:
    child_tasks: list[TaskRecord]
    jobs: list[SpawnedJob]


class SpawnHandler:
    """Fan-out expansion for spawn requests.

    Allocation note: when role_reader is None, floor checks use floor=0.0 (no
    min_cost/max_cost enforcement). A live role_reader (RoleMetadata floor/ceiling)
    is wired by the Supervisor (production) and by the LocalOrchestrator whenever a
    bundle_workspace is available (v1-roadmap §1.2). role_reader stays None only for
    bare orchestrator unit tests with no evo bundle to read role metadata from.
    Independent of role_reader, expand() unconditionally rejects a spawn the parent
    cannot afford (distributable <= 0).
    """

    def __init__(
        self,
        state: SupervisorState,
        role_reader: RoleMetadataReader | None = None,
        config: TrenniConfig | None = None,
        budget_provider=None,
    ) -> None:
        self.state = state
        self._role_reader = role_reader  # ADR-0004 D1a: for max_cost / min_cost validation
        self._config = config  # Phase 1: credit clamp parameters
        # Optional callable(parent_job) -> float | None: live budget base for the
        # allocation (the orchestrator wires the ledger account balance). None or
        # a None return falls back to the static launch grant (parent_job.budget).
        self._budget_provider = budget_provider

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

        # --- Phase 1 credit clamp: compute child_share from parent budget ---
        # Read allocation parameters from config (with hardcoded fallbacks when
        # config is absent, e.g. in tests that don't pass a config).
        if self._config is not None:
            rho = self._config.self_reserve_fraction
            sc = self._config.spawn_cost
        else:
            rho = 0.25
            sc = 0.001  # 2026-07-03: matches TrenniConfig.spawn_cost default

        parent_budget = parent_job.budget if parent_job is not None else 0.0
        # Live ledger balance beats the static launch grant: it already reflects
        # shares granted by earlier spawns in the same scriptio and all landed
        # charges. (The requester's own in-flight cost is covered by spent_cost.)
        if self._budget_provider is not None and parent_job is not None:
            _live = self._budget_provider(parent_job)
            if _live is not None:
                parent_budget = _live
        k = len(payload.tasks)

        # Live-spend affordability: the requester stamps its cumulative LLM cost
        # into the spawn_request (spent_cost; -1.0 = unknown/legacy). Distribute
        # from live remaining, not the static grant — otherwise a job that spends
        # then spawns overcommits and its own continuation starves at epsilon
        # (observed: run-04 assembly death, 2026-07-04).
        spent_cost = float(getattr(payload, "spent_cost", -1.0))
        alloc_base = max(parent_budget - spent_cost, 0.0) if spent_cost >= 0.0 else parent_budget

        distributable = alloc_base * (1.0 - rho) - sc * k

        # AFFORDABILITY CHECK (correctness, unconditional): the parent must be
        # able to fund the spawn at all. distributable can go <= 0 (tiny budget,
        # large k, or spawn_cost eating the pool). The floor check below is
        # role-dependent — on the local path floor=0.0 and does NOT reject
        # child_share==0 (0 < 0 is false), so a zero/negative pool would silently
        # hand children a non-positive budget. Reject here, independent of
        # role_reader/floor: the parent simply cannot afford to delegate.
        if k > 0 and distributable <= 0.0:
            _spent_note = f", spent=${spent_cost:.6f}" if spent_cost >= 0.0 else ""
            raise ValueError(
                f"parent cannot afford to spawn {k} sub-tasks: "
                f"distributable=${distributable:.6f} <= 0 "
                f"(budget=${parent_budget:.6f}{_spent_note}, self_reserve={rho}, spawn_cost={sc})."
            )

        child_share = distributable / k if k > 0 else 0.0

        # Resolve floor from the child role's RoleMetadata.min_cost.
        # We use the role of the first non-empty task as representative; all
        # children in a single spawn call inherit the same role in §2.5.
        # When role_reader is absent (mock/local path), floor=0.0 (no enforcement).
        child_role_for_floor = ""
        for child in payload.tasks:
            r = child.role.strip()
            if r:
                child_role_for_floor = r
                break
        if not child_role_for_floor and parent_job is not None:
            child_role_for_floor = parent_job.role or ""

        floor = 0.0
        floor_role_meta = None
        if self._role_reader and child_role_for_floor:
            floor_role_meta = self._role_reader.get_definition(child_role_for_floor)
            if floor_role_meta is not None:
                floor = floor_role_meta.min_cost

        # FLOOR CHECK: insufficient delegation budget -> reject the whole spawn.
        if child_share < floor:
            raise ValueError(
                f"insufficient delegation budget to spawn {k} sub-tasks "
                f"(child_share=${child_share:.6f} < floor=${floor:.6f})."
            )

        # CEILING CHECK: child_share must not exceed role's max_cost.
        if self._role_reader and floor_role_meta is not None:
            if child_share > floor_role_meta.max_cost:
                raise ValueError(
                    f"spawn budget ${child_share:.6f} exceeds role '{child_role_for_floor}' "
                    f"max_cost ${floor_role_meta.max_cost:.6f}."
                )

        # Allocation conservation — with R = alloc_base (live remaining when the
        # requester stamped spent_cost, else the static grant):
        #   sum = k * child_share = R*(1-rho) - sc*k
        #   sum + rho*R = R - sc*k <= R
        # Live-spend feedback: the requester's own cumulative cost is now folded
        # in via spent_cost (2026-07-04); CHILD live spend still settles only at
        # completion (lineage-conserved reentry accounting in the orchestrator).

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
            # expand() ignores any agent-supplied budget in child.budget and uses
            # the system-computed child_share (same for all children in this spawn).
            budget = child_share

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
                    budget=budget,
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
