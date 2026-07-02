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

import fcntl
import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable, Any, Callable

from loguru import logger

from yoitsu_contracts import FinalizeResult, EventData, AnalyzerVersion, TargetSource
from yoitsu_contracts.kv_backend import LocalFsKvBackend, VersionedLocalFsKvBackend


# ---------------------------------------------------------------------------
# Global-monotonic flush_seq counter (cross-process, per shared_root)
# ---------------------------------------------------------------------------
# Design:
#   - Counter file: <shared_root>/.flush_seq  (integer text)
#   - Lock file:    <shared_root>/.flush_seq.lock
#   - Locking:      fcntl.flock(LOCK_EX) — cross-process safe (real subprocesses
#                   on POSIX share the same on-disk inode; advisory locks work
#                   across fork/exec).
#   - Per-key increment: each flushed key gets its OWN monotonic seq number so
#     every distinct write can be attributed unambiguously in the event log.
#     E.g. flushing 3 keys when counter=5 yields seqs 6,7,8 and leaves counter=8.
#   - Crash-safe:   the counter file is rewritten via temp-file + os.replace, so an
#     external kill mid-finalize (OOM, orchestrator timeout) can never leave it
#     truncated/empty (which would reset the counter to 0 and re-issue
#     already-allocated seqs, breaking monotonicity permanently).

_FLUSH_SEQ_FILENAME = ".flush_seq"
_FLUSH_SEQ_LOCK_FILENAME = ".flush_seq.lock"
_BLOB_DIR = ".blobs"
_VALUE_INLINE_THRESHOLD = 4096  # bytes: values <= 4 KB are inlined in the event


def _atomic_write_int(path: Path, value: int) -> None:
    """Write an integer to *path* atomically via temp-file + os.replace.

    os.replace is atomic on POSIX within the same filesystem, so a crash between
    truncate and write is impossible — a concurrent or subsequent reader sees
    either the old or the new complete value, never an empty file.
    """
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".flush_seq.tmp")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(str(value))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _allocate_flush_seqs(shared_root: Path, count: int) -> list[int]:
    """Atomically allocate *count* monotonic seq numbers from the shared counter.

    Returns a list of *count* consecutive integers [start, start+1, ..., start+count-1]
    where start is the first newly-allocated seq (counter before == start-1).

    Uses fcntl.flock(LOCK_EX) on a lock file so two OS processes sharing the same
    shared_root on disk cannot race.  Counter file is plain integer text.

    When count==0, returns [] without touching the filesystem.
    """
    if count == 0:
        return []

    shared_root.mkdir(parents=True, exist_ok=True)
    lock_path = shared_root / _FLUSH_SEQ_LOCK_FILENAME
    seq_path = shared_root / _FLUSH_SEQ_FILENAME

    lock_fd = open(lock_path, "w")  # noqa: WPS515 — intentional open kept alive
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        # Read current value
        if seq_path.exists():
            current = int(seq_path.read_text().strip() or "0")
        else:
            current = 0
        # Allocate
        start = current + 1
        new_current = current + count
        _atomic_write_int(seq_path, new_current)
        return list(range(start, new_current + 1))
    finally:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        lock_fd.close()


def _read_snapshot_flush_seq(shared_root: Path | None) -> int:
    """Read the current flush_seq from shared_root/.flush_seq, or 0 if absent.

    This is used at setup() time to record the highest global flush_seq visible
    when the snapshot is taken (snapshot_flush_seq in kv.ready event).
    No lock needed — the counter is rewritten atomically via temp-file + os.replace
    (see _atomic_write_int), so this lock-free read never sees a torn/empty file.
    """
    if shared_root is None:
        return 0
    seq_path = shared_root / _FLUSH_SEQ_FILENAME
    if not seq_path.exists():
        return 0
    try:
        return int(seq_path.read_text().strip() or "0")
    except (ValueError, OSError):
        return 0


