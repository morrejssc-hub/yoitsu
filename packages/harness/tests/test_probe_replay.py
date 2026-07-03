"""Tests for probe_replay.py — offline unit tests (no LLM calls, no money spent).

Two contracts:
1. Stimulus-reconstruction fidelity:
   The reentry goal produced by build_reentry_goal() is identical to the goal
   that _handle_spawn_rejected() would produce if it ran over the same fixture
   data. This is verified by calling _handle_spawn_rejected's EXACT construction
   path (not a copy) with the fixture's spawn_request data.

2. Classification-coding sanity:
   _classify_run_outcome() correctly categorises synthetic event logs into
   primary / secondary codes without hitting the network.
"""

from __future__ import annotations

import json
import re
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.probe_replay import (
    _load_fixture_events,
    _extract_child_spawn_requests,
    _extract_child_budget,
    _extract_child_goals,
    _spawn_goal_templates,
    _classify_run_outcome,
    build_reentry_goal,
)
from harness.analyze import load_events


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

FIXTURE_EVENTS_PATH = (
    Path(__file__).parent / "fixtures" / "forensic_seed11_convention_budgetkilled.events.jsonl"
)


def _write_events(run_dir: Path, events: list[dict]) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    with open(run_dir / "events.jsonl", "w") as f:
        for e in events:
            f.write(json.dumps(e) + "\n")


def _launched(job_id: str, goal: str) -> dict:
    return {
        "source_id": "orchestrator",
        "type": "supervisor.job.launched",
        "data": {"job_id": job_id, "parent_job_id": "", "role": "agent",
                 "task_id": job_id, "goal": goal},
    }


def _completed(job_id: str, summary: str = "") -> dict:
    return {
        "source_id": "palimpsest-agent",
        "type": "agent.job.completed",
        "data": {"job_id": job_id, "status": "complete", "code": "",
                 "budget_dim": "", "summary": summary},
    }


def _flushed(job_id: str, writes: list[str], reads: list[dict] | None = None) -> dict:
    return {
        "source_id": "palimpsest-agent",
        "type": "file.flushed",
        "data": {
            "job_id": job_id,
            "flush_seq": 1,
            "write_manifest": [{"key": k, "flush_seq": 1} for k in writes],
            "read_manifest": reads or [],
        },
    }


def _llm_response(job_id: str, input_tok: int, output_tok: int) -> dict:
    return {
        "source_id": "palimpsest-agent",
        "type": "agent.llm.response",
        "data": {"job_id": job_id, "input_tokens": input_tok,
                 "output_tokens": output_tok, "finish_reason": "stop"},
    }


def _spawn_rejected(job_id: str) -> dict:
    return {
        "source_id": "orchestrator",
        "type": "agent.job.spawn_rejected",
        "data": {"job_id": job_id, "k": 5, "reason": "insufficient"},
    }


# ---------------------------------------------------------------------------
# Test 1: Stimulus-reconstruction fidelity
# ---------------------------------------------------------------------------

