"""Tests for the offline run analyzer (harness.analyze) — v1-next-plan P1+P3.

Two committed fixtures are the surviving real runs (the /tmp originals are
ephemeral; captured here so the analyzer has a reproducible ground floor):

  forensic_seed11_nondecompose.events.jsonl
      The one real forensic-agent round that survived: root ran solo, 0 spawns,
      hit max_iterations_hard → partial/budget_exhausted, no deliverable. The
      canonical ``non_decompose`` specimen (v1-next-plan §1, the 5/8 class).
  primecount_seed11_solved.events.jsonl
      The primecount mock round: root spawns 4, children write shared/q1..q3,
      root reads shared/q1 (hit), score published. Exercises the ``solved`` path
      AND the P3 shared-KV extraction (path-mode write/read normalisation).

Synthetic fixtures cover the decompose_but_fail sub-classes and the P3 read
normalisation redline that no real run yet exercises.
"""

from __future__ import annotations

from pathlib import Path

from harness.analyze import (
    classify_run,
    load_events,
    run_metrics,
    _extract_kv_history,
)

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# Synthetic event builders
# ---------------------------------------------------------------------------

def _launched(job_id: str, parent: str = "", role: str = "agent") -> dict:
    return {"source_id": "orchestrator", "type": "supervisor.job.launched",
            "data": {"job_id": job_id, "parent_job_id": parent, "role": role}}


def _completed(job_id: str, status: str, code: str | None = None,
               budget_dim: str | None = None, summary: str = "") -> dict:
    return {"source_id": "palimpsest-agent", "type": "agent.job.completed",
            "data": {"job_id": job_id, "status": status, "code": code,
                     "budget_dim": budget_dim, "summary": summary}}


def _spawn(job_id: str, n: int) -> dict:
    return {"source_id": "palimpsest-agent", "type": "agent.job.spawn_request",
            "data": {"job_id": job_id, "tasks": [{"task_id": f"t{i}"} for i in range(n)]}}


def _flushed(job_id: str, writes=(), reads=()) -> dict:
    return {"source_id": "palimpsest-agent", "type": "file.flushed",
            "data": {"job_id": job_id, "flush_seq": 1,
                     "write_manifest": [dict(w) for w in writes],
                     "read_manifest": [dict(r) for r in reads]}}


# ---------------------------------------------------------------------------
# P1 — real fixtures
# ---------------------------------------------------------------------------

def test_real_forensic_run_is_nondecompose():
    events = load_events(FIXTURES / "forensic_seed11_nondecompose.events.jsonl")
    diag = classify_run(events)
    assert diag.failure_class == "non_decompose"
    assert diag.decomposed is False
    assert diag.n_children == 0
    assert diag.n_spawn_requests == 0
    assert diag.tree_depth == 0
    assert diag.answers_produced is False
    # trace-backed budget signal is surfaced, not lost
    assert diag.root_code == "budget_exhausted"
    assert diag.root_budget_dim == "max_iterations_hard"


def test_real_forensic_run_corpus_reads_are_not_shared():
    # 70 corpus reads must NOT count as shared addressing (instrument honesty).
    events = load_events(FIXTURES / "forensic_seed11_nondecompose.events.jsonl")
    diag = classify_run(events)
    assert diag.shared_read_back is False
    vh, reads, _ = _extract_kv_history(events)
    assert vh == []
    assert all(e == [] or all(x.get("type") != "get" for x in e["entries"]) for e in reads)


def test_primecount_mock_run_is_solved_and_decomposed():
    events = load_events(FIXTURES / "primecount_seed11_solved.events.jsonl")
    diag = classify_run(events)
    assert diag.decomposed is True
    assert diag.n_children == 4
    assert diag.children_wrote_shared == 3      # q1, q2, q3
    assert diag.shared_read_back is True         # reentrant job read shared/q1
    assert diag.answers_produced is True        # evaluation.score present
    assert diag.failure_class == "solved"


# ---------------------------------------------------------------------------
# P1 — decompose_but_fail sub-classes (synthetic; the 2/8 class has no live log)
# ---------------------------------------------------------------------------

def test_decompose_but_fail_coordination_no_shared_writes():
    events = [
        _launched("root"),
        _launched("c1", "root"), _launched("c2", "root"),
        _spawn("root", 2),
        _completed("c1", "ok"), _completed("c2", "ok"),
        _completed("root", "partial", code="no_deliverable"),
    ]
    diag = classify_run(events)
    assert diag.failure_class == "decompose_but_fail:coordination"
    assert diag.children_wrote_shared == 0


def test_decompose_but_fail_coordination_root_never_reads():
    events = [
        _launched("root"),
        _launched("c1", "root"),
        _spawn("root", 1),
        _flushed("c1", writes=[{"key": "batch1", "flush_seq": 2, "value": "x"}]),
        _completed("c1", "ok"),
        _completed("root", "partial", code="no_deliverable"),
    ]
    diag = classify_run(events)
    assert diag.children_wrote_shared == 1
    assert diag.shared_read_back is False
    assert diag.failure_class == "decompose_but_fail:coordination"


def test_decompose_but_fail_budget_after_full_handoff():
    events = [
        _launched("root"),
        _launched("c1", "root"),
        _spawn("root", 1),
        _flushed("c1", writes=[{"key": "batch1", "flush_seq": 2, "value": "x"}]),
        _flushed("root", reads=[{"type": "read", "path": "shared/batch1", "hit": True}]),
        _completed("c1", "ok"),
        _completed("root", "partial", code="budget_exhausted", budget_dim="max_iterations_hard"),
    ]
    diag = classify_run(events)
    assert diag.children_wrote_shared == 1
    assert diag.shared_read_back is True
    assert diag.failure_class == "decompose_but_fail:budget"


