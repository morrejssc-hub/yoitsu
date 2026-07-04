"""ledger_audit: replay-based conservation check over a real orchestrator log."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.ledger_audit import audit_ledger


def test_audit_on_synthetic_journal(tmp_path):
    from trenni.ledger import BudgetLedger, LEDGER_EVENT_TYPE

    entries = []
    led = BudgetLedger(emit=entries.append)
    led.open_root("t", 0.4)
    led.transfer("t", "t/a", 0.1)
    led.burn_fee("t", 0.001)
    led.charge("t/a", 0.04)
    led.reclaim_subtree("t/a", "t")

    log = tmp_path / "events.jsonl"
    log.write_text("\n".join(
        json.dumps({"type": LEDGER_EVENT_TYPE, "data": e}) for e in entries
    ))
    a = audit_ledger(tmp_path)
    assert a["conserved"]
    assert abs(a["spent"] - 0.04) < 1e-12
    assert abs(a["reclaim_total"] - 0.06) < 1e-12


def test_audit_rejects_pre_ledger_run(tmp_path):
    (tmp_path / "events.jsonl").write_text(
        json.dumps({"type": "agent.job.completed", "data": {}}) + "\n"
    )
    with pytest.raises(ValueError):
        audit_ledger(tmp_path)
