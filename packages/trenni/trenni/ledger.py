"""Budget ledger: double-entry accounts with lifecycle decoupled from scriptios.

Why this exists (2026-07-04): budget used to live as a static field on each job,
and every reentry RECOMPUTED the remaining pool from formulas over tracking dicts.
That shape produced three formula bugs in a row (full re-grant leak run-02; two
formula errors caught in the 9be643a review; the HARNESS_SHARE_REFUND inflight
leak, "instrument-lie #9"). The ledger kills the class: balances are never
computed, only MOVED. Conservation holds by construction:

    Σ balances + Σ spent + fees == Σ opened      (checked after every op)

Semantics:
  * One account per TASK lineage (a job and all its reentrant continuations
    share one task_id and therefore one account — "the parent scriptio ended"
    no longer means the remainder has nowhere to live).
  * spawn        -> transfer(parent_task, child_task, child_share)
                    + burn_fee(parent_task, spawn_cost * k)
  * LLM spend    -> charge(task, cost) when the job's completed event lands
                    (balance may go slightly negative: palimpsest enforcement
                    slack — last call is indivisible; recorded, not hidden).
  * settle       -> reclaim_subtree(child_task, parent_task): sweep the whole
                    quiescent subtree's remaining balances back to the parent.
                    Money in an INFLIGHT subtree sits in that subtree's
                    accounts — the parent structurally cannot spend it.
  * reentry      -> a snapshot READ of the account balance (not a ledger op);
                    the continuation's local max_total_cost gate is set from it
                    and is never raised mid-flight.

Persistence: every mutation is journaled and (optionally) emitted to the event
bus as an ``agent.job.ledger`` event; the JSONL event log is the durable journal.
``BudgetLedger.replay`` rebuilds the ledger from those events (recovery/audit).
"""

from __future__ import annotations

import logging
from typing import Callable, Iterable

logger = logging.getLogger(__name__)

# Event type under which journal entries are published on the lineage plane.
LEDGER_EVENT_TYPE = "agent.job.ledger"

# Conservation tolerance: pure float error only — every op is add/subtract of
# the same quantity on two sides, so drift beyond this means a coding bug.
_CONSERVATION_TOL = 1e-9


