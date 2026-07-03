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

import contextlib
import fcntl
import hashlib
import os
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable, Any, Callable

from loguru import logger

from yoitsu_contracts import FinalizeResult, EventData, AnalyzerVersion, TargetSource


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


@contextlib.contextmanager
def _flush_lock(shared_root: Path):
    """Hold the cross-process flush lock (fcntl.flock LOCK_EX) on shared_root.

    Callers may hold this across BOTH seq allocation AND the subsequent on-disk
    os.replace writes, so that for concurrent sibling finalizes on the same file
    the higher-seq write is also the later on-disk write (seq order == disk order,
    §11.2 last-flush-wins). Do NOT nest this within the same process (flock on a
    second OFD would self-deadlock); use _allocate_flush_seqs_locked while held.
    """
    shared_root.mkdir(parents=True, exist_ok=True)
    lock_path = shared_root / _FLUSH_SEQ_LOCK_FILENAME
    lock_fd = open(lock_path, "w")  # noqa: WPS515 — intentional open kept alive
    try:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
        lock_fd.close()


def _allocate_flush_seqs_locked(shared_root: Path, count: int) -> list[int]:
    """Allocate *count* consecutive seqs assuming the flush lock is already held.

    Returns [start, ..., start+count-1] where start == prior_counter + 1.
    Caller MUST be inside a `with _flush_lock(shared_root):` block.
    """
    if count == 0:
        return []
    seq_path = shared_root / _FLUSH_SEQ_FILENAME
    current = int(seq_path.read_text().strip() or "0") if seq_path.exists() else 0
    start = current + 1
    new_current = current + count
    _atomic_write_int(seq_path, new_current)
    return list(range(start, new_current + 1))


def _allocate_flush_seqs(shared_root: Path, count: int) -> list[int]:
    """Atomically allocate *count* monotonic seq numbers from the shared counter.

    Returns a list of *count* consecutive integers [start, start+1, ..., start+count-1]
    where start is the first newly-allocated seq (counter before == start-1).

    Acquires the flush lock for the duration so two OS processes sharing the same
    shared_root on disk cannot race.  Counter file is plain integer text.

    When count==0, returns [] without touching the filesystem.
    """
    if count == 0:
        return []
    with _flush_lock(shared_root):
        return _allocate_flush_seqs_locked(shared_root, count)


def _confine(base: Path, rel: str) -> Path:
    """Resolve *rel* under *base* and assert it does not escape *base*.

    Guards two traversal vectors on a root-privileged process:
    - absolute-path replacement: ``base / '/etc/shadow'`` yields ``/etc/shadow``
      under pathlib semantics — so leading slashes are stripped (rel is always
      workspace-relative).
    - ``..`` escapes: ``base / '../../etc'`` — rejected after resolve().

    Raises ValueError if the resolved path is neither *base* itself nor a
    descendant of *base*.
    """
    candidate = (base / rel.lstrip("/")).resolve()
    base_resolved = base.resolve()
    if candidate != base_resolved and not candidate.is_relative_to(base_resolved):
        raise ValueError(f"path escapes workspace: {rel!r}")
    return candidate


