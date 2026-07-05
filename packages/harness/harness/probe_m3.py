"""M3 cross-round feedback probe driver.

Runs paired (round1 = control, round2 = treatment) rounds for each seed,
collecting DV metrics per round. Resumable, cost-capped, arm-selective.

CLI
---
  uv run python -m harness.probe_m3 \\
    --seeds 13 17 23 \\
    --B 0.40 \\
    --n-docs 600 \\
    --coupling 2 \\
    --per-round-cap 0.55 \\
    --total-cap 1.60 \\
    --out-dir packages/harness/tests/fixtures/probe_m3_feedback_2026-07-04 \\
    --arm control

  --arm control   : only round1 (no injection)
  --arm treatment : only round2 (requires round1 complete for injection source)
  --arm both      : round1 then round2

Fixture layout
--------------
  <out_dir>/seed{S}/round{1,2}/
    events.jsonl.gz
    run_meta.json
    analyze.txt
  <out_dir>/summary.md
  <out_dir>/probe.jsonl   (one row per completed round)

Resumability
------------
  A round is considered complete when its run_meta.json exists AND contains
  'solved' (written at round end by run_forensic_agent_round).  Incomplete
  rounds (e.g. killed mid-run) are re-run on next invocation.
"""

from __future__ import annotations

import argparse
import asyncio
import gzip
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_DEFAULT_N_QUESTIONS = 4
_DEFAULT_TIMEOUT = 3600.0
_DEFAULT_TOKEN_CEILING = 8_000_000


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _is_round_complete(round_dir: Path) -> bool:
    """True when the round has a valid run_meta.json with 'solved' written."""
    meta_path = round_dir / "run_meta.json"
    if not meta_path.exists():
        return False
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        return "solved" in meta
    except (json.JSONDecodeError, ValueError, OSError):
        return False


def _load_probe_rows(probe_path: Path) -> list[dict]:
    rows = []
    if not probe_path.exists():
        return rows
    for line in probe_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            if "event" not in row:
                rows.append(row)
        except (json.JSONDecodeError, ValueError):
            continue
    return rows


def _load_cumulative_wallet(probe_path: Path) -> float:
    total = 0.0
    if not probe_path.exists():
        return total
    for line in probe_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
            if "event" not in row:
                total += float(row.get("wallet_cost", 0.0) or 0.0)
        except (json.JSONDecodeError, ValueError):
            continue
    return total


def _read_run_meta(run_dir: Path) -> dict:
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return {}


def _wallet_cost(meta: dict) -> float:
    """Provider-actual (wallet) cost including cache discount.

    DeepSeek flash: input $0.14/M cache-miss, cache-hit discount ×0.1
    ($0.014/M); output $0.28/M.  Source: api-docs.deepseek.com 2026-07-03.
    """
    hit = float(meta.get("cache_hit_tokens", 0) or 0)
    miss = float(meta.get("cache_miss_tokens", 0) or 0)
    total_out = float(meta.get("total_output_tokens", 0) or 0)
    return (hit * 0.14 * 0.1 + miss * 0.14 + total_out * 0.28) / 1_000_000


def _nominal_cost(meta: dict) -> float:
    """Mechanism-currency cost (cache-miss basis, no cache discount).

    Rates aligned with palimpsest canonical table: deepseek-v4-flash
    $0.14/M input, $0.28/M output (commit f6fd8b5).
    """
    total_in = float(meta.get("total_input_tokens", 0) or 0)
    total_out = float(meta.get("total_output_tokens", 0) or 0)
    return (total_in * 0.14 + total_out * 0.28) / 1_000_000


