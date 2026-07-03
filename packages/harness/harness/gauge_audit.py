"""Fuel-gauge audit: verify the agent-facing gauge against ground truth.

The fuel gauge is the `[system] resources: spent $A/$B` line injected into every
tool result (palimpsest interaction stage). Instrument-lie #6 (2026-07-03) showed
the *harness* round-level tally lagged reality ~2x; this tool audits the *agent*
level gauge, which the events log could not verify before gauge_spent_cost was
added to LLMRequestData.

Invariant checked per job:
    gauge_spent_cost at llm.request N == Σ cost(llm.response 1..N-1)
where cost is recomputed offline from per-call tokens × the nominal price table
(same deterministic currency the mechanism uses — cache split is irrelevant here).

Usage:
    uv run python -m harness.gauge_audit /path/to/events.jsonl [--model deepseek-v4-flash]
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path

from palimpsest.runtime.llm import UnifiedLLMGateway

_TOLERANCE = 1e-9


@dataclass
class JobGaugeAudit:
    job_id: str
    checks: int = 0
    mismatches: list[dict] = field(default_factory=list)
    gauge_budget: float | None = None
    recomputed_total: float = 0.0
    cost_tracking_active: bool = True


def _call_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    # Mirror UnifiedLLMGateway._estimate_cost exactly (same associativity) so the
    # recomputed sum is bit-identical to the runtime accumulator.
    pricing = UnifiedLLMGateway._lookup_model_pricing(model)
    if pricing is None:
        raise SystemExit(f"no pricing for model {model!r}; pass --model or extend the table")
    input_rate, output_rate = pricing
    return (
        (max(0, input_tokens) / 1_000_000.0) * input_rate
        + (max(0, output_tokens) / 1_000_000.0) * output_rate
    )


def audit_events(log_path: Path, model_override: str | None = None) -> dict[str, JobGaugeAudit]:
    """Replay events per job and check every gauge reading against recomputed cost."""
    jobs: dict[str, JobGaugeAudit] = {}
    # Running recomputed cost per job, accumulated in event order exactly as
    # UnifiedLLMGateway._record_usage does (float sum of per-call estimates).
    running: dict[str, float] = {}

    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        etype = ev.get("type")
        data = ev.get("data", {}) or {}
        job_id = data.get("job_id", "")
        if not job_id:
            continue

        if etype == "agent.llm.request":
            audit = jobs.setdefault(job_id, JobGaugeAudit(job_id=job_id))
            gauge_spent = data.get("gauge_spent_cost")
            gauge_budget = data.get("gauge_budget_cost")
            if gauge_spent is None:
                # Pre-instrumentation events: nothing to audit.
                continue
            if gauge_spent < 0:
                audit.cost_tracking_active = False
                continue
            audit.gauge_budget = gauge_budget
            expected = running.get(job_id, 0.0)
            audit.checks += 1
            if abs(gauge_spent - expected) > _TOLERANCE:
                audit.mismatches.append(
                    {
                        "iteration": data.get("iteration"),
                        "gauge_spent": gauge_spent,
                        "recomputed": expected,
                        "delta": gauge_spent - expected,
                    }
                )
        elif etype == "agent.llm.response":
            model = model_override or data.get("model", "")
            cost = _call_cost(
                model,
                int(data.get("input_tokens", 0) or 0),
                int(data.get("output_tokens", 0) or 0),
            )
            running[job_id] = running.get(job_id, 0.0) + cost
            audit = jobs.setdefault(job_id, JobGaugeAudit(job_id=job_id))
            audit.recomputed_total = running[job_id]

    return jobs


def render_report(jobs: dict[str, JobGaugeAudit]) -> tuple[str, bool]:
    """Return (report_text, all_clean)."""
    lines: list[str] = []
    total_checks = sum(a.checks for a in jobs.values())
    bad_jobs = [a for a in jobs.values() if a.mismatches]
    inactive = [a for a in jobs.values() if not a.cost_tracking_active]

    lines.append(f"jobs audited: {len(jobs)}   gauge checks: {total_checks}   mismatches: {sum(len(a.mismatches) for a in bad_jobs)}")
    if inactive:
        lines.append(f"cost tracking inactive (gauge=-1) on {len(inactive)} jobs: {', '.join(a.job_id for a in inactive[:10])}")
    for a in sorted(bad_jobs, key=lambda x: x.job_id):
        lines.append(f"\nJOB {a.job_id} (budget ${a.gauge_budget}):")
        for m in a.mismatches[:5]:
            lines.append(
                f"  iter {m['iteration']}: gauge ${m['gauge_spent']:.6f} vs recomputed ${m['recomputed']:.6f} (delta {m['delta']:+.6f})"
            )
        if len(a.mismatches) > 5:
            lines.append(f"  ... and {len(a.mismatches) - 5} more")
    clean = not bad_jobs and total_checks > 0
    if clean:
        lines.append("VERDICT: gauge exact — every reading matches per-call recomputation.")
    elif total_checks == 0:
        lines.append("VERDICT: nothing auditable (events predate gauge instrumentation?)")
    else:
        lines.append("VERDICT: GAUGE MISMATCH — agent was shown wrong numbers.")
    return "\n".join(lines), clean


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("--model", default=None, help="override model for pricing")
    args = parser.parse_args()
    if not args.events.exists():
        print(f"no such file: {args.events}", file=sys.stderr)
        return 2
    jobs = audit_events(args.events, model_override=args.model)
    report, clean = render_report(jobs)
    print(report)
    return 0 if clean else 1


if __name__ == "__main__":
    sys.exit(main())
