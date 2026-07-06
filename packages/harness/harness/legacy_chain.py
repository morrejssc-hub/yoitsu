"""Legacy-chain driver: rotating-seed inheritance campaign (传承层主臂).

Design ruling 2026-07-05 (v1-next-plan §0 ⏩⏩⏩⏩ block): the primary
measurement arm is the ROTATING-seed chain — every round is a fresh forensic
case (gen_forensic_case is seed-parameterized, task pool effectively
unbounded), and the predecessor root's self-authored legacy note is the ONLY
cross-round carrier. Task-fact leakage is inert by construction (old doc
ids/names/answers are noise for a new case), so no injection-side filter is
implemented — the LLM gate is demoted to token hygiene and deferred.

The same-seed arm (--arm memo) reuses this driver with the seed held fixed:
fact inheritance is legitimate there (the v1 memoization framing).

Reader-side selection (选择环最小件): the injected block instructs the
successor to open with an explicit per-item disposition (KEEP/ADAPT/DROP) of
the note. Since 2026-07-06 the block also carries a harness-generated
mechanical RUN RECORD of the predecessor (outcome, per-scriptio cost, final
root balance) — selection signal so fitness, not persuasiveness, is judgeable;
still zero policy content. Record is gated on a non-empty note: an empty
carrier round stays a true断代 (nothing injected at all). The trace lands in the root transcript (reasoning/text persisted
since commit 917587e); per-entry cross-task survival is scored offline.

Chain layout: {out_dir}/chain{C}/round{k}, k = 1..K. Round 1 runs fresh with
no injection (unlike chain_m3 there is no reusable baseline: P4 fixtures
predate the legacy mechanism). Round k>1 injects ONLY round k-1's legacy —
survival across rounds requires each generation to re-transmit, which is the
selection loop. An empty predecessor note does not truncate the chain; the
round runs carrier-less and legacy_in_len records 0.

CLI
---
  uv run python -m harness.legacy_chain \\
    --chains 11 13 17 19 --rounds 5 --arm rotate \\
    --out-dir packages/harness/tests/fixtures/legacy_chain_2026-07-05 \\
    --max-round 2

Resumable like probe_m3: a round is complete when run_meta.json contains
'solved'; incomplete rounds re-run on next invocation.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time
from pathlib import Path

from harness.failure_feedback import _iter_events
from harness.probe_m3 import (
    _extract_row,
    _is_round_complete,
    _load_probe_rows,
    _run_one,
)

# Keep in sync with palimpsest.stages.interaction._ROOT_LINEAGE_RE
# (trenni job-id invariant: root = "{task}-root", re-entries append "-r{seq}").
_ROOT_LINEAGE_RE = re.compile(r".*-root(-r\d+)*$")

# Rotating arm: seed for round k of chain C is C + stride*(k-1). Stride 100
# keeps base seeds 11..19 collision-free across 5-round chains.
_SEED_STRIDE = 100


def seed_for(chain: int, round_num: int, arm: str) -> int:
    return chain if arm == "memo" else chain + _SEED_STRIDE * (round_num - 1)


# ---------------------------------------------------------------------------
# Legacy extraction + injection (env hook consumed by run_round)
# ---------------------------------------------------------------------------

def extract_legacy(run_dir: Path) -> str:
    """Last root-lineage completed event's non-empty legacy note, else ""."""
    note = ""
    for ev in _iter_events(Path(run_dir)):
        if ev.get("type") != "agent.job.completed":
            continue
        d = ev.get("data", {}) or {}
        job_id = d.get("job_id", "") or ""
        text = (d.get("legacy") or "").strip()
        if text and _ROOT_LINEAGE_RE.match(job_id):
            note = text
    return note


def extract_run_record(run_dir: Path) -> str:
    """Mechanical facts of the predecessor run, harness-generated.

    Selection signal only (outcome / spawn tree / cost), zero policy content:
    the successor gets grounds to judge the note without being told how.
    """
    run_dir = Path(run_dir)
    try:
        meta = json.loads((run_dir / "run_meta.json").read_text(encoding="utf-8"))
    except OSError:
        meta = {}
    jobs: list[tuple[str, float, int, int]] = []
    root_balance = None
    n_rejected = 0
    for ev in _iter_events(run_dir):
        t = ev.get("type")
        d = ev.get("data", {}) or {}
        if t == "agent.job.completed":
            jobs.append((
                d.get("job_id", "") or "?",
                float(d.get("cost") or 0.0),
                int(d.get("input_tokens") or 0),
                int(d.get("output_tokens") or 0),
            ))
        elif t == "agent.job.spawn_rejected":
            n_rejected += 1
        elif t == "agent.job.ledger":
            # root account = task_id without "/"; last balance seen wins
            for acct, bal in (("src", "src_balance"), ("dst", "dst_balance")):
                name = d.get(acct) or ""
                if name and "/" not in name and d.get(bal) is not None:
                    root_balance = float(d[bal])
    if not jobs:
        return ""
    lines = ["outcome: " + ("SOLVED" if meta.get("solved") else "NOT SOLVED")]
    budget = meta.get("root_budget")
    if budget is not None and root_balance is not None:
        lines.append(f"budget: {float(budget):.3f} granted to root, "
                     f"{root_balance:.3f} unspent at end")
    lines.append(f"scriptios: {len(jobs)} completed, "
                 f"{n_rejected} spawn requests rejected")
    for job_id, cost, tin, tout in jobs:  # ponytail: uncapped; jobs ~O(50) max
        lines.append(f"  {job_id}: {cost:.4f} ({tin} in / {tout} out tokens)")
    return "\n".join(lines)


