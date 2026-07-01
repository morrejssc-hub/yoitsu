"""End-to-end integration test for one mock-phase round.

Spawns real ``palimpsest`` subprocesses (planner, N actors, join) through the
LocalProcessBackend and asserts the full pipeline: the spawn DAG is stamped, the
join rehydrates and aggregates the children's answers, and the deterministic
scorer emits a perfect ``evaluation.score`` for the scripted mock answers.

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

    # The join actually wrote the aggregated deliverable to disk.
    assert res.answers_path.is_file()

    # Spawn DAG: root planner -> 3 actors + 1 join, all rooted at the planner, and
    # exactly one lineage-plane evaluation.score landed in the same log.
    from trenni.event_log import JsonlEventLog

    log = JsonlEventLog(res.log_path)
    launched = log.read(type_="supervisor.job.launched")
    roles = sorted(e.data.get("role", "") for e in launched)
    assert roles == ["actor", "actor", "actor", "planner", "planner"], roles

    root_id = f"{res.task.task_id}-root"
    children = [e for e in launched if e.data.get("parent_job_id") == root_id]
    assert len(children) == 4, [e.data.get("job_id") for e in children]

    scores = log.read(type_="evaluation.score")
    assert len(scores) == 1 and scores[0].data.get("score") == 1.0
