"""Tests for harness.reentry_forensics — B 阶梯病灶取证分析器。

使用 fixtures/b_ladder_conserved_2026-07-04/run-07/events.jsonl.gz
(已持久化的真实 run,seed=11/cf=2/n=600/B=0.40,10 写手落地)。

断言来自手工挖掘的 run-07 已知数字:
  - root 链:5 个跳(root, root-r1, root-r1-r1, root-r1-r1-r1, root-r1-r1-r1-r1)
  - P-blind ≥ 2(root-r1 和 root-r1-r1-r1 均在 spawn 前无 shared/ 接触)
  - n_writers = 10(clohp 子树 10 个 writer)
  - board_docs = 100(d001–d100)
  - needle docs d388/d389/d256/d551/d231/d502 均不在 board 覆盖范围内
"""

from __future__ import annotations

from pathlib import Path

import pytest

from harness.reentry_forensics import analyze, load_events

FIXTURE_DIR = Path(__file__).parent / "fixtures" / "b_ladder_conserved_2026-07-04" / "run-07"


@pytest.fixture(scope="module")
def run07_result():
    """Load and analyze the run-07 fixture (events.jsonl.gz)."""
    return analyze(FIXTURE_DIR)


def test_run07_fixture_exists():
    """Smoke: fixture file must exist."""
    assert (FIXTURE_DIR / "events.jsonl.gz").exists(), (
        "run-07 events.jsonl.gz not found; re-run step-0 to persist it"
    )


def test_root_chain_length(run07_result):
    """Root chain must have exactly 5 jobs (root + 4 reentry jumps)."""
    reentry_jobs = run07_result["reentry_jobs"]
    # root chain = reentry jobs whose suffix after 'root' is only -rN segments
    import re
    root_chain = [
        jid for jid in reentry_jobs
        if re.fullmatch(r"(-r\d+)+", re.sub(r"^[^-]+-seed\d+-root", "", jid))
    ]
    # Plus the original root job (not a reentry) = 5 total
    # The original root is NOT in reentry_jobs (it doesn't end with -rN)
    # So we count: root-r1, root-r1-r1, root-r1-r1-r1, root-r1-r1-r1-r1
    assert len(root_chain) == 4, f"Expected 4 root chain reentry jobs, got {len(root_chain)}: {sorted(root_chain)}"


def test_p_blind_at_least_2(run07_result):
    """P-blind must flag ≥ 2 reentry jobs in run-07."""
    pathogen = run07_result["pathogen"]
    assert len(pathogen.p_blind) >= 2, (
        f"Expected P-blind ≥ 2, got {len(pathogen.p_blind)}: {pathogen.p_blind}"
    )


def test_p_blind_includes_root_r1(run07_result):
    """root-r1 must be P-blind (spawned without reading shared/ first)."""
    pathogen = run07_result["pathogen"]
    assert "forensic-seed11-root-r1" in pathogen.p_blind, (
        f"root-r1 not in P-blind list: {pathogen.p_blind}"
    )


def test_n_writers_10(run07_result):
    """run-07 must have exactly 10 writer jobs (clohp children)."""
    economy = run07_result["economy"]
    assert economy.n_writers == 10, f"Expected 10 writers, got {economy.n_writers}"


def test_board_docs_100(run07_result):
    """Shared board must cover exactly 100 docs (d001–d100)."""
    board_docs = run07_result["board_docs"]
    assert len(board_docs) == 100, f"Expected 100 board docs, got {len(board_docs)}"


def test_needle_docs_not_on_board(run07_result):
    """All 6 needle docs (d231, d256, d388, d389, d502, d551) must NOT be on the board."""
    board_docs = run07_result["board_docs"]
    needle_docs = {"d231", "d256", "d388", "d389", "d502", "d551"}
    on_board = needle_docs & board_docs
    assert not on_board, (
        f"Needle docs found on board (fatal: evidence was available but assembly still failed): {on_board}"
    )


