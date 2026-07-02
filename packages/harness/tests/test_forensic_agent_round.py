"""Tests for the forensic agent-round core chain (§4.4 real-agent path).

Covers the deterministic pieces that do NOT require spawning real agents:
- balanced-brace deliverable recovery (nested JSON, key-coverage);
- recovery from an event-log completion summary (D8 channel);
- the mock guard (no forensic mock LLM wired yet).
"""
from __future__ import annotations

import json

import pytest

from harness.run_round import (
    _iter_balanced_json,
    _extract_deliverable,
    _recover_forensic_deliverable,
    run_forensic_agent_round,
)


_DELIVERABLE = {
    "q1": {"answer": "oslo", "chain": [{"fact": ["alice", "oslo"], "doc_id": "d001"}]},
    "q2": {"answer": "t03", "chain": []},
}


def test_iter_balanced_json_handles_nesting():
    text = 'noise {"a": {"b": 1}} more {"c": 2} tail'
    found = list(_iter_balanced_json(text))
    assert found == ['{"a": {"b": 1}}', '{"c": 2}']


def test_extract_deliverable_nested_and_key_coverage():
    summary = f"Final result: {json.dumps(_DELIVERABLE)} — done."
    assert _extract_deliverable(summary, ("q1", "q2")) == _DELIVERABLE
    # An object missing a required key is not accepted.
    assert _extract_deliverable('{"q1": {"answer": "x"}}', ("q1", "q2")) == {}
    # No JSON at all.
    assert _extract_deliverable("no json here", ("q1",)) == {}


def test_recover_forensic_deliverable_from_log(tmp_path):
    """The deliverable rides the root's completion summary; recover newest-first."""
    log_path = tmp_path / "events.jsonl"
    # Write the event log directly in the JsonlSink line format {source_id,type,data}.
    # A leaf completion (partial), then the root completion carrying the full object.
    lines = [
        {"source_id": "leaf", "type": "agent.job.completed",
         "data": {"job_id": "leaf", "summary": '{"q1": {"answer": "oslo"}}'}},
        {"source_id": "root", "type": "agent.job.completed",
         "data": {"job_id": "root", "summary": f"aggregated {json.dumps(_DELIVERABLE)}"}},
    ]
    log_path.write_text("\n".join(json.dumps(x) for x in lines) + "\n")

    recovered = _recover_forensic_deliverable(log_path, ("q1", "q2"))
    assert recovered == _DELIVERABLE


def test_forensic_agent_round_requires_llm():
    """Without an llm config the agent-round refuses (mock not wired); offline
    run_forensic_round is the no-agent path."""
    import asyncio
    with pytest.raises(NotImplementedError, match="forensic mock"):
        asyncio.run(run_forensic_agent_round(seed=0, n_questions=2, n_docs=8))