class BudgetLedger:
    """In-memory account table + append-only journal.

    ``emit``: optional callback receiving each journal entry dict (the
    orchestrator wires this to the event bus so the event log persists the
    journal). The ledger itself never depends on the bus.
    """

    def __init__(self, emit: Callable[[dict], None] | None = None) -> None:
        self._balance: dict[str, float] = {}
        self._spent: dict[str, float] = {}
        self._fees: float = 0.0
        self._opened: float = 0.0
        self._seq: int = 0
        self._emit = emit
        self.journal: list[dict] = []

    # --- queries ------------------------------------------------------------
    def has_account(self, task_id: str) -> bool:
        return task_id in self._balance

    def balance(self, task_id: str) -> float:
        return self._balance.get(task_id, 0.0)

    def spent(self, task_id: str) -> float:
        return self._spent.get(task_id, 0.0)

    def spent_total(self) -> float:
        return sum(self._spent.values())

    def conservation(self) -> dict:
        """Return the conservation snapshot; ``delta`` must stay ~0 always.

        ``overdraft`` is the sum of negative balances (palimpsest enforcement
        slack made visible, not corrected — tightening it is a separate debt).
        """
        balances = sum(self._balance.values())
        spent = self.spent_total()
        delta = balances + spent + self._fees - self._opened
        overdraft = sum(v for v in self._balance.values() if v < 0.0)
        return {
            "opened": self._opened,
            "balances": balances,
            "spent": spent,
            "fees": self._fees,
            "delta": delta,
            "overdraft": overdraft,
        }

    # --- operations ---------------------------------------------------------
    def open_root(self, task_id: str, amount: float) -> None:
        """Mint the root account. The only op that creates money."""
        self._balance[task_id] = self._balance.get(task_id, 0.0) + amount
        self._opened += amount
        self._record("open", src="", dst=task_id, amount=amount)

    def transfer(self, src: str, dst: str, amount: float) -> None:
        """Move a granted share from parent account to child account.

        Does not reject overdrawing src: affordability is the credit clamp's
        job (expand); the ledger records what actually happened.
        """
        self._balance[src] = self._balance.get(src, 0.0) - amount
        self._balance[dst] = self._balance.get(dst, 0.0) + amount
        if self._balance[src] < -_CONSERVATION_TOL:
            logger.warning(
                "ledger: transfer overdrew %s to %.9f (amount=%.9f)",
                src, self._balance[src], amount,
            )
        self._record("transfer", src=src, dst=dst, amount=amount)

    def burn_fee(self, src: str, amount: float) -> None:
        """Spawn fee: leaves the account system but stays in the conservation sum."""
        self._balance[src] = self._balance.get(src, 0.0) - amount
        self._fees += amount
        self._record("fee", src=src, dst="", amount=amount)

    def charge(self, task_id: str, cost: float) -> None:
        """Record actual LLM spend against the task's account (may overdraw)."""
        self._balance[task_id] = self._balance.get(task_id, 0.0) - cost
        self._spent[task_id] = self._spent.get(task_id, 0.0) + cost
        self._record("charge", src=task_id, dst="", amount=cost)

    def reclaim_subtree(self, subtree_task: str, dst: str) -> float:
        """Sweep remaining balances of ``subtree_task`` and all its descendants
        back to ``dst``. Caller must have established the subtree is quiescent.

        Negative balances (overdraft) are NOT swept — they stay on the account
        that overdrew, keeping the slack attributable.
        Returns the total amount reclaimed.
        """
        prefix = subtree_task + "/"
        total = 0.0
        for tid in list(self._balance.keys()):
            if tid == dst:
                continue
            if tid == subtree_task or tid.startswith(prefix):
                amt = self._balance[tid]
                if amt > 0.0:
                    self._balance[tid] = 0.0
                    self._balance[dst] = self._balance.get(dst, 0.0) + amt
                    total += amt
                    self._record("reclaim", src=tid, dst=dst, amount=amt)
        return total

    # --- journal ------------------------------------------------------------
    def _record(self, op: str, *, src: str, dst: str, amount: float) -> None:
        cons = self.conservation()
        if abs(cons["delta"]) > _CONSERVATION_TOL:
            # By construction this cannot happen; if it does, a future edit
            # broke double-entry. Scream, don't crash the round.
            logger.error(
                "ledger: CONSERVATION VIOLATED after %s: delta=%.12f (%r)",
                op, cons["delta"], cons,
            )
        self._seq += 1
        entry = {
            "seq": self._seq,
            "op": op,
            "src": src,
            "dst": dst,
            "amount": amount,
            "src_balance": self._balance.get(src, 0.0) if src else None,
            "dst_balance": self._balance.get(dst, 0.0) if dst else None,
            "conservation_delta": cons["delta"],
            "overdraft": cons["overdraft"],
        }
        self.journal.append(entry)
        if self._emit is not None:
            self._emit(entry)

    # --- recovery / audit -----------------------------------------------------
    @classmethod
    def replay(cls, journal_entries: Iterable[dict]) -> "BudgetLedger":
        """Rebuild a ledger from journal entries (dicts as recorded/emitted).

        Accepts either raw entry dicts or full bus events whose ``type`` is
        ``agent.job.ledger`` (entry under ``data``). Entries with unknown ops
        raise: a journal we cannot replay is a journal we cannot trust.
        """
        ledger = cls()
        for raw in journal_entries:
            entry = raw.get("data", raw) if raw.get("type") == LEDGER_EVENT_TYPE else raw
            op = entry.get("op", "")
            src, dst, amount = entry.get("src", ""), entry.get("dst", ""), float(entry.get("amount", 0.0))
            if op == "open":
                ledger.open_root(dst, amount)
            elif op == "transfer":
                ledger.transfer(src, dst, amount)
            elif op == "fee":
                ledger.burn_fee(src, amount)
            elif op == "charge":
                ledger.charge(src, amount)
            elif op == "reclaim":
                # Replay as a plain move (reclaim_subtree would re-sweep).
                ledger._balance[src] = ledger._balance.get(src, 0.0) - amount
                ledger._balance[dst] = ledger._balance.get(dst, 0.0) + amount
                ledger._record("reclaim", src=src, dst=dst, amount=amount)
            else:
                raise ValueError(f"unknown ledger op in journal: {op!r}")
        return ledger
