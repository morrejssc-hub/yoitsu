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
from yoitsu_contracts.kv_backend import LocalFsKvBackend, VersionedLocalFsKvBackend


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

_KV_TOOL_SCHEMA_LIST: dict = {
    "type": "function",
    "function": {
        "name": "kv_list",
        "description": (
            "List all keys in the job-scoped key-value snapshot whose names begin with "
            "*prefix*. An empty prefix returns all keys. "
            "Only sees keys present in the local snapshot taken at job start — "
            "keys written by siblings after setup() are not visible (§11.2)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "prefix": {
                    "type": "string",
                    "description": (
                        "Key prefix to filter by. Pass an empty string to list all keys."
                    ),
                },
            },
            "required": [],
        },
    },
}


def _make_kv_get(backend: LocalFsKvBackend, read_log: list[dict]) -> Callable:
    """Return a kv_get tool callable bound to *backend* that appends to *read_log*."""

    def kv_get(key: str) -> str | None:
        """Retrieve a value from the job-scoped key-value store.

        Returns the stored string value, or None on a lookup miss.
        """
        raw = backend.get(key)
        hit = raw is not None
        read_log.append({"type": "get", "key": key, "hit": hit})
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


def _make_kv_list(backend: LocalFsKvBackend, read_log: list[dict]) -> Callable:
    """Return a kv_list tool callable bound to *backend* that appends to *read_log*.

    kv_list touches ONLY the local snapshot (§11.2, §11.3): it is a discovery
    tool over the one-time snapshot taken at setup(), not a live read of the
    shared board mid-run.  Keys written by siblings after setup() are not visible.
    """

    def kv_list(prefix: str = "") -> list[str]:
        """List keys in the local snapshot whose names begin with *prefix*.

        Returns only keys (no values, no version/writer info) — §11.6 claim-only.
        An empty prefix returns all keys in the local snapshot.
        """
        result = backend.list_keys(prefix)
        read_log.append({"type": "list", "prefix": prefix, "keys_returned": len(result)})
        return result

    kv_list.__is_tool__ = True  # type: ignore[attr-defined]
    kv_list.__tool_schema__ = _KV_TOOL_SCHEMA_LIST  # type: ignore[attr-defined]
    return kv_list


# Keys used to stash KvBackend handles in ctx.resources
_KV_RESOURCE_KEY = "kv_backend"          # local cache (agent tools touch only this)
_KV_SHARED_ROOT_KEY = "kv_shared_root"   # versioned shared root (finalize flushes to this)
_KV_FLUSH_SEQ_KEY = "kv_flush_seq"       # monotonic flush counter (per shared root)
_KV_READ_LOG_KEY = "kv_read_log"         # list[dict] of get/list calls (read manifest)


