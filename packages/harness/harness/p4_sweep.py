"""P4 sweep driver: declarative, resumable, cost-capped sweep over forensic-agent rounds.

CLI
---
  uv run python -m harness.p4_sweep <plan.json>   # run from a plan file
  uv run python -m harness.p4_sweep --pilot        # generate + run 4-round pilot
  uv run python -m harness.p4_sweep --main         # generate + run 40-round main
  uv run python -m harness.p4_sweep --report <out_dir>  # report from existing sweep.jsonl

Plan JSON schema
----------------
{
  "nominal_cost_cap": 20.0,       # stop when cumulative nominal cost exceeds this (USD)
  "out_dir": "/path/to/out",      # where sweep.jsonl and report.md are written
  "rounds": [
    {
      "seed": 11,
      "coupling_factor": 0,
      "n_docs": 600,
      "root_budget": 0.06,
      "token_ceiling": 8000000,
      "timeout": 3600
    },
    ...
  ]
}

sweep.jsonl columns
-------------------
Each round produces one JSONL row with fields:
  seed, coupling_factor (cf), n_docs, run_dir, solved, failure_class, n_jobs,
  tree_depth, convention_intent, convention_writers, n_templates, children_wrote_shared,
  shared_read_back, cross_writer_hit, spawn_rejected, n_spawn_requests,
  nominal_cost, wallet_cost, total_tokens, duration_s,
  gate_hits (# budget-gate events), endgame_count (# endgame events),
  ledger_conserved, ledger_replay_delta, ledger_overdraft, spent_plus_fees,
  over_b_ratio ((spent+fees)/B), gauge_ok, persisted_dir.

Per round the driver also persists events.jsonl.gz + run_meta.json + analyze.txt
into <out_dir>/seed{S}_cf{C}/ (the durable record; run_dir is /tmp-ephemeral)
and runs the economy health check (ledger conservation + gauge audit). A
conservation violation HALTS the campaign (instrument integrity precedes
measurement).

Special event rows: {"event": "cost_cap_hit"}, {"event": "ledger_violation", ...}
or {"event": "round_error", seed, cf, error}.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import random
import sys
import time
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Plan generation
# ---------------------------------------------------------------------------

_P4_N_DOCS = 600
# Probe-validated honest-ledger regime (2026-07-05): the ONLY regime verified
# under BudgetLedger + settle-join + predictive gate (6/6 rounds conserved,
# B hard). The 07-03 pilot's B=0.06 starved the writer layer under the leaky
# economy and is obsolete. See docs/p4-m2-baseline-2026-07-05.md for the
# pre-registered deviation from the 07-03 plan's n_docs=150.
_P4_ROOT_BUDGET = 0.40
_P4_TOKEN_CEILING = 8_000_000
_P4_TIMEOUT = 3600.0
_P4_NOMINAL_COST_CAP = 25.0  # pre-registered protocol hard cap (nominal)
_P4_N_QUESTIONS = 4


def make_pilot_plan(out_dir: str | Path) -> dict:
    """4-round pilot: seed∈{11,12} × cf∈{0,2}, seed-major interleaved."""
    rounds = [
        {
            "seed": seed,
            "coupling_factor": cf,
            "n_docs": _P4_N_DOCS,
            "root_budget": _P4_ROOT_BUDGET,
            "token_ceiling": _P4_TOKEN_CEILING,
            "timeout": _P4_TIMEOUT,
        }
        for seed in (11, 12)
        for cf in (0, 2)
    ]
    return {
        "nominal_cost_cap": 3.0,
        "out_dir": str(out_dir),
        "rounds": rounds,
    }


def make_main_plan(out_dir: str | Path) -> dict:
    """40-round main: seed∈{11..30} × cf∈{0,2}, seed-major interleaved.

    Interleaving (seed outer, cf inner) time-matches the two arms: any drift
    over the campaign's hours (API latency/behaviour) spreads across both arms
    instead of loading onto whichever arm a cf-outer loop would run last.
    The 4 pilot combos are included — resume skips them when the pilot ran
    into the SAME out_dir (one campaign dir, sweep.jsonl is the ledger).
    """
    rounds = []
    for seed in range(11, 31):
        for cf in (0, 2):
            rounds.append({
                "seed": seed,
                "coupling_factor": cf,
                "n_docs": _P4_N_DOCS,
                "root_budget": _P4_ROOT_BUDGET,
                "token_ceiling": _P4_TOKEN_CEILING,
                "timeout": _P4_TIMEOUT,
            })
    return {
        "nominal_cost_cap": _P4_NOMINAL_COST_CAP,
        "out_dir": str(out_dir),
        "rounds": rounds,
    }


# ---------------------------------------------------------------------------
# Resume: read already-completed (seed, cf, n_docs) combos from sweep.jsonl
# ---------------------------------------------------------------------------

def _load_completed(sweep_path: Path) -> set[tuple[int, int, int]]:
    """Return the set of (seed, cf, n_docs) combos already in sweep.jsonl."""
    done: set[tuple[int, int, int]] = set()
    if not sweep_path.exists():
        return done
    for line in sweep_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        # Skip event/error rows
        if "event" in row:
            continue
        seed = row.get("seed")
        cf = row.get("coupling_factor")
        n_docs = row.get("n_docs")
        if seed is not None and cf is not None and n_docs is not None:
            done.add((int(seed), int(cf), int(n_docs)))
    return done


def _load_cumulative_nominal(sweep_path: Path) -> float:
    """Sum all nominal_cost entries in sweep.jsonl (excluding event rows)."""
    total = 0.0
    if not sweep_path.exists():
        return total
    for line in sweep_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if "event" in row:
            continue
        total += float(row.get("nominal_cost", 0.0) or 0.0)
    return total


# ---------------------------------------------------------------------------
# Token / cost accounting from run_meta.json (written by run_forensic_agent_round)
# ---------------------------------------------------------------------------

def _read_run_meta(run_dir: Path) -> dict:
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return {}


def _model_pricing() -> tuple[float, float]:
    """(input, output) $/M for the active model, from the gateway's table.

    Deriving from the same table the in-economy cost gate uses keeps the
    harness-side accounting consistent with the ledger's money. The probe-era
    hardcoded 0.07/M input was HALF the table price (api-docs 2026-07-03:
    deepseek-v4-flash 0.14/0.28 cache-miss basis) — probe.jsonl wallet rows
    undercounted input cost ~2×; do not compare those columns across arcs.
    """
    from palimpsest.runtime.llm import UnifiedLLMGateway

    model = os.environ.get("LLM_MODEL", "deepseek-v4-flash")
    pricing = UnifiedLLMGateway._lookup_model_pricing(model)
    return pricing if pricing is not None else (0.14, 0.28)


def _nominal_cost(meta: dict) -> float:
    """Nominal cost: 1:1 token counting at table prices (no cache discount).

    Nominal is the spend-guard basis (matches the ledger's cache-miss-basis
    money), not a billing predictor — wallet cost applies the cache discount.
    """
    total_in = float(meta.get("total_input_tokens", 0) or 0)
    total_out = float(meta.get("total_output_tokens", 0) or 0)
    price_in, price_out = _model_pricing()
    return (total_in * price_in + total_out * price_out) / 1_000_000


def _wallet_cost(meta: dict) -> float:
    """Real wallet cost with the provider cache discount applied (hit ≈ 1/10)."""
    hit = float(meta.get("cache_hit_tokens", 0) or 0)
    miss = float(meta.get("cache_miss_tokens", 0) or 0)
    total_out = float(meta.get("total_output_tokens", 0) or 0)
    price_in, price_out = _model_pricing()
    return (hit * price_in * 0.1 + miss * price_in + total_out * price_out) / 1_000_000


# ---------------------------------------------------------------------------
# Gate / endgame counting from events.jsonl
# ---------------------------------------------------------------------------

def _count_events(events_path: Path, type_: str) -> int:
    if not events_path.exists():
        return 0
    n = 0
    for line in events_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if ev.get("type") == type_:
            n += 1
    return n


# ---------------------------------------------------------------------------
# Single-round execution and metric extraction
# ---------------------------------------------------------------------------

async def _run_one_round(
    seed: int,
    coupling_factor: int,
    n_docs: int,
    root_budget: float,
    token_ceiling: int,
    timeout: float,
    api_key: str,
    llm: dict,
) -> tuple[Path, dict]:  # (run_dir, run_meta)
    """Run one forensic-agent round, return (run_dir, run_meta).

    Sets HARNESS_ROOT_BUDGET and HARNESS_TOKEN_CEILING in os.environ before
    calling; they are read by run_forensic_agent_round's internals.
    """
    from harness.run_round import run_forensic_agent_round

    os.environ["HARNESS_ROOT_BUDGET"] = str(root_budget)
    os.environ["HARNESS_TOKEN_CEILING"] = str(int(token_ceiling))

    result = await asyncio.wait_for(
        run_forensic_agent_round(
            seed=seed,
            coupling_factor=coupling_factor,
            n_questions=_P4_N_QUESTIONS,
            n_docs=n_docs,
            timeout=timeout,
            llm=llm,
            api_key=api_key,
            root_budget=root_budget,
        ),
        timeout=timeout + 60.0,   # outer guard: 60 s above inner
    )
    run_dir = result.run_dir
    meta = _read_run_meta(run_dir) if run_dir else {}
    return run_dir, meta


def _extract_row(
    seed: int,
    coupling_factor: int,
    n_docs: int,
    run_dir: Path,
    meta: dict,
    duration_s: float,
) -> dict:
    """Combine run_meta + analyze outputs into a single sweep row dict."""
    from harness.analyze import classify_run, run_metrics, load_events

    events_path = run_dir / "events.jsonl"
    events: list[dict] = []
    if events_path.exists():
        try:
            events = load_events(events_path)
        except Exception:
            events = []

    # P1: decomposition + failure class
    diag = classify_run(events, run_meta=meta)

    # P3: addressing-convention metrics
    try:
        m = run_metrics(run_dir)
    except Exception:
        m = None

    cross_writer_hit = m.cross_writer_hit_rate if m is not None else float("nan")

    # Gate + endgame event counts
    gate_hits = _count_events(events_path, "agent.job.gate_rejected") + _count_events(
        events_path, "agent.job.spawn_rejected"
    )
    endgame_count = _count_events(events_path, "agent.job.endgame")

    total_tokens = int(
        (meta.get("total_input_tokens", 0) or 0)
        + (meta.get("total_output_tokens", 0) or 0)
    )

    return {
        "seed": seed,
        "coupling_factor": coupling_factor,
        "n_docs": n_docs,
        "run_dir": str(run_dir),
        "solved": bool(meta.get("solved", diag.answers_produced)),
        "failure_class": diag.failure_class,
        "n_jobs": diag.n_jobs,
        "tree_depth": diag.tree_depth,
        "convention_intent": diag.convention_intent,
        "convention_writers": diag.convention_writers,
        "n_templates": len(diag.convention_templates),
        "children_wrote_shared": diag.children_wrote_shared,
        "shared_read_back": diag.shared_read_back,
        "cross_writer_hit": cross_writer_hit,
        "spawn_rejected": diag.spawn_rejected_jobs,
        "n_spawn_requests": diag.n_spawn_requests,
        "nominal_cost": _nominal_cost(meta),
        "wallet_cost": _wallet_cost(meta),
        "total_tokens": total_tokens,
        "duration_s": round(duration_s, 1),
        "gate_hits": gate_hits,
        "endgame_count": endgame_count,
    }


# ---------------------------------------------------------------------------
# Bootstrap CI (pure Python, no numpy required)
# ---------------------------------------------------------------------------

def _bootstrap_ci(
    values: list[float],
    n_resamples: int = 10_000,
    ci: float = 0.95,
    rng_seed: int | None = None,
) -> tuple[float, float]:
    """Return (lower, upper) bootstrap CI for the mean of *values*.

    Uses random.choices (stdlib) so no numpy dependency.  Returns (nan, nan)
    when values is empty.
    """
    if not values:
        return float("nan"), float("nan")
    rng = random.Random(rng_seed)
    n = len(values)
    means = []
    for _ in range(n_resamples):
        sample = rng.choices(values, k=n)
        means.append(sum(sample) / n)
    means.sort()
    lo = int((1.0 - ci) / 2 * n_resamples)
    hi = int((1.0 + ci) / 2 * n_resamples)
    hi = min(hi, n_resamples - 1)
    return means[lo], means[hi]


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------

def _load_sweep_rows(sweep_path: Path) -> list[dict]:
    rows = []
    if not sweep_path.exists():
        return rows
    for line in sweep_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if "event" not in row:
            rows.append(row)
    return rows


def _arm_rows(rows: list[dict], cf: int) -> list[dict]:
    return [r for r in rows if r.get("coupling_factor") == cf]


def _mean(values: list[float]) -> float:
    vals = [v for v in values if not (isinstance(v, float) and math.isnan(v))]
    return sum(vals) / len(vals) if vals else float("nan")


def generate_report(out_dir: Path) -> str:
    sweep_path = out_dir / "sweep.jsonl"
    rows = _load_sweep_rows(sweep_path)

    def _arm_stats(cf: int, key: str) -> tuple[float, int, float, float]:
        arm = _arm_rows(rows, cf)
        raw = [r.get(key, float("nan")) for r in arm]
        # coerce booleans to float
        vals = [float(v) for v in raw if v is not None]
        mu = _mean(vals)
        lo, hi = _bootstrap_ci(vals, n_resamples=10_000, rng_seed=42)
        return mu, len(arm), lo, hi

    lines: list[str] = ["# P4 Sweep Report", ""]

    lines.append("## Arm summary")
    dvs = [
        ("convention_intent", "convention_intent_rate"),
        ("shared_read_back", "shared_read_back_rate"),
        ("cross_writer_hit", "cross_writer_hit_rate"),
        ("solved", "solve_rate"),
    ]
    for key, label in dvs:
        mu0, n0, lo0, hi0 = _arm_stats(0, key)
        mu2, n2, lo2, hi2 = _arm_stats(2, key)
        diff = mu2 - mu0
        lines.append(f"### {label}")
        lines.append(
            f"  cf=0  mean={mu0:.3f}  n={n0}  95%CI=[{lo0:.3f},{hi0:.3f}]"
        )
        lines.append(
            f"  cf=2  mean={mu2:.3f}  n={n2}  95%CI=[{lo2:.3f},{hi2:.3f}]"
        )
        lines.append(f"  diff (cf2-cf0) = {diff:+.3f}")
        lines.append("")

    # Cost totals
    total_nominal = sum(r.get("nominal_cost", 0.0) or 0.0 for r in rows)
    total_wallet = sum(r.get("wallet_cost", 0.0) or 0.0 for r in rows)
    total_tokens = sum(int(r.get("total_tokens", 0) or 0) for r in rows)
    lines.append("## Cost totals")
    lines.append(f"  rounds recorded : {len(rows)}")
    lines.append(f"  nominal cost    : ${total_nominal:.3f}")
    lines.append(f"  wallet cost     : ${total_wallet:.3f}")
    lines.append(f"  total tokens    : {total_tokens:,}")
    lines.append("")

    # Economy health (pre-registered per-round checks, aggregated)
    conserved_vals = [r.get("ledger_conserved") for r in rows]
    n_conserved = sum(1 for v in conserved_vals if v is True)
    over_b = [float(r["over_b_ratio"]) for r in rows if r.get("over_b_ratio") is not None]
    gauge_vals = [r.get("gauge_ok") for r in rows]
    n_gauge_ok = sum(1 for v in gauge_vals if v is True)
    lines.append("## Economy health")
    lines.append(f"  ledger conserved : {n_conserved}/{len(rows)}")
    lines.append(f"  gauge audit ok   : {n_gauge_ok}/{len(rows)}")
    if over_b:
        lines.append(
            f"  (spent+fees)/B   : mean={_mean(over_b):.3f}  max={max(over_b):.3f}  "
            f"(post predictive-gate expectation ≈ ≤1.02)"
        )
    lines.append("")

    # Per-arm breakdown
    for cf in (0, 2):
        arm = _arm_rows(rows, cf)
        arm_nominal = sum(r.get("nominal_cost", 0.0) or 0.0 for r in arm)
        arm_wallet = sum(r.get("wallet_cost", 0.0) or 0.0 for r in arm)
        lines.append(f"## cf={cf} arm ({len(arm)} rounds)")
        for key in ("n_jobs", "tree_depth", "spawn_rejected", "gate_hits", "endgame_count", "duration_s"):
            mu, n, lo, hi = _arm_stats(cf, key)
            lines.append(f"  {key:25s}: mean={mu:.2f}  95%CI=[{lo:.2f},{hi:.2f}]")
        lines.append(f"  {'nominal_cost':25s}: ${arm_nominal:.3f}")
        lines.append(f"  {'wallet_cost':25s}: ${arm_wallet:.3f}")
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Per-round persistence + economy health check (pre-registered: every round)
# ---------------------------------------------------------------------------

def _persist_round(run_dir: Path, dest_dir: Path) -> None:
    """Persist events.jsonl.gz + run_meta.json + analyze.txt into the campaign
    out_dir. run_dir lives under /tmp and dies with the machine; the campaign
    dir is the durable record (threat 8: the 8-round emergence logs were lost
    exactly because runs only lived in /tmp)."""
    from harness.probe_m3 import _persist_events, _run_analyze

    dest_dir.mkdir(parents=True, exist_ok=True)
    _persist_events(run_dir, dest_dir)
    try:
        analyze_text = _run_analyze(dest_dir)
        (dest_dir / "analyze.txt").write_text(analyze_text, encoding="utf-8")
    except Exception as exc:
        (dest_dir / "analyze.txt").write_text(f"analyze error: {exc}", encoding="utf-8")


def _economy_audit(run_dir: Path, root_budget: float) -> dict:
    """Per-round economy health check (pre-registered, m3 arc §2.5 practice):
    ledger journal conservation + gauge audit + honest overdraft visibility.

    Returns a dict merged into the sweep row. ledger_conserved=False is a
    campaign-halting condition (instrument integrity precedes measurement)."""
    from harness.gauge_audit import audit_events as _gauge_audit_events, render_report
    from harness.ledger_audit import audit_ledger

    out: dict = {
        "ledger_conserved": None,
        "ledger_replay_delta": None,
        "ledger_overdraft": None,
        "spent_plus_fees": None,
        "over_b_ratio": None,
        "gauge_ok": None,
    }
    try:
        a = audit_ledger(run_dir)
        out["ledger_conserved"] = bool(a["conserved"])
        out["ledger_replay_delta"] = a["replay_delta"]
        out["ledger_overdraft"] = a["overdraft"]
        out["spent_plus_fees"] = a["spent"] + a["fees"]
        if root_budget > 0:
            out["over_b_ratio"] = (a["spent"] + a["fees"]) / root_budget
    except ValueError:
        # No ledger journal in the log: under the ledger economy every real
        # round must carry one — treat as a violated instrument, not a skip.
        out["ledger_conserved"] = False
    try:
        events_path = run_dir / "events.jsonl"
        jobs = _gauge_audit_events(events_path)
        _, gauge_ok = render_report(jobs)
        out["gauge_ok"] = bool(gauge_ok)
    except Exception:
        out["gauge_ok"] = None
    return out


# ---------------------------------------------------------------------------
# Main sweep loop
# ---------------------------------------------------------------------------

async def run_sweep(plan: dict) -> None:
    """Execute the sweep described by *plan* (see module docstring)."""
    out_dir = Path(plan["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    sweep_path = out_dir / "sweep.jsonl"
    nominal_cap = float(plan.get("nominal_cost_cap", 40.0))
    rounds: list[dict] = plan["rounds"]

    # P4 is the M2 baseline: NO cross-round feedback. A stale injection env
    # var from a probe session would silently turn the whole campaign into an
    # uncontrolled treatment arm.
    os.environ.pop("HARNESS_INJECT_FROM", None)

    # Resume: find already-completed combos
    completed = _load_completed(sweep_path)
    cumulative_nominal = _load_cumulative_nominal(sweep_path)

    # LLM config from env (same as run_round CLI)
    api_key = os.environ.get("LLM_API_KEY", "")
    model = os.environ.get("LLM_MODEL", "deepseek-v4-flash")
    api_base = os.environ.get("LLM_API_BASE", "https://api.deepseek.com")
    if not api_key:
        raise RuntimeError("p4_sweep: LLM_API_KEY is not set — refusing to start a paid campaign blind.")
    # Fail-loud pricing guard (same rationale as the run_round CLI): without a
    # pricing entry the cost gate silently degrades and B stops being a budget.
    if os.environ.get("LLM_PRICE_INPUT_PER_M") is None or os.environ.get("LLM_PRICE_OUTPUT_PER_M") is None:
        from palimpsest.runtime.llm import UnifiedLLMGateway
        if UnifiedLLMGateway._lookup_model_pricing(model) is None:
            raise RuntimeError(
                f"p4_sweep: model {model!r} has no pricing entry and no env override — "
                "cost tracking would degrade (B unenforced). Add pricing or set "
                "LLM_PRICE_INPUT_PER_M / LLM_PRICE_OUTPUT_PER_M."
            )
    llm = {
        "model": model,
        "api_base": api_base,
        "max_iterations": 0,
        "max_iterations_hard": 0,
    }

    total = len(rounds)
    done_count = len(completed)

    for i, rnd in enumerate(rounds, start=1):
        seed = int(rnd["seed"])
        cf = int(rnd["coupling_factor"])
        n_docs = int(rnd["n_docs"])
        root_budget = float(rnd.get("root_budget", _P4_ROOT_BUDGET))
        token_ceiling = int(rnd.get("token_ceiling", _P4_TOKEN_CEILING))
        timeout = float(rnd.get("timeout", _P4_TIMEOUT))

        # Resumability
        if (seed, cf, n_docs) in completed:
            continue

        # Cost cap check before each round
        if cumulative_nominal >= nominal_cap:
            print(
                f"[p4_sweep] cost cap hit: cumulative ${cumulative_nominal:.3f} >= cap ${nominal_cap:.3f}; stopping.",
                flush=True,
            )
            with sweep_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps({"event": "cost_cap_hit"}) + "\n")
            return

        done_count += 1
        t0 = time.monotonic()
        try:
            run_dir, meta = await _run_one_round(
                seed=seed,
                coupling_factor=cf,
                n_docs=n_docs,
                root_budget=root_budget,
                token_ceiling=token_ceiling,
                timeout=timeout,
                api_key=api_key,
                llm=llm,
            )
            duration_s = time.monotonic() - t0

            row = _extract_row(
                seed=seed,
                coupling_factor=cf,
                n_docs=n_docs,
                run_dir=run_dir,
                meta=meta,
                duration_s=duration_s,
            )

            # Pre-registered per-round economy health check + durable persistence.
            audit = _economy_audit(run_dir, root_budget)
            row.update(audit)
            dest_dir = out_dir / f"seed{seed}_cf{cf}"
            try:
                _persist_round(run_dir, dest_dir)
                row["persisted_dir"] = str(dest_dir)
            except Exception as exc:
                row["persisted_dir"] = None
                print(f"[p4_sweep] WARNING: persistence failed for seed={seed} cf={cf}: {exc}", flush=True)

            completed.add((seed, cf, n_docs))
            cumulative_nominal += float(row.get("nominal_cost", 0.0) or 0.0)

            with sweep_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row) + "\n")

            print(
                f"[p4_sweep] {done_count}/{total}  seed={seed} cf={cf}  "
                f"solved={row['solved']}  fc={row['failure_class']}  "
                f"dur={duration_s:.0f}s  "
                f"ledger={'OK' if row['ledger_conserved'] else 'VIOLATED'}  "
                f"overB={row['over_b_ratio'] if row['over_b_ratio'] is None else round(row['over_b_ratio'], 3)}  "
                f"cumulative_nominal=${cumulative_nominal:.3f}  "
                f"cumulative_wallet=${_load_wallet(sweep_path):.3f}",
                flush=True,
            )

            # HALT on conservation violation: an instrument that lies makes
            # every subsequent measurement worthless (discipline #5). The
            # sweep row is already on disk for the post-mortem.
            if row["ledger_conserved"] is not True:
                print(
                    f"[p4_sweep] LEDGER CONSERVATION VIOLATED at seed={seed} cf={cf} "
                    f"(replay_delta={row['ledger_replay_delta']}); HALTING campaign.",
                    flush=True,
                )
                with sweep_path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps({
                        "event": "ledger_violation",
                        "seed": seed,
                        "coupling_factor": cf,
                        "replay_delta": row["ledger_replay_delta"],
                    }) + "\n")
                return

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            duration_s = time.monotonic() - t0
            err_str = f"{type(exc).__name__}: {exc}"
            print(
                f"[p4_sweep] {done_count}/{total}  seed={seed} cf={cf}  "
                f"ROUND ERROR after {duration_s:.0f}s: {err_str}",
                flush=True,
            )
            with sweep_path.open("a", encoding="utf-8") as fh:
                fh.write(
                    json.dumps(
                        {
                            "event": "round_error",
                            "seed": seed,
                            "coupling_factor": cf,
                            "n_docs": n_docs,
                            "error": err_str,
                            "duration_s": round(duration_s, 1),
                        }
                    )
                    + "\n"
                )
            # Do NOT add to completed — allow a retry on next resume

    # Write report at the end
    report_text = generate_report(out_dir)
    report_path = out_dir / "report.md"
    report_path.write_text(report_text, encoding="utf-8")
    print(f"[p4_sweep] done. Report written to {report_path}", flush=True)


def _load_wallet(sweep_path: Path) -> float:
    total = 0.0
    if not sweep_path.exists():
        return total
    for line in sweep_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if "event" not in row:
            total += float(row.get("wallet_cost", 0.0) or 0.0)
    return total


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="P4 sweep driver: declarative, resumable, cost-capped forensic-agent sweep"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--pilot", action="store_true", help="generate + run 4-round pilot plan")
    group.add_argument("--main", action="store_true", help="generate + run 40-round main plan")
    group.add_argument("--report", metavar="OUT_DIR", help="generate report from existing sweep.jsonl")
    parser.add_argument("plan_file", nargs="?", help="path to plan JSON file")
    parser.add_argument(
        "--out-dir",
        default=None,
        help="output directory (overrides plan.out_dir or default /tmp/p4-sweep/{mode})",
    )

    args = parser.parse_args(argv)

    if args.report:
        out_dir = Path(args.report)
        print(generate_report(out_dir))
        report_path = out_dir / "report.md"
        report_path.write_text(generate_report(out_dir), encoding="utf-8")
        print(f"\nReport written to {report_path}", flush=True)
        return 0

    if args.pilot:
        out_dir = Path(args.out_dir) if args.out_dir else Path("/tmp/p4-sweep/pilot")
        plan = make_pilot_plan(out_dir)
    elif getattr(args, "main"):
        out_dir = Path(args.out_dir) if args.out_dir else Path("/tmp/p4-sweep/main")
        plan = make_main_plan(out_dir)
    elif args.plan_file:
        plan_path = Path(args.plan_file)
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            print(f"[p4_sweep] ERROR: cannot read plan file {plan_path}: {exc}", file=sys.stderr)
            return 1
        if args.out_dir:
            plan["out_dir"] = args.out_dir
    else:
        parser.print_help()
        return 2

    asyncio.run(run_sweep(plan))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