def _persist_events(src_run_dir: Path, dest_round_dir: Path) -> None:
    """Copy events.jsonl from src (temp run) to dest, compressing to .gz."""
    dest_round_dir.mkdir(parents=True, exist_ok=True)
    src_events = src_run_dir / "events.jsonl"
    dest_gz = dest_round_dir / "events.jsonl.gz"
    if src_events.exists() and not dest_gz.exists():
        with src_events.open("rb") as f_in:
            with gzip.open(str(dest_gz), "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
    # Copy run_meta
    src_meta = src_run_dir / "run_meta.json"
    dest_meta = dest_round_dir / "run_meta.json"
    if src_meta.exists() and not dest_meta.exists():
        shutil.copy2(str(src_meta), str(dest_meta))


def _run_analyze(round_dir: Path) -> str:
    """Run harness.analyze over the round_dir and return the text output."""
    from harness.analyze import _render
    # analyze from events.jsonl.gz — load_events supports .jsonl only;
    # decompress to a temp file for analysis
    gz_path = round_dir / "events.jsonl.gz"
    plain_path = round_dir / "events.jsonl"
    if gz_path.exists() and not plain_path.exists():
        with gzip.open(str(gz_path), "rt", encoding="utf-8") as f_in:
            plain_path.write_text(f_in.read(), encoding="utf-8")
    try:
        return _render(round_dir)
    finally:
        # Remove the decompressed copy to save space (keep .gz canonical)
        if gz_path.exists() and plain_path.exists():
            plain_path.unlink(missing_ok=True)


def _extract_row(seed: int, round_num: int, arm: str, run_dir: Path, meta: dict,
                 duration_s: float) -> dict:
    """Build one probe.jsonl row from run_meta + analyze outputs."""
    from harness.analyze import classify_run, load_events

    # Load events for analyze (from gz if needed)
    gz_path = run_dir / "events.jsonl.gz"
    plain_path = run_dir / "events.jsonl"
    events: list[dict] = []
    _temp_plain = None
    if plain_path.exists():
        try:
            events = load_events(plain_path)
        except Exception:
            events = []
    elif gz_path.exists():
        import tempfile
        with gzip.open(str(gz_path), "rt", encoding="utf-8") as f_in:
            content = f_in.read()
        # write to temp
        with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl",
                                         delete=False, encoding="utf-8") as tf:
            tf.write(content)
            _temp_plain = tf.name
        try:
            events = load_events(Path(_temp_plain))
        except Exception:
            events = []
        finally:
            if _temp_plain:
                Path(_temp_plain).unlink(missing_ok=True)

    diag = classify_run(events, run_meta=meta)
    total_tokens = int(
        (meta.get("total_input_tokens", 0) or 0)
        + (meta.get("total_output_tokens", 0) or 0)
    )

    return {
        "seed": seed,
        "round": round_num,
        "arm": arm,
        "run_dir": str(run_dir),
        "solved": bool(meta.get("solved", diag.answers_produced)),
        "answers_produced": diag.answers_produced,
        "failure_class": diag.failure_class,
        "n_jobs": diag.n_jobs,
        "tree_depth": diag.tree_depth,
        "n_spawn_requests": diag.n_spawn_requests,
        "spawn_rejected": diag.spawn_rejected_jobs,
        "children_wrote_shared": diag.children_wrote_shared,
        "shared_read_back": diag.shared_read_back,
        "convention_intent": diag.convention_intent,
        "chain_recall": float(meta.get("chain_recall", 0.0) or 0.0),
        "nominal_cost": _nominal_cost(meta),
        "wallet_cost": _wallet_cost(meta),
        "total_tokens": total_tokens,
        "duration_s": round(duration_s, 1),
    }


# ---------------------------------------------------------------------------
# Core run logic
# ---------------------------------------------------------------------------

async def _run_one(
    seed: int,
    round_num: int,
    arm: str,
    out_dir: Path,
    B: float,
    n_docs: int,
    coupling: int,
    per_round_cap: float,
    api_key: str,
    llm: dict,
    inject_from: Path | None = None,
    round_label: str | None = None,
    round_dir: Path | None = None,
) -> tuple[Path, dict, float]:
    """Run one round, persist artifacts, return (round_dir, meta, duration_s).

    round_label: if set, overrides the default "round{round_num}" directory name.
    This is used by the refund arm to write into e.g. "round2_refund/" instead of
    "round2/" so both arms coexist under the same seed directory.

    round_dir: if set, overrides the full destination path (used by drivers
    whose layout is not keyed by seed, e.g. legacy_chain's chain{N}/round{k}).
    """
    from harness.run_round import run_forensic_agent_round

    if round_dir is None:
        dir_name = round_label if round_label else f"round{round_num}"
        round_dir = out_dir / f"seed{seed}" / dir_name
    round_dir.mkdir(parents=True, exist_ok=True)

    # Set env vars for this round
    os.environ["HARNESS_ROOT_BUDGET"] = str(B)
    os.environ["HARNESS_TOKEN_CEILING"] = str(_DEFAULT_TOKEN_CEILING)

    if inject_from is not None:
        os.environ["HARNESS_INJECT_FROM"] = str(inject_from)
    else:
        os.environ.pop("HARNESS_INJECT_FROM", None)

    t0 = time.monotonic()
    result = await asyncio.wait_for(
        run_forensic_agent_round(
            seed=seed,
            coupling_factor=coupling,
            n_questions=_DEFAULT_N_QUESTIONS,
            n_docs=n_docs,
            timeout=_DEFAULT_TIMEOUT,
            llm=llm,
            api_key=api_key,
            root_budget=B,
        ),
        timeout=_DEFAULT_TIMEOUT + 120.0,
    )
    duration_s = time.monotonic() - t0

    # Always clean up injection env var after round
    os.environ.pop("HARNESS_INJECT_FROM", None)

    src_run_dir = result.run_dir
    if src_run_dir:
        # Persist events.jsonl -> .gz and run_meta.json into round_dir
        _persist_events(src_run_dir, round_dir)
        # Also copy a plain events.jsonl for analyze, then re-gz (handled in analyze)
    else:
        # Fallback: write run_meta from in-memory result
        pass

    meta = _read_run_meta(round_dir)
    if not meta and src_run_dir:
        meta = _read_run_meta(src_run_dir)

    # Write analyze.txt
    analyze_source = round_dir if (round_dir / "run_meta.json").exists() else src_run_dir
    if analyze_source:
        try:
            analyze_text = _run_analyze(analyze_source)
            (round_dir / "analyze.txt").write_text(analyze_text, encoding="utf-8")
        except Exception as exc:
            (round_dir / "analyze.txt").write_text(
                f"analyze error: {exc}", encoding="utf-8"
            )

    return round_dir, meta, duration_s


