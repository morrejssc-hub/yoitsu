"""Lifecycle + config-rewrite tests for LocalProcessBackend.

Uses /bin/sh as a stand-in for the palimpsest console script so we can exercise
the prepare -> start -> inspect -> logs -> remove contract without a real agent.
"""

from __future__ import annotations

import asyncio
import base64

import pytest
import yaml

from palimpsest.job.local_process_backend import LocalProcessBackend, _rewrite_workspaces_to_host
from palimpsest.job.runtime_types import JobRuntimeSpec, RuntimeDefaults


def _defaults() -> RuntimeDefaults:
    return RuntimeDefaults(
        kind="local",
        socket_uri="",
        pod_name="",
        image="",
        pull_policy="never",
        stop_grace_seconds=2,
        cleanup_timeout_seconds=2,
        retain_on_failure=False,
        labels={},
        env_allowlist=(),
        git_token_env="GIT_TOKEN",
    )


def _spec(job_id: str, sh_args: str, *, env=None, mounts=(), b64="") -> JobRuntimeSpec:
    # command[0] gets replaced by the backend with palimpsest_bin (here /bin/sh).
    return JobRuntimeSpec(
        job_id=job_id,
        source_event_id="evt-1",
        container_name=f"yoitsu-job-{job_id}",
        image="",
        pod_name=None,
        labels={},
        env=env or {},
        command=("palimpsest", "-c", sh_args),
        config_payload_b64=b64,
        volume_mounts=mounts,
    )


async def _wait_exit(backend, handle, timeout=10.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        state = await backend.inspect(handle)
        if state.exists and not state.running:
            return state
        await asyncio.sleep(0.05)
    raise AssertionError("process did not exit in time")


@pytest.mark.asyncio
async def test_lifecycle_success(tmp_path):
    backend = LocalProcessBackend(_defaults(), palimpsest_bin="/bin/sh", work_root=str(tmp_path))
    spec = _spec("job-ok", "echo hello-stdout; exit 0")

    await backend.ensure_ready(spec)
    handle = await backend.prepare(spec)

    # Before start: known job, no proc yet -> exists False is acceptable.
    await backend.start(handle)

    # Right after start it should report running at least once is not guaranteed
    # (fast exit), but after completion the contract must hold exactly.
    state = await _wait_exit(backend, handle)
    assert state.exists is True
    assert state.running is False
    assert state.exit_code == 0

    logs = await backend.logs(handle)
    assert "hello-stdout" in logs

    await backend.remove(handle)
    # After remove, the job is gone from the registry.
    assert (await backend.inspect(handle)).exists is False
    await backend.close()


@pytest.mark.asyncio
async def test_lifecycle_nonzero_exit(tmp_path):
    backend = LocalProcessBackend(_defaults(), palimpsest_bin="/bin/sh", work_root=str(tmp_path))
    spec = _spec("job-fail", "echo to-stderr 1>&2; exit 7")

    handle = await backend.prepare(spec)
    await backend.start(handle)
    state = await _wait_exit(backend, handle)
    assert state.exit_code == 7
    # stderr is merged into the log.
    assert "to-stderr" in await backend.logs(handle)
    await backend.close()


@pytest.mark.asyncio
async def test_stop_terminates_long_runner(tmp_path):
    backend = LocalProcessBackend(_defaults(), palimpsest_bin="/bin/sh", work_root=str(tmp_path))
    spec = _spec("job-long", "sleep 60")

    handle = await backend.prepare(spec)
    await backend.start(handle)
    assert (await backend.inspect(handle)).running is True

    await backend.stop(handle, timeout_s=2)
    state = await backend.inspect(handle)
    assert state.running is False
    await backend.close()


@pytest.mark.asyncio
async def test_config_b64_is_rewritten_in_env(tmp_path):
    # Job config carries container-internal workspace paths; the backend must
    # rewrite them to host paths using volume_mounts before launch.
    config = {
        "job_id": "x",
        "bundle_source": {"name": "evo", "workspace": "/opt/yoitsu/palimpsest/bundle"},
        "target_source": {"workspace": "/opt/yoitsu/palimpsest/target"},
    }
    b64 = base64.b64encode(yaml.safe_dump(config).encode()).decode()
    mounts = (
        ("/host/bundle", "/opt/yoitsu/palimpsest/bundle", False),
        ("/host/target", "/opt/yoitsu/palimpsest/target", True),
    )
    spec = _spec("job-cfg", "true", b64=b64, mounts=mounts)

    backend = LocalProcessBackend(_defaults(), palimpsest_bin="/bin/sh", work_root=str(tmp_path))
    handle = await backend.prepare(spec)
    launch = backend._launches[handle.job_id]

    decoded = yaml.safe_load(base64.b64decode(launch.env["PALIMPSEST_JOB_CONFIG_B64"]).decode())
    assert decoded["bundle_source"]["workspace"] == "/host/bundle"
    assert decoded["target_source"]["workspace"] == "/host/target"
    # cwd defaults to the RW (target) host mount.
    assert launch.cwd == "/host/target"


def test_rewrite_noop_without_mounts():
    b64 = base64.b64encode(yaml.safe_dump({"a": 1}).encode()).decode()
    assert _rewrite_workspaces_to_host(b64, ()) == b64
