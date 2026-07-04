"""Offline ledger-journal audit: replay agent.job.ledger events, verify conservation.

Companion instrument to gauge_audit (which cross-checks token→cost math per LLM
call). This one checks the ORCHESTRATOR's money movements: the event log carries
the full BudgetLedger journal, so we can rebuild the ledger offline and assert

    Σ balances + Σ spent + fees == opened (root B)        [conservation]

plus report the run's economic shape: total actual spend, fees, overdraft
(enforcement slack made visible), reclaim volume, and per-account remainders.

Usage:
    python -m harness.ledger_audit <run_dir | events.jsonl[.gz]>
"""

from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

from trenni.ledger import BudgetLedger, LEDGER_EVENT_TYPE

# Pure float-error tolerance: journal ops are symmetric add/subtract pairs.
_TOL = 1e-9


def _resolve_log(path: Path) -> Path:
    if path.is_dir():
        for name in ("events.jsonl", "events.jsonl.gz"):
            cand = path / name
            if cand.exists():
                return cand
        raise FileNotFoundError(f"no events.jsonl[.gz] under {path}")
    return path


def _iter_events(log_path: Path):
    opener = gzip.open if log_path.suffix == ".gz" else open
    with opener(log_path, "rt") as f:
        for line in f:
            line = line.strip()
            if line:
                yield json.loads(line)


def audit_ledger(run_or_log: Path) -> dict:
    """Replay the journal from a run's event log; return the audit summary.

    Raises ValueError when the log contains no ledger events (pre-ledger run —
    the audit does not apply) or an unknown op (untrustworthy journal).
    """
    log_path = _resolve_log(Path(run_or_log))
    entries = [e for e in _iter_events(log_path) if e.get("type") == LEDGER_EVENT_TYPE]
    if not entries:
        raise ValueError(f"no {LEDGER_EVENT_TYPE} events in {log_path} (pre-ledger run?)")

    ledger = BudgetLedger.replay(entries)
    cons = ledger.conservation()

    reclaim_total = sum(
        float(e["data"].get("amount", 0.0))
        for e in entries
        if e["data"].get("op") == "reclaim"
    )
    # Max |delta| recorded at write time (in-flight check) vs replay delta.
    max_recorded_delta = max(
        abs(float(e["data"].get("conservation_delta", 0.0))) for e in entries
    )

    return {
        "log": str(log_path),
        "n_entries": len(entries),
        "opened": cons["opened"],
        "spent": cons["spent"],
        "fees": cons["fees"],
        "balances": cons["balances"],
        "overdraft": cons["overdraft"],
        "reclaim_total": reclaim_total,
        "replay_delta": cons["delta"],
        "max_recorded_delta": max_recorded_delta,
        "conserved": abs(cons["delta"]) <= _TOL and max_recorded_delta <= _TOL,
    }


def render(a: dict) -> str:
    status = "OK" if a["conserved"] else "VIOLATED"
    return (
        f"ledger audit [{status}] {a['log']}\n"
        f"  entries={a['n_entries']}  opened=${a['opened']:.6f}\n"
        f"  spent=${a['spent']:.6f}  fees=${a['fees']:.6f}  "
        f"balances=${a['balances']:.6f}\n"
        f"  reclaimed=${a['reclaim_total']:.6f}  overdraft=${a['overdraft']:.6f}\n"
        f"  replay_delta={a['replay_delta']:.3e}  "
        f"max_recorded_delta={a['max_recorded_delta']:.3e}"
    )


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 2
    audit = audit_ledger(Path(sys.argv[1]))
    print(render(audit))
    return 0 if audit["conserved"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
