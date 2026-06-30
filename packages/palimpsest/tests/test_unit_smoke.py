"""Unit smoke test: drive ONE real palimpsest scriptio through the job-control
boundary (LocalProcessBackend) and assert a real ``agent.job.completed`` lands.

Unlike the job-layer unit tests (which stub the binary with /bin/sh or python),
this launches the actual workspace ``palimpsest`` binary, so it proves the new
palimpsest = scriptio + job control unit runs end-to-end in the monorepo --
without needing the orchestrator (trenni), which is not migrated yet.
"""

import asyncio
import base64
import shutil
import sys
from pathlib import Path

import yaml

from palimpsest.job.event_bus import EventBus, JsonlSink
from palimpsest.job.event_log import JsonlEventLog
from palimpsest.job.local_process_backend import LocalProcessBackend
from palimpsest.job.runtime_types import JobRuntimeSpec, RuntimeDefaults
from yoitsu_contracts.config import BundleSource, JobConfig

SMOKE_BUNDLE = Path(__file__).parent / "fixtures" / "evo" / "smoke"


def _local_defaults() -> RuntimeDefaults:
    return RuntimeDefaults(
        kind="local",
        socket_uri="",
        pod_name="",
        image="",
        pull_policy="missing",
        stop_grace_seconds=5,
        cleanup_timeout_seconds=5,
        retain_on_failure=False,
        labels={},
        env_allowlist=(),
        git_token_env="",
    )


def _job_config_b64() -> str:
    config = JobConfig(
        job_id="smoke-1",
        goal="smoke",
        role="smoke",
        bundle="smoke",
        bundle_source=BundleSource(name="smoke", workspace=str(SMOKE_BUNDLE)),
    )
    payload = yaml.safe_dump(config.model_dump(mode="json", exclude_none=True))
    return base64.b64encode(payload.encode("utf-8")).decode("utf-8")


def _palimpsest_bin() -> str:
    return shutil.which("palimpsest") or str(Path(sys.executable).parent / "palimpsest")


async def _drive_one_scriptio(tmp_path: Path) -> Path:
    log_path = tmp_path / "events.jsonl"
    bus = EventBus(JsonlSink(log_path))
    backend = LocalProcessBackend(
        _local_defaults(),
        palimpsest_bin=_palimpsest_bin(),
        work_root=str(tmp_path / "work"),
        bus=bus,
    )
    spec = JobRuntimeSpec(
        job_id="smoke-1",
        source_event_id="",
        container_name="smoke-1",
        image="",
        pod_name=None,
        labels={},
        env={},
        command=("palimpsest", "container-entrypoint"),
        config_payload_b64=_job_config_b64(),
    )
    bus.start()
    try:
        handle = await backend.prepare(spec)
        await backend.start(handle)
        for _ in range(600):  # up to ~60s
            state = await backend.inspect(handle)
            if not state.running:
                break
            await asyncio.sleep(0.1)
    finally:
        await backend.close()  # finishes the event drain (all events published)
        await bus.stop()  # flushes the consumer to the JSONL sink
    return log_path


async def test_unit_smoke_real_scriptio_completes(tmp_path, monkeypatch):
    # No API key => the runner selects the mock gateway. The empty script means the
    # 'smoke' role (outside {planner,actor,join}) hits the mock's default idle
    # branch and the interaction loop converges in one turn.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    script = tmp_path / "mock.json"
    script.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PALIMPSEST_MOCK_SCRIPT", str(script))

    log_path = await _drive_one_scriptio(tmp_path)

    log = JsonlEventLog(log_path)
    completed = log.read(type_="agent.job.completed")
    assert completed, "expected an agent.job.completed event from the real scriptio"
    smoke = [e for e in completed if e.data.get("job_id") == "smoke-1"]
    assert smoke, f"no completed event for smoke-1; events={[e.type for e in log.read()]}"
    # The scripted mock's default-branch summary: confirms the real interaction loop
    # ran and converged via the mock idle path -- not an error or empty exit.
    assert smoke[-1].data.get("summary") == "Nothing to do for this role."