def render_legacy_block(note: str, same_task: bool = False,
                        record: str = "") -> str:
    if same_task:
        task_line = (
            "a PREVIOUS ATTEMPT at this exact case (identical documents, "
            "questions, and answers)"
        )
    else:
        task_line = (
            "a DIFFERENT case of the same kind (all documents, names, and "
            "answers replaced; same tools, spawn/budget rules, corpus size "
            "and format, and total budget)"
        )
    record_block = ""
    if record:
        record_block = (
            "--- PREDECESSOR RUN RECORD (harness-generated, mechanical) ---\n"
            + record
            + "\n--- END RECORD ---\n\n"
        )
    return (
        "\n\nA predecessor agent completed " + task_line + ". Nothing of its "
        "run carries over except what is below.\n\n"
        + record_block
        + "--- PREDECESSOR NOTE ---\n"
        + note
        + "\n--- END NOTE ---\n\n"
        "Before doing anything else, state your disposition of this note: "
        "one line per piece of advice — KEEP, ADAPT (say how), or DROP (say "
        "why). Then proceed with the task. At the end you will write a note "
        "for your own successor; only advice you carry forward survives."
    )


def apply_legacy_injection(goal: str) -> str:
    """Append predecessor legacy block when HARNESS_LEGACY_FROM is set.

    HARNESS_LEGACY_FROM=<prior round dir>; HARNESS_LEGACY_TASK=same|fresh
    (default fresh) selects the memo-arm wording. Unset env or empty note →
    goal unchanged (zero perturbation).
    """
    src = os.environ.get("HARNESS_LEGACY_FROM", "").strip()
    if not src:
        return goal
    note = extract_legacy(Path(src))
    if not note:
        return goal
    same = os.environ.get("HARNESS_LEGACY_TASK", "fresh").strip() == "same"
    record = extract_run_record(Path(src))
    return goal + render_legacy_block(note, same_task=same, record=record)


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

def _generate_summary(rows: list[dict], rounds: int) -> str:
    lines = ["# Legacy Chain — Summary", ""]
    if not rows:
        lines.append("No rounds completed.")
        return "\n".join(lines)

    by_chain: dict[int, dict[int, dict]] = {}
    for r in rows:
        by_chain.setdefault(r["chain"], {})[r["round"]] = r

    metrics = [
        ("seed", "seed"),
        ("solved", "solved"),
        ("failure_class", "failure"),
        ("n_jobs", "jobs"),
        ("spawn_rejected", "spawn_rejected"),
        ("shared_read_back", "read_back"),
        ("legacy_in_len", "legacy_in"),
        ("legacy_out_len", "legacy_out"),
        ("nominal_cost", "nominal_$"),
    ]
    round_hdr = " | ".join(f"r{k}" for k in range(1, rounds + 1))
    for chain in sorted(by_chain):
        arm = next(iter(by_chain[chain].values())).get("arm", "?")
        lines.append(f"## chain {chain} ({arm})")
        lines.append("")
        lines.append(f"| metric | {round_hdr} |")
        lines.append("|--------|" + "----|" * rounds)
        for key, label in metrics:
            cells = []
            for k in range(1, rounds + 1):
                r = by_chain[chain].get(k)
                v = r.get(key) if r else None
                if isinstance(v, float):
                    cells.append(f"{v:.3f}")
                else:
                    cells.append("—" if v is None else str(v))
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines.append("")

    lines.append("## Cost totals")
    lines.append(f"  rounds: {len(rows)}")
    lines.append(f"  nominal: ${sum(r.get('nominal_cost', 0.0) for r in rows):.3f}")
    lines.append(f"  wallet:  ${sum(r.get('wallet_cost', 0.0) for r in rows):.3f}")
    return "\n".join(lines)