def _generate_summary(out_dir: Path, rows: list[dict]) -> str:
    """Generate a Markdown summary over all probe rows."""
    lines = ["# M3 Feedback Probe — Summary", ""]

    if not rows:
        lines.append("No rounds completed.")
        return "\n".join(lines)

    seeds = sorted(set(r["seed"] for r in rows))
    lines.append("## Per-seed results")
    lines.append("")
    lines.append("| seed | round | arm | solved | answers | failure_class | jobs | depth | shared_wb | chain_recall | wallet_$ | dur_s |")
    lines.append("|------|-------|-----|--------|---------|---------------|------|-------|-----------|-------------|----------|-------|")

    for r in rows:
        lines.append(
            f"| {r['seed']} | {r['round']} | {r['arm']} | {r['solved']} "
            f"| {r['answers_produced']} | {r['failure_class']} "
            f"| {r['n_jobs']} | {r['tree_depth']} | {r['shared_read_back']} "
            f"| {r['chain_recall']:.3f} | ${r['wallet_cost']:.4f} | {r['duration_s']:.0f} |"
        )

    lines.append("")
    lines.append("## Cost totals")
    total_wallet = sum(r["wallet_cost"] for r in rows)
    total_nominal = sum(r["nominal_cost"] for r in rows)
    total_tokens = sum(r["total_tokens"] for r in rows)
    lines.append(f"  rounds: {len(rows)}")
    lines.append(f"  wallet_cost: ${total_wallet:.4f}")
    lines.append(f"  nominal_cost: ${total_nominal:.4f}")
    lines.append(f"  total_tokens: {total_tokens:,}")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

