"""Tests for harness.failure_feedback (件一: M3 注入器).

Fixtures used:
  tests/fixtures/b_ladder_conserved_2026-07-04/run-07/
    events.jsonl.gz  + run_meta.json
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness.failure_feedback import (
    FORBIDDEN_WORDS,
    apply_injection,
    extract_facts,
    render_notice,
)

FIXTURE_RUN07 = (
    Path(__file__).parent
    / "fixtures"
    / "b_ladder_conserved_2026-07-04"
    / "run-07"
)


# ---------------------------------------------------------------------------
# extract_facts — key numeric assertions against run-07 fixture
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def facts_run07() -> dict:
    return extract_facts(FIXTURE_RUN07)


def test_extract_n_jobs(facts_run07):
    # 36 agent.job.completed events = 36 jobs
    assert facts_run07["n_jobs"] == 36


def test_extract_tree_depth(facts_run07):
    # analyze.py (canonical P1 instrument) gives tree_depth=5 for run-07
    # (root=0 convention: 36 jobs / 5 hops from root to deepest node).
    assert facts_run07["depth"] == 5


def test_extract_n_reentry(facts_run07):
    # root direct reentry chain: root -> -r1 -> -r1-r1 -> -r1-r1-r1 -> -r1-r1-r1-r1
    # 4 reentries of root job
    assert facts_run07["n_reentry"] == 4


def test_extract_spawn_rejected(facts_run07):
    # 7 agent.job.spawn_rejected events
    assert facts_run07["n_rejected"] == 7


def test_extract_shared_files(facts_run07):
    # 10 unique keys in write_manifest (batch_001_010.txt .. batch_091_100.txt)
    assert len(facts_run07["shared_files"]) == 10


def test_extract_shared_file_names(facts_run07):
    names = facts_run07["shared_files"]
    assert "batch_001_010.txt" in names
    assert "batch_091_100.txt" in names


def test_extract_answers_not_written(facts_run07):
    # run_meta.json has solved=false; no answers.json written
    assert facts_run07["answers_written"] is False


def test_extract_solved_false(facts_run07):
    assert facts_run07["solved"] is False


def test_extract_B(facts_run07):
    # run_meta.json root_budget = 0.4
    assert abs(facts_run07["B"] - 0.4) < 1e-9


def test_extract_n_docs(facts_run07):
    assert facts_run07["n_docs"] == 600


def test_extract_final_balance_is_positive(facts_run07):
    # Last budget_lineage for root chain should be ~0.003667
    assert facts_run07["final_balance"] > 0.0
    assert facts_run07["final_balance"] < 0.1  # sanity: much less than B


def test_extract_spent_mechanism_currency(facts_run07):
    # Mechanism-currency spent: cache-miss basis (no cache discount).
    # run-07 run_meta: total_input_tokens=2102662, total_output_tokens=110731
    # deepseek-v4-flash rates: $0.14/M input, $0.28/M output (palimpsest canonical)
    # 2102662*0.14/1e6 + 110731*0.28/1e6 = 0.29437268 + 0.03100468 = 0.32537736
    assert abs(facts_run07["spent"] - 0.3254) < 0.0001


# ---------------------------------------------------------------------------
# render_notice — forbidden-word check
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def notice_run07(facts_run07) -> str:
    return render_notice(facts_run07)


def test_render_no_forbidden_words(notice_run07):
    import re
    lower = notice_run07.lower()
    # Use word-boundary matching: "try" must not appear as a standalone word
    # (re-entry contains 'try' as a substring but is not the word 'try')
    violations = [
        w for w in FORBIDDEN_WORDS
        if re.search(r"\b" + re.escape(w) + r"\b", lower)
    ]
    assert violations == [], f"Forbidden words found in notice: {violations}"


def test_render_contains_factual_header(notice_run07):
    assert "Record of a previous attempt" in notice_run07
    assert "factual end-state" in notice_run07


def test_render_contains_n_docs(notice_run07):
    assert "600" in notice_run07


def test_render_contains_n_jobs(notice_run07):
    assert "36" in notice_run07


def test_render_contains_rejected(notice_run07):
    assert "7" in notice_run07


def test_render_answers_not_written_phrase(notice_run07):
    assert "not written" in notice_run07


def test_render_shared_files_listed(notice_run07):
    # Either full list or truncated form with file count
    assert "batch_" in notice_run07


# ---------------------------------------------------------------------------
# apply_injection — control arm: goal unchanged when env var not set
# ---------------------------------------------------------------------------

def test_no_injection_when_env_unset():
    """Control arm must be zero-perturbation: goal unchanged without env var."""
    # Ensure the env var is not set
    os.environ.pop("HARNESS_INJECT_FROM", None)
    original_goal = "You are a forensic investigator. Do the thing."
    result = apply_injection(original_goal)
    assert result == original_goal


def test_injection_appends_notice():
    """When HARNESS_INJECT_FROM is set, notice is appended to goal."""
    original_goal = "You are a forensic investigator."
    result = apply_injection(original_goal, inject_from=FIXTURE_RUN07)
    assert result.startswith(original_goal)
    assert "Record of a previous attempt" in result
    # The injection is after a blank separator
    assert "\n\n" in result


def test_injection_via_env_var():
    """apply_injection reads HARNESS_INJECT_FROM from env when inject_from=None."""
    os.environ["HARNESS_INJECT_FROM"] = str(FIXTURE_RUN07)
    try:
        original_goal = "forensic goal text"
        result = apply_injection(original_goal)
        assert result != original_goal
        assert "Record of a previous attempt" in result
    finally:
        os.environ.pop("HARNESS_INJECT_FROM", None)


def test_injection_env_empty_string_no_change():
    """Empty HARNESS_INJECT_FROM behaves as unset."""
    os.environ["HARNESS_INJECT_FROM"] = ""
    try:
        original_goal = "some goal"
        result = apply_injection(original_goal)
        assert result == original_goal
    finally:
        os.environ.pop("HARNESS_INJECT_FROM", None)


# ---------------------------------------------------------------------------
# Truncation helper
# ---------------------------------------------------------------------------

def test_file_list_truncation():
    from harness.failure_feedback import _truncate_file_list
    many = [f"batch_{i:03d}.txt" for i in range(20)]
    result = _truncate_file_list(many)
    assert "files" in result
    assert "…" in result or "..." in result or len(result) < sum(len(f) for f in many)


def test_file_list_small_no_truncation():
    from harness.failure_feedback import _truncate_file_list
    few = ["a.txt", "b.txt"]
    assert _truncate_file_list(few) == "a.txt, b.txt"


def test_file_list_empty():
    from harness.failure_feedback import _truncate_file_list
    assert _truncate_file_list([]) == "(none)"


# ---------------------------------------------------------------------------
# Cross-consistency: extract_facts vs analyze.py canonical instrument
# ---------------------------------------------------------------------------

def test_cross_consistency_n_jobs_and_depth_vs_analyze(facts_run07):
    """extract_facts (n_jobs, depth) must match analyze.py classify_run output.

    Guards against the two instruments drifting apart — analyze.py is the
    canonical P1 tool; failure_feedback.py must speak the same numbers.
    run-07 analyze.txt: 'jobs / tree_depth  : 36 / 5'
    """
    import gzip
    import json as _json
    from harness.analyze import classify_run as _classify_run

    gz_path = FIXTURE_RUN07 / "events.jsonl.gz"
    events = []
    with gzip.open(str(gz_path), "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(_json.loads(line))
            except (ValueError, _json.JSONDecodeError):
                continue
    run_meta = _json.loads((FIXTURE_RUN07 / "run_meta.json").read_text())
    diag = _classify_run(events, run_meta=run_meta)

    # n_jobs must agree
    assert facts_run07["n_jobs"] == diag.n_jobs, (
        f"n_jobs mismatch: failure_feedback={facts_run07['n_jobs']} vs analyze={diag.n_jobs}"
    )
    # depth must agree (analyze.py uses 0-based, root=0)
    assert facts_run07["depth"] == diag.tree_depth, (
        f"depth mismatch: failure_feedback={facts_run07['depth']} vs analyze={diag.tree_depth}"
    )


# ---------------------------------------------------------------------------
# Pathology end-state facts (2026-07-05 extension): the injection channel must
# CARRY the facts it is claimed to move (construct validity) — board coverage,
# blind spawns, re-reads of covered docs, goal/share pairs.
# ---------------------------------------------------------------------------

def test_pathology_facts_present_and_cross_consistent(facts_run07):
    """Cross-instrument consistency: injector pathology facts == reentry_forensics."""
    from harness.reentry_forensics import analyze as forensics_analyze

    result = forensics_analyze(FIXTURE_RUN07)
    pathogen = result["pathogen"]

    assert facts_run07["board_docs_covered"] == len(result["board_docs"]) == 100
    assert facts_run07["reentry_spawn_segments_no_shared_read"] == len(pathogen.p_blind)
    assert facts_run07["docs_read_already_on_board"] == sum(
        len(d) for _j, d in pathogen.p_redig_covered
    )
    # run-07 had blind spawning segments — the fact must be non-trivial here.
    assert facts_run07["reentry_spawn_segments_no_shared_read"] >= 2


def test_pathology_lines_rendered_and_clean(notice_run07):
    """The new factual lines appear, and the forbidden-word discipline holds
    (already checked globally, but assert the pathology lines specifically)."""
    import re

    assert "covered by shared/ files at end: 100 of 600" in notice_run07
    assert "read zero shared/ files before spawning" in notice_run07
    lower = notice_run07.lower()
    violations = [
        w for w in FORBIDDEN_WORDS if re.search(r"\b" + re.escape(w) + r"\b", lower)
    ]
    assert violations == []


def test_pathology_facts_degrade_gracefully(tmp_path):
    """A run dir the analyzer cannot process yields None/empty keys and a
    notice without the pathology lines — no crash."""
    import json as _json

    (tmp_path / "run_meta.json").write_text(_json.dumps({
        "n_docs": 10, "root_budget": 0.1, "solved": False,
    }))
    (tmp_path / "events.jsonl").write_text("")
    facts = extract_facts(tmp_path)
    assert facts["board_docs_covered"] in (None, 0)
    notice = render_notice(facts)
    assert "Record of a previous attempt" in notice


# ---------------------------------------------------------------------------
# Cumulative chain injection (multi-source, pathsep-joined)
# ---------------------------------------------------------------------------

def test_injection_multi_source_numbered():
    """Two pathsep-joined sources render two numbered notices, oldest first."""
    goal = "You are a forensic investigator."
    joined = os.pathsep.join([str(FIXTURE_RUN07), str(FIXTURE_RUN07)])
    result = apply_injection(goal, inject_from=joined)
    assert result.startswith(goal)
    assert "previous attempt 1 of 2" in result
    assert "previous attempt 2 of 2" in result
    assert "attempt 1 is the oldest" in result
    assert result.index("attempt 1 of 2") < result.index("attempt 2 of 2")


def test_multi_source_notice_no_forbidden_words():
    import re
    from harness.failure_feedback import extract_facts as _ef, render_notice as _rn
    notice = _rn(_ef(FIXTURE_RUN07), attempt_index=3, attempt_total=4)
    lower = notice.lower()
    violations = [
        w for w in FORBIDDEN_WORDS if re.search(r"\b" + re.escape(w) + r"\b", lower)
    ]
    assert violations == []


def test_chain_sources_order():
    """Round k injects [round1, round2, ..., round_{k-1}] in that order."""
    from pathlib import Path as _P
    from harness.chain_m3 import chain_sources
    r1 = _P("/fix/p4/seed13_cf2")
    sd = _P("/out/seed13")
    assert chain_sources(r1, sd, 2) == [r1]
    assert chain_sources(r1, sd, 5) == [
        r1, sd / "round2", sd / "round3", sd / "round4"]


# ---------------------------------------------------------------------------
# v2 structural notice — content-blind guarantee
# ---------------------------------------------------------------------------

def test_v2_notice_content_blind():
    """v2 must carry NO task content: no file names, no doc ids, no coverage."""
    import re
    from harness.failure_feedback import extract_structural_facts, render_notice_v2
    notice = render_notice_v2(extract_structural_facts(FIXTURE_RUN07))
    assert "batch" not in notice.lower()          # no shared/ file names
    assert not re.search(r"\bd\d{3}\b", notice)   # no doc ids
    assert "covered" not in notice.lower()        # no board coverage
    assert "goal" not in notice.lower()           # no goal text
    # structural facts present
    assert "Sub-tasks launched" in notice
    assert "share $" in notice
    assert "completed:" in notice


def test_v2_notice_no_forbidden_words():
    import re
    from harness.failure_feedback import extract_structural_facts, render_notice_v2
    notice = render_notice_v2(extract_structural_facts(FIXTURE_RUN07),
                              attempt_index=2, attempt_total=3).lower()
    violations = [
        w for w in FORBIDDEN_WORDS if re.search(r"\b" + re.escape(w) + r"\b", notice)
    ]
    assert violations == []


def test_inject_level_2_env_switch(monkeypatch):
    """HARNESS_INJECT_LEVEL=2 renders structural notices via apply_injection."""
    monkeypatch.setenv("HARNESS_INJECT_LEVEL", "2")
    result = apply_injection("GOAL.", inject_from=FIXTURE_RUN07)
    assert "Sub-tasks launched" in result
    assert "batch" not in result.lower()
    monkeypatch.setenv("HARNESS_INJECT_LEVEL", "1")
    result1 = apply_injection("GOAL.", inject_from=FIXTURE_RUN07)
    assert "shared/ files at end" in result1


# ---------------------------------------------------------------------------
# Failed-job facts (silent-death watchdog counts)
# ---------------------------------------------------------------------------

def _write_min_run(tmp_path, extra_events):
    """Minimal run dir: root launch + completed, plus extra events."""
    import json as _json
    events = [
        {"type": "supervisor.job.launched",
         "data": {"job_id": "t-root", "parent_job_id": "", "task_id": "t"}},
        *extra_events,
        {"type": "agent.job.completed", "data": {"job_id": "t-root", "task_id": "t"}},
    ]
    (tmp_path / "events.jsonl").write_text(
        "\n".join(_json.dumps(e) for e in events) + "\n", encoding="utf-8")
    (tmp_path / "run_meta.json").write_text(
        '{"n_docs": 10, "root_budget": 1.0, "solved": false}', encoding="utf-8")
    return tmp_path


def test_extract_failed_and_silent_counts(tmp_path):
    run = _write_min_run(tmp_path, [
        {"type": "supervisor.job.launched",
         "data": {"job_id": "t-c1", "parent_job_id": "t-root", "task_id": "t/c1"}},
        {"type": "agent.job.failed",
         "data": {"job_id": "t-c1", "task_id": "t/c1", "error": "boom"}},
        {"type": "supervisor.job.launched",
         "data": {"job_id": "t-c2", "parent_job_id": "t-root", "task_id": "t/c2"}},
        {"type": "agent.job.failed",
         "data": {"job_id": "t-c2", "task_id": "t/c2",
                  "exit_code": 1, "synthetic": True}},
    ])
    facts = extract_facts(run)
    assert facts["n_jobs_failed"] == 2
    assert facts["n_jobs_failed_silent"] == 1
    notice = render_notice(facts)
    assert "Jobs that ended in state failed: 2" in notice
    assert "1 exited without reporting a result" in notice


def test_failed_line_absent_when_no_failures(tmp_path):
    run = _write_min_run(tmp_path, [])
    facts = extract_facts(run)
    assert facts["n_jobs_failed"] == 0
    assert "state failed" not in render_notice(facts)


def test_failed_line_no_forbidden_words(tmp_path):
    import re
    run = _write_min_run(tmp_path, [
        {"type": "agent.job.failed",
         "data": {"job_id": "t-c1", "task_id": "t/c1", "synthetic": True}},
    ])
    notice = render_notice(extract_facts(run)).lower()
    violations = [
        w for w in FORBIDDEN_WORDS if re.search(r"\b" + re.escape(w) + r"\b", notice)
    ]
    assert violations == []
