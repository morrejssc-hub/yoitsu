"""End-to-end integration test for one mock-phase round.

Spawns real ``palimpsest`` subprocesses (root agent, N leaf agents, reentrant
agent) through the LocalProcessBackend and asserts the full pipeline: the spawn
DAG is stamped, the reentrant agent rehydrates and aggregates the children's
answers, and the deterministic scorer emits a perfect ``evaluation.score`` for
the scripted mock answers.

§11.4: There is no separate join job type. The reentrant agent IS the join:
root agent spawns N leaf agents -> all leaf agents complete -> orchestrator
launches the root agent's next scriptio (reentrant) -> it writes answers.json
and completes. C1 single-role (§2.5): all jobs use role="agent".

Skipped automatically when the palimpsest console script is absent from PATH
(the child interpreter), so a bare ``pytest`` outside ``uv run`` stays green
instead of failing to spawn children.
"""

from __future__ import annotations

import asyncio
import shutil

import pytest

from harness.run_round import run_round

pytestmark = pytest.mark.skipif(
    shutil.which("palimpsest") is None,
    reason="palimpsest console script not on PATH; integration round cannot spawn children",
)


def test_round_scores_perfect(tmp_path):
    # Sync wrapper: drive the coroutine directly rather than depend on pytest-asyncio.
    res = asyncio.run(run_round(seed=11, n=3, run_dir=tmp_path, timeout=180.0))

    # Scorer: scripted-correct mock answers => exact match.
    assert res.score_value == 1.0
    assert res.answers == res.task.ground_truth

    # Deliverable-via-summary (D8): the reentrant parent rides the aggregated
    # answers on its completion summary; the harness recovers them and materializes
    # the canonical deliverable at run_dir/answers.json (the agent cannot write here
    # — SharedDirCapability path confinement).
    assert res.answers_path.is_file()

    # Spawn DAG: root agent + 3 leaf agents + 1 reentrant agent = 5 total.
    # §11.4: no separate join job; the reentrant agent is role='agent' with
    # parent_job_id pointing to the root. C1 single-role (§2.5): all are 'agent'.
    from trenni.event_log import JsonlEventLog

    log = JsonlEventLog(res.log_path)
    launched = log.read(type_="supervisor.job.launched")
    roles = sorted(e.data.get("role", "") for e in launched)
    # root agent + reentrant agent + 3 leaf agents = ["agent","agent","agent","agent","agent"]
    assert roles == ["agent", "agent", "agent", "agent", "agent"], roles

    root_id = f"{res.task.task_id}-root"
    children = [e for e in launched if e.data.get("parent_job_id") == root_id]
    # 3 actors + 1 reentrant parent, all parented to root
    assert len(children) == 4, [e.data.get("job_id") for e in children]

    # The condition-gating subsystem is deleted: lineage events carry no
    # 'condition' field (regression guard for the cut).
    for e in launched:
        assert "condition" not in e.data, (
            f"Job {e.data.get('job_id')} unexpectedly still carries a 'condition' field: {e.data.get('condition')}"
        )

    scores = log.read(type_="evaluation.score")
    assert len(scores) == 1 and scores[0].data.get("score") == 1.0