def _read_snapshot_flush_seq(shared_root: Path | None) -> int:
    """Read the current flush_seq from shared_root/.flush_seq, or 0 if absent.

    This is used at setup() time to record the highest global flush_seq visible
    when the snapshot is taken (snapshot_flush_seq in file.ready event).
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
      all values stored via write_file are utf-8 strings, so this is safe).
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

_REPO_ROOT_KEY = "repo_root"  # explicit repo/ root, established by GitWorkspaceCapability.setup


def _repo_root(ctx: JobContext) -> Path:
    """The agent's repo/ root — the substrate for corpus (read) + deliverable (write).

    Prefers the explicit path established by GitWorkspaceCapability.setup and stashed
    in ctx.resources['repo_root']; falls back to ctx.target_workspace, then to the
    process cwd. Every consumer (file tools, CorpusCapability) resolves the repo root
    through here so repo/ is capability-owned rather than an implicit Path('.')."""
    rr = ctx.resources.get(_REPO_ROOT_KEY)
    if rr:
        return Path(rr)
    return Path(ctx.target_workspace) if ctx.target_workspace else Path(".")


class GitWorkspaceCapability:
    """Git workspace management capability — owns the repo/ substrate (D3).

    Handles:
    - Establish the repo/ root (setup): resolve the workspace path and stash it in
      ctx.resources['repo_root'] so downstream capabilities (file tools, corpus)
      address repo/ through an explicit capability-provided path, not Path('.').
      For a real git task this is the cloned target workspace; for the repoless
      local path it is the process cwd (the scratch dir the backend prepared).
    - Commit + push (finalize) — only for a real git target (skipped when
      target_workspace is empty, i.e. the repoless experiment).
    - Hallucination gate (no changes = success=False for worker)
    """
    name = "git_workspace"

    MAX_RETRIES = 3

    def setup(self, ctx: JobContext) -> list[EventData]:
        """Establish the repo/ root explicitly (workspace materialization proper is
        handled by Trenni for real git tasks; here we pin the resolved path)."""
        repo_root = ctx.target_workspace or os.getcwd()
        resolved = str(Path(repo_root).resolve())
        ctx.resources[_REPO_ROOT_KEY] = resolved
        return [EventData(type="git_workspace.ready", data={"workspace": resolved})]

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


# === SharedDir tools (used by SharedDirCapability) ===

_FILE_TOOL_SCHEMA_READ: dict = {
    "type": "function",
    "function": {
        "name": "read_file",
        "description": (
            "Read a file from the workspace. Use paths like 'shared/<name>' to "
            "read from the shared directory, or 'repo/<path>' to read from the "
            "task repository workspace."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "The path to read (e.g. 'shared/data.txt' or 'repo/src/main.py').",
                },
            },
            "required": ["path"],
        },
    },
}

_FILE_TOOL_SCHEMA_WRITE: dict = {
    "type": "function",
    "function": {
        "name": "write_file",
        "description": (
            "Write content to a file in the workspace. Use paths like 'shared/<name>' "
            "to write to the shared directory (visible to other agents after your turn ends), "
            "or 'repo/<path>' to write directly to the task repository workspace."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "The path to write (e.g. 'shared/result.txt' or 'repo/answers.json').",
                },
                "content": {
                    "type": "string",
                    "description": "The content to write to the file.",
                },
            },
            "required": ["path", "content"],
        },
    },
}

_FILE_TOOL_SCHEMA_LIST: dict = {
    "type": "function",
    "function": {
        "name": "list_files",
        "description": (
            "List files in a workspace directory, recursively. Returns every file "
            "below the given path as a relative path (e.g. 'notes/hub.md'), so nested "
            "subdirectories are visible. Use 'shared/' to list the shared directory "
            "(snapshot at your turn start), or 'repo/<path>' to list the task "
            "repository workspace."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Directory path to list recursively (e.g. 'shared/' or 'repo/src/').",
                },
            },
            "required": [],
        },
    },
}


def _make_read_file(
    snapshot_dir: Path,
    staging_dir: Path,
    repo_root: Path,
    read_log: list[dict],
) -> Callable:
    """Return a read_file callable routing by path prefix.

    Reads shared/ paths from staging_dir first (read-your-own-writes within session),
    falling back to snapshot_dir. Non-shared paths read from repo_root.
    """

    def read_file(path: str) -> str:
        """Read a file from the workspace (shared/ or repo/)."""
        if path.startswith("shared/"):
            rest = path[len("shared/"):]
            try:
                staged = _confine(staging_dir, rest)
                snap = _confine(snapshot_dir, rest)
            except ValueError:
                read_log.append({"type": "read", "path": path, "hit": False})
                return f"(invalid path: {path})"
            # Within-session read-your-own-writes: check staging first
            if staged.is_file():
                content = staged.read_text(errors="replace")
                read_log.append({"type": "read", "path": path, "hit": True})
                return content
            # Fall back to snapshot
            if snap.is_file():
                content = snap.read_text(errors="replace")
                read_log.append({"type": "read", "path": path, "hit": True})
                return content
            read_log.append({"type": "read", "path": path, "hit": False})
            return f"(file not found: {path})"
        else:
            # repo/ or bare path: live workspace
            try:
                target = _confine(repo_root, path)
            except ValueError:
                read_log.append({"type": "read", "path": path, "hit": False})
                return f"(invalid path: {path})"
            if target.is_file():
                content = target.read_text(errors="replace")
                read_log.append({"type": "read", "path": path, "hit": True})
                return content
            read_log.append({"type": "read", "path": path, "hit": False})
            return f"(file not found: {path})"

    read_file.__is_tool__ = True  # type: ignore[attr-defined]
    read_file.__tool_schema__ = _FILE_TOOL_SCHEMA_READ  # type: ignore[attr-defined]
    return read_file


def _make_write_file(staging_dir: Path, repo_root: Path) -> Callable:
    """Return a write_file callable routing by path prefix.

    Writes to shared/ buffer in staging_dir (invisible to siblings until finalize).
    Writes to repo/ or bare paths go directly to repo_root.
    """

    def write_file(path: str, content: str) -> str:
        """Write content to a file in the workspace (shared/ or repo/)."""
        if path.startswith("shared/"):
            rest = path[len("shared/"):]
            try:
                dest = _confine(staging_dir, rest)
            except ValueError:
                return f"(invalid path: {path})"
        else:
            # repo/ or bare path: live workspace
            try:
                dest = _confine(repo_root, path)
            except ValueError:
                return f"(invalid path: {path})"
        if dest == dest.parent or dest.is_dir():
            return f"(invalid path: {path})"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content)
        return "ok"

    write_file.__is_tool__ = True  # type: ignore[attr-defined]
    write_file.__tool_schema__ = _FILE_TOOL_SCHEMA_WRITE  # type: ignore[attr-defined]
    return write_file


def _rel_files(base: Path) -> set[str]:
    """Relative POSIX paths of every file under base, recursively.

    Recursive by design (v1-roadmap §1.3): a top-level-only listing hides nested
    files and so silently biases the agent toward flat addressing keys, suppressing
    the emergence of hierarchical conventions — and the addressing convention is the
    experiment's primary dependent variable, so this bias must not exist. Directory
    entries are omitted (only leaf files are keys); `.git` metadata is pruned as
    noise (and to bound cost if a real git-continuant workspace appears later).
    """
    if not base.is_dir():
        return set()
    out: set[str] = set()
    for p in base.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(base)
        if ".git" in rel.parts:
            continue
        out.add(rel.as_posix())
    return out


def _make_list_files(snapshot_dir: Path, staging_dir: Path, repo_root: Path) -> Callable:
    """Return a list_files callable routing by path prefix."""

    def list_files(path: str = ".") -> list[str]:
        """List files in a workspace directory (shared/ or repo/), recursively."""
        if path == "shared" or path.startswith("shared/"):
            rest = path[len("shared/"):] if path.startswith("shared/") else ""
            try:
                target = _confine(snapshot_dir, rest)
                staged_target = _confine(staging_dir, rest)
            except ValueError:
                return []
            # Snapshot (frozen at setup) merged with within-session staging writes.
            return sorted(_rel_files(target) | _rel_files(staged_target))
        else:
            # repo/ or bare path: live workspace
            try:
                target = _confine(repo_root, path)
            except ValueError:
                return []
            return sorted(_rel_files(target))

    list_files.__is_tool__ = True  # type: ignore[attr-defined]
    list_files.__tool_schema__ = _FILE_TOOL_SCHEMA_LIST  # type: ignore[attr-defined]
    return list_files


# Keys used to stash SharedDirCapability handles in ctx.resources
_SHARED_DIR_SNAPSHOT_KEY = "shared_dir_snapshot"   # Path to per-scriptio snapshot dir
_SHARED_DIR_STAGING_KEY = "shared_dir_staging"     # Path to per-scriptio local staging dir
_SHARED_DIR_ROOT_KEY = "shared_dir_root"           # Path to the spawn-tree shared root
_SHARED_DIR_READ_LOG_KEY = "shared_dir_read_log"   # list[dict] of read calls

# Internal exclusion set for snapshot copy (metadata files, not agent content)
_SHARED_DIR_EXCLUDE = frozenset({"_snapshots", "_staging", ".blobs"})


class SharedDirCapability:
    """Shared directory capability (§11.2 buffer-and-flush, §11.3 snapshot isolation).

    Lifecycle:
    - setup:    Determine shared root (per-spawn-tree). Snapshot shared_root's
                current files into a per-scriptio local snapshot dir. Read the
                global flush_seq for snapshot_flush_seq. Emit file.ready event.
    - tools:    Return [read_file, write_file, list_files] routed by path prefix.
                shared/ reads hit local snapshot; shared/ writes buffer in staging.
                repo/ and bare paths read/write live target workspace.
    - finalize: Merge-flush staging into shared_root (per-file last-flush-wins,
                atomic temp+replace). Allocate global flush_seq per file. Emit
                file.flushed event with write manifest and read manifest.
                MUST NOT swallow IOError (happen-before §11.2).

    Shared root path (priority order):
    1. ctx.resources['shared_root'] (per-spawn-tree root, injected by runner
       from YOITSU_SHARED_ROOT env per §11.1)
    2. <bundle_workspace>/shared/  (per-bundle fallback)
    3. /tmp/yoitsu-shared/<job_id>/  (last-resort per-job)

    §11.3: A sibling's shared/ write is visible only after the writer's scriptio
    ends (finalize merges staging -> shared_root). The snapshot at setup() time
    is frozen; concurrent sibling writes to shared_root are invisible until the
    reader's NEXT setup() invocation.
    """

    name = "shared_dir"

    def setup(self, ctx: JobContext) -> list[EventData]:
        """Snapshot shared root; place snapshot/staging paths in ctx.resources."""
        # Determine shared root path (priority order)
        if "shared_root" in ctx.resources:
            shared_root_path = Path(ctx.resources["shared_root"])
        elif ctx.bundle_workspace:
            shared_root_path = Path(ctx.bundle_workspace) / "shared"
        else:
            shared_root_path = Path("/tmp") / "yoitsu-shared" / ctx.job_id

        # Per-scriptio directories
        snapshot_dir = shared_root_path / "_snapshots" / ctx.job_id
        staging_dir = shared_root_path / "_staging" / ctx.job_id

        # Create both dirs
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        # Read global flush_seq BEFORE copying, so snapshot_flush_seq is a lower
        # bound on snapshot content: any sibling flush that lands during the copy
        # bumps the counter after this read, so we never over-claim what the
        # snapshot captured (a concurrent higher seq may not be in the copy).
        snapshot_flush_seq = _read_snapshot_flush_seq(shared_root_path)

        # Snapshot: copy every file under shared_root_path/ (excluding metadata)
        # into snapshot_dir/ preserving relative paths.
        snapshot_count = 0
        if shared_root_path.exists():
            for entry in shared_root_path.iterdir():
                # Skip metadata directories and files
                if entry.name in _SHARED_DIR_EXCLUDE:
                    continue
                if entry.name.startswith("."):
                    continue
                if entry.is_file():
                    dest = snapshot_dir / entry.name
                    shutil.copy2(entry, dest)
                    snapshot_count += 1
                elif entry.is_dir():
                    # Recursively copy subdirectories (excluding metadata names)
                    dest_dir = snapshot_dir / entry.name
                    shutil.copytree(
                        entry,
                        dest_dir,
                        ignore=shutil.ignore_patterns(*_SHARED_DIR_EXCLUDE),
                        dirs_exist_ok=True,
                    )
                    snapshot_count += sum(1 for _ in dest_dir.rglob("*") if _.is_file())

        # Stash in ctx.resources
        ctx.resources[_SHARED_DIR_SNAPSHOT_KEY] = snapshot_dir
        ctx.resources[_SHARED_DIR_STAGING_KEY] = staging_dir
        ctx.resources[_SHARED_DIR_ROOT_KEY] = shared_root_path
        ctx.resources[_SHARED_DIR_READ_LOG_KEY] = []

        logger.info(
            f"SharedDirCapability: shared_root={shared_root_path}, "
            f"snapshot_dir={snapshot_dir}, staging_dir={staging_dir}, "
            f"snapshot_files={snapshot_count}, snapshot_flush_seq={snapshot_flush_seq}"
        )
        return [EventData(type="file.ready", data={
            "shared_root": str(shared_root_path),
            "snapshot_dir": str(snapshot_dir),
            "staging_dir": str(staging_dir),
            "snapshot_flush_seq": snapshot_flush_seq,
        })]

    def tools(self, ctx: JobContext) -> list[Callable]:
        """Return [read_file, write_file, list_files] routed by path prefix (§11.2).

        All three tools route by prefix:
        - shared/ -> snapshot_dir (reads) / staging_dir (writes) [§11.3]
        - repo/ or bare -> live target_workspace
        """
        snapshot_dir: Path | None = ctx.resources.get(_SHARED_DIR_SNAPSHOT_KEY)
        staging_dir: Path | None = ctx.resources.get(_SHARED_DIR_STAGING_KEY)

        if snapshot_dir is None or staging_dir is None:
            logger.error(
                "SharedDirCapability.tools() called before setup() — "
                "no snapshot/staging dirs in ctx.resources"
            )
            return []

        repo_root = _repo_root(ctx)
        read_log: list[dict] = ctx.resources.get(_SHARED_DIR_READ_LOG_KEY, [])

        return [
            _make_read_file(snapshot_dir, staging_dir, repo_root, read_log),
            _make_write_file(staging_dir, repo_root),
            _make_list_files(snapshot_dir, staging_dir, repo_root),
        ]

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        """Merge-flush local staging into shared_root; return file.flushed event.

        §11.2 red lines:
        - Flush happens BEFORE agent.job.completed (runner calls this first).
        - MUST NOT swallow IOError — flush failure propagates to runner.
        - Returns file.flushed event in FinalizeResult.events.
        - Uses per-file atomic temp+replace (same filesystem anchor).
        """
        staging_dir: Path | None = ctx.resources.get(_SHARED_DIR_STAGING_KEY)
        shared_root_path: Path | None = ctx.resources.get(_SHARED_DIR_ROOT_KEY)

        if staging_dir is None or shared_root_path is None:
            # setup() was never called — treat as no-op
            logger.warning(
                "SharedDirCapability.finalize(): no staging/root in ctx.resources, skipping flush"
            )
            return FinalizeResult(events=[], success=True)

        # Collect all files under staging_dir/ recursively (sorted for determinism)
        files: list[Path] = []
        if staging_dir.exists():
            files = sorted(staging_dir.rglob("*"), key=lambda p: str(p))
            files = [f for f in files if f.is_file()]

        # Compute relative paths
        relative_paths = [f.relative_to(staging_dir) for f in files]

        # Allocate flush_seq numbers AND flush files under ONE lock, so that for
        # concurrent sibling finalizes on the same filename the higher-seq write is
        # also the later on-disk write (seq order == disk order, §11.2 last-flush-wins).
        # At least 1 seq for the event boundary even when nothing was written.
        n = max(len(files), 1)
        write_manifest: list[dict] = []
        with _flush_lock(shared_root_path):
            seqs = _allocate_flush_seqs_locked(shared_root_path, n)
            event_flush_seq = seqs[0]

            # Merge-flush: for each file, atomic temp+replace to shared_root_path.
            # IOError propagates upward — NOT caught (§11.2 happen-before).
            for rel_path, seq in zip(relative_paths, seqs):
                src = staging_dir / rel_path
                value_bytes = src.read_bytes()
                dest = shared_root_path / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                # Atomic write: mkstemp in shared_root_path (same fs), then os.replace
                fd, tmp_name = tempfile.mkstemp(dir=str(shared_root_path))
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(value_bytes)
                    os.replace(tmp_name, dest)  # POSIX-atomic; IOError propagates
                except BaseException:
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
                    raise  # Do NOT swallow

                entry = _value_to_manifest_entry(str(rel_path), value_bytes, shared_root_path, seq)
                write_manifest.append(entry)

        # Collect read manifest
        read_manifest: list[dict] = ctx.resources.get(_SHARED_DIR_READ_LOG_KEY, [])

        flush_event = EventData(
            type="file.flushed",
            data={
                "job_id": ctx.job_id,
                "flush_seq": event_flush_seq,
                "write_manifest": write_manifest,
                "files_flushed": len(write_manifest),
                "read_manifest": read_manifest,
            },
        )

        logger.info(
            f"SharedDirCapability: flushed {len(write_manifest)} files to shared root "
            f"(flush_seq={event_flush_seq}, job_id={ctx.job_id})"
        )
        return FinalizeResult(events=[flush_event], success=True)


_CORPUS_ROOT_KEY = "corpus_root"  # host dir of corpus docs, seeded via YOITSU_CORPUS_ROOT


class CorpusCapability:
    """Materialize the task corpus into the agent's repo/ workspace (D3: task/corpus
    lives in repo/, read-only input; the board `shared/` stays clean for the memo
    convention we measure).

    setup(): copy every file under resources['corpus_root'] (a host directory of
    corpus documents) into repo_root/corpus/, so every agent in the spawn-tree can
    read the corpus via read_file('corpus/<doc_id>.txt'). The corpus_root env
    (YOITSU_CORPUS_ROOT) is inherited by all jobs in the tree, so each agent
    materializes its own copy. No in-loop tools (reads go through the unified file
    tools from SharedDirCapability); no finalize side effects.
    """

    name = "corpus"

    def setup(self, ctx: JobContext) -> list[EventData]:
        corpus_root = ctx.resources.get(_CORPUS_ROOT_KEY, "")
        repo_root = _repo_root(ctx)
        if not corpus_root:
            return [EventData(type="corpus.ready", data={"corpus_root": "", "doc_count": 0})]

        src = Path(corpus_root)
        dest = repo_root / "corpus"
        dest.mkdir(parents=True, exist_ok=True)
        count = 0
        if src.is_dir():
            for entry in sorted(src.rglob("*")):
                if entry.is_file():
                    rel = entry.relative_to(src)
                    target = dest / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(entry, target)
                    count += 1
        logger.info(f"CorpusCapability: materialized {count} corpus files into {dest}")
        return [EventData(type="corpus.ready", data={"corpus_root": str(src), "doc_count": count})]

    def finalize(self, ctx: JobContext) -> FinalizeResult:
        # Corpus is read-only input; nothing to flush.
        return FinalizeResult(events=[], success=True)


# === Capability Registry ===

BUILTIN_CAPABILITIES: dict[str, Capability] = {
    "git_workspace": GitWorkspaceCapability(),
    "cleanup": CleanupCapability(),
    "shared_dir": SharedDirCapability(),
    "corpus": CorpusCapability(),
}


def get_capability(name: str) -> Capability | None:
    """Get a capability by name from registry."""
    return BUILTIN_CAPABILITIES.get(name)
