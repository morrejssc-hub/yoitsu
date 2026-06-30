"""Tests for the parent-side read half of the agent unit (event_log)."""

from __future__ import annotations

import json

from palimpsest.job.event_log import JsonlEventLog, collect_child_outcomes


def _write_log(path, frames):
    with open(path, "w", encoding="utf-8") as fh:
        for frame in frames:
            fh.write(json.dumps(frame) + "\n")


def _completed(task_id, job_id, summary):
    return {
        "source_id": "palimpsest-agent",
        "type": "agent.job.completed",
        "data": {"job_id": job_id, "task_id": task_id, "summary": summary},
    }


def _failed(task_id, job_id, error):
    return {
        "source_id": "palimpsest-agent",
        "type": "agent.job.failed",
        "data": {"job_id": job_id, "task_id": task_id, "error": error},
    }


def test_read_missing_file_is_empty(tmp_path):
    assert JsonlEventLog(tmp_path / "nope.jsonl").read() == []


def test_read_all_and_filter_by_type(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [
        _completed("t1", "j1", "done one"),
        {"source_id": "orchestrator", "type": "supervisor.job.launched", "data": {"job_id": "j1"}},
        _failed("t2", "j2", "boom"),
    ])
    log = JsonlEventLog(p)
    assert len(log.read()) == 3
    completed = log.read(type_="agent.job.completed")
    assert len(completed) == 1 and completed[0].data["task_id"] == "t1"
    assert completed[0].seq == 0


def test_read_filter_by_source(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [
        _completed("t1", "j1", "x"),
        {"source_id": "orchestrator", "type": "supervisor.job.launched", "data": {}},
    ])
    rows = JsonlEventLog(p).read(source="orchestrator")
    assert len(rows) == 1 and rows[0].type == "supervisor.job.launched"


def test_read_skips_malformed_and_blank_lines(tmp_path):
    p = tmp_path / "log.jsonl"
    with open(p, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(_completed("t1", "j1", "ok")) + "\n")
        fh.write("\n")
        fh.write("{not valid json\n")
        fh.write("[1,2,3]\n")  # valid json but not an object
        fh.write(json.dumps(_completed("t2", "j2", "ok2")) + "\n")
    rows = JsonlEventLog(p).read(type_="agent.job.completed")
    assert [r.data["task_id"] for r in rows] == ["t1", "t2"]


def test_collect_child_outcomes_basic(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [
        _completed("t1", "j1", "q1 answer is 7"),
        _completed("t2", "j2", "q2 answer is 3"),
        _failed("t3", "j3", "timed out"),
    ])
    out = collect_child_outcomes(JsonlEventLog(p), ["t1", "t2", "t3"])
    assert [o["task_id"] for o in out] == ["t1", "t2", "t3"]
    assert out[0] == {"task_id": "t1", "status": "completed", "summary": "q1 answer is 7", "job_id": "j1"}
    assert out[2]["status"] == "failed"
    assert out[2]["summary"] == "timed out"


def test_collect_preserves_requested_order_and_drops_unknown(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [
        _completed("t2", "j2", "second"),
        _completed("t1", "j1", "first"),
    ])
    # Requested order is t1, t2, t3; t3 never terminated -> omitted.
    out = collect_child_outcomes(JsonlEventLog(p), ["t1", "t2", "t3"])
    assert [o["task_id"] for o in out] == ["t1", "t2"]


def test_collect_latest_terminal_wins_by_file_order(tmp_path):
    p = tmp_path / "log.jsonl"
    # Same task with two terminal events; the later (by file order) wins.
    _write_log(p, [
        _failed("t1", "j1", "first attempt failed"),
        _completed("t1", "j1b", "retry succeeded"),
    ])
    out = collect_child_outcomes(JsonlEventLog(p), ["t1"])
    assert out == [{"task_id": "t1", "status": "completed", "summary": "retry succeeded", "job_id": "j1b"}]


def test_collect_empty_summary_falls_back(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [_completed("t1", "j1", "")])
    out = collect_child_outcomes(JsonlEventLog(p), ["t1"])
    assert out[0]["summary"] == "(no summary)"


def test_collect_ignores_unrelated_tasks(tmp_path):
    p = tmp_path / "log.jsonl"
    _write_log(p, [_completed("other", "jx", "nope"), _completed("t1", "j1", "yes")])
    out = collect_child_outcomes(JsonlEventLog(p), ["t1"])
    assert [o["task_id"] for o in out] == ["t1"]
