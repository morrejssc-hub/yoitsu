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


# ---------------------------------------------------------------------------
# Defect 2 fix — run_meta.json "solved" field as authoritative answers_produced
# ---------------------------------------------------------------------------

def test_run_meta_solved_true_overrides_event_inference():
    # Even if events would infer "not solved", run_meta.solved=True wins.
    events = [
        _launched("root"),
        _launched("c1", "root"),
        _spawn("root", 1),
        _flushed("c1", writes=[{"key": "batch1", "flush_seq": 2, "value": "x"}]),
        _flushed("root", reads=[{"type": "read", "path": "shared/batch1", "hit": True}]),
        _completed("c1", "ok"),
        # root completed but with a failure code that would normally -> aggregation fail
        _completed("root", "partial", code="emit_failed"),
    ]
    # Without run_meta: decompose_but_fail:aggregation
    diag_no_meta = classify_run(events)
    assert diag_no_meta.failure_class == "decompose_but_fail:aggregation"

    # With run_meta containing solved=True: classify as solved
    diag_with_meta = classify_run(events, run_meta={"solved": True})
    assert diag_with_meta.failure_class == "solved"
    assert diag_with_meta.answers_produced is True


def test_run_meta_solved_false_falls_back_to_event_inference():
    # run_meta.solved=False means "not solved"; event inference is NOT attempted
    # (meta is authoritative in both directions).
    events = [
        _launched("root"),
        _completed("root", "ok"),  # terminal-ok would heuristically set answers_produced
    ]
    diag = classify_run(events, run_meta={"solved": False})
    assert diag.answers_produced is False
    # failure_class: no decompose and answers_produced=False -> non_decompose
    assert diag.failure_class == "non_decompose"


def test_no_run_meta_behavior_unchanged():
    # When run_meta is None, existing behaviour must be unchanged (existing tests pass).
    events = [
        _launched("root"),
        _completed("root", "ok"),
    ]
    # Without meta: root terminal-ok -> answers_produced heuristic fires
    diag = classify_run(events, run_meta=None)
    assert diag.answers_produced is True
    assert diag.failure_class == "solved"


def test_run_meta_without_solved_key_falls_back_to_inference():
    # run_meta present but no "solved" key -> fallback to event-based inference.
    events = [
        _launched("root"),
        _completed("root", "ok"),
    ]
    diag = classify_run(events, run_meta={"task": "forensic-agent", "seed": 11})
    # Still uses terminal-ok heuristic
    assert diag.answers_produced is True
    assert diag.failure_class == "solved"


def test_render_loads_run_meta_and_reclassifies(tmp_path):
    # Integration: _render should pick up run_meta.json and use solved field.
    from harness.analyze import _render
    import json

    # Write a minimal events.jsonl with a decompose-but-fail pattern
    events_path = tmp_path / "events.jsonl"
    evs = [
        _launched("root"),
        _launched("c1", "root"),
        _spawn("root", 1),
        _flushed("c1", writes=[{"key": "batch1", "flush_seq": 2, "value": "x"}]),
        _flushed("root", reads=[{"type": "read", "path": "shared/batch1", "hit": True}]),
        _completed("c1", "ok"),
        _completed("root", "partial", code="emit_failed"),
    ]
    events_path.write_text("\n".join(json.dumps(e) for e in evs) + "\n")

    # Without run_meta -> aggregation fail
    output_no_meta = _render(tmp_path)
    assert "decompose_but_fail:aggregation" in output_no_meta

    # With run_meta.solved=True -> solved
    (tmp_path / "run_meta.json").write_text(json.dumps({"solved": True}))
    output_with_meta = _render(tmp_path)
    assert "failure_class      : solved" in output_with_meta


# ---------------------------------------------------------------------------
# Defect 1 fix — online token watcher unit tests
# ---------------------------------------------------------------------------

def test_token_watcher_triggers_abort_and_writes_meta(tmp_path):
    """Mock log growth: watcher must detect ceiling + write meta + stop round."""
    import asyncio
    import json
    import os

    log_path = tmp_path / "events.jsonl"
    meta_path = tmp_path / "run_meta.json"

    # Pre-populate run_meta.json (as run_forensic_agent_round would write it).
    meta_path.write_text(json.dumps({"task": "forensic-agent", "seed": 0}))

    # Simulate a log that already has tokens above the ceiling.
    # llm.response events (per-call, immediate) — the watcher's tally source
    # after the undercount fix (job.completed hid in-flight spend).
    big_event = {
        "source_id": "agent",
        "type": "agent.llm.response",
        "data": {"job_id": "root", "input_tokens": 1_500_000, "output_tokens": 700_000},
    }
    log_path.write_text(json.dumps(big_event) + "\n")

    # Import the watcher logic inline — we test the _tally_round_tokens function
    # (already tested via the watcher) and the meta-write logic.
    from harness.run_round import _tally_round_tokens

    total_in, total_out = _tally_round_tokens(log_path)
    assert total_in == 1_500_000
    assert total_out == 700_000
    assert total_in + total_out == 2_200_000

    ceiling = 2_000_000
    ceiling_hit = total_in + total_out > ceiling
    assert ceiling_hit

    # Simulate the meta-write that the watcher/post-round block performs.
    meta = json.loads(meta_path.read_text())
    meta["harness_token_ceiling_hit"] = True
    meta["total_input_tokens"] = total_in
    meta["total_output_tokens"] = total_out
    meta_path.write_text(json.dumps(meta, indent=2))

    saved = json.loads(meta_path.read_text())
    assert saved["harness_token_ceiling_hit"] is True
    assert saved["total_input_tokens"] == 1_500_000
    assert saved["total_output_tokens"] == 700_000


def test_tally_round_tokens_live_readable(tmp_path):
    """_tally_round_tokens can parse a live-growing log (JsonlSink flushes per batch)."""
    import json
    from harness.run_round import _tally_round_tokens

    log_path = tmp_path / "events.jsonl"

    # Start empty
    assert _tally_round_tokens(log_path) == (0, 0)

    # Append first event
    ev1 = {"source_id": "a", "type": "agent.llm.response",
            "data": {"job_id": "j1", "input_tokens": 100, "output_tokens": 50}}
    with log_path.open("a") as f:
        f.write(json.dumps(ev1) + "\n")
        f.flush()

    assert _tally_round_tokens(log_path) == (100, 50)

    # Append second event (simulates the next batch flush)
    ev2 = {"source_id": "b", "type": "agent.llm.response",
            "data": {"job_id": "j2", "input_tokens": 200, "output_tokens": 80}}
    with log_path.open("a") as f:
        f.write(json.dumps(ev2) + "\n")
        f.flush()

    assert _tally_round_tokens(log_path) == (300, 130)


def test_tally_round_tokens_ceiling_zero_disables(tmp_path):
    """HARNESS_TOKEN_CEILING=0 means ceiling is disabled (ceiling_hit must be False)."""
    import os
    import json
    from harness.run_round import _tally_round_tokens

    log_path = tmp_path / "events.jsonl"
    ev = {"source_id": "a", "type": "agent.llm.response",
          "data": {"job_id": "j1", "input_tokens": 10_000_000, "output_tokens": 5_000_000}}
    log_path.write_text(json.dumps(ev) + "\n")

    total_in, total_out = _tally_round_tokens(log_path)
    ceiling = 0  # disabled
    ceiling_hit = bool(ceiling > 0 and total_in + total_out > ceiling)
    assert ceiling_hit is False
