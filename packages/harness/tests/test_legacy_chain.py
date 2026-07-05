"""Tests for harness.legacy_chain (extraction, injection, seed schedule)."""

import json

import pytest

from harness.legacy_chain import (
    apply_legacy_injection,
    extract_legacy,
    render_legacy_block,
    seed_for,
)


def _write_events(run_dir, rows):
    run_dir.mkdir(parents=True, exist_ok=True)
    with (run_dir / "events.jsonl").open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row) + "\n")


def _completed(job_id, legacy=""):
    return {"type": "agent.job.completed",
            "data": {"job_id": job_id, "legacy": legacy}}


class TestExtractLegacy:
    def test_last_root_note_wins(self, tmp_path):
        _write_events(tmp_path, [
            _completed("t-root", "early note"),
            _completed("t-root-c1", "child note ignored"),
            _completed("t-root-r1", "final note"),
        ])
        assert extract_legacy(tmp_path) == "final note"

    def test_empty_when_no_root_legacy(self, tmp_path):
        _write_events(tmp_path, [
            _completed("t-root-c1", "child note"),
            _completed("t-root"),  # root, but empty legacy
        ])
        assert extract_legacy(tmp_path) == ""

    def test_missing_events_file(self, tmp_path):
        assert extract_legacy(tmp_path) == ""


class TestInjection:
    def test_env_unset_is_identity(self, monkeypatch):
        monkeypatch.delenv("HARNESS_LEGACY_FROM", raising=False)
        assert apply_legacy_injection("goal") == "goal"

    def test_empty_note_is_identity(self, tmp_path, monkeypatch):
        _write_events(tmp_path, [_completed("t-root")])
        monkeypatch.setenv("HARNESS_LEGACY_FROM", str(tmp_path))
        assert apply_legacy_injection("goal") == "goal"

    def test_appends_note_and_disposition(self, tmp_path, monkeypatch):
        _write_events(tmp_path, [_completed("t-root", "split by ranges")])
        monkeypatch.setenv("HARNESS_LEGACY_FROM", str(tmp_path))
        monkeypatch.delenv("HARNESS_LEGACY_TASK", raising=False)
        out = apply_legacy_injection("goal")
        assert out.startswith("goal")
        assert "split by ranges" in out
        # reader-side disposition instruction (选择环最小件)
        for word in ("KEEP", "ADAPT", "DROP"):
            assert word in out
        # rotate-arm wording by default
        assert "DIFFERENT case" in out

    def test_memo_arm_wording(self, tmp_path, monkeypatch):
        _write_events(tmp_path, [_completed("t-root", "note")])
        monkeypatch.setenv("HARNESS_LEGACY_FROM", str(tmp_path))
        monkeypatch.setenv("HARNESS_LEGACY_TASK", "same")
        out = apply_legacy_injection("goal")
        assert "exact case" in out
        assert "DIFFERENT case" not in out

    def test_render_contains_note_verbatim(self):
        block = render_legacy_block("line1\nline2")
        assert "line1\nline2" in block


class TestSeedSchedule:
    def test_rotate_is_fresh_per_round(self):
        seeds = [seed_for(11, k, "rotate") for k in range(1, 6)]
        assert seeds[0] == 11
        assert len(set(seeds)) == 5

    def test_rotate_no_cross_chain_collision(self):
        chains = [11, 13, 14, 15, 16, 17, 18, 19]
        all_seeds = [seed_for(c, k, "rotate") for c in chains for k in range(1, 6)]
        assert len(set(all_seeds)) == len(all_seeds)

    def test_memo_is_fixed(self):
        assert [seed_for(11, k, "memo") for k in range(1, 6)] == [11] * 5


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-q"]))
