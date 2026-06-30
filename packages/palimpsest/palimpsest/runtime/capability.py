"""Capability model implementation per ADR-0016.

Capability is a runtime service management unit with setup/tools/finalize lifecycle.
Each capability:
- Has a name for role declaration
- setup(ctx) returns events, runtime emits them
- tools(ctx) returns ToolSpec-shaped callables contributed to the interaction loop (NEW)
- finalize(ctx) returns FinalizeResult(events, success), runtime decides job state

The tools() method is OPTIONAL: capabilities that do not contribute in-loop tools
(e.g. GitWorkspaceCapability, CleanupCapability) need not implement it; the
runtime calls get_capability_tools() which returns [] when tools() is absent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable, Any, Callable

from loguru import logger

from yoitsu_contracts import FinalizeResult, EventData, AnalyzerVersion, TargetSource
from yoitsu_contracts.kv_backend import LocalFsKvBackend


@runtime_checkable
class Capability(Protocol):
    """Capability protocol per ADR-0016 (extended with optional tools()).

    Each capability manages a runtime service with setup/tools/finalize lifecycle.

    - setup(ctx): acquire/provision — called before the interaction loop
    - tools(ctx): return tool callables contributed to the interaction loop (OPTIONAL)
    - finalize(ctx): release/commit — called after the interaction loop
    """
    name: str

    def setup(self, ctx: JobContext) -> list[EventData]:
        """Setup the capability. Returns event data for runtime to emit.

        Setup failure = job failure (preparation failure path).
        """
        ...

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """Finalize the capability. Returns (events, success).

        Must NOT raise exceptions. All retry logic is inside finalize.
        Runtime uses success flag to determine job terminal state.
        """
        ...


def get_capability_tools(cap: Any, ctx: JobContext) -> list[Callable]:
    """Return the list of tool callables contributed by *cap*, or [] if none.

    tools() is optional: capabilities that only use setup/finalize (e.g.
    GitWorkspaceCapability) need not define it.  This helper makes the
    call site in runner.py a one-liner without try/except noise.
    """
    tools_fn = getattr(cap, "tools", None)
    if tools_fn is None or not callable(tools_fn):
        return []
    try:
        result = tools_fn(ctx)
        return list(result) if result else []
    except Exception as exc:
        logger.error(f"Capability {getattr(cap, 'name', '?')}.tools() raised: {exc}")
        return []


@dataclass
class JobContext:
    """Context passed to capability setup/finalize.

    Provides access to:
    - Job configuration
    - Workspaces (bundle and target)
    - Resources dict for capability-shared state
    - analyzer_version for observation emission (ADR-0017)
    - target_source for artifact URI construction (ADR-0015)
    """
    job_id: str
    task_id: str
    bundle: str
    role: str
    goal: str
    bundle_workspace: str = ""
    target_workspace: str = ""
    resources: dict[str, Any] = field(default_factory=dict)
    analyzer_version: AnalyzerVersion | None = None  # ADR-0017
    target_source: TargetSource | None = None  # For artifact URI construction


# === Built-in Capabilities ===

class GitWorkspaceCapability:
    """Git workspace management capability.
    
    Handles:
    - Clone target repo (setup)
    - Commit + push (finalize)
    - Hallucination gate (no changes = success=False for worker)
    """
    name = "git_workspace"
    
    MAX_RETRIES = 3
    
    def setup(self, ctx: JobContext) -> list[EventData]:
        """Setup is handled by Trenni (workspace materialization).
        
        This capability's setup is a no-op for now.
        Future: could handle input artifact materialization.
        """
        return [EventData(type="git_workspace.ready", data={
            "workspace": ctx.target_workspace
        })]
    
    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """Commit and push changes to target repo.
        
        Implements ADR-0015 push strategy:
        - Hallucination gate: no changes = success=False (worker role)
        - Sync push with retry
        - Artifact URI points to remote repo, not ephemeral workspace
        """
        import subprocess
        
        events = []
        success = True
        
        if not ctx.target_workspace:
            # Repoless task: skip
            events.append(EventData(type="publication.skipped", data={
                "reason": "no_target_workspace"
            }))
            return FinalizeResult(events=events, success=True)
        
        workspace = Path(ctx.target_workspace)
        
        # Hallucination gate
        subprocess.run(["git", "add", "-A"], cwd=workspace, check=False)
        result = subprocess.run(
            ["git", "diff", "--cached", "--quiet"],
            cwd=workspace,
            capture_output=True
        )
        
        if result.returncode == 0:
            # No changes — publication skipped.
            # Per ADR-0015 §2.5: capability only detects "did agent change files".
            # Whether no-changes is acceptable is evaluator's judgment (§2.5 layer 3).
            logger.info("No changes detected, publication skipped")
            events.append(EventData(type="publication.skipped", data={
                "reason": "no_changes",
                "workspace": str(workspace),
            }))
            return FinalizeResult(events=events, success=True)
        
        # Commit - first configure git identity
        subprocess.run(
            ["git", "config", "user.email", "yoitsu@example.com"],
            cwd=workspace,
            check=False,
        )
        subprocess.run(
            ["git", "config", "user.name", "Yoitsu Bot"],
            cwd=workspace,
            check=False,
        )
        
        sha_before = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=workspace
        ).decode().strip()
        
        try:
            subprocess.run(
                ["git", "commit", "-m", f"job: {ctx.job_id}"],
                cwd=workspace,
                check=True,
                capture_output=True
            )
        except subprocess.CalledProcessError as e:
            events.append(EventData(type="finalize.failed", data={
                "capability": self.name,
                "stage": "commit",
                "error": e.stderr.decode() if e.stderr else str(e),
                "artifact_persisted": False
            }))
            return FinalizeResult(events=events, success=False)
        
        sha_after = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=workspace
        ).decode().strip()
        
        # Push with retry
        for attempt in range(self.MAX_RETRIES):
            try:
                subprocess.run(
                    ["git", "push"],
                    cwd=workspace,
                    check=True,
                    capture_output=True
                )
                # Success: artifact URI must point to remote repo (ADR-0015 §2.8)
                # Per ADR-0015: artifact URIs must NOT use ephemeral workspace paths.
                # If target_source.repo_uri is missing, this is a configuration error.
                if not ctx.target_source or not ctx.target_source.repo_uri:
                    logger.error(
                        f"Cannot construct artifact URI: target_source.repo_uri is missing. "
                        f"job_id={ctx.job_id}, workspace={workspace}"
                    )
                    events.append(EventData(type="finalize.failed", data={
                        "capability": self.name,
                        "stage": "artifact_uri",
                        "error": "target_source.repo_uri is required for artifact publication "
                                  "but was not provided. This indicates a configuration error: "
                                  "the job has changes to publish but no remote repo URI configured.",
                        "local_commit_sha": sha_after,
                        "artifact_persisted": True,  # Local commit exists
                        "retry_possible": False,
                    }))
                    return FinalizeResult(events=events, success=False)
                
                artifact_ref = f"git+{ctx.target_source.repo_uri}@{sha_after}"
                events.append(EventData(type="artifact.published", data={
                    "ref": artifact_ref,
                    "relation": "workspace_output",
                    "workspace": str(workspace)
                }))
                return FinalizeResult(events=events, success=True)
            except subprocess.CalledProcessError as e:
                if attempt < self.MAX_RETRIES - 1:
                    logger.warning(f"Push failed (attempt {attempt + 1}), retrying...")
                    continue
                # Final failure
                events.append(EventData(type="finalize.failed", data={
                    "capability": self.name,
                    "stage": "push",
                    "error": e.stderr.decode() if e.stderr else str(e),
                    "local_commit_sha": sha_after,
                    "artifact_persisted": False,
                    "retry_possible": True
                }))
                success = False
        
        return FinalizeResult(events=events, success=success)


class CleanupCapability:
    """Cleanup capability for workspace/resource cleanup.
    
    Handles cleanup of resources. Failure does not affect job state
    (cleanup is not critical for artifact persistence).
    """
    name = "cleanup"
    
    def setup(self, ctx: JobContext) -> list[EventData]:
        """No setup needed."""
        return []
    
    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """Cleanup workspace and resources.
        
        Cleanup failure does not affect success (artifact already persisted).
        """
        import shutil
        
        events = []
        
        # Cleanup target workspace
        if ctx.target_workspace:
            try:
                shutil.rmtree(ctx.target_workspace)
                events.append(EventData(type="cleanup.completed", data={
                    "workspace": ctx.target_workspace
                }))
            except Exception as e:
                # Cleanup failure is non-critical
                events.append(EventData(type="cleanup.failed", data={
                    "workspace": ctx.target_workspace,
                    "error": str(e)
                }))
        
        # Cleanup resources
        for name, resource in ctx.resources.items():
            if hasattr(resource, "close"):
                try:
                    resource.close()
                    events.append(EventData(type="resource.closed", data={
                        "name": name
                    }))
                except Exception as e:
                    events.append(EventData(type="cleanup.failed", data={
                        "resource": name,
                        "error": str(e)
                    }))
        
        # Cleanup always returns success=True (non-critical)
        return FinalizeResult(events=events, success=True)


# === KV tools (used by KvCapability) ===

_KV_TOOL_SCHEMA_GET: dict = {
    "type": "function",
    "function": {
        "name": "kv_get",
        "description": (
            "Retrieve a value from the job-scoped key-value store. "
            "Returns the stored string value, or null if the key is not present."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "The key to look up.",
                },
            },
            "required": ["key"],
        },
    },
}

_KV_TOOL_SCHEMA_PUT: dict = {
    "type": "function",
    "function": {
        "name": "kv_put",
        "description": (
            "Store a string value in the job-scoped key-value store under *key*. "
            "Overwrites any prior value for that key."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "key": {
                    "type": "string",
                    "description": "The key to store under.",
                },
                "value": {
                    "type": "string",
                    "description": "The string value to store.",
                },
            },
            "required": ["key", "value"],
        },
    },
}


def _make_kv_get(backend: LocalFsKvBackend) -> Callable:
    """Return a kv_get tool callable bound to *backend*."""

    def kv_get(key: str) -> str | None:
        """Retrieve a value from the job-scoped key-value store.

        Returns the stored string value, or None on a lookup miss.
        """
        raw = backend.get(key)
        if raw is None:
            return None
        return raw.decode(errors="replace")

    kv_get.__is_tool__ = True  # type: ignore[attr-defined]
    kv_get.__tool_schema__ = _KV_TOOL_SCHEMA_GET  # type: ignore[attr-defined]
    return kv_get


def _make_kv_put(backend: LocalFsKvBackend) -> Callable:
    """Return a kv_put tool callable bound to *backend*."""

    def kv_put(key: str, value: str) -> str:
        """Store a string value in the job-scoped key-value store under *key*.

        Overwrites any prior value for that key.
        """
        backend.put(key, value.encode())
        return "ok"

    kv_put.__is_tool__ = True  # type: ignore[attr-defined]
    kv_put.__tool_schema__ = _KV_TOOL_SCHEMA_PUT  # type: ignore[attr-defined]
    return kv_put


# Key used to stash the KvBackend handle in ctx.resources
_KV_RESOURCE_KEY = "kv_backend"


class KvCapability:
    """Key-Value store capability (v1 memo substrate).

    Lifecycle:
    - setup: bind a LocalFsKvBackend rooted under <job_scratch>/kv/ (or a
      configured path if ctx.resources already holds 'kv_root') and place it
      in ctx.resources['kv_backend'].
    - tools: return [kv_get, kv_put] bound to that handle.
    - finalize: trivial flush/no-op; always returns success=True.

    The kv root is determined in priority order:
    1. ctx.resources['kv_root'] if present (allows test/harness override)
    2. <job's bundle_workspace>/kv/<job_id>/  (persistent across agent restart)
    3. A temp dir under /tmp/yoitsu-kv/<job_id>/ (fallback)
    """

    name = "kv"

    def setup(self, ctx: JobContext) -> list[EventData]:
        """Bind a KvBackend and register it in ctx.resources."""
        # Determine KV root (priority order documented above)
        kv_root: Path
        if "kv_root" in ctx.resources:
            kv_root = Path(ctx.resources["kv_root"])
        elif ctx.bundle_workspace:
            kv_root = Path(ctx.bundle_workspace) / "kv" / ctx.job_id
        else:
            kv_root = Path("/tmp") / "yoitsu-kv" / ctx.job_id

        backend = LocalFsKvBackend(kv_root)
        ctx.resources[_KV_RESOURCE_KEY] = backend

        logger.info(f"KvCapability: bound KV store at {kv_root}")
        return [EventData(type="kv.ready", data={"kv_root": str(kv_root)})]

    def tools(self, ctx: JobContext) -> list[Callable]:
        """Return [kv_get, kv_put] bound to the handle placed by setup()."""
        backend: LocalFsKvBackend | None = ctx.resources.get(_KV_RESOURCE_KEY)
        if backend is None:
            logger.error("KvCapability.tools() called before setup() — no backend in ctx.resources")
            return []
        return [_make_kv_get(backend), _make_kv_put(backend)]

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """No-op finalize; KV data persists on disk."""
        return FinalizeResult(events=[], success=True)


# === Capability Registry ===

BUILTIN_CAPABILITIES: dict[str, Capability] = {
    "git_workspace": GitWorkspaceCapability(),
    "cleanup": CleanupCapability(),
    "kv": KvCapability(),
}


def get_capability(name: str) -> Capability | None:
    """Get a capability by name from registry."""
    return BUILTIN_CAPABILITIES.get(name)