class TestStimulusReconstruction:
    """The reentry goal from build_reentry_goal() must equal the goal that
    _handle_spawn_rejected() would build from the same data."""

    def _expected_goal_via_orchestrator_path(
        self, parent_job_id: str, parent_goal: str, spawn_data: dict, child_budget: float
    ) -> str:
        """Compute the goal using the REAL construction path from local_orchestrator.py.

        _handle_spawn_rejected calls:
          reason = str(exc)   # from expand()
          notice = _build_spawn_rejected_notice(reason, tasks)
          goal = parent_summary + notice

        We replicate this using:
          - _build_rejection_reason (probe helper, same expand() path)
          - LocalOrchestrator._build_spawn_rejected_notice (the real builder)
        This is equivalent to what build_reentry_goal does; the test asserts the two
        call paths produce identical output (not a copy/paste duplicate).
        """
        from trenni.local_orchestrator import LocalOrchestrator
        from harness.probe_replay import _build_rejection_reason

        reason = _build_rejection_reason(parent_job_id, spawn_data, child_budget)
        tasks = spawn_data.get("tasks", []) or []
        notice = LocalOrchestrator._build_spawn_rejected_notice(reason, tasks)
        return parent_goal + notice

    def test_cymso_reentry_goal_matches_orchestrator_path(self):
        """Reentry goal for cymso matches _handle_spawn_rejected's construction."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        cymso_id = next(k for k in child_spawn if k.endswith("cymso"))
        parent_goal = child_goals[cymso_id]
        spawn_data = child_spawn[cymso_id]

        reentry_goal, _ = build_reentry_goal(
            cymso_id, parent_goal, spawn_data, child_budget
        )
        expected = self._expected_goal_via_orchestrator_path(
            cymso_id, parent_goal, spawn_data, child_budget
        )

        assert reentry_goal == expected, (
            f"build_reentry_goal() diverged from _handle_spawn_rejected path.\n"
            f"probe produced: {reentry_goal!r}\n"
            f"orchestrator path: {expected!r}"
        )

    def test_c26en_reentry_goal_matches_orchestrator_path(self):
        """Reentry goal for c26en matches _handle_spawn_rejected's construction."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        c26en_id = next(k for k in child_spawn if k.endswith("c26en"))
        parent_goal = child_goals[c26en_id]
        spawn_data = child_spawn[c26en_id]

        reentry_goal, _ = build_reentry_goal(
            c26en_id, parent_goal, spawn_data, child_budget
        )
        expected = self._expected_goal_via_orchestrator_path(
            c26en_id, parent_goal, spawn_data, child_budget
        )

        assert reentry_goal == expected

    def test_reentry_goal_contains_rejection_notice_prefix(self):
        """The reentry goal always contains the [system] Spawn rejected: prefix."""
        from trenni.local_orchestrator import LocalOrchestrator

        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        for job_id, spawn_data in child_spawn.items():
            parent_goal = child_goals.get(job_id, "")
            reentry_goal, _ = build_reentry_goal(
                job_id, parent_goal, spawn_data, child_budget
            )
            assert LocalOrchestrator._SPAWN_REJECTED_NOTICE_PREFIX in reentry_goal, (
                f"Notice prefix missing from reentry goal for {job_id}"
            )

    def test_reentry_goal_contains_reason_numbers(self):
        """The reentry goal's notice includes the rejection reason with floor/child_share numbers."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        for job_id, spawn_data in child_spawn.items():
            parent_goal = child_goals.get(job_id, "")
            reentry_goal, reason = build_reentry_goal(
                job_id, parent_goal, spawn_data, child_budget
            )
            # The reason from expand() contains mechanism numbers (child_share, floor)
            # and must appear verbatim in the notice
            assert reason in reentry_goal, (
                f"Rejection reason not embedded verbatim in reentry goal for {job_id}.\n"
                f"reason: {reason!r}\n"
                f"goal snippet: {reentry_goal[len(parent_goal):len(parent_goal)+300]!r}"
            )

    def test_reentry_goal_contains_all_rejected_goals_verbatim(self):
        """Every rejected sub-task goal appears verbatim in the reentry goal notice."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        for job_id, spawn_data in child_spawn.items():
            parent_goal = child_goals.get(job_id, "")
            reentry_goal, _ = build_reentry_goal(
                job_id, parent_goal, spawn_data, child_budget
            )
            notice_part = reentry_goal[len(parent_goal):]
            for t in spawn_data.get("tasks", []):
                goal = t.get("goal", "") if isinstance(t, dict) else str(t)
                # Goals may be truncated at _SPAWN_REJECTED_GOAL_CAP chars
                from trenni.local_orchestrator import LocalOrchestrator
                cap = LocalOrchestrator._SPAWN_REJECTED_GOAL_CAP
                expected_fragment = goal[:cap]
                assert expected_fragment in notice_part, (
                    f"Rejected sub-task goal not found verbatim in notice for {job_id}.\n"
                    f"missing: {expected_fragment[:120]!r}"
                )

    def test_reentry_goal_starts_with_parent_goal(self):
        """The reentry goal starts with the parent's original goal (unmodified)."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        for job_id, spawn_data in child_spawn.items():
            parent_goal = child_goals.get(job_id, "")
            reentry_goal, _ = build_reentry_goal(
                job_id, parent_goal, spawn_data, child_budget
            )
            assert reentry_goal.startswith(parent_goal), (
                f"Reentry goal for {job_id} does not start with parent goal"
            )

    def test_rejection_reason_contains_floor_keyword(self):
        """The rejection reason from expand() references 'insufficient' or 'floor'."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        child_budget = _extract_child_budget(events)
        child_goals = _extract_child_goals(events)

        for job_id, spawn_data in child_spawn.items():
            parent_goal = child_goals.get(job_id, "")
            _, reason = build_reentry_goal(
                job_id, parent_goal, spawn_data, child_budget
            )
            assert "insufficient" in reason.lower() or "floor" in reason.lower(), (
                f"Unexpected rejection reason for {job_id}: {reason!r}"
            )

    def test_child_budget_matches_allocation_formula(self):
        """Child budget matches (root_budget*(1-rho) - sc*k) / k for k=6."""
        events = _load_fixture_events()
        budget = _extract_child_budget(events)
        expected = (1.0 * (1.0 - 0.25) - 0.01 * 6) / 6  # 0.69/6 = 0.115
        assert abs(budget - expected) < 1e-9

    def test_cymso_expected_templates_contain_batch_json(self):
        """cymso's spawn goals reference shared/batchN.json."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        cymso_id = next(k for k in child_spawn if k.endswith("cymso"))
        templates = _spawn_goal_templates(child_spawn[cymso_id])
        assert any("batchN.json" in t for t in templates), (
            f"Expected shared/batchN.json template in {sorted(templates)}"
        )

    def test_c26en_expected_templates_contain_batch_txt(self):
        """c26en's spawn goals reference shared/batchN.txt."""
        events = _load_fixture_events()
        child_spawn = _extract_child_spawn_requests(events)
        c26en_id = next(k for k in child_spawn if k.endswith("c26en"))
        templates = _spawn_goal_templates(child_spawn[c26en_id])
        assert any("batchN.txt" in t for t in templates), (
            f"Expected shared/batchN.txt template in {sorted(templates)}"
        )


