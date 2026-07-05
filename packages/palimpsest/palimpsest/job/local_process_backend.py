"""Local subprocess isolation backend (no podman / no containers).

Drop-in replacement for :class:`PodmanBackend` that satisfies the same
``IsolationBackend`` surface the supervisor consumes
(``ensure_ready / prepare / start / inspect / stop / remove / logs / close``)
but launches each job as a plain host subprocess running
``palimpsest container-entrypoint`` instead of a Podman container.

This is the single place that knows "we are not in a container":

  * Container-internal workspace paths baked into the job config by
    ``RuntimeSpecBuilder`` (e.g. ``/opt/yoitsu/palimpsest/bundle``) are rewritten
    back to their host paths using the ``volume_mounts`` translation table, so the
    subprocess reads bundle/target code straight from the host filesystem.
  * ``inspect`` reports liveness from the subprocess ``returncode`` using the same
    ContainerState contract ``checkpoint.mark_exited_jobs`` expects: alive ->
    ``running=True``; exited -> ``running=False, exit_code=N`` (never
    ``exists=False`` while we still hold the process, or the exit code would be lost).

Designed for the spawn-DAG experiment on an 8c8g box: no images, no socket, no pod.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import shutil
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from .event_bus import EventBus, Plane, classify_plane
from .runtime_types import ContainerState, JobHandle, JobRuntimeSpec, RuntimeDefaults

logger = logging.getLogger(__name__)


@dataclass
class _Launch:
    """Per-job launch record kept out of the (frozen-ish) JobHandle."""

    command: list[str]
    env: dict[str, str]
    cwd: str
    log_path: Path
    job_id: str = ""
    task_id: str = ""
    proc: asyncio.subprocess.Process | None = None
    log_fh: Any = None
    # Agent-unit event pipe (set only when a bus is wired in).
    event_read_fd: int | None = None
    event_transport: Any = None
    drain_task: asyncio.Task | None = None
    # Silent-death watchdog: did any terminal event pass through this pipe?
    # One pipe == one child == one job, so pipe-level tracking is job-level.
    saw_terminal: bool = False


def _resolve_palimpsest_bin(explicit: str | None) -> str:
    """Locate the palimpsest console script.

    palimpsest lives in its own venv; its console-script shebang pins the right
    interpreter, so we just need the absolute path. Order: explicit arg ->
    ``PALIMPSEST_BIN`` env -> ``PATH``.
    """
    candidate = explicit or os.environ.get("PALIMPSEST_BIN") or shutil.which("palimpsest")
    if not candidate:
        raise RuntimeError(
            "Cannot locate the 'palimpsest' executable. Set PALIMPSEST_BIN to the "
            "palimpsest venv console script (e.g. "
            ".../palimpsest/.venv/bin/palimpsest)."
        )
    return candidate


def _rewrite_workspaces_to_host(payload_b64: str, volume_mounts: tuple) -> str:
    """Translate container-internal workspace paths back to host paths.

    ``RuntimeSpecBuilder`` hardcodes container mount points
    (``/opt/yoitsu/palimpsest/{bundle,target}``) into the job config and relies on
    ``volume_mounts`` (host_path, container_path, rw) to map them. With no
    container there is no mount, so we rewrite ``bundle_source.workspace`` /
    ``target_source.workspace`` to the host paths directly.
    """
    container_to_host = {cpath: hpath for (hpath, cpath, _rw) in volume_mounts}
    if not container_to_host:
        return payload_b64

    text = base64.b64decode(payload_b64).decode("utf-8")
    config = yaml.safe_load(text)
    if not isinstance(config, dict):
        return payload_b64

    for source_key in ("bundle_source", "target_source"):
        source = config.get(source_key)
        if isinstance(source, dict):
            ws = source.get("workspace")
            if ws in container_to_host:
                source["workspace"] = container_to_host[ws]

    new_text = yaml.safe_dump(config, sort_keys=False)
    return base64.b64encode(new_text.encode("utf-8")).decode("utf-8")


class LocalProcessBackend:
    """Run jobs as host subprocesses instead of Podman containers."""

    def __init__(
        self,
        defaults: RuntimeDefaults,
        *,
        palimpsest_bin: str | None = None,
        work_root: str | None = None,
        bus: EventBus | None = None,
        plane_of: Callable[[str], Plane] | None = None,
    ) -> None:
        self.defaults = defaults
        self._palimpsest_bin = _resolve_palimpsest_bin(palimpsest_bin)
        self._work_root = Path(work_root or os.environ.get("TRENNI_LOCAL_WORK_ROOT") or "/tmp/trenni-local")
        self._work_root.mkdir(parents=True, exist_ok=True)
        self._launches: dict[str, _Launch] = {}
        # When a bus is wired in, the backend becomes the unit's I/O boundary:
        # it hands each child a dedicated event fd and forwards JSON-line events
        # to the bus, tagged by plane. Without a bus it stays a plain runner.
        self._bus = bus
        self._plane_of = plane_of or classify_plane

    async def close(self) -> None:
        for job_id in list(self._launches):
            launch = self._launches.get(job_id)
            if launch and launch.proc and launch.proc.returncode is None:
                # Teardown kill, not a silent death: suppress the watchdog so
                # round shutdown does not synthesize failure events post-hoc.
                launch.saw_terminal = True
                launch.proc.kill()
                await launch.proc.wait()
            await self._finish_event_drain(launch)
            self._close_log(launch)
        self._launches.clear()

    async def ensure_ready(self, spec: JobRuntimeSpec) -> None:
        # No pod / image / network to provision. Just confirm the binary is there.
        if not Path(self._palimpsest_bin).exists() and not shutil.which(self._palimpsest_bin):
            raise RuntimeError(f"palimpsest binary not found: {self._palimpsest_bin}")

    async def prepare(self, spec: JobRuntimeSpec) -> JobHandle:
        rewritten_b64 = _rewrite_workspaces_to_host(spec.config_payload_b64, spec.volume_mounts)

        env = {**os.environ, **dict(spec.env)}
        env["PALIMPSEST_JOB_CONFIG_B64"] = rewritten_b64

        # cwd: prefer the host target workspace (RW execution dir), else a per-job scratch.
        cwd = ""
        for (host_path, _container_path, rw) in spec.volume_mounts:
            if rw:
                cwd = host_path
                break
        if not cwd:
            cwd = str(self._work_root / spec.container_name)
            Path(cwd).mkdir(parents=True, exist_ok=True)

        command = [self._palimpsest_bin, *list(spec.command)[1:]]
        log_path = self._work_root / f"{spec.container_name}.log"

        self._launches[spec.job_id] = _Launch(
            command=command,
            env=env,
            cwd=cwd,
            log_path=log_path,
            job_id=spec.job_id,
            task_id=spec.labels.get("io.yoitsu.task-id", "") or spec.job_id,
        )
        # container_id == container_name: a stable local ref (no real container).
        return JobHandle(
            job_id=spec.job_id,
            container_id=spec.container_name,
            container_name=spec.container_name,
        )

    async def create(self, spec: JobRuntimeSpec) -> JobHandle:
        return await self.prepare(spec)

    async def start(self, handle: JobHandle) -> None:
        launch = self._launches.get(handle.job_id)
        if launch is None:
            raise RuntimeError(f"start() called before prepare() for job {handle.job_id}")

        launch.log_fh = open(launch.log_path, "wb")

        # Agent-unit event pipe: create a dedicated fd for the child's events.
        # FD_CLOEXEC on both ends; pass_fds clears it on the write end for the
        # child only. The parent MUST close its write end after spawn or the
        # reader never sees EOF.
        write_fd: int | None = None
        pass_fds: tuple[int, ...] = ()
        env = launch.env
        if self._bus is not None:
            read_fd, write_fd = os.pipe2(os.O_CLOEXEC)
            launch.event_read_fd = read_fd
            env = {**launch.env, "PALIMPSEST_EVENT_FD": str(write_fd)}
            pass_fds = (write_fd,)

        try:
            launch.proc = await asyncio.create_subprocess_exec(
                *launch.command,
                cwd=launch.cwd,
                env=env,
                stdout=launch.log_fh,
                stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,  # own process group so stop() can signal the tree
                pass_fds=pass_fds,
            )
        except BaseException:
            # Spawn failed after the pipe was created: close both ends so a failed
            # launch does not leak fds (they would accumulate to the ulimit).
            for fd in (write_fd, launch.event_read_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
            launch.event_read_fd = None
            self._close_log(launch)
            raise

        if self._bus is not None and write_fd is not None:
            os.close(write_fd)  # mandatory: else the reader hangs at EOF forever
            await self._begin_event_drain(launch)

        logger.info(
            "Launched local job %s pid=%s cmd=%s",
            handle.job_id,
            launch.proc.pid,
            " ".join(launch.command),
        )

    # StreamReader line limit. Lineage completion events (JobCompletedData carries an
    # unbounded tool_call_history) can be large, and dropping one would leave a DAG
    # node open -- so the limit is generous. An even larger pathological frame is
    # tolerated (dropped, drain survives) by the ValueError guard in _drain_events.
    _EVENT_LINE_LIMIT = 8 * 1024 * 1024

    async def _begin_event_drain(self, launch: _Launch) -> None:
        """Wrap the child's event read fd in a StreamReader and forward frames.

        NOTE on ordering: each child gets its own drain task and they all publish
        into one bus concurrently, so JSONL line order is NOT a cross-child causality
        guarantee. DAG reconstruction must use logical edges (parent_job_id / job_id),
        not file position. Within a single child, order is preserved.
        """
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader(limit=self._EVENT_LINE_LIMIT)
        protocol = asyncio.StreamReaderProtocol(reader)
        read_obj = os.fdopen(launch.event_read_fd, "rb", buffering=0)
        transport, _ = await loop.connect_read_pipe(lambda: protocol, read_obj)
        launch.event_transport = transport
        launch.drain_task = asyncio.create_task(self._drain_events(reader, launch))

    # The lineage events that settle a job. If a child exits without emitting
    # one (crash, kill, unhandled exception blowing through the runner), the
    # orchestrator would wait on it forever — the "false-hang" class observed
    # with concurrency-limited LLM channels (429 storms killing children).
    _TERMINAL_EVENT_TYPES = frozenset({"agent.job.completed", "agent.job.failed"})

    async def _drain_events(self, reader: asyncio.StreamReader, launch: _Launch) -> None:
        bus = self._bus
        assert bus is not None
        while True:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError) as exc:
                # Frame exceeded the StreamReader limit; asyncio clears the offending
                # bytes, so log and keep draining rather than letting the task die.
                logger.warning("Dropping oversized event frame: %s", exc)
                continue
            if not line:  # EOF: child closed the write end (exited)
                break
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError as exc:
                logger.warning("Dropping malformed event frame: %s raw=%r", exc, line[:200])
                continue
            if event.get("type") in self._TERMINAL_EVENT_TYPES:
                launch.saw_terminal = True
            plane = self._plane_of(event.get("type", ""))
            bus.publish(event, plane)
        # Silent-death watchdog. EOF alone is not death (a child could close its
        # fd early and keep working), so cross-check: wait for the process to
        # actually exit before judging. EOF also guarantees every event the
        # child ever wrote has been forwarded above — no in-flight-terminal
        # race. Only then synthesize the missing terminal event, which drives
        # the ordinary settle path (reap, join, ledger reclaim of the subtree)
        # instead of leaving the parent waiting forever.
        if launch.proc is not None:
            await launch.proc.wait()
        if not launch.saw_terminal:
            rc = launch.proc.returncode if launch.proc is not None else None
            logger.warning(
                "Job %s exited (code %s) without a terminal event — synthesizing agent.job.failed",
                launch.job_id, rc,
            )
            bus.publish(
                {
                    "source_id": "local_process_backend",
                    "type": "agent.job.failed",
                    "data": {
                        "job_id": launch.job_id,
                        "task_id": launch.task_id or launch.job_id,
                        "error": f"job process exited with code {rc} and no terminal event was reported",
                        "exit_code": rc,
                        "synthetic": True,
                    },
                },
                self._plane_of("agent.job.failed"),
            )

    async def inspect(self, handle: JobHandle) -> ContainerState:
        launch = self._launches.get(handle.job_id)
        if launch is None or launch.proc is None:
            # Unknown job (e.g. replay of a process that did not survive restart).
            return ContainerState(exists=False)

        rc = launch.proc.returncode
        if rc is None:
            return ContainerState(exists=True, status="running", running=True)
        return ContainerState(exists=True, status="exited", running=False, exit_code=rc)

    async def logs(self, handle: JobHandle) -> str:
        launch = self._launches.get(handle.job_id)
        path = launch.log_path if launch else (self._work_root / f"{handle.container_name}.log")
        try:
            return path.read_text(errors="replace")
        except OSError:
            return ""

    async def stop(self, handle: JobHandle, timeout_s: int) -> None:
        launch = self._launches.get(handle.job_id)
        if launch is None or launch.proc is None or launch.proc.returncode is not None:
            return
        proc = launch.proc
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=max(1, timeout_s))
        except asyncio.TimeoutError:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            await proc.wait()

    async def remove(self, handle: JobHandle, *, force: bool = False) -> None:
        launch = self._launches.get(handle.job_id)
        if launch is None:
            return
        if launch.proc is not None and launch.proc.returncode is None:
            if force:
                try:
                    os.killpg(os.getpgid(launch.proc.pid), signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    launch.proc.kill()
                await launch.proc.wait()
            else:
                await self.stop(handle, self.defaults.stop_grace_seconds)
        # Drain remaining events: the child has exited, so EOF is imminent.
        await self._finish_event_drain(launch)
        self._close_log(launch)
        # Keep the log file on disk for post-run inspection; drop the registry entry.
        self._launches.pop(handle.job_id, None)

    async def _finish_event_drain(self, launch: _Launch | None) -> None:
        """Await the drain task (it ends at EOF once the child has exited) + close."""
        if launch is None:
            return
        if launch.drain_task is None:
            # Pipe created but drain never started (e.g. spawn failed before
            # _begin_event_drain): close the raw read fd directly so it does not leak.
            if launch.event_read_fd is not None and launch.event_transport is None:
                try:
                    os.close(launch.event_read_fd)
                except OSError:
                    pass
                launch.event_read_fd = None
            return
        try:
            await asyncio.wait_for(launch.drain_task, timeout=10.0)
        except asyncio.TimeoutError:
            launch.drain_task.cancel()
            try:
                await launch.drain_task  # reap the cancelled task before closing
            except (asyncio.CancelledError, Exception):
                pass
        except asyncio.CancelledError:
            pass
        except Exception:
            # A drain failure must never crash the caller (remove/close).
            logger.exception("Event drain task failed for a local job")
        finally:
            launch.drain_task = None
            # Transport owns the read fd (via fdopen); its close() closes it.
            if launch.event_transport is not None:
                launch.event_transport.close()
                launch.event_transport = None
            launch.event_read_fd = None

    @staticmethod
    def _close_log(launch: _Launch | None) -> None:
        if launch and launch.log_fh is not None:
            try:
                launch.log_fh.close()
            except OSError:
                pass
            launch.log_fh = None
