"""Four-stage pipeline orchestrator.

The runner is part of the Runtime (skeleton) — it is immutable and not
subject to Agent self-evolution.  It orchestrates:

  1. Setup       (capability setup; or scratch dir for needs=[])
  2. Context     (system prompt, goal, tools, event-derived context)
  3. Interaction (LLM calls + tool execution loop)
  4. Finalize    (capability finalize; or no-op for needs=[])

Architecture note: Why are the stages fixed and not event-driven?
During the runtime redesign exploration (2026-04), an alternative was
considered where stages could be selected dynamically via an event-driven
kernel. This was rejected because the four stages form a causal dependency
chain: context cannot be built without a workspace, interaction cannot
start without context, finalize cannot happen without interaction output.
An event-driven selector that always walks 1→2→3→4 adds overhead without
flexibility. Variation between task types belongs in capability
*implementations*, not in stage *topology*.

Stage-level events (transitions, job-started, cleanup issues) are emitted
by the stage functions themselves.  The runner only emits job-lifecycle
events (completed / failed) and orchestration-level events.

ADR-0016: capability path is the ONLY path. needs==[] means zero capabilities,
scratch workspace (tempfile.mkdtemp), no git, no publication.
"""

from __future__ import annotations

from dataclasses import asdict, is_dataclass
import io
import os
import signal
import subprocess
import sys
import tarfile
import tempfile
import traceback
from contextlib import contextmanager
from pathlib import Path

import git
from loguru import logger

from palimpsest.config import JobConfig
from palimpsest.emitter import EventEmitter
from palimpsest.events import (
    JobCompletedData,
    JobFailedData,
    JobStartedData,
    RuntimeIssueData,
)
from palimpsest.runtime import (
    EventGateway,
    RuntimeContext,
    UnifiedLLMGateway,
    RoleManager,
    UnifiedToolGateway,
)
from palimpsest.runtime.capability import JobContext, get_capability, get_capability_tools
from yoitsu_contracts import AnalyzerVersion, RoleMetadata
from palimpsest.runtime.roles import JobSpec
from palimpsest.stages import (
    build_context,
    finalize_workspace_after_job,
    run_interaction_loop,
)

# The evolvable repo is always located at <project_root>/evo.
# This is a structural constant, not a per-job configuration.
_EVO_DIR = "evo"