def _value_to_manifest_entry(
    key: str,
    value_bytes: bytes,
    shared_root: Path | None,
    flush_seq: int,
) -> dict:
    """Build a manifest entry for one flushed key.

    Design (§ value payload, LOCKED thresholds):
    - value <= 4096 bytes: inline as utf-8 text in `value` field (lossy-replace
      for binary; if binary detection needed later, switch to base64 — for now
      all KV values stored via kv_put are utf-8 strings, so this is safe).
    - value > 4096 bytes: record `value_sha256` (hex) and write blob to
      <shared_root>/.blobs/<sha256hex>; create dir as needed.

    Always includes: key, flush_seq.
    """
    sha = hashlib.sha256(value_bytes).hexdigest()
    entry: dict = {"key": key, "flush_seq": flush_seq}

    if len(value_bytes) <= _VALUE_INLINE_THRESHOLD:
        # Inline: decode as utf-8 (replace surrogates for safety)
        entry["value"] = value_bytes.decode("utf-8", errors="replace")
    else:
        # Large: write blob sidecar, record sha256 only
        entry["value_sha256"] = sha
        if shared_root is not None:
            blob_dir = shared_root / _BLOB_DIR
            blob_dir.mkdir(parents=True, exist_ok=True)
            blob_path = blob_dir / sha
            if not blob_path.exists():
                blob_path.write_bytes(value_bytes)

    return entry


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

        # Fix 3: read the highest global flush_seq visible at snapshot time
        # so cross-writer hit attribution can be reconstructed from the event log.
        snapshot_flush_seq = _read_snapshot_flush_seq(shared_root_path)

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
            f"local_cache={local_cache_path}, snapshot_keys={snapshot_count}, "
            f"snapshot_flush_seq={snapshot_flush_seq}"
        )
        return [EventData(type="kv.ready", data={
            "shared_root": str(shared_root_path),
            "local_cache": str(local_cache_path),
            "snapshot_keys": snapshot_count,
            "snapshot_flush_seq": snapshot_flush_seq,  # Fix 3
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

        Fix 1 (global-monotonic flush_seq):
        - Per-key allocation from a shared-disk atomic counter under shared_root.
        - Each flushed key gets its own unique seq number (per-key increment).
        - fcntl.flock ensures cross-process safety.
        - Fallback: when no shared_root, seqs start from 1 (single-job isolation).

        Fix 2 (value in manifest):
        - Values <= 4096 bytes: inlined as utf-8 text in `value` field.
        - Values > 4096 bytes: sha256 hex in `value_sha256`, blob in
          <shared_root>/.blobs/<sha256hex>.
        """
        local_cache: LocalFsKvBackend | None = ctx.resources.get(_KV_RESOURCE_KEY)
        shared_root: VersionedLocalFsKvBackend | None = ctx.resources.get(_KV_SHARED_ROOT_KEY)

        if local_cache is None or shared_root is None:
            # setup() was never called (e.g. test harness skipped it) — treat as no-op
            logger.warning("KvCapability.finalize(): no backends in ctx.resources, skipping flush")
            return FinalizeResult(events=[], success=True)

        # Collect keys to flush first (before locking) to determine count
        keys_to_flush = local_cache.list_keys()
        key_values: list[tuple[str, bytes]] = []
        for key in keys_to_flush:
            value = local_cache.get(key)
            if value is not None:
                key_values.append((key, value))

        # Fix 1: Allocate per-key monotonic seq numbers from shared disk counter.
        # Each key gets its own unique seq so every distinct write is attributable.
        shared_root_path: Path = shared_root._root
        if key_values:
            seqs = _allocate_flush_seqs(shared_root_path, len(key_values))
        else:
            # No keys to flush: allocate one seq for the event itself (marks the
            # finalize boundary) so the event log has a monotonic position even for
            # zero-write flushes.
            seqs = _allocate_flush_seqs(shared_root_path, 1)

        # The "primary" flush_seq for the event header is the first allocated seq.
        event_flush_seq = seqs[0]

        # Stamp the shared root backend with current flush context (uses first seq
        # for version sidecar; each key will update it below).
        shared_root.set_flush_context(flush_seq=event_flush_seq, writer_id=ctx.job_id)

        # Merge-flush: iterate local cache keys, write each to shared root
        # IOError propagates to caller (runner sets all_success=False on exception)
        write_manifest: list[dict] = []
        for (key, value_bytes), seq in zip(key_values, seqs):
            # Update flush context to this key's unique seq before writing
            shared_root.set_flush_context(flush_seq=seq, writer_id=ctx.job_id)
            shared_root.put(key, value_bytes)  # may raise IOError — intentional
            # Fix 2: include value or value_sha256 in manifest entry
            entry = _value_to_manifest_entry(key, value_bytes, shared_root_path, seq)
            write_manifest.append(entry)

        # Collect the read manifest (get hit/miss records + list call records)
        read_manifest: list[dict] = ctx.resources.get(_KV_READ_LOG_KEY, [])

        # Build kv.flushed event — returned in FinalizeResult.events so the
        # runner's existing emit loop (runner.py) handles emission exactly once.
        flush_event = EventData(
            type="kv.flushed",
            data={
                "job_id": ctx.job_id,
                "flush_seq": event_flush_seq,
                "write_manifest": write_manifest,
                "keys_flushed": len(write_manifest),
                "read_manifest": read_manifest,
            },
        )

        logger.info(
            f"KvCapability: flushed {len(write_manifest)} keys to shared root "
            f"(flush_seq={event_flush_seq}, job_id={ctx.job_id})"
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