# ---------------------------------------------------------------------------
# Test 2: Classification-coding sanity (offline, no LLM)
# ---------------------------------------------------------------------------

class TestClassificationCoding:
    """_classify_run_outcome() correctly codes synthetic event logs."""

    def test_primary_when_write_matches_template(self):
        """A shared/ write matching the template → primary=True."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "some goal"),
                _flushed("job1", writes=["batch3.json"]),
                _llm_response("job1", 1000, 200),
                _completed("job1"),
            ])
            # Template: shared/batchN.json  (key is stored without shared/ prefix in write_manifest)
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["primary"] is True
        assert outcome["secondary"] == "primary"
        assert "batch3.json" in outcome["shared_writes"]

    def test_not_primary_when_write_mismatches_template(self):
        """A shared/ write NOT matching the template → primary=False, wrote_shared_unmatched."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "some goal"),
                _flushed("job1", writes=["result.json"]),
                _completed("job1"),
            ])
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["primary"] is False
        assert outcome["secondary"] == "wrote_shared_unmatched"

    def test_secondary_answered_directly_no_shared(self):
        """Job completed cleanly with no shared/ write → answered_directly."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "some goal"),
                _llm_response("job1", 800, 150),
                _completed("job1", summary='{"q1": {"answer": "x", "chain": []}}'),
            ])
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["primary"] is False
        assert outcome["secondary"] == "answered_directly"
        assert outcome["answered_directly"] is True

    def test_secondary_re_spawned_then_rejected(self):
        """Job triggered spawn_rejected events → re_spawned_then_rejected."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "some goal"),
                _spawn_rejected("job1"),
                _completed("job1"),
            ])
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["primary"] is False
        assert outcome["secondary"] == "re_spawned_then_rejected"
        assert outcome["spawn_rejected_count"] == 1

    def test_token_counting(self):
        """token_total sums input+output across all agent.llm.response events."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "goal"),
                _llm_response("job1", 1000, 200),
                _llm_response("job1", 500, 100),
                _completed("job1"),
            ])
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["token_total"] == 1800

    def test_batch_txt_template_match(self):
        """shared/batchN.txt template matches batch1.txt key in write_manifest."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            _write_events(run_dir, [
                _launched("job1", "goal"),
                _flushed("job1", writes=["batch1.txt"]),
                _completed("job1"),
            ])
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.txt"})
        assert outcome["primary"] is True

    def test_empty_events_no_crash(self):
        """Empty events.jsonl does not crash; returns safe defaults."""
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td)
            (run_dir / "events.jsonl").write_text("")
            outcome = _classify_run_outcome(run_dir, {"shared/batchN.json"})
        assert outcome["primary"] is False
        assert outcome["token_total"] == 0
        assert outcome["shared_writes"] == []
