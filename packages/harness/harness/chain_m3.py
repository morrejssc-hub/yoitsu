"""M3 chain crystallization driver (preregistration: docs/m3-chain-crystallization-2026-07-05.md).

Per seed: round1 is a pre-existing P4 baseline round (free); rounds 2..K are
run fresh, with round k injecting the cumulative end-state facts of rounds
1..k-1 (oldest first, numbered notices — see failure_feedback.apply_injection).

Execution is wave-major: all round2s, then all round3s, ... so the wave-1
gate (§4 of the prereg) has a natural pause point (--max-round 2).

CLI
---
  uv run python -m harness.chain_m3 \\
    --seeds 11 13 14 15 16 17 18 19 \\
    --round1-root packages/harness/tests/fixtures/p4_m2_baseline_2026-07-05 \\
    --round1-pattern 'seed{seed}_cf2' \\
    --out-dir packages/harness/tests/fixtures/m3_chain_2026-07-05 \\
    --chain-len 5 --max-round 2

Resumable like probe_m3: a round is complete when run_meta.json contains
'solved'; incomplete rounds re-run on next invocation. A failed round leaves
its chain truncated (later rounds skip because their injection sources are
incomplete) until it is re-run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

from harness.probe_m3 import (
    _extract_row,
    _is_round_complete,
    _load_probe_rows,
    _run_one,
)


def chain_sources(round1_dir: Path, seed_dir: Path, round_num: int) -> list[Path]:
    """Injection sources for round_num: [round1, round2, ..., round_{num-1}]."""
    return [round1_dir] + [seed_dir / f"round{j}" for j in range(2, round_num)]


def _pathology_cols(round_dir: Path) -> dict:
    """Primary-endpoint pathology facts for the chain row (fact layer only)."""
    from harness.failure_feedback import _pathology_facts

    p = _pathology_facts(round_dir)
    return {
        "board_docs_covered": p.get("board_docs_covered"),
        "p_blind_segments": p.get("reentry_spawn_segments_no_shared_read"),
        "docs_read_already_on_board": p.get("docs_read_already_on_board"),
    }


def _cumulative_nominal(rows: list[dict]) -> float:
    return sum(float(r.get("nominal_cost", 0.0) or 0.0) for r in rows)


def _generate_summary(rows: list[dict], chain_len: int) -> str:
    """Per-seed trajectory table for the primary endpoints."""
    lines = ["# M3 Chain Crystallization — Summary", ""]
    if not rows:
        lines.append("No rounds completed.")
        return "\n".join(lines)

    by_seed: dict[int, dict[int, dict]] = {}
    for r in rows:
        by_seed.setdefault(r["seed"], {})[r["round"]] = r

    metrics = [
        ("spawn_rejected", "spawn_rejected"),
        ("p_blind_segments", "P-blind segs"),
        ("board_docs_covered", "board docs"),
        ("shared_read_back", "read_back"),
        ("solved", "solved"),
        ("nominal_cost", "nominal_$"),
    ]
    round_hdr = " | ".join(f"r{k}" for k in range(2, chain_len + 1))
    for seed in sorted(by_seed):
        lines.append(f"## seed {seed}")
        lines.append("")
        lines.append(f"| metric | {round_hdr} |")
        lines.append("|--------|" + "----|" * (chain_len - 1))
        for key, label in metrics:
            cells = []
            for k in range(2, chain_len + 1):
                r = by_seed[seed].get(k)
                v = r.get(key) if r else None
                if isinstance(v, float):
                    cells.append(f"{v:.3f}")
                else:
                    cells.append("—" if v is None else str(v))
            lines.append(f"| {label} | " + " | ".join(cells) + " |")
        lines.append("")

    lines.append("## Cost totals")
    lines.append(f"  rounds: {len(rows)}")
    lines.append(f"  nominal: ${_cumulative_nominal(rows):.3f}")
    lines.append(f"  wallet:  ${sum(r.get('wallet_cost', 0.0) for r in rows):.3f}")
    return "\n".join(lines)


async def run_chains(
    seeds: list[int],
    chain_len: int,
    max_round: int,
    round1_root: Path,
    round1_pattern: str,
    out_dir: Path,
    B: float,
    n_docs: int,
    coupling: int,
    per_round_cap: float,
    total_cap_nominal: float,
    v2_from_round: int = 4,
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
    cumulative_nominal = _cumulative_nominal(rows)

    def _append(obj: dict) -> None:
        with chain_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(obj) + "\n")

    # Wave-major: all round2s, then round3s, ...
    for round_num in range(2, min(chain_len, max_round) + 1):
        for seed in seeds:
            seed_dir = out_dir / f"seed{seed}"
            round_dir = seed_dir / f"round{round_num}"
            round1_dir = round1_root / round1_pattern.format(seed=seed)

            if _is_round_complete(round_dir):
                print(f"[chain_m3] SKIP seed={seed} round{round_num} (complete)", flush=True)
                continue
            if cumulative_nominal >= total_cap_nominal:
                print(f"[chain_m3] NOMINAL CAP hit: ${cumulative_nominal:.3f} >= "
                      f"${total_cap_nominal:.2f}; stopping.", flush=True)
                _append({"event": "nominal_cap_hit", "cumulative_nominal": cumulative_nominal})
                return

            sources = chain_sources(round1_dir, seed_dir, round_num)
            incomplete = [s for s in sources if not _is_round_complete(s)]
            if incomplete:
                print(f"[chain_m3] seed={seed} round{round_num}: sources incomplete "
                      f"({incomplete[0]}); chain truncated here.", flush=True)
                continue

            inject = os.pathsep.join(str(s) for s in sources)
            # Prereg amendment §6.3: v1 (thin) notices through round3, v2
            # (structural-only, content-blind) from round4 — a uniform step
            # across all chains so a trajectory jump at r4 is attributable.
            level = "2" if round_num >= v2_from_round else "1"
            os.environ["HARNESS_INJECT_LEVEL"] = level
            print(f"[chain_m3] seed={seed} round{round_num} "
                  f"inject={len(sources)} sources level={level} "
                  f"cumulative_nominal=${cumulative_nominal:.3f}",
                  flush=True)
            t0 = time.monotonic()
            try:
                round_dir, meta, duration_s = await _run_one(
                    seed=seed, round_num=round_num, arm="chain",
                    out_dir=out_dir, B=B, n_docs=n_docs, coupling=coupling,
                    per_round_cap=per_round_cap, api_key=api_key, llm=llm,
                    inject_from=inject,  # pathsep-joined; apply_injection splits
                )
                row = _extract_row(seed, round_num, "chain", round_dir, meta, duration_s)
                row.update(_pathology_cols(round_dir))
                cumulative_nominal += row["nominal_cost"]
                _append(row)
                rows.append(row)
                print(f"[chain_m3] done seed={seed} round{round_num} "
                      f"solved={row['solved']} fc={row['failure_class']} "
                      f"rejected={row['spawn_rejected']} blind={row['p_blind_segments']} "
                      f"board={row['board_docs_covered']} nominal=${row['nominal_cost']:.3f}",
                      flush=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                _append({"event": "round_error", "seed": seed, "round": round_num,
                         "error": f"{type(exc).__name__}: {exc}",
                         "duration_s": round(time.monotonic() - t0, 1)})
                print(f"[chain_m3] ERROR seed={seed} round{round_num}: {exc}", flush=True)

    all_rows = _load_probe_rows(chain_path)
    (out_dir / "summary.md").write_text(
        _generate_summary(all_rows, chain_len), encoding="utf-8")
    print(f"[chain_m3] summary written to {out_dir / 'summary.md'}", flush=True)


def _main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(description="M3 chain crystallization driver")
    p.add_argument("--seeds", nargs="+", type=int,
                   default=[11, 13, 14, 15, 16, 17, 18, 19])
    p.add_argument("--chain-len", type=int, default=5,
                   help="total chain length incl. round1 (default 5)")
    p.add_argument("--max-round", type=int, default=None,
                   help="run waves only up to this round (e.g. 2 for the wave-1 gate)")
    p.add_argument("--round1-root",
                   default="packages/harness/tests/fixtures/p4_m2_baseline_2026-07-05")
    p.add_argument("--round1-pattern", default="seed{seed}_cf2")
    p.add_argument("--out-dir",
                   default="packages/harness/tests/fixtures/m3_chain_2026-07-05")
    p.add_argument("--B", type=float, default=0.40)
    p.add_argument("--n-docs", type=int, default=600)
    p.add_argument("--coupling", type=int, default=2)
    p.add_argument("--per-round-cap", type=float, default=0.55)
    p.add_argument("--total-cap-nominal", type=float, default=20.0)
    p.add_argument("--v2-from-round", type=int, default=4,
                   help="inject structural-only (v2) notices from this round on (default 4)")
    args = p.parse_args(argv)

    asyncio.run(run_chains(
        seeds=args.seeds,
        chain_len=args.chain_len,
        max_round=args.max_round if args.max_round else args.chain_len,
        round1_root=Path(args.round1_root),
        round1_pattern=args.round1_pattern,
        out_dir=Path(args.out_dir),
        B=args.B,
        n_docs=args.n_docs,
        coupling=args.coupling,
        per_round_cap=args.per_round_cap,
        total_cap_nominal=args.total_cap_nominal,
        v2_from_round=args.v2_from_round,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