def test_assembly_job_is_root_r1_r1(run07_result):
    """Assembly job must be root-r1-r1 (the deepest root-chain job that read shared/)."""
    economy = run07_result["economy"]
    assert economy.assembly_job_id == "forensic-seed11-root-r1-r1", (
        f"Expected assembly job root-r1-r1, got {economy.assembly_job_id}"
    )


def test_p_redig_covered_present(run07_result):
    """P-redig_covered must be nonzero in run-07 (board has 100 docs, chain re-reads them)."""
    pathogen = run07_result["pathogen"]
    assert len(pathogen.p_redig_covered) > 0, "Expected at least 1 P-redig_covered instance"


def test_coverage_arithmetic_all_infeasible(run07_result):
    """All B values in [0.12, 0.20, 0.30, 0.40] must be infeasible for 600-doc full coverage
    when using run-07 writer economics (10 docs/writer)."""
    economy = run07_result["economy"]
    assert len(economy.coverage_arithmetic) == 4, "Expected 4 coverage arithmetic rows"
    for row in economy.coverage_arithmetic:
        assert not row["feasible"], (
            f"B={row['B']} unexpectedly feasible: total_min_needed=${row['total_min_needed']:.4f}"
        )


# ---------------------------------------------------------------------------
# Debt ② regression (m3-probe arc, instrument note #5): board coverage must be
# content-aware. seed13/round2 (probe_m3_ledger_2026-07-05) flushed 20 files
# named batchN_results.txt / search_d551_d600.txt — the old parser (JSON value
# or NNN_NNN key range only) counted 0 docs; the round's真实 coverage is ~200.
# ---------------------------------------------------------------------------

LEDGER_FIXTURE = (
    Path(__file__).parent / "fixtures" / "probe_m3_ledger_2026-07-05" / "seed13" / "round2"
)


@pytest.fixture(scope="module")
def seed13_r2_result(tmp_path_factory):
    """Decompress the archived round into a temp dir and analyze it."""
    import gzip
    import shutil

    td = tmp_path_factory.mktemp("seed13_r2")
    with gzip.open(LEDGER_FIXTURE / "events.jsonl.gz", "rt", encoding="utf-8") as f:
        (td / "events.jsonl").write_text(f.read(), encoding="utf-8")
    shutil.copy2(LEDGER_FIXTURE / "run_meta.json", td / "run_meta.json")
    return analyze(td)


def test_content_named_board_files_count_as_coverage(seed13_r2_result):
    """batchN_results.txt files cite dNNN per reviewed doc (incl. negative
    findings); citation ∩ writer's own corpus reads must yield real coverage,
    not 0. Known content: batch1 documents d001–d030."""
    board_docs = seed13_r2_result["board_docs"]
    assert len(board_docs) >= 100, (
        f"Content-named board files still invisible: {len(board_docs)} docs "
        "(expected ≥100; 0 = the pre-fix instrument bug)"
    )
    assert {"d001", "d015", "d030"} <= board_docs, "batch1 (d001–d030) not parsed from content"


def test_d_prefixed_range_key_counts_as_coverage(seed13_r2_result):
    """search_d551_d600.txt (blob-referenced, no inline value) must be covered
    via its d-prefixed range key — the old NNN_NNN pattern missed it."""
    board_docs = seed13_r2_result["board_docs"]
    assert {"d551", "d575", "d600"} <= board_docs, "d551_d600 range key not parsed"


def test_mentions_of_unread_docs_never_count(seed13_r2_result):
    """The intersection rule: content citations only count when the writer
    actually read the doc — otherwise plan files mentioning future targets
    would fake coverage and flip needle-rationality readouts. Sanity: coverage
    must stay well below the full corpus (600) for this failed round."""
    board_docs = seed13_r2_result["board_docs"]
    assert len(board_docs) < 400, (
        f"Coverage implausibly high ({len(board_docs)}/600) — mention-only "
        "citations may be leaking into coverage"
    )
