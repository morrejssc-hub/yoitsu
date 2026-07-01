"""Tests for the deterministic scorer."""

from __future__ import annotations

import json

from harness.scorer import (
    SCORE_EVENT_TYPE,
    SCORE_PLANE,
    make_score_event,
    read_answers_file,
    score,
    score_run,
)
from harness.tasks import gen_task


def test_perfect_score():
    gt = {"q1": 10, "q2": 5, "q3": 7}
    r = score({"q1": 10, "q2": 5, "q3": 7}, gt)
    assert r.scalar == 1.0
    assert r.correct == 3 and r.total == 3
    assert r.per_key == {"q1": True, "q2": True, "q3": True}
    assert r.missing == ()


def test_partial_score():
    gt = {"q1": 10, "q2": 5, "q3": 7}
    r = score({"q1": 10, "q2": 99, "q3": 7}, gt)
    assert r.scalar == 2 / 3
    assert r.correct == 2
    assert r.per_key["q2"] is False


def test_missing_key_is_wrong_not_error():
    gt = {"q1": 10, "q2": 5}
    r = score({"q1": 10}, gt)
    assert r.scalar == 0.5
    assert r.missing == ("q2",)
    assert r.per_key["q2"] is False


def test_empty_answers_is_zero():
    r = score({}, {"q1": 1, "q2": 2})
    assert r.scalar == 0.0
    assert r.correct == 0


def test_string_integer_accepted():
    r = score({"q1": "10"}, {"q1": 10})
    assert r.scalar == 1.0


def test_bool_rejected():
    # True == 1 in Python, but a bool is not a valid integer answer.
    assert score({"q1": True}, {"q1": 1}).scalar == 0.0


def test_integer_valued_float_accepted():
    # A JSON 2.0 is the correct answer for an integer count.
    assert score({"q1": 2.0}, {"q1": 2}).scalar == 1.0


def test_non_integer_values_rejected():
    assert score({"q1": 1.5}, {"q1": 1}).scalar == 0.0
    assert score({"q1": "1.5"}, {"q1": 1}).scalar == 0.0
    assert score({"q1": "garbage"}, {"q1": 1}).scalar == 0.0


def test_empty_ground_truth_does_not_divide_by_zero():
    assert score({}, {}).scalar == 0.0


def test_read_answers_file_roundtrip(tmp_path):
    p = tmp_path / "answers.json"
    p.write_text(json.dumps({"q1": 3, "q2": 4}), encoding="utf-8")
    assert read_answers_file(p) == {"q1": 3, "q2": 4}


def test_read_missing_file_is_empty(tmp_path):
    assert read_answers_file(tmp_path / "nope.json") == {}


def test_read_malformed_file_is_empty(tmp_path):
    p = tmp_path / "answers.json"
    p.write_text("{not json", encoding="utf-8")
    assert read_answers_file(p) == {}


def test_read_non_object_json_is_empty(tmp_path):
    p = tmp_path / "answers.json"
    p.write_text("[1, 2, 3]", encoding="utf-8")
    assert read_answers_file(p) == {}


def test_score_run_end_to_end(tmp_path):
    task = gen_task(seed=11)
    answers_path = tmp_path / "answers.json"
    answers_path.write_text(json.dumps(task.ground_truth), encoding="utf-8")
    r = score_run(answers_path, task.ground_truth)
    assert r.scalar == 1.0


def test_make_score_event_shape():
    r = score({"q1": 10, "q2": 99}, {"q1": 10, "q2": 5})
    ev = make_score_event(r, task_id="primecount-seed11", seed=11)
    assert ev["type"] == SCORE_EVENT_TYPE
    assert ev["source_id"] == "scorer"
    data = ev["data"]
    assert data["task_id"] == "primecount-seed11"
    assert data["score"] == 0.5
    assert data["correct"] == 1 and data["total"] == 2
    assert data["seed"] == 11
    assert data["per_key"] == {"q1": True, "q2": False}


def test_score_plane_is_lineage():
    # The carrier event must ride the durable lineage plane.
    assert SCORE_PLANE == "lineage"


def test_publish_score_uses_lineage_plane():
    captured = []

    class FakeBus:
        def publish(self, event, plane):
            captured.append((event, plane))

    # Only run the trenni-coupled path if trenni is importable in this env.
    try:
        from trenni.event_bus import Plane
    except Exception:
        return

    from harness.scorer import publish_score

    r = score({"q1": 10}, {"q1": 10})
    ev = publish_score(FakeBus(), r, task_id="t", seed=1)
    assert captured == [(ev, Plane.LINEAGE)]
    assert ev["data"]["score"] == 1.0