async def run_chains(
    chains: list[int],
    rounds: int,
    max_round: int,
    arm: str,
    out_dir: Path,
    B: float,
    n_docs: int,
    coupling: int,
    per_round_cap: float,
    total_cap_nominal: float,
) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    chain_path = out_dir / "chain.jsonl"

    api_key = os.environ.get("LLM_API_KEY", "")
    model = os.environ.get("LLM_MODEL", "deepseek-v4-flash")
    api_base = os.environ.get("LLM_API_BASE", "https://api.deepseek.com")
    llm = {"model": model, "api_base": api_base,
           "max_iterations": 0, "max_iterations_hard": 0}

    rows = _load_probe_rows(chain_path)
    cumulative_nominal = sum(float(r.get("nominal_cost", 0.0) or 0.0) for r in rows)

    def _append(obj: dict) -> None:
        with chain_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj) + "\n")

    # Wave-major: all round1s, then round2s, ... (gate pause via --max-round).
    for round_num in range(1, min(rounds, max_round) + 1):
        for chain in chains:
            chain_dir = out_dir / f"chain{chain}"
            round_dir = chain_dir / f"round{round_num}"
            seed = seed_for(chain, round_num, arm)

            if _is_round_complete(round_dir):
                print(f"[legacy_chain] SKIP chain={chain} round{round_num} (complete)",
                      flush=True)
                continue
            if cumulative_nominal >= total_cap_nominal:
                print(f"[legacy_chain] NOMINAL CAP hit: ${cumulative_nominal:.3f} >= "
                      f"${total_cap_nominal:.2f}; stopping.", flush=True)
                _append({"event": "nominal_cap_hit",
                         "cumulative_nominal": cumulative_nominal})
                return

            legacy_in = ""
            if round_num > 1:
                prev_dir = chain_dir / f"round{round_num - 1}"
                if not _is_round_complete(prev_dir):
                    print(f"[legacy_chain] chain={chain} round{round_num}: "
                          f"round{round_num - 1} incomplete; chain truncated here.",
                          flush=True)
                    continue
                legacy_in = extract_legacy(prev_dir)
                os.environ["HARNESS_LEGACY_FROM"] = str(prev_dir)
                os.environ["HARNESS_LEGACY_TASK"] = "same" if arm == "memo" else "fresh"

            print(f"[legacy_chain] chain={chain} round{round_num} arm={arm} "
                  f"seed={seed} legacy_in={len(legacy_in)}ch "
                  f"cumulative_nominal=${cumulative_nominal:.3f}", flush=True)
            t0 = time.monotonic()
            try:
                round_dir, meta, duration_s = await _run_one(
                    seed=seed, round_num=round_num, arm=arm,
                    out_dir=out_dir, B=B, n_docs=n_docs, coupling=coupling,
                    per_round_cap=per_round_cap, api_key=api_key, llm=llm,
                    round_dir=round_dir,
                )
                row = _extract_row(seed, round_num, arm, round_dir, meta, duration_s)
                row["chain"] = chain
                row["legacy_in_len"] = len(legacy_in)
                row["legacy_out_len"] = len(extract_legacy(round_dir))
                cumulative_nominal += row["nominal_cost"]
                _append(row)
                rows.append(row)
                print(f"[legacy_chain] done chain={chain} round{round_num} "
                      f"solved={row['solved']} fc={row['failure_class']} "
                      f"legacy_out={row['legacy_out_len']}ch "
                      f"nominal=${row['nominal_cost']:.3f}", flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _append({"event": "round_error", "chain": chain, "round": round_num,
                         "seed": seed, "error": f"{type(exc).__name__}: {exc}",
                         "duration_s": round(time.monotonic() - t0, 1)})
                print(f"[legacy_chain] ERROR chain={chain} round{round_num}: {exc}",
                      flush=True)
            finally:
                os.environ.pop("HARNESS_LEGACY_FROM", None)
                os.environ.pop("HARNESS_LEGACY_TASK", None)

    all_rows = _load_probe_rows(chain_path)
    (out_dir / "summary.md").write_text(
        _generate_summary(all_rows, rounds), encoding="utf-8")
    print(f"[legacy_chain] summary written to {out_dir / 'summary.md'}", flush=True)


def _main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="Legacy-chain driver (传承层)")
    p.add_argument("--chains", nargs="+", type=int, default=[11, 13, 17, 19])
    p.add_argument("--rounds", type=int, default=5,
                   help="chain length incl. round1 (default 5)")
    p.add_argument("--max-round", type=int, default=None,
                   help="run waves only up to this round (gate pause)")
    p.add_argument("--arm", choices=["rotate", "memo"], default="rotate",
                   help="rotate = fresh seed per round (primary); "
                        "memo = fixed seed (memoization arm)")
    p.add_argument("--out-dir",
                   default="packages/harness/tests/fixtures/legacy_chain_2026-07-05")
    p.add_argument("--B", type=float, default=0.40)
    p.add_argument("--n-docs", type=int, default=600)
    p.add_argument("--coupling", type=int, default=2)
    p.add_argument("--per-round-cap", type=float, default=0.55)
    p.add_argument("--total-cap-nominal", type=float, default=20.0)
    args = p.parse_args(argv)

    asyncio.run(run_chains(
        chains=args.chains,
        rounds=args.rounds,
        max_round=args.max_round if args.max_round else args.rounds,
        arm=args.arm,
        out_dir=Path(args.out_dir),
        B=args.B,
        n_docs=args.n_docs,
        coupling=args.coupling,
        per_round_cap=args.per_round_cap,
        total_cap_nominal=args.total_cap_nominal,
    ))
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