class KvCapability:
    """Key-Value store capability (v1 memo substrate, §11.2 buffer-and-flush).

    Lifecycle (§11.2):
    - setup:    Determine shared root (versioned) and local cache (plain).
                Snapshot shared root → local cache (one-time, not live).
                Place local cache backend in ctx.resources[kv_backend].
    - tools:    Return [kv_get, kv_put] bound to local cache ONLY.
                Agents never touch the shared root directly.
    - finalize: Merge-flush local cache → shared root per key (last-flush-wins).
                Emit EventData(type='kv.flushed') with write manifest.
                MUST NOT swallow exceptions — flush failure propagates to runner
                which sets all_success=False and emits agent.job.failed.

    Shared root path (priority order):
    1. ctx.resources['kv_root'] if present (per-spawn-tree root, injected by runner
       from YOITSU_KV_ROOT env per §11.1)
    2. <bundle_workspace>/kv/  (per-bundle persistent shared store)
    3. /tmp/yoitsu-kv/<job_id>/  (fallback, effectively per-job)

    Local cache path: <shared_root>/_local/<job_id>/  (always fresh, job-scoped)
    """

    name = "kv"

    def setup(self, ctx: JobContext) -> list[EventData]:
        """Snapshot shared root into local cache; place local cache in ctx.resources."""
        # Determine shared root path
        if "kv_root" in ctx.resources:
            shared_root_path = Path(ctx.resources["kv_root"])
        elif ctx.bundle_workspace:
            shared_root_path = Path(ctx.bundle_workspace) / "kv"
        else:
            shared_root_path = Path("/tmp") / "yoitsu-kv" / ctx.job_id

        # Local cache: always fresh, job-scoped subdirectory of shared root
        local_cache_path = shared_root_path / "_local" / ctx.job_id

        # Instantiate backends
        shared_root = VersionedLocalFsKvBackend(shared_root_path)
        local_cache = LocalFsKvBackend(local_cache_path)

        # Snapshot: copy all keys from shared root into local cache (one-time)
        snapshot_count = 0
        for key in shared_root.list_keys():
            value = shared_root.get(key)
            if value is not None:
                local_cache.put(key, value)
                snapshot_count += 1

        # Stash both handles and a fresh read log in ctx.resources
        ctx.resources[_KV_RESOURCE_KEY] = local_cache
        ctx.resources[_KV_SHARED_ROOT_KEY] = shared_root
        ctx.resources[_KV_READ_LOG_KEY] = []

        logger.info(
            f"KvCapability: shared_root={shared_root_path}, "
            f"local_cache={local_cache_path}, snapshot_keys={snapshot_count}"
        )
        return [EventData(type="kv.ready", data={
            "shared_root": str(shared_root_path),
            "local_cache": str(local_cache_path),
            "snapshot_keys": snapshot_count,
        })]

    def tools(self, ctx: JobContext) -> list[Callable]:
        """Return [kv_get, kv_put, kv_list] bound to local cache ONLY (§11.2).

        All three tools touch only the local snapshot; agents never reach the
        shared root directly.  kv_list is the stigmergic discovery affordance (§2).
        """
        backend: LocalFsKvBackend | None = ctx.resources.get(_KV_RESOURCE_KEY)
        if backend is None:
            logger.error("KvCapability.tools() called before setup() — no backend in ctx.resources")
            return []
        read_log: list[dict] = ctx.resources.get(_KV_READ_LOG_KEY, [])
        return [
            _make_kv_get(backend, read_log),
            _make_kv_put(backend),
            _make_kv_list(backend, read_log),
        ]

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """Merge-flush local cache to shared root; return kv.flushed event.

        §11.2 red lines:
        - Flush happens BEFORE agent.job.completed (runner calls this first).
        - MUST NOT swallow IOError — flush failure = round failure.
        - Returns kv.flushed event in FinalizeResult.events; the runner loop
          (runner.py) emits it via gateway.emit_data — no direct emit here.
        - Uses VersionedLocalFsKvBackend.set_flush_context() to stamp version records.
        """
        local_cache: LocalFsKvBackend | None = ctx.resources.get(_KV_RESOURCE_KEY)
        shared_root: VersionedLocalFsKvBackend | None = ctx.resources.get(_KV_SHARED_ROOT_KEY)

        if local_cache is None or shared_root is None:
            # setup() was never called (e.g. test harness skipped it) — treat as no-op
            logger.warning("KvCapability.finalize(): no backends in ctx.resources, skipping flush")
            return FinalizeResult(events=[], success=True)

        # Determine monotonic flush sequence number
        flush_seq: int = ctx.resources.get(_KV_FLUSH_SEQ_KEY, 0) + 1
        ctx.resources[_KV_FLUSH_SEQ_KEY] = flush_seq

        # Stamp the shared root backend with current flush context
        shared_root.set_flush_context(flush_seq=flush_seq, writer_id=ctx.job_id)

        # Merge-flush: iterate local cache keys, write each to shared root
        # IOError propagates to caller (runner sets all_success=False on exception)
        write_manifest: list[dict] = []
        keys_to_flush = local_cache.list_keys()
        for key in keys_to_flush:
            value = local_cache.get(key)
            if value is not None:
                shared_root.put(key, value)  # may raise IOError — intentional
                write_manifest.append({"key": key, "flush_seq": flush_seq})

        # Collect the read manifest (get hit/miss records + list call records)
        read_manifest: list[dict] = ctx.resources.get(_KV_READ_LOG_KEY, [])

        # Build kv.flushed event — returned in FinalizeResult.events so the
        # runner's existing emit loop (runner.py) handles emission exactly once.
        flush_event = EventData(
            type="kv.flushed",
            data={
                "job_id": ctx.job_id,
                "flush_seq": flush_seq,
                "write_manifest": write_manifest,
                "keys_flushed": len(write_manifest),
                "read_manifest": read_manifest,
            },
        )

        logger.info(
            f"KvCapability: flushed {len(write_manifest)} keys to shared root "
            f"(flush_seq={flush_seq}, job_id={ctx.job_id})"
        )
        return FinalizeResult(events=[flush_event], success=True)


# === Capability Registry ===

BUILTIN_CAPABILITIES: dict[str, Capability] = {
    "git_workspace": GitWorkspaceCapability(),
    "cleanup": CleanupCapability(),
    "kv": KvCapability(),
}


def get_capability(name: str) -> Capability | None:
    """Get a capability by name from registry."""
    return BUILTIN_CAPABILITIES.get(name)