"""Tests for harness.gauge_audit — the fuel-gauge ground-truth auditor."""

from __future__ import annotations

import json
from pathlib import Path

from harness.gauge_audit import audit_events, render_report


def _ev(etype: str, **data) -> str:
    return json.dumps({"type": etype, "data": data})


def _write(tmp_path: Path, lines: list[str]) -> Path:
    p = tmp_path / "events.jsonl"
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return p


# deepseek-v4-flash: in $0.14/M, out $0.28/M
_COST_1M_IN = 0.14  # 1M input tokens
_COST_1M_OUT = 0.28


def test_gauge_exact_match_is_clean(tmp_path):
    # Request 1: gauge 0. Response 1: 1M in / 0 out => cost 0.14.
    # Request 2: gauge must read 0.14 exactly.
    log = _write(tmp_path, [
        _ev("agent.llm.request", job_id="j1", iteration=1,
            gauge_spent_cost=0.0, gauge_budget_cost=0.5),
        _ev("agent.llm.response", job_id="j1", model="deepseek-v4-flash",
            input_tokens=1_000_000, output_tokens=0),
        _ev("agent.llm.request", job_id="j1", iteration=2,
            gauge_spent_cost=(1_000_000 / 1_000_000.0) * 0.14, gauge_budget_cost=0.5),
    ])
    jobs = audit_events(log)
    report, clean = render_report(jobs)
    assert clean, report
    assert jobs["j1"].checks == 2
    assert not jobs["j1"].mismatches


def test_gauge_mismatch_detected(tmp_path):
    # Second request shows a stale (lower) gauge — must be flagged.
    log = _write(tmp_path, [
        _ev("agent.llm.request", job_id="j1", iteration=1,
            gauge_spent_cost=0.0, gauge_budget_cost=0.5),
        _ev("agent.llm.response", job_id="j1", model="deepseek-v4-flash",
            input_tokens=1_000_000, output_tokens=0),
        _ev("agent.llm.request", job_id="j1", iteration=2,
            gauge_spent_cost=0.07, gauge_budget_cost=0.5),  # truth is 0.14
    ])
    jobs = audit_events(log)
    report, clean = render_report(jobs)
    assert not clean
    assert len(jobs["j1"].mismatches) == 1
    m = jobs["j1"].mismatches[0]
    assert abs(m["delta"] - (0.07 - 0.14)) < 1e-12
    assert "GAUGE MISMATCH" in report


def test_jobs_accumulate_independently(tmp_path):
    # j2's spend must not leak into j1's expectation.
    log = _write(tmp_path, [
        _ev("agent.llm.request", job_id="j1", iteration=1,
            gauge_spent_cost=0.0, gauge_budget_cost=0.5),
        _ev("agent.llm.response", job_id="j2", model="deepseek-v4-flash",
            input_tokens=2_000_000, output_tokens=0),
        _ev("agent.llm.request", job_id="j1", iteration=2,
            gauge_spent_cost=0.0, gauge_budget_cost=0.5),
    ])
    jobs = audit_events(log)
    _, clean = render_report(jobs)
    assert clean
    assert jobs["j1"].checks == 2 and not jobs["j1"].mismatches


def test_pre_instrumentation_events_not_auditable(tmp_path):
    # Old events without gauge fields → zero checks, explicit not-auditable verdict.
    log = _write(tmp_path, [
        _ev("agent.llm.request", job_id="j1", iteration=1),
        _ev("agent.llm.response", job_id="j1", model="deepseek-v4-flash",
            input_tokens=100, output_tokens=10),
    ])
    jobs = audit_events(log)
    report, clean = render_report(jobs)
    assert not clean
    assert "nothing auditable" in report


def test_cost_tracking_inactive_flagged(tmp_path):
    log = _write(tmp_path, [
        _ev("agent.llm.request", job_id="j1", iteration=1,
            gauge_spent_cost=-1.0, gauge_budget_cost=-1.0),
    ])
    jobs = audit_events(log)
    assert not jobs["j1"].cost_tracking_active
    assert jobs["j1"].checks == 0
