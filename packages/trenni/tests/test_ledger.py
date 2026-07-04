"""Unit tests for BudgetLedger: ops, conservation, overdraft, journal replay."""
from __future__ import annotations

import pytest

from trenni.ledger import BudgetLedger, LEDGER_EVENT_TYPE


def test_basic_flow_conserves():
    led = BudgetLedger()
    led.open_root("root", 1.0)
    led.transfer("root", "root/a", 0.3)
    led.transfer("root", "root/b", 0.3)
    led.burn_fee("root", 0.002)
    led.charge("root", 0.05)
    led.charge("root/a", 0.1)

    assert abs(led.balance("root") - (1.0 - 0.6 - 0.002 - 0.05)) < 1e-12
    assert abs(led.balance("root/a") - 0.2) < 1e-12
    assert abs(led.spent_total() - 0.15) < 1e-12
    cons = led.conservation()
    assert abs(cons["delta"]) < 1e-12
    assert cons["overdraft"] == 0.0


def test_reclaim_sweeps_descendants_but_not_overdrafts():
    led = BudgetLedger()
    led.open_root("root", 1.0)
    led.transfer("root", "root/a", 0.4)
    led.transfer("root/a", "root/a/x", 0.2)
    led.transfer("root/a", "root/a/y", 0.1)
    led.charge("root/a/x", 0.05)      # x keeps 0.15 unspent
    led.charge("root/a/y", 0.12)      # y overdraws to −0.02 (enforcement slack)
    led.charge("root/a", 0.03)        # a keeps 0.07 unspent

    reclaimed = led.reclaim_subtree("root/a", "root")
    # Sweeps a (0.07) and x (0.15); y's negative balance stays put.
    assert abs(reclaimed - 0.22) < 1e-12
    assert led.balance("root/a") == 0.0
    assert led.balance("root/a/x") == 0.0
    assert abs(led.balance("root/a/y") - (-0.02)) < 1e-12
    cons = led.conservation()
    assert abs(cons["delta"]) < 1e-12
    assert abs(cons["overdraft"] - (-0.02)) < 1e-12


def test_reclaim_does_not_touch_sibling_prefix():
    """Prefix matching must be path-aware: root/a1 is NOT under root/a."""
    led = BudgetLedger()
    led.open_root("root", 1.0)
    led.transfer("root", "root/a", 0.2)
    led.transfer("root", "root/a1", 0.2)
    reclaimed = led.reclaim_subtree("root/a", "root")
    assert abs(reclaimed - 0.2) < 1e-12
    assert abs(led.balance("root/a1") - 0.2) < 1e-12


def test_journal_emit_and_replay_roundtrip():
    emitted: list[dict] = []
    led = BudgetLedger(emit=emitted.append)
    led.open_root("root", 0.5)
    led.transfer("root", "root/c", 0.2)
    led.burn_fee("root", 0.001)
    led.charge("root/c", 0.05)
    led.reclaim_subtree("root/c", "root")

    assert len(emitted) == len(led.journal) == 5

    # Replay from raw journal entries reproduces balances and conservation.
    replayed = BudgetLedger.replay(led.journal)
    assert abs(replayed.balance("root") - led.balance("root")) < 1e-12
    assert abs(replayed.balance("root/c") - led.balance("root/c")) < 1e-12
    assert abs(replayed.spent_total() - led.spent_total()) < 1e-12
    assert abs(replayed.conservation()["delta"]) < 1e-12

    # Replay also accepts full bus-event shape.
    as_events = [{"type": LEDGER_EVENT_TYPE, "data": dict(e)} for e in led.journal]
    replayed2 = BudgetLedger.replay(as_events)
    assert abs(replayed2.balance("root") - led.balance("root")) < 1e-12


def test_replay_rejects_unknown_op():
    with pytest.raises(ValueError):
        BudgetLedger.replay([{"op": "mint_extra", "src": "", "dst": "x", "amount": 1.0}])