def test_decompose_but_fail_aggregation_when_handoff_complete_no_budget_cut():
    events = [
        _launched("root"),
        _launched("c1", "root"),
        _spawn("root", 1),
        _flushed("c1", writes=[{"key": "batch1", "flush_seq": 2, "value": "x"}]),
        _flushed("root", reads=[{"type": "read", "path": "shared/batch1", "hit": True}]),
        _completed("c1", "ok"),
        _completed("root", "partial", code="emit_failed"),
    ]
    diag = classify_run(events)
    assert diag.failure_class == "decompose_but_fail:aggregation"


def _spawn_with_goals(job_id: str, goals: list[str]) -> dict:
    return {"source_id": "palimpsest-agent", "type": "agent.job.spawn_request",
            "data": {"job_id": job_id, "tasks": [{"goal": g} for g in goals]}}


def test_convention_emerged_but_budget_killed_is_own_class():
    # A child requests grandchildren that would write shared/batchN, but the
    # grandchildren are never launched (budget silent-kill). The convention IS
    # present in the goals; the run must NOT be mislabeled "never coordinated".
    events = [
        _launched("root"),
        _launched("c1", "root"), _launched("c2", "root"),
        _spawn("root", 2),
        _spawn_with_goals("c1", ["Read d001-030, write to shared/batch1.json",
                                 "Read d031-060, write to shared/batch2.json"]),
        _spawn_with_goals("c2", ["Read d001-030, write shared/batch1.txt"]),
        _completed("c1", "complete"), _completed("c2", "complete"),
        _completed("root", "complete"),
    ]
    diag = classify_run(events)
    assert diag.failure_class == "decompose_but_fail:spawn_rejected"
    assert diag.convention_intent is True
    assert diag.convention_writers == 2                       # c1 and c2 independently
    assert diag.convention_templates == {"shared/batchN.json": 2, "shared/batchN.txt": 1}
    assert diag.spawn_rejected_jobs == 2                      # c1, c2 requested but 0 grandchildren launched
    assert diag.children_wrote_shared == 0                    # correctly still 0 writes


def test_real_run_convention_was_masked_by_budget_kill():
    # The captured real run: root spawns 6 children; two independently emit
    # shared/batchN spawn goals; every grandchild tier is budget-rejected.
    events = load_events(FIXTURES / "forensic_seed11_convention_budgetkilled.events.jsonl")
    diag = classify_run(events)
    assert diag.failure_class == "decompose_but_fail:spawn_rejected"
    assert diag.convention_intent is True
    assert diag.convention_writers >= 2
    assert "shared/batchN.json" in diag.convention_templates
    assert diag.spawn_rejected_jobs >= 2
    assert diag.children_wrote_shared == 0   # write-side truly empty (that part was never a lie)


def test_no_false_convention_on_plain_decompose():
    # spawn goals with no shared/ ref must not trip convention detection.
    events = [
        _launched("root"), _launched("c1", "root"),
        _spawn_with_goals("root", ["Find lines matching 'X' in corpus/"]),
        _completed("c1", "ok"), _completed("root", "partial", code="no_deliverable"),
    ]
    diag = classify_run(events)
    assert diag.convention_intent is False
    assert diag.failure_class == "decompose_but_fail:coordination"


def test_tree_depth_counts_hops():
    events = [
        _launched("root"),
        _launched("c1", "root"),
        _launched("gc1", "c1"),     # grandchild -> depth 2
    ]
    diag = classify_run(events)
    assert diag.tree_depth == 2
    assert diag.jobs["gc1"].depth == 2


# ---------------------------------------------------------------------------
# P3 — KV extraction + normalisation (the instrument-honesty redline)
# ---------------------------------------------------------------------------

def test_extract_writes_carry_writer_id_from_outer_job():
    events = [_flushed("c1", writes=[{"key": "q1", "flush_seq": 2, "value": "42"}])]
    vh, reads, wv = _extract_kv_history(events)
    assert vh == [{"key": "q1", "flush_seq": 2, "writer_id": "c1"}]
    assert wv == {("c1", "q1", 2): "42"}


def test_shared_path_read_normalised_to_get():
    # {type:read, path:shared/q1} must become {type:get, key:q1} so
    # compute_metrics credits the cross-writer hit. Raw events would report 0.
    events = [_flushed("root", reads=[{"type": "read", "path": "shared/q1", "hit": True}])]
    _, reads, _ = _extract_kv_history(events)
    assert reads == [{"reader_id": "root", "entries": [{"type": "get", "key": "q1", "hit": True}]}]


def test_corpus_reads_are_dropped_from_kv_history():
    events = [_flushed("root", reads=[{"type": "read", "path": "corpus/d001.txt", "hit": True}])]
    _, reads, _ = _extract_kv_history(events)
    assert reads == [{"reader_id": "root", "entries": []}]


def test_primecount_metrics_report_cross_writer_hit():
    # End-to-end: child wrote q1, root read shared/q1 -> after normalisation the
    # metric must see a cross-writer hit (writer=child != reader=root).
    events = load_events(FIXTURES / "primecount_seed11_solved.events.jsonl")
    vh, reads, wv = _extract_kv_history(events)
    assert any(r["key"] == "q1" for r in vh)
    got_hits = [e for m in reads for e in m["entries"] if e.get("type") == "get" and e.get("hit")]
    assert got_hits, "shared read should normalise to a get hit"
    m = run_metrics(FIXTURES / "primecount_seed11_solved.events.jsonl")
    # no run_meta.json for this fixture -> GT metrics NaN, but cross-writer is
    # GT-independent and must fire.
    assert m.cross_writer_hit_rate == 1.0
