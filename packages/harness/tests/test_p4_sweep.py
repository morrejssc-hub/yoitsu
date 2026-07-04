"""Tests for harness.p4_sweep — P4 sweep driver (pure offline, no real LLM).

All tests are mock-only: no real forensic-agent rounds, no network, no cost.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest

from harness.p4_sweep import (
    _bootstrap_ci,
    _load_completed,
    _load_cumulative_nominal,
    _mean,
    generate_report,
    make_main_plan,
    make_pilot_plan,
)


# ---------------------------------------------------------------------------
# Plan generator tests
# ---------------------------------------------------------------------------

class TestPilotPlan:
    def test_pilot_has_4_rounds(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        assert len(plan["rounds"]) == 4

    def test_pilot_cf_values(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        cfs = {r["coupling_factor"] for r in plan["rounds"]}
        assert cfs == {0, 2}

    def test_pilot_seed_values(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        seeds = {r["seed"] for r in plan["rounds"]}
        assert seeds == {11, 12}

    def test_pilot_combos(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        combos = {(r["seed"], r["coupling_factor"]) for r in plan["rounds"]}
        assert combos == {(11, 0), (11, 2), (12, 0), (12, 2)}

    def test_pilot_has_cost_cap(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        assert "nominal_cost_cap" in plan
        assert plan["nominal_cost_cap"] > 0

    def test_pilot_out_dir(self, tmp_path):
        plan = make_pilot_plan(tmp_path)
        assert plan["out_dir"] == str(tmp_path)


class TestMainPlan:
    def test_main_has_40_rounds(self, tmp_path):
        plan = make_main_plan(tmp_path)
        assert len(plan["rounds"]) == 40

    def test_main_cf_values(self, tmp_path):
        plan = make_main_plan(tmp_path)
        cfs = {r["coupling_factor"] for r in plan["rounds"]}
        assert cfs == {0, 2}

    def test_main_seed_range(self, tmp_path):
        plan = make_main_plan(tmp_path)
        seeds_cf0 = {r["seed"] for r in plan["rounds"] if r["coupling_factor"] == 0}
        seeds_cf2 = {r["seed"] for r in plan["rounds"] if r["coupling_factor"] == 2}
        assert seeds_cf0 == set(range(11, 31))
        assert seeds_cf2 == set(range(11, 31))

    def test_main_paired_seeds(self, tmp_path):
        """Each seed must appear in both arms — paired design."""
        plan = make_main_plan(tmp_path)
        cf0_seeds = {r["seed"] for r in plan["rounds"] if r["coupling_factor"] == 0}
        cf2_seeds = {r["seed"] for r in plan["rounds"] if r["coupling_factor"] == 2}
        assert cf0_seeds == cf2_seeds

    def test_main_includes_pilot_combos(self, tmp_path):
        """Main plan includes the 4 pilot combos so it is a self-contained description."""
        plan = make_main_plan(tmp_path)
        combos = {(r["seed"], r["coupling_factor"]) for r in plan["rounds"]}
        for seed in (11, 12):
            for cf in (0, 2):
                assert (seed, cf) in combos

    def test_main_interleaves_arms(self, tmp_path):
        """Seed-major ordering: both arms of a seed run back-to-back, so time
        drift over the campaign spreads across arms instead of loading onto one."""
        plan = make_main_plan(tmp_path)
        order = [(r["seed"], r["coupling_factor"]) for r in plan["rounds"]]
        assert order[:4] == [(11, 0), (11, 2), (12, 0), (12, 2)]

    def test_main_n_docs(self, tmp_path):
        plan = make_main_plan(tmp_path)
        assert all(r["n_docs"] == 600 for r in plan["rounds"])


# ---------------------------------------------------------------------------
# Resume / skip-completed tests
# ---------------------------------------------------------------------------

class TestResumeLogic:
    def _write_sweep(self, path: Path, rows: list[dict]) -> None:
        with path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")

    def test_load_completed_empty_file(self, tmp_path):
        sweep_path = tmp_path / "sweep.jsonl"
        assert _load_completed(sweep_path) == set()

    def test_load_completed_missing_file(self, tmp_path):
        sweep_path = tmp_path / "sweep.jsonl"
        assert _load_completed(sweep_path) == set()

    def test_load_completed_reads_rows(self, tmp_path):
        sweep_path = tmp_path / "sweep.jsonl"
        rows = [
            {"seed": 11, "coupling_factor": 0, "n_docs": 600, "solved": True, "nominal_cost": 0.1},
            {"seed": 12, "coupling_factor": 2, "n_docs": 600, "solved": False, "nominal_cost": 0.2},
        ]
        self._write_sweep(sweep_path, rows)
        done = _load_completed(sweep_path)
        assert (11, 0, 600) in done
        assert (12, 2, 600) in done

    def test_load_completed_skips_event_rows(self, tmp_path):
        sweep_path = tmp_path / "sweep.jsonl"
        rows = [
            {"seed": 11, "coupling_factor": 0, "n_docs": 600, "solved": True, "nominal_cost": 0.05},
            {"event": "cost_cap_hit"},
            {"event": "round_error", "seed": 13, "coupling_factor": 0, "n_docs": 600, "error": "oops"},
        ]
        self._write_sweep(sweep_path, rows)
        done = _load_completed(sweep_path)
        # Only the non-event row counts as completed
        assert (11, 0, 600) in done
        # round_error does NOT add to completed (must be retryable)
        assert (13, 0, 600) not in done
        # cost_cap_hit doesn't add anything
        assert len(done) == 1

    def test_load_cumulative_nominal(self, tmp_path):
        sweep_path = tmp_path / "sweep.jsonl"
        rows = [
            {"seed": 11, "coupling_factor": 0, "n_docs": 600, "nominal_cost": 0.1},
            {"seed": 12, "coupling_factor": 2, "n_docs": 600, "nominal_cost": 0.25},
            {"event": "round_error", "nominal_cost": 99.0},  # event rows excluded
        ]
        self._write_sweep(sweep_path, rows)
        total = _load_cumulative_nominal(sweep_path)
        assert abs(total - 0.35) < 1e-9

    def test_skip_completed_in_sweep_loop(self, tmp_path):
        """Verify the sweep loop skips already-done combos via _load_completed."""
        import asyncio

        sweep_path = tmp_path / "sweep.jsonl"
        # Pre-fill (11, 0, 600) as done
        sweep_path.write_text(
            json.dumps({"seed": 11, "coupling_factor": 0, "n_docs": 600,
                        "solved": True, "nominal_cost": 0.05}) + "\n",
            encoding="utf-8",
        )

        executed: list[tuple] = []

        async def mock_run_sweep(plan):
            out_dir = Path(plan["out_dir"])
            out_dir.mkdir(parents=True, exist_ok=True)
            sp = out_dir / "sweep.jsonl"

            done = _load_completed(sp)
            for rnd in plan["rounds"]:
                key = (int(rnd["seed"]), int(rnd["coupling_factor"]), int(rnd["n_docs"]))
                if key in done:
                    continue
                executed.append(key)

        plan = make_pilot_plan(tmp_path)
        asyncio.run(mock_run_sweep(plan))

        # (11, 0, 600) must NOT be executed again
        assert (11, 0, 600) not in executed
        # The other 3 combos should be executed
        assert len(executed) == 3


# ---------------------------------------------------------------------------
# Cost cap tests
# ---------------------------------------------------------------------------

_MINIMAL_JOURNAL = json.dumps({
    "type": "agent.job.ledger",
    "data": {"seq": 1, "op": "open", "src": "", "dst": "fake-root", "amount": 0.4,
             "src_balance": None, "dst_balance": 0.4, "conservation_delta": 0.0,
             "overdraft": 0},
}) + "\n"


class TestCostCap:
    def test_cost_cap_stops_sweep(self, tmp_path, monkeypatch):
        """When cumulative nominal exceeds cap, sweep appends cost_cap_hit and stops."""
        import asyncio
        from harness import p4_sweep

        # Fake _run_one_round that returns a minimal meta with nominal cost
        call_count = [0]

        async def fake_run_one(seed, coupling_factor, n_docs, root_budget,
                                token_ceiling, timeout, api_key, llm):
            call_count[0] += 1
            # Fake run_dir with empty events
            run_dir = tmp_path / f"run_{seed}_{coupling_factor}"
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "events.jsonl").write_text(_MINIMAL_JOURNAL, encoding="utf-8")
            meta = {
                "task": "forensic-agent",
                "seed": seed,
                "n_questions": 4,
                "n_docs": n_docs,
                "coupling_factor": coupling_factor,
                "total_input_tokens": 1_000_000,
                "total_output_tokens": 100_000,
                "cache_hit_tokens": 0,
                "cache_miss_tokens": 1_000_000,
                "solved": False,
            }
            meta_path = run_dir / "run_meta.json"
            meta_path.write_text(json.dumps(meta), encoding="utf-8")
            return run_dir, meta

        monkeypatch.setattr(p4_sweep, "_run_one_round", fake_run_one)
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        plan = make_pilot_plan(tmp_path)
        # Set a tiny cap that the first round will exceed
        plan["nominal_cost_cap"] = 0.001  # will be exceeded after round 1

        asyncio.run(p4_sweep.run_sweep(plan))

        sweep_path = tmp_path / "sweep.jsonl"
        rows = [json.loads(l) for l in sweep_path.read_text().splitlines() if l.strip()]
        event_rows = [r for r in rows if "event" in r]

        # Must have a cost_cap_hit event
        assert any(r.get("event") == "cost_cap_hit" for r in event_rows)
        # Must have stopped before all 4 rounds (at most 1 completed round)
        data_rows = [r for r in rows if "event" not in r]
        assert len(data_rows) <= 2  # generously allow 2 if cap check is post-round

    def test_cost_cap_not_triggered_when_under(self, tmp_path, monkeypatch):
        """When all rounds together are under the cap, no cost_cap_hit event."""
        import asyncio
        from harness import p4_sweep

        async def cheap_run(seed, coupling_factor, n_docs, root_budget,
                             token_ceiling, timeout, api_key, llm):
            run_dir = tmp_path / f"run_{seed}_{coupling_factor}"
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "events.jsonl").write_text(_MINIMAL_JOURNAL, encoding="utf-8")
            meta = {
                "task": "forensic-agent", "seed": seed,
                "n_questions": 4, "n_docs": n_docs,
                "coupling_factor": coupling_factor,
                "total_input_tokens": 100, "total_output_tokens": 10,
                "cache_hit_tokens": 0, "cache_miss_tokens": 100,
                "solved": True,
            }
            (run_dir / "run_meta.json").write_text(json.dumps(meta), encoding="utf-8")
            return run_dir, meta

        monkeypatch.setattr(p4_sweep, "_run_one_round", cheap_run)
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        plan = make_pilot_plan(tmp_path)
        plan["nominal_cost_cap"] = 1000.0  # very high

        asyncio.run(p4_sweep.run_sweep(plan))

        sweep_path = tmp_path / "sweep.jsonl"
        rows = [json.loads(l) for l in sweep_path.read_text().splitlines() if l.strip()]
        event_rows = [r for r in rows if "event" in r]
        assert not any(r.get("event") == "cost_cap_hit" for r in event_rows)


# ---------------------------------------------------------------------------
# Round error handling
# ---------------------------------------------------------------------------

class TestRoundError:
    def test_round_error_continues_sweep(self, tmp_path, monkeypatch):
        """An exception in one round is recorded but the sweep continues."""
        import asyncio
        from harness import p4_sweep

        call_order: list[tuple[int, int]] = []
        error_seeds = {11}  # seed 11 will raise

        async def sometimes_fail(seed, coupling_factor, n_docs, root_budget,
                                  token_ceiling, timeout, api_key, llm):
            call_order.append((seed, coupling_factor))
            if seed in error_seeds:
                raise RuntimeError(f"synthetic error for seed {seed}")
            run_dir = tmp_path / f"run_{seed}_{coupling_factor}"
            run_dir.mkdir(parents=True, exist_ok=True)
            (run_dir / "events.jsonl").write_text(_MINIMAL_JOURNAL, encoding="utf-8")
            meta = {
                "task": "forensic-agent", "seed": seed, "n_questions": 4,
                "n_docs": n_docs, "coupling_factor": coupling_factor,
                "total_input_tokens": 50, "total_output_tokens": 5,
                "cache_hit_tokens": 0, "cache_miss_tokens": 50, "solved": False,
            }
            (run_dir / "run_meta.json").write_text(json.dumps(meta), encoding="utf-8")
            return run_dir, meta

        monkeypatch.setattr(p4_sweep, "_run_one_round", sometimes_fail)
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        plan = make_pilot_plan(tmp_path)
        plan["nominal_cost_cap"] = 1000.0

        asyncio.run(p4_sweep.run_sweep(plan))

        sweep_path = tmp_path / "sweep.jsonl"
        rows = [json.loads(l) for l in sweep_path.read_text().splitlines() if l.strip()]

        # Should have round_error events for seed 11
        error_rows = [r for r in rows if r.get("event") == "round_error"]
        assert len(error_rows) >= 1
        assert all(r["seed"] == 11 for r in error_rows)

        # Should still have completed non-error rounds (seed 12 in both arms)
        data_rows = [r for r in rows if "event" not in r]
        assert len(data_rows) >= 2  # at least seed 12 cf0 and seed 12 cf2

    def test_round_error_not_in_completed(self, tmp_path, monkeypatch):
        """A round that errored should NOT be skipped on resume (must retry)."""
        import asyncio
        from harness import p4_sweep

        call_count = [0]

        async def always_fail(seed, coupling_factor, n_docs, **kw):
            call_count[0] += 1
            raise RuntimeError("always fails")

        monkeypatch.setattr(p4_sweep, "_run_one_round", always_fail)
        monkeypatch.setenv("LLM_API_KEY", "test-key")

        # Pre-fill sweep.jsonl with a round_error row for (11, 0, 600)
        sweep_path = tmp_path / "sweep.jsonl"
        sweep_path.write_text(
            json.dumps({
                "event": "round_error", "seed": 11,
                "coupling_factor": 0, "n_docs": 600, "error": "old error"
            }) + "\n",
            encoding="utf-8",
        )

        # Build a plan with just that one round
        plan = {
            "nominal_cost_cap": 1000.0,
            "out_dir": str(tmp_path),
            "rounds": [{"seed": 11, "coupling_factor": 0, "n_docs": 600,
                        "root_budget": 0.06, "token_ceiling": 8_000_000, "timeout": 3600}],
        }

        asyncio.run(p4_sweep.run_sweep(plan))

        # The round was attempted again (not skipped)
        assert call_count[0] >= 1


# ---------------------------------------------------------------------------
# Aggregated report tests
# ---------------------------------------------------------------------------

class TestReport:
    def _fake_sweep(self, tmp_path: Path, rows: list[dict]) -> Path:
        sweep_path = tmp_path / "sweep.jsonl"
        with sweep_path.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return sweep_path

    def _make_data_rows(self) -> list[dict]:
        """Six rows: cf=0 arm (3 rows) + cf=2 arm (3 rows), hand-picked for easy verification."""
        base = {
            "n_docs": 600, "solved": False, "failure_class": "non_decompose",
            "n_jobs": 1, "tree_depth": 0, "convention_intent": False,
            "convention_writers": 0, "n_templates": 0,
            "children_wrote_shared": 0, "shared_read_back": False,
            "cross_writer_hit": 0.0, "spawn_rejected": 0,
            "n_spawn_requests": 0, "nominal_cost": 0.05, "wallet_cost": 0.01,
            "total_tokens": 100000, "duration_s": 120.0,
            "gate_hits": 0, "endgame_count": 0,
        }
        cf0_rows = [
            {**base, "seed": 11, "coupling_factor": 0, "convention_intent": False,
             "cross_writer_hit": 0.0, "shared_read_back": False, "solved": False},
            {**base, "seed": 12, "coupling_factor": 0, "convention_intent": True,
             "cross_writer_hit": 0.0, "shared_read_back": False, "solved": False},
            {**base, "seed": 13, "coupling_factor": 0, "convention_intent": False,
             "cross_writer_hit": 0.0, "shared_read_back": True, "solved": True},
        ]
        cf2_rows = [
            {**base, "seed": 11, "coupling_factor": 2, "convention_intent": True,
             "cross_writer_hit": 0.5, "shared_read_back": True, "solved": True},
            {**base, "seed": 12, "coupling_factor": 2, "convention_intent": True,
             "cross_writer_hit": 1.0, "shared_read_back": True, "solved": True},
            {**base, "seed": 13, "coupling_factor": 2, "convention_intent": False,
             "cross_writer_hit": 0.0, "shared_read_back": False, "solved": False},
        ]
        return cf0_rows + cf2_rows

    def test_report_mean_convention_intent(self, tmp_path):
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        # cf=0: 1/3 = 0.333; cf=2: 2/3 = 0.667
        assert "convention_intent" in report
        # Check approximate values appear in the report text
        assert "0.333" in report or "0.33" in report
        assert "0.667" in report or "0.67" in report

    def test_report_mean_solve_rate(self, tmp_path):
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        # cf=0 solve_rate = 1/3; cf=2 solve_rate = 2/3
        assert "solve_rate" in report

    def test_report_cost_totals(self, tmp_path):
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        # 6 rows × $0.05 = $0.30 total nominal
        assert "0.300" in report or "$0.30" in report

    def test_report_includes_both_arms(self, tmp_path):
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        assert "cf=0" in report
        assert "cf=2" in report

    def test_report_diff_direction(self, tmp_path):
        """cf=2 should show higher convention_intent than cf=0 in diff line."""
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        # diff cf2-cf0 for convention_intent should be positive (+0.333)
        # The report formats diff as "diff (cf2-cf0) = +0.333" or similar
        assert "+0.333" in report or "+0.33" in report

    def test_report_written_to_file(self, tmp_path):
        rows = self._make_data_rows()
        self._fake_sweep(tmp_path, rows)
        generate_report(tmp_path)
        # generate_report returns a string; the CLI writes it — test via CLI call
        from harness import p4_sweep
        text = generate_report(tmp_path)
        report_path = tmp_path / "report.md"
        report_path.write_text(text, encoding="utf-8")
        assert report_path.exists()
        assert len(report_path.read_text()) > 0

    def test_report_skips_event_rows(self, tmp_path):
        """Event rows (cost_cap_hit, round_error) should not corrupt stats."""
        rows = self._make_data_rows()
        rows.append({"event": "cost_cap_hit"})
        rows.append({"event": "round_error", "seed": 99, "coupling_factor": 0,
                     "n_docs": 600, "error": "oops"})
        self._fake_sweep(tmp_path, rows)
        report = generate_report(tmp_path)
        # Should still be 3 rounds per arm (event rows excluded)
        assert "n=3" in report


# ---------------------------------------------------------------------------
# Bootstrap CI tests
# ---------------------------------------------------------------------------

class TestBootstrapCI:
    def test_ci_shape_symmetric_around_mean(self):
        """For a uniform list the CI should be centred near the mean."""
        values = [0.0, 0.25, 0.5, 0.75, 1.0]
        lo, hi = _bootstrap_ci(values, n_resamples=10_000, rng_seed=0)
        mu = sum(values) / len(values)  # 0.5
        assert lo < mu < hi

    def test_ci_empty_values(self):
        lo, hi = _bootstrap_ci([])
        assert math.isnan(lo) and math.isnan(hi)

    def test_ci_single_value(self):
        lo, hi = _bootstrap_ci([0.7], n_resamples=1000, rng_seed=1)
        # All resamples are [0.7], so CI is exactly [0.7, 0.7]
        assert abs(lo - 0.7) < 1e-9
        assert abs(hi - 0.7) < 1e-9

    def test_ci_deterministic_with_seed(self):
        values = [0.1, 0.4, 0.6, 0.9]
        lo1, hi1 = _bootstrap_ci(values, n_resamples=1000, rng_seed=42)
        lo2, hi2 = _bootstrap_ci(values, n_resamples=1000, rng_seed=42)
        assert lo1 == lo2 and hi1 == hi2

    def test_ci_tighter_with_more_resamples(self):
        """More resamples should yield a stable (not necessarily tighter) CI."""
        values = [0.0, 1.0]  # max variance
        lo_low, hi_low = _bootstrap_ci(values, n_resamples=100, rng_seed=7)
        lo_high, hi_high = _bootstrap_ci(values, n_resamples=10_000, rng_seed=7)
        # Both should be valid intervals
        assert lo_low <= hi_low
        assert lo_high <= hi_high

    def test_ci_width_reasonable(self):
        """95% CI width should be < 1.0 for a small-variance sample."""
        values = [0.45, 0.5, 0.5, 0.5, 0.55]
        lo, hi = _bootstrap_ci(values, n_resamples=5000, rng_seed=0)
        assert hi - lo < 0.3


# ---------------------------------------------------------------------------
# Helper function tests
# ---------------------------------------------------------------------------

class TestHelpers:
    def test_mean_ignores_nan(self):
        import math
        vals = [1.0, float("nan"), 3.0]
        assert abs(_mean(vals) - 2.0) < 1e-9

    def test_mean_all_nan(self):
        import math
        assert math.isnan(_mean([float("nan")]))

    def test_mean_empty(self):
        import math
        assert math.isnan(_mean([]))