class ControlledJobFailure(Exception):
    """Runtime-detected job failure that should not produce a traceback."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


def run_job(config: JobConfig) -> None:
    """Resolve the role into a JobSpec and execute the four-stage pipeline.

    Per ADR-0015: bundle_workspace is for code loading, target workspace for execution.
    Trenni clones repos, Palimpsest just uses the paths.
    """
    # ADR-0015: Use bundle_source/target_source from config (Trenni prepared)
    bundle_workspace = ""
    target_workspace = ""

    if config.bundle_source:
        bundle_workspace = config.bundle_source.workspace
    if config.target_source:
        target_workspace = config.target_source.workspace

    if not bundle_workspace:
        bundle_name = config.bundle or "<missing>"
        raise ControlledJobFailure(
            f"Bundle workspace missing for bundle {bundle_name!r}. "
            "Trenni must provide bundle_source.workspace.",
            code="missing_bundle_workspace",
        )

    evo_path = Path(bundle_workspace)

    resolver = RoleManager(evo_path)
    spec = resolver.resolve(config.role, **dict(config.role_params or {}))

    logger.info(
        f"Resolved role '{config.role}' -> JobSpec "
        f"(source_role={spec.source_role!r}, tools={spec.tools})"
    )

    # Get role metadata for needs
    role_meta = resolver.get_definition(config.role)
    needs = role_meta.needs if role_meta else []

    _run_job_from_spec(
        config, spec, evo_path,
        bundle_workspace=bundle_workspace,
        target_workspace=target_workspace,
        needs=needs,
        role_meta=role_meta,
    )


# ---------------------------------------------------------------------------
# Pipeline orchestrator
# ---------------------------------------------------------------------------

def _run_job_from_spec(
    config: JobConfig,
    spec: JobSpec,
    evo_path: Path,
    *,
    bundle_workspace: str = "",
    target_workspace: str = "",
    needs: list[str] | None = None,
    role_meta: RoleMetadata | None = None,
) -> None:
    """Execute the four-stage pipeline (ADR-0016 capability model).

    Per ADR-0016: ONE pipeline = cap.setup* → context → interaction → cap.finalize*.
    - needs non-empty: run capabilities, use Trenni-prepared target_workspace
    - needs == []: zero capabilities, create scratch tempdir, no git, no publication
    """
    needs = needs or []
    job_id = config.job_id
    if not job_id:
        raise ValueError("Job ID must be specified in the configuration.")

    # Agent-unit pipe: when the parent (trenni-side unit I/O boundary) hands us a
    # dedicated event fd, write JSON-line events to it instead of POSTing to pasloe.
    # A malformed/absent value falls through to the normal HTTP emitter.
    _event_fd = os.environ.get("PALIMPSEST_EVENT_FD", "")
    emitter = None
    if _event_fd:
        try:
            _fd_int = int(_event_fd)
        except ValueError:
            _fd_int = -1
        if _fd_int >= 0:
            from palimpsest.fd_emitter import FdEventEmitter

            emitter = FdEventEmitter(
                _fd_int,
                source_id=getattr(config.eventstore, "source_id", "palimpsest-agent"),
            )
    if emitter is None:
        emitter = EventEmitter(config.eventstore)
    task_id = config.task_id or job_id
    gateway = EventGateway(emitter, job_id, task_id)

    logger.info(f"Starting job {job_id} (bundle={config.bundle}, needs={needs})")

    # ADR-0015: Make bundle workspace importable for role/tool/context modules
    if bundle_workspace and bundle_workspace not in sys.path:
        sys.path.insert(0, bundle_workspace)

    _install_timeout(config.timeout)

    # Create RuntimeContext at job start (ADR-0011 D6)
    runtime_context = RuntimeContext(
        job_id=job_id,
        task_id=task_id,
        bundle=config.bundle,
        role=config.role,
    )

    # §11.1: if the orchestrator injected a per-spawn-tree shared root via env, load
    # it into resources so SharedDirCapability.setup() picks it up at priority 1 and
    # all jobs in the same spawn tree share one shared directory namespace.
    _initial_resources: dict = {}
    _shared_root_env = os.environ.get("YOITSU_SHARED_ROOT", "")
    if _shared_root_env:
        _initial_resources["shared_root"] = _shared_root_env
    _corpus_root_env = os.environ.get("YOITSU_CORPUS_ROOT", "")
    if _corpus_root_env:
        _initial_resources["corpus_root"] = _corpus_root_env

    # Create JobContext for capabilities (ADR-0016)
    cap_ctx = JobContext(
        job_id=job_id,
        task_id=task_id,
        bundle=config.bundle,
        role=config.role,
        goal=config.goal,
        bundle_workspace=bundle_workspace,
        target_workspace=target_workspace,
        resources=_initial_resources,  # Populated by capabilities; shared_root pre-seeded if env set
        analyzer_version=config.analyzer_version,  # ADR-0017
        target_source=config.target_source,  # For artifact URI
    )

    workspace: str | None = None
    scratch_workspace: str | None = None  # Tracks scratch dirs for cleanup
    llm = _setup_llm(config, gateway)
    cost_tracking_degraded = llm.cost_tracking_degraded()
    # Expose the LLM runtime to tools (runtime_context injection) so spawn can stamp
    # the requester's live spent-cost into SpawnRequestData — the orchestrator's
    # affordability check then works on live remaining, not the static grant.
    runtime_context.resources["llm"] = llm
    all_success = True  # Track capability finalize success

    try:
        role_params = dict(config.role_params or {})

        # ADR-0016: Stage 1 - Capability setup (or scratch dir for needs=[])
        if needs:
            for cap_name in needs:
                cap = get_capability(cap_name)
                if cap:
                    try:
                        events = cap.setup(cap_ctx)
                        for evt in events:
                            gateway.emit_data(evt)
                    except Exception as e:
                        logger.error(f"Capability {cap_name} setup failed: {e}")
                        gateway.emit(
                            RuntimeIssueData(
                                stage="setup",
                                fatal=True,
                                code=f"{cap_name}_setup_failed",
                                error=str(e),
                            )
                        )
                        raise ControlledJobFailure(
                            f"Capability {cap_name} setup failed: {e}",
                            code="capability_setup",
                        )
            workspace = target_workspace  # Use Trenni-prepared workspace
        else:
            # needs == [] → scratch workspace, no capabilities, no git, no publication
            scratch_workspace = tempfile.mkdtemp(prefix="palimpsest-scratch-")
            workspace = scratch_workspace
            logger.info(f"No capabilities needed; using scratch workspace: {workspace}")
            gateway.emit(
                JobStartedData(
                    workspace_path=workspace,
                    evo_sha="",
                    base_sha="",
                    cost_tracking_degraded=cost_tracking_degraded,
                )
            )

        # ADR-0011: set workspace_path after workspace setup
        runtime_context.workspace_path = workspace
        cap_ctx.target_workspace = workspace

        # Stage 2: Context (for LLM prompt, not a capability)
        context_spec = spec.context_fn(
            workspace=workspace,
            job_id=job_id,
            goal=config.goal,
            job_config=config,
            evo_root=str(evo_path),
            **role_params,
        )
        context = build_context(
            job_id, workspace, config.goal, context_spec, config, gateway, bundle_workspace=Path(bundle_workspace),
        )

        # Stage 3: Interaction
        bundle_sha = config.bundle_source.resolved_ref if config.bundle_source else ""

        # Collect tools contributed by each needed capability.
        # setup() runs before this point, so each cap's setup() has already placed
        # any handles it needs into cap_ctx.resources.
        cap_tool_fns: list = []
        if needs:
            for cap_name in needs:
                cap = get_capability(cap_name)
                if cap:
                    cap_tool_fns.extend(get_capability_tools(cap, cap_ctx))

        tools = _setup_tools(config, spec, Path(bundle_workspace), bundle_sha, gateway,
                             capability_tools=cap_tool_fns if cap_tool_fns else None)

        result = run_interaction_loop(
            job_id, context, workspace, llm, tools,
            runtime_context=runtime_context,
        )
        git_ref = ""

        # ADR-0016: Stage 4 - Capability finalize (skip for needs=[])
        if needs:
            for cap_name in needs:
                cap = get_capability(cap_name)
                if cap:
                    try:
                        finalize_result = cap.finalize(cap_ctx)
                        for evt in finalize_result.events:
                            gateway.emit_data(evt)
                        if not finalize_result.success:
                            all_success = False
                            logger.warning(f"Capability {cap_name} finalize returned success=False")
                    except Exception as e:
                        logger.error(f"Capability {cap_name} finalize failed: {e}")
                        gateway.emit(
                            RuntimeIssueData(
                                stage="finalize",
                                fatal=True,
                                code=f"{cap_name}_finalize_failed",
                                error=str(e),
                            )
                        )
                        all_success = False
        # else: needs == [] → no capabilities, no finalize, always success

        # Emit completion
        if all_success:
            gateway.emit(
                JobCompletedData(
                    git_ref=git_ref,
                    summary=result.get("summary", ""),
                    status=str(result.get("status", "complete") or "complete"),
                    code=str(result.get("code", "") or ""),
                    budget_dim=str(result.get("budget_dim", "") or ""),
                    cost_tracking_degraded=cost_tracking_degraded,
                    cost=llm.total_cost,
                    input_tokens=getattr(llm, "total_input_tokens", 0),
                    output_tokens=getattr(llm, "total_output_tokens", 0),
                    artifact_bindings=result.get("artifact_bindings", []),
                    legacy=result.get("legacy", ""),
                )
            )
            logger.info(f"Job {job_id} completed")
        else:
            gateway.emit(
                JobFailedData(
                    error="Capability finalize returned success=False",
                    code="finalize_failed",
                )
            )
            logger.warning(f"Job {job_id} failed (finalize success=False)")

    except ControlledJobFailure as exc:
        error_msg = str(exc)
        logger.error(f"Job {job_id} failed: {error_msg}")
        gateway.emit(JobFailedData(error=error_msg, code=exc.code))
        raise

    except _JobTimeout:
        logger.error(f"Job {job_id} timed out ({config.timeout}s)")
        gateway.emit(
            JobFailedData(
                error=f"Job timed out after {config.timeout}s",
                code="timeout",
            )
        )
        raise ControlledJobFailure(f"Job timed out after {config.timeout}s", code="timeout")

    except Exception as exc:
        error_msg = str(exc)
        tb_str = traceback.format_exc()
        logger.exception(f"Job {job_id} failed")
        gateway.emit(JobFailedData(error=error_msg, traceback=tb_str))
        raise

    finally:
        if 'runtime_context' in locals():
            runtime_context.cleanup()
        if scratch_workspace:  # Cleanup scratch dir (needs==[])
            finalize_workspace_after_job(scratch_workspace, gateway=gateway)
        gateway.close()


# ---------------------------------------------------------------------------
# Internal helpers (orchestration logic, not independent stages)
# ---------------------------------------------------------------------------

def _setup_tools(
    config: JobConfig,
    spec: JobSpec,
    bundle_workspace: Path,
    bundle_sha: str,
    gateway: EventGateway,
    capability_tools: list | None = None,
) -> UnifiedToolGateway:
    """Create the unified tool gateway from builtin + bundle + capability providers."""
    return UnifiedToolGateway(
        config.tools,
        bundle_workspace,
        spec.tools,
        gateway,
        bundle_sha=bundle_sha,
        tool_timeout_seconds=config.llm.tool_timeout_seconds,
        capability_tools=capability_tools,
    )


def _setup_llm(config: JobConfig, gateway: EventGateway) -> UnifiedLLMGateway:
    """Create the LLM gateway with configuration."""
    return UnifiedLLMGateway(config.llm, gateway)


# ---------------------------------------------------------------------------
# Timeout
# ---------------------------------------------------------------------------

class _JobTimeout(Exception):
    """Raised by the SIGALRM handler when the job wall-clock timeout expires."""


def _timeout_handler(signum, frame):
    raise _JobTimeout()


def _install_timeout(seconds: int) -> None:
    """Arm a SIGALRM-based wall-clock timeout. 0 means no limit."""
    if seconds <= 0:
        return
    signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(seconds)


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def _read_bundle_sha(bundle_path: Path) -> str:
    """Return the HEAD SHA of the bundle repo, or empty string."""
    try:
        return git.Repo(bundle_path).head.commit.hexsha
    except Exception:
        logger.debug("Could not read bundle repo HEAD")
        return ""

# Backward compat alias
_read_evo_sha = _read_bundle_sha


@contextmanager
def _materialize_bundle_root(requested_sha: str | None):
    bundle_path = Path.cwd() / _EVO_DIR
    if not requested_sha:
        yield bundle_path, _read_bundle_sha(bundle_path)
        return

    repo = git.Repo(bundle_path)
    resolved_commit = repo.commit(requested_sha).hexsha
    current_sha = _read_bundle_sha(bundle_path)
    if current_sha == resolved_commit:
        yield bundle_path, resolved_commit
        return

    with tempfile.TemporaryDirectory(prefix="palimpsest-bundle-") as tmpdir:
        materialized = Path(tmpdir) / "bundle"
        materialized.mkdir(parents=True, exist_ok=True)
        archive = subprocess.run(
            ["git", "-C", str(bundle_path), "archive", "--format=tar", resolved_commit],
            capture_output=True,
            check=True,
        )
        with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tar:
            # filter="data" was added in Python 3.12 (backported to 3.11.4);
            # this env runs 3.11.2 so fall back gracefully when the kwarg is absent.
            try:
                tar.extractall(materialized, filter="data")
            except TypeError:
                tar.extractall(materialized)
        yield materialized, resolved_commit