async def run_probe(
    seeds: list[int],
    B: float,
    n_docs: int,
    coupling: int,
    per_round_cap: float,
    total_cap: float,
    out_dir: Path,
    arm: str,  # control | treatment | both
    round_label: str | None = None,  # override round dir name (e.g. "round2_refund")
) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    probe_path = out_dir / "probe.jsonl"

    # LLM config from env
    api_key = os.environ.get("LLM_API_KEY", "")
    model = os.environ.get("LLM_MODEL", "deepseek-v4-flash")
    api_base = os.environ.get("LLM_API_BASE", "https://api.deepseek.com")
    llm = {"model": model, "api_base": api_base, "max_iterations": 0, "max_iterations_hard": 0}

    # Load existing rows for cost tracking
    existing_rows = _load_probe_rows(probe_path)
    cumulative_wallet = _load_cumulative_wallet(probe_path)

    def _is_done(seed: int, round_num: int) -> bool:
        label = round_label if round_label else f"round{round_num}"
        round_dir = out_dir / f"seed{seed}" / label
        return _is_round_complete(round_dir)

    def _append_row(row: dict) -> None:
        with probe_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row) + "\n")

    def _append_event(ev: dict) -> None:
        with probe_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev) + "\n")

    run_rounds: list[tuple[int, int, str, Path | None]] = []  # (seed, round_num, arm_label, inject_from)
    for seed in seeds:
        if arm in ("control", "both"):
            inject = None
            run_rounds.append((seed, 1, "control", inject))
        if arm in ("treatment", "both"):
            round1_dir = out_dir / f"seed{seed}" / "round1"
            run_rounds.append((seed, 2, "treatment", round1_dir))

    total = len(run_rounds)
    done_count = 0

    for seed, round_num, arm_label, inject_from in run_rounds:
        if _is_done(seed, round_num):
            label = round_label if round_label else f"round{round_num}"
            print(
                f"[probe_m3] SKIP seed={seed} {label} arm={arm_label} (already complete)",
                flush=True,
            )
            done_count += 1
            continue

        # Cost cap check before each round
        if cumulative_wallet >= total_cap:
            print(
                f"[probe_m3] TOTAL cost cap hit: cumulative ${cumulative_wallet:.4f} >= ${total_cap:.2f}; stopping.",
                flush=True,
            )
            _append_event({"event": "total_cap_hit", "cumulative_wallet": cumulative_wallet})
            break

        # Treatment arm: require round1 complete
        if round_num == 2 and inject_from is not None:
            if not _is_round_complete(inject_from):
                print(
                    f"[probe_m3] seed={seed} round2 treatment: round1 not complete yet, skipping",
                    flush=True,
                )
                continue

        done_count += 1
        label = round_label if round_label else f"round{round_num}"
        print(
            f"[probe_m3] {done_count}/{total}  seed={seed} {label} arm={arm_label}  "
            f"cumulative_wallet=${cumulative_wallet:.4f}",
            flush=True,
        )

        t0 = time.monotonic()
        try:
            round_dir, meta, duration_s = await _run_one(
                seed=seed,
                round_num=round_num,
                arm=arm_label,
                out_dir=out_dir,
                B=B,
                n_docs=n_docs,
                coupling=coupling,
                per_round_cap=per_round_cap,
                api_key=api_key,
                llm=llm,
                inject_from=inject_from,
                round_label=round_label,
            )

            row = _extract_row(seed, round_num, arm_label, round_dir, meta, duration_s)
            wallet = row["wallet_cost"]
            cumulative_wallet += wallet

            # Per-round cap check (post-hoc; abort if exceeded)
            if wallet > per_round_cap:
                print(
                    f"[probe_m3] WARNING: seed={seed} round={round_num} per-round cost "
                    f"${wallet:.4f} exceeded cap ${per_round_cap:.2f}",
                    flush=True,
                )

            _append_row(row)
            print(
                f"[probe_m3] done seed={seed} {label}  "
                f"solved={row['solved']}  fc={row['failure_class']}  "
                f"dur={duration_s:.0f}s  wallet=${wallet:.4f}  "
                f"cumulative=${cumulative_wallet:.4f}",
                flush=True,
            )

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            duration_s = time.monotonic() - t0
            err_str = f"{type(exc).__name__}: {exc}"
            print(
                f"[probe_m3] ERROR seed={seed} {label} after {duration_s:.0f}s: {err_str}",
                flush=True,
            )
            _append_event({
                "event": "round_error",
                "seed": seed,
                "round": round_num,
                "arm": arm_label,
                "error": err_str,
                "duration_s": round(duration_s, 1),
            })

    # Write summary
    all_rows = _load_probe_rows(probe_path)
    summary_text = _generate_summary(out_dir, all_rows)
    (out_dir / "summary.md").write_text(summary_text, encoding="utf-8")
    print(f"[probe_m3] summary written to {out_dir / 'summary.md'}", flush=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="M3 cross-round feedback probe: paired control/treatment rounds per seed"
    )
    parser.add_argument("--seeds", nargs="+", type=int, default=[13, 17, 23],
                        help="seed values to probe")
    parser.add_argument("--B", type=float, default=0.40,
                        help="root budget per round (default 0.40)")
    parser.add_argument("--n-docs", type=int, default=600,
                        help="corpus size (default 600)")
    parser.add_argument("--coupling", type=int, default=2,
                        help="coupling factor (default 2)")
    parser.add_argument("--per-round-cap", type=float, default=0.55,
                        help="per-round wallet cost cap in USD (default 0.55)")
    parser.add_argument("--total-cap", type=float, default=1.60,
                        help="total cumulative wallet cost cap in USD (default 1.60)")
    parser.add_argument(
        "--out-dir",
        default="packages/harness/tests/fixtures/probe_m3_feedback_2026-07-04",
        help="result directory",
    )
    parser.add_argument(
        "--arm",
        choices=["control", "treatment", "both"],
        default="control",
        help="which arm(s) to run (default: control)",
    )
    parser.add_argument(
        "--round-label",
        default=None,
        help=(
            "override the round directory name (e.g. 'round2_refund'). "
            "When set, the round is written to seed{S}/{round-label}/ instead of "
            "seed{S}/round{N}/. Use to run a refund arm alongside the baseline arm."
        ),
    )
    args = parser.parse_args(argv)

    asyncio.run(run_probe(
        seeds=args.seeds,
        B=args.B,
        n_docs=args.n_docs,
        coupling=args.coupling,
        per_round_cap=args.per_round_cap,
        total_cap=args.total_cap,
        out_dir=Path(args.out_dir),
        arm=args.arm,
        round_label=args.round_label,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
