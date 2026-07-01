"""Deterministic scalar scorer for the M4 spawn-DAG experiment.

The scorer is the experiment's *reward channel*. It must be fully deterministic
(no LLM judgement) so that, across the M5 runs, score differences reflect the
delegation structure and the agents' answers -- never scorer noise.

Contract
--------
The answer deliverable is a JSON object mapping each sub-problem key to an
integer, written by the run to ``answers.json`` in the run's scratch workspace
(publication is skipped on the local light path, so the answer travels as a file,
not as a pushed git artifact). The scorer:

  1. reads that ``answers.json`` (or takes an already-parsed mapping),
  2. compares it key-by-key against the task's ground truth,
  3. produces a scalar in ``[0, 1]`` = (exact matches) / (total keys),
  4. emits a single ``evaluation.score`` event on the **lineage** plane of the
     same event bus the orchestrator writes to, so the score lands in the JSONL
     next to the spawn-DAG edges and M5 can read both from one log.

``evaluation.score`` is a synthesised carrier event (yoitsu has no native score
event); it is registered in ``trenni.event_bus.LINEAGE_EVENT_TYPES`` so the bus
fsyncs it as durable lineage.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

SCORE_EVENT_TYPE = "evaluation.score"
# String form of trenni's Plane.LINEAGE -- kept as a plain constant so the pure
# scoring core never imports trenni. publish_score() maps it to the real enum.
SCORE_PLANE = "lineage"


@dataclass(frozen=True)
class ScoreResult:
    """The outcome of scoring one run against a task's ground truth."""

    scalar: float                       # exact-match fraction in [0, 1]
    correct: int
    total: int
    per_key: dict[str, bool] = field(default_factory=dict)
    missing: tuple[str, ...] = ()       # ground-truth keys absent from the answer

    def as_event_data(self, *, task_id: str, seed: int | None = None) -> dict[str, Any]:
        """The ``data`` payload of the ``evaluation.score`` event."""
        data: dict[str, Any] = {
            "task_id": task_id,
            "score": self.scalar,
            "correct": self.correct,
            "total": self.total,
            "per_key": self.per_key,
            "missing": list(self.missing),
        }
        if seed is not None:
            data["seed"] = seed
        return data


def score(answers: Mapping[str, Any], ground_truth: Mapping[str, int]) -> ScoreResult:
    """Score an answer mapping against ground truth: exact-match fraction.

    A key counts as correct only if present in ``answers`` and its value equals
    the ground-truth integer. Missing or non-integer values are wrong, never an
    error -- the scorer must always yield a number, even for a degenerate run.
    """
    total = len(ground_truth)
    per_key: dict[str, bool] = {}
    missing: list[str] = []
    correct = 0
    for key, truth in ground_truth.items():
        if key not in answers:
            per_key[key] = False
            missing.append(key)
            continue
        ok = _coerce_int(answers[key]) == truth
        per_key[key] = ok
        correct += int(ok)
    scalar = correct / total if total else 0.0
    return ScoreResult(
        scalar=scalar,
        correct=correct,
        total=total,
        per_key=per_key,
        missing=tuple(missing),
    )


def _coerce_int(value: Any) -> int | None:
    """Best-effort int coercion. Accepts ``int``, integer-valued ``float`` (a JSON
    ``2.0`` is the correct answer for an integer count -- rejecting it would
    systematically under-score the real-LLM phase), and clean integer strings.
    Non-integer floats/strings, garbage, and ``None`` are non-answers (wrong)."""
    if isinstance(value, bool):  # bool is an int subclass -- reject explicitly
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        try:
            return int(text)
        except ValueError:
            return None
    return None


def read_answers_file(path: str | Path) -> dict[str, Any]:
    """Read and parse the run's ``answers.json``. A missing or malformed file
    yields an empty mapping -- a zero score, not a crash."""
    p = Path(path)
    if not p.is_file():
        return {}
    try:
        loaded = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return loaded if isinstance(loaded, dict) else {}


def score_run(
    answers_path: str | Path,
    ground_truth: Mapping[str, int],
) -> ScoreResult:
    """Convenience: read ``answers.json`` from disk and score it."""
    return score(read_answers_file(answers_path), ground_truth)


def make_score_event(
    result: ScoreResult,
    *,
    task_id: str,
    seed: int | None = None,
    source_id: str = "scorer",
) -> dict[str, Any]:
    """Build the ``evaluation.score`` event dict (same envelope shape the
    orchestrator publishes: ``{source_id, type, data}``)."""
    return {
        "source_id": source_id,
        "type": SCORE_EVENT_TYPE,
        "data": result.as_event_data(task_id=task_id, seed=seed),
    }


def publish_score(
    bus: Any,
    result: ScoreResult,
    *,
    task_id: str,
    seed: int | None = None,
    source_id: str = "scorer",
) -> dict[str, Any]:
    """Publish the score on the bus's lineage plane. Imports trenni lazily so the
    pure scoring core stays dependency-free. Returns the published event.

    Persistence contract: ``bus.publish`` is fire-and-forget (non-blocking), so
    the caller MUST publish the score *before* ``bus.stop()`` and then ensure the
    consumer drains (``await bus.stop()`` / ``await bus.drain()``). A score
    published after the consumer is cancelled is silently dropped."""
    from trenni.event_bus import Plane

    event = make_score_event(result, task_id=task_id, seed=seed, source_id=source_id)
    bus.publish(event, Plane.LINEAGE)
    return event
