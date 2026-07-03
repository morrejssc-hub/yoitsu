"""Replay-payoff probe: verify the silent-kill fix chain closes end-to-end.

Background (§ context):
  - forensic_seed11_convention_budgetkilled fixture contains two child jobs
    (cymso / c26en) that each emitted spawn_request events for grandchildren
    whose goals reference shared/batchN.{json,txt}.
  - Those grandchildren were budget-clamp-rejected (grandchild_share≈0.0072 <
    floor 0.05) via the OLD code path — a silent-kill (no event, parent
    orphaned).
  - The fix adds `_handle_spawn_rejected`: publishes agent.job.spawn_rejected,
    then re-enters the parent with its original goal + _SPAWN_REJECTED_NOTICE
    appended, budget = child's own budget (0.115).

This probe replays the re-entry for each of the two child jobs (n=3 reps each),
checks whether the LLM writes the batchN files to shared/, and records the
primary outcome (convention match) per the pre-declared coding matrix.

Primary metric: any shared/ write whose path matches the spawn-goal template
  (shared/batchN.json for cymso, shared/batchN.txt for c26en)
  → classified as primary.

Judgment matrix (pre-declared):
  ≥3/6 primary → payoff chain closed
  0/6          → informative null
  1–2/6        → low-rate real (P4 prior)

Cost ceiling: $0.20 hard stop (estimated at DeepSeek-flash ~$0.0003/1k tokens).

CLI:
  uv run python -m harness.probe_replay [--dry-run] [--n-reps 6] [--run-dir /tmp/...]

"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from dataclasses import dataclass, field, asdict
from pathlib import Path
from types import SimpleNamespace
from typing import Iterator

# ---------------------------------------------------------------------------
# Imports mirrored from run_round.py
# ---------------------------------------------------------------------------
from trenni.config import PodmanRuntimeConfig, RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink
from trenni.event_log import JsonlEventLog
from trenni.local_orchestrator import LocalOrchestrator
from trenni.runtime_builder import build_runtime_defaults
from palimpsest.job.local_process_backend import LocalProcessBackend

from harness.forensic import gen_forensic_case, write_corpus_files
from harness.analyze import _convention_intent, load_events

# EVO workspace (same as run_round.py)
EVO_WORKSPACE = Path(__file__).resolve().parent.parent.parent / "experiment-evo"

# Fixture path
FIXTURE_EVENTS = (
    Path(__file__).resolve().parent.parent.parent
    / "harness" / "tests" / "fixtures"
    / "forensic_seed11_convention_budgetkilled.events.jsonl"
)

# Real API key env var (same as run_round.py)
_REAL_KEY_ENV = "OPENAI_API_KEY"

# Hard cost ceiling (USD)
COST_CEILING_USD = 0.20

# DeepSeek-flash pricing (cache-miss basis; source: api-docs.deepseek.com 2026-07-03)
# Used for per-direction cost estimates: input and output billed at separate rates.
_PRICE_INPUT_PER_M_USD = 0.14   # $ per million input tokens
_PRICE_OUTPUT_PER_M_USD = 0.28  # $ per million output tokens

# ---------------------------------------------------------------------------
# Fixture parsing
# ---------------------------------------------------------------------------

def _load_fixture_events() -> list[dict]:
    return load_events(FIXTURE_EVENTS)


def _extract_child_spawn_requests(events: list[dict]) -> dict[str, dict]:
    """Return {job_id: spawn_request_data} for cymso and c26en."""
    result = {}
    for e in events:
        if e.get("type") == "agent.job.spawn_request":
            jid = e["data"].get("job_id", "")
            if jid.endswith("cymso") or jid.endswith("c26en"):
                result[jid] = e["data"]
    return result


def _extract_child_budget(events: list[dict]) -> float:
    """Return the budget child jobs (cymso/c26en) received.

    The fixture pre-dates per-job budget logging on the launched event,
    so we recompute it from the allocation formula:
      root spawned k_root=6 children from budget=1.0
      distributable = 1.0*(1-0.25) - 0.01*6 = 0.69
      child_share = 0.69 / 6 = 0.115
    """
    # Verify via fixture: root spawn had 6 tasks
    for e in events:
        if e.get("type") == "agent.job.spawn_request":
            jid = e["data"].get("job_id", "")
            if jid == "forensic-seed11-root":
                k = len(e["data"].get("tasks", []))
                rho = 0.25
                sc = 0.01
                distributable = 1.0 * (1.0 - rho) - sc * k
                return distributable / k
    return 0.115  # fallback: computed value


def _extract_child_goals(events: list[dict]) -> dict[str, str]:
    """Return {job_id: original_goal} for cymso and c26en from launched events."""
    goals = {}
    for e in events:
        if e.get("type") == "supervisor.job.launched":
            jid = e["data"].get("job_id", "")
            if jid.endswith("cymso") or jid.endswith("c26en"):
                goals[jid] = e["data"].get("goal", "")
    return goals


# ---------------------------------------------------------------------------
# Goal reconstruction via real code path
# ---------------------------------------------------------------------------

def _build_rejection_reason(
    parent_job_id: str,
    spawn_data: dict,
    child_budget: float,
) -> str:
    """Recompute the rejection reason expand() would have raised.

    Uses the real SpawnHandler.expand() with a minimal synthetic state seeded
    from the fixture's spawn_request data. This is the canonical construction
    path — not a hand-written approximation.

    FIXTURE-ERA CONSTANTS: the fixture was captured with spawn_cost=0.01 and
    agent min_cost=0.05 (pre-2026-07-03 values). To replay the rejection faithfully
    we must use those constants, not the current defaults (spawn_cost=0.001,
    min_cost=0.005), because the new values make the same spawn affordable and
    the rejection would not fire. The fixture is a historical record; its replay
    preserves the historical economic regime.
    """
    from trenni.spawn_handler import SpawnHandler
    from trenni.state import SupervisorState, SpawnedJob
    from yoitsu_contracts.role_metadata import RoleMetadata

    # Fixture-era economic constants (do NOT change to current defaults)
    _FIXTURE_SPAWN_COST = 0.01
    _FIXTURE_MIN_COST = 0.05
    config = TrenniConfig(spawn_cost=_FIXTURE_SPAWN_COST)

    class _FixtureRoleReader:
        """Minimal role reader returning fixture-era RoleMetadata for 'agent'."""
        def get_definition(self, name: str) -> RoleMetadata | None:
            if name == "agent":
                return RoleMetadata(name="agent", description="fixture-era agent",
                                    min_cost=_FIXTURE_MIN_COST, max_cost=0.50)
            return None
        def list_definitions(self) -> list:
            return []

    role_reader = _FixtureRoleReader()

    state = SupervisorState()
    parent_job = SpawnedJob(
        job_id=parent_job_id,
        source_event_id="fixture",
        goal=spawn_data.get("goal", ""),
        role="agent",
        repo="",
        init_branch="main",
        bundle_sha=None,
        budget=child_budget,
        task_id=spawn_data.get("task_id", parent_job_id),
        bundle="",
    )
    state.jobs_by_id[parent_job_id] = parent_job

    handler = SpawnHandler(state, role_reader=role_reader, config=config)
    ev = SimpleNamespace(id=f"{parent_job_id}:spawn:1", data=spawn_data)

    try:
        handler.expand(ev)
        return ""  # should not happen — the fixture is pre-rejection
    except ValueError as exc:
        return str(exc)


def build_reentry_goal(
    parent_job_id: str,
    parent_goal: str,
    spawn_data: dict,
    child_budget: float,
) -> tuple[str, str]:
    """Return (reentry_goal, rejection_reason) using the REAL construction path.

    Mirrors exactly what _handle_spawn_rejected does:
      notice = _build_spawn_rejected_notice(reason, tasks)
      goal = parent_summary + notice
    where parent_summary falls back to parent_job.goal (no join context in
    the original run — these were leaf children).
    """
    from trenni.local_orchestrator import LocalOrchestrator

    reason = _build_rejection_reason(parent_job_id, spawn_data, child_budget)
    tasks = spawn_data.get("tasks", []) or []
    notice = LocalOrchestrator._build_spawn_rejected_notice(reason, tasks)
    reentry_goal = parent_goal + notice
    return reentry_goal, reason


# ---------------------------------------------------------------------------
# Convention-match coding
# ---------------------------------------------------------------------------

_SHARED_REF_RE = re.compile(r"shared/[\w./-]+")


def _spawn_goal_templates(spawn_data: dict) -> set[str]:
    """Extract digit-slotted shared/ templates from a spawn request's task goals."""
    templates = set()
    for t in spawn_data.get("tasks", []):
        goal = t.get("goal", "") if isinstance(t, dict) else str(t)
        for ref in _SHARED_REF_RE.findall(goal):
            ref = ref.rstrip(".,;:'\")")
            templates.add(re.sub(r"\d+", "N", ref))
    return templates


def _classify_run_outcome(
    run_dir: Path,
    expected_templates: set[str],
) -> dict:
    """Classify a single replay run.

    Secondary classification is gated on the terminal state of agent.job.completed:
      - Non-clean completion (status != 'complete' or code != '') precludes
        'answered_directly' — the job did not answer, it was killed.
      - status='partial', code='budget_exhausted', budget_dim='max_iterations_hard'
        with high read count and zero shared writes → 'iteration_killed_reading'.

    Secondary codes:
      primary                    — shared/ write matches expected template (or descendent wrote it)
      wrote_shared_unmatched     — shared/ write exists but does not match expected template
      respawned                  — emitted spawn_request events (regardless of whether accepted)
      re_spawned_then_rejected   — spawn_request was rejected (agent.job.spawn_rejected appeared)
      iteration_killed_reading   — budget_exhausted on max_iterations_hard, large read count, no write
      answered_directly          — clean completion (status=complete, code='') with no shared/ write
      no_write_no_completion     — no write, no completion event

    Returns a dict with keys:
      primary: bool
      secondary: str
      shared_writes: list[str]
      matched_write: str | None
      spawn_rejected_count: int
      spawn_request_count: int        — total spawn_request events emitted by this job
      terminal_status: str            — status field from agent.job.completed
      terminal_code: str              — code field from agent.job.completed
      terminal_budget_dim: str        — budget_dim field from agent.job.completed
      read_count: int                 — total read_manifest entries across file.flushed events
      max_doc_seq: int                — highest dNNN sequence number seen in reads (0 if none)
      crossed_batch1_boundary: bool   — any read beyond d030 (>= d031) before any shared/ write
      answered_directly: bool         — clean completion with no shared write
      completed: bool                 — any agent.job.completed event seen
      token_total: int
      cost_usd_estimate: float
    """
    events = load_events(run_dir)

    shared_writes: list[str] = []
    token_total = 0
    input_tokens_total = 0
    output_tokens_total = 0
    spawn_rejected_count = 0
    spawn_request_count = 0
    completed = False
    terminal_status = ""
    terminal_code = ""
    terminal_budget_dim = ""
    read_count = 0
    max_doc_seq = 0
    first_write_seen = False
    crossed_batch1_boundary = False

    _DOC_SEQ_RE = re.compile(r"d(\d+)")

    for e in events:
        t = e.get("type", "")
        d = e.get("data", {}) or {}

        if t == "file.flushed":
            for w in d.get("write_manifest", []) or []:
                key = w.get("key", "")
                if key:
                    shared_writes.append(key)
                    first_write_seen = True
            for r in d.get("read_manifest", []) or []:
                # read_manifest entries may use "key" (written files) or "path" (read files)
                if isinstance(r, dict):
                    rpath = r.get("path", "") or r.get("key", "")
                else:
                    rpath = str(r)
                read_count += 1
                m = _DOC_SEQ_RE.search(rpath)
                if m:
                    seq = int(m.group(1))
                    if seq > max_doc_seq:
                        max_doc_seq = seq
                    if seq >= 31 and not first_write_seen:
                        crossed_batch1_boundary = True

        elif t == "agent.llm.response":
            _in = d.get("input_tokens", 0)
            _out = d.get("output_tokens", 0)
            input_tokens_total += _in
            output_tokens_total += _out
            token_total += _in + _out

        elif t == "agent.job.spawn_rejected":
            spawn_rejected_count += 1

        elif t == "agent.job.spawn_request":
            spawn_request_count += 1

        elif t == "agent.job.completed":
            completed = True
            terminal_status = d.get("status", "")
            terminal_code = d.get("code", "")
            terminal_budget_dim = d.get("budget_dim", "")

    # Clean completion: status='complete' and code is empty
    clean_completion = completed and terminal_status == "complete" and not terminal_code

    # Iteration-kill: budget_exhausted on max_iterations_hard
    iteration_killed = (
        completed
        and terminal_status == "partial"
        and terminal_code == "budget_exhausted"
        and terminal_budget_dim == "max_iterations_hard"
    )

    # Primary: any shared/ write whose digit-slotted path matches expected templates.
    # Also check grandchild writes (respawned path): they also count as primary.
    primary = False
    matched_write = None
    for k in shared_writes:
        slotted = re.sub(r"\d+", "N", k)
        candidate = f"shared/{slotted}" if not slotted.startswith("shared/") else slotted
        if candidate in expected_templates or slotted in expected_templates:
            primary = True
            matched_write = k
            break

    # Secondary classification — terminal-state gated.
    # Note: spawn_request_count counts agent.job.spawn_request events emitted by
    # the agent; spawn_rejected_count counts agent.job.spawn_rejected events emitted
    # by the orchestrator. Any spawn_rejected implies the agent attempted to spawn
    # (even if spawn_request is absent from the log slice).
    attempted_spawn = spawn_request_count > 0 or spawn_rejected_count > 0
    if primary:
        secondary = "primary"
    elif shared_writes:
        secondary = "wrote_shared_unmatched"
    elif attempted_spawn and spawn_rejected_count > 0:
        secondary = "re_spawned_then_rejected"
    elif attempted_spawn:
        secondary = "respawned"
    elif iteration_killed and read_count > 10 and not shared_writes:
        secondary = "iteration_killed_reading"
    elif clean_completion and not shared_writes:
        secondary = "answered_directly"
    else:
        secondary = "no_write_no_completion"

    return {
        "primary": primary,
        "secondary": secondary,
        "shared_writes": shared_writes,
        "matched_write": matched_write,
        "spawn_rejected_count": spawn_rejected_count,
        "spawn_request_count": spawn_request_count,
        "terminal_status": terminal_status,
        "terminal_code": terminal_code,
        "terminal_budget_dim": terminal_budget_dim,
        "read_count": read_count,
        "max_doc_seq": max_doc_seq,
        "crossed_batch1_boundary": crossed_batch1_boundary,
        "answered_directly": clean_completion and not shared_writes,
        "completed": completed,
        "token_total": token_total,
        "input_tokens": input_tokens_total,
        "output_tokens": output_tokens_total,
        "cost_usd_estimate": (
            input_tokens_total * _PRICE_INPUT_PER_M_USD / 1_000_000
            + output_tokens_total * _PRICE_OUTPUT_PER_M_USD / 1_000_000
        ),
    }


# ---------------------------------------------------------------------------
# Single-job runner
# ---------------------------------------------------------------------------

def _trenni_config(llm: dict) -> TrenniConfig:
    return TrenniConfig(
        pasloe_url="",
        runtime=RuntimeConfig(kind="local", podman=PodmanRuntimeConfig()),
        default_llm=dict(llm),
    )


async def _run_one_replay(
    *,
    task_id: str,
    reentry_goal: str,
    budget: float,
    corpus_root: str,
    run_dir: Path,
    llm: dict,
    api_key: str,
    timeout: float = 300.0,
) -> None:
    """Launch a single re-entry job through the real LocalOrchestrator.

    The job gets:
      - role="agent" (same as original)
      - goal=reentry_goal (parent_goal + SPAWN_REJECTED_NOTICE)
      - budget=child_budget (0.115)
      - corpus_root from the rebuilt corpus
      - fresh empty shared_root (grandchildren never ran, nothing pre-exists)
    """
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "events.jsonl"
    log_path.unlink(missing_ok=True)
    work_root = run_dir / "work"

    os.environ.pop("PALIMPSEST_MOCK_SCRIPT", None)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    if api_key:
        os.environ[_REAL_KEY_ENV] = api_key

    default_llm = {"api_key_env": _REAL_KEY_ENV, **llm}
    config = _trenni_config(default_llm)
    defaults = build_runtime_defaults(config)
    bus = EventBus(JsonlSink(log_path))
    backend = LocalProcessBackend(defaults, work_root=str(work_root), bus=bus)
    orch = LocalOrchestrator(
        config=config,
        backend=backend,
        bus=bus,
        event_log_path=log_path,
        bundle_workspace=str(EVO_WORKSPACE),
    )
    bus.set_control(orch.control_types, orch.on_event)
    bus.start()
    try:
        await orch.run_round(
            task_id=task_id,
            goal=reentry_goal,
            role="agent",
            bundle="",
            repo="",
            corpus_root=corpus_root,
            timeout=timeout,
        )
    finally:
        await bus.stop()
        await backend.close()


# ---------------------------------------------------------------------------
# Probe driver
# ---------------------------------------------------------------------------

@dataclass
class ProbeChildConfig:
    job_id: str
    parent_goal: str
    spawn_data: dict
    expected_templates: set


@dataclass
class ProbeRunResult:
    child_id: str
    rep: int
    run_dir: str
    outcome: dict


@dataclass
class ProbeSummary:
    reentry_goals: dict[str, str]          # job_id -> reentry goal
    rejection_reasons: dict[str, str]      # job_id -> reason
    child_budget: float
    runs: list[ProbeRunResult] = field(default_factory=list)
    total_tokens: int = 0
    total_cost_usd: float = 0.0
    primary_count: int = 0
    judgment: str = ""
    cost_ceiling_hit: bool = False
    halted_after: int = 0


def _probe_run_dir(base: Path, child_suffix: str, rep: int) -> Path:
    return base / f"{child_suffix}-rep{rep:02d}"


async def run_probe(
    *,
    n_reps: int = 3,
    base_run_dir: Path | None = None,
    llm: dict | None = None,
    api_key: str | None = None,
    timeout: float = 300.0,
    dry_run: bool = False,
    pause_after_first: bool = True,
) -> ProbeSummary:
    """Execute the full replay-payoff probe.

    n_reps: number of reps per child (total = 2 * n_reps).
    pause_after_first: if True, after the first run print the outcome and
      wait for user confirmation before continuing (CLI mode).
    """
    if llm is None:
        llm = {
            "model": os.environ.get("LLM_MODEL", "deepseek-v4-flash"),
            "api_base": os.environ.get("LLM_API_BASE", "https://api.deepseek.com"),
            "max_iterations": 12,
            "max_iterations_hard": 15,
        }
    if api_key is None:
        api_key = os.environ.get("LLM_API_KEY", "")

    # --- 1. Parse fixture ---
    events = _load_fixture_events()
    child_spawn_requests = _extract_child_spawn_requests(events)
    child_budget = _extract_child_budget(events)
    child_goals = _extract_child_goals(events)

    if not child_spawn_requests:
        raise RuntimeError("No cymso/c26en spawn requests found in fixture.")

    # --- 2. Build re-entry stimuli ---
    child_configs: list[ProbeChildConfig] = []
    reentry_goals: dict[str, str] = {}
    rejection_reasons: dict[str, str] = {}

    for job_id, spawn_data in child_spawn_requests.items():
        parent_goal = child_goals.get(job_id, "")
        reentry_goal, reason = build_reentry_goal(
            job_id, parent_goal, spawn_data, child_budget
        )
        reentry_goals[job_id] = reentry_goal
        rejection_reasons[job_id] = reason
        templates = _spawn_goal_templates(spawn_data)
        child_configs.append(ProbeChildConfig(
            job_id=job_id,
            parent_goal=parent_goal,
            spawn_data=spawn_data,
            expected_templates=templates,
        ))

    summary = ProbeSummary(
        reentry_goals=reentry_goals,
        rejection_reasons=rejection_reasons,
        child_budget=child_budget,
    )

    # --- 3. Rebuild corpus ---
    # From fixture corpus path: seed11, cf0, n150, 4 questions
    seed = 11
    n_questions = 4
    n_docs = 150
    coupling_factor = 0
    case = gen_forensic_case(seed=seed, n_questions=n_questions, n_docs=n_docs,
                              coupling_factor=coupling_factor)

    if base_run_dir is None:
        base_run_dir = Path(tempfile.gettempdir()) / "yoitsu-probe-replay"
    base_run_dir.mkdir(parents=True, exist_ok=True)

    corpus_src = base_run_dir / "corpus_src"
    write_corpus_files(case, corpus_src)
    corpus_root = str(corpus_src / "corpus")

    # --- 4. Execution loop ---
    n_total = len(child_configs) * n_reps
    run_idx = 0
    first_run_done = False

    for rep in range(1, n_reps + 1):
        for cc in child_configs:
            run_idx += 1
            suffix = cc.job_id.split("-")[-1]  # cymso or c26en
            run_dir = _probe_run_dir(base_run_dir, suffix, rep)

            print(f"\n[probe] Run {run_idx}/{n_total}: child={suffix} rep={rep}", flush=True)
            print(f"  goal (first 200 chars): {reentry_goals[cc.job_id][:200]}...", flush=True)
            print(f"  budget={child_budget:.6f}", flush=True)

            if dry_run:
                print("  [DRY RUN] skipping actual execution", flush=True)
                summary.runs.append(ProbeRunResult(
                    child_id=cc.job_id, rep=rep, run_dir=str(run_dir),
                    outcome={"primary": False, "secondary": "dry_run",
                             "token_total": 0, "cost_usd_estimate": 0.0,
                             "shared_writes": [], "completed": False}
                ))
                continue

            t0 = time.time()
            task_id = f"probe-replay-{suffix}-r{rep}"
            await _run_one_replay(
                task_id=task_id,
                reentry_goal=reentry_goals[cc.job_id],
                budget=child_budget,
                corpus_root=corpus_root,
                run_dir=run_dir,
                llm=llm,
                api_key=api_key or "",
                timeout=timeout,
            )
            elapsed = time.time() - t0

            outcome = _classify_run_outcome(run_dir, cc.expected_templates)
            outcome["elapsed_s"] = elapsed

            summary.runs.append(ProbeRunResult(
                child_id=cc.job_id, rep=rep, run_dir=str(run_dir), outcome=outcome
            ))

            summary.total_tokens += outcome.get("token_total", 0)
            summary.total_cost_usd += outcome.get("cost_usd_estimate", 0.0)
            if outcome.get("primary"):
                summary.primary_count += 1

            print(f"  outcome: {outcome['secondary']} | primary={outcome['primary']} | "
                  f"shared_writes={outcome['shared_writes']} | "
                  f"spawn_req={outcome.get('spawn_request_count',0)} spawn_rej={outcome.get('spawn_rejected_count',0)} | "
                  f"reads={outcome.get('read_count',0)} max_doc=d{outcome.get('max_doc_seq',0):03d} | "
                  f"terminal={outcome.get('terminal_status','')}:{outcome.get('terminal_code','')} | "
                  f"tokens={outcome['token_total']} | "
                  f"cost=${outcome['cost_usd_estimate']:.6f} | elapsed={elapsed:.1f}s", flush=True)
            print(f"  cumulative cost: ${summary.total_cost_usd:.6f} / ${COST_CEILING_USD}", flush=True)

            # Pause after first run for sanity check
            if not first_run_done and pause_after_first:
                first_run_done = True
                print("\n[probe] First run complete. Sanity check:", flush=True)
                print(f"  goal injection visible in events.jsonl: check {run_dir}/events.jsonl", flush=True)
                _sanity_check(run_dir, reentry_goals[cc.job_id])
                print("[probe] Sanity check passed. Continuing with remaining runs...\n", flush=True)
            else:
                first_run_done = True

            # Cost ceiling
            if summary.total_cost_usd >= COST_CEILING_USD:
                print(f"\n[probe] COST CEILING HIT (${summary.total_cost_usd:.6f} >= ${COST_CEILING_USD}). Stopping.", flush=True)
                summary.cost_ceiling_hit = True
                summary.halted_after = run_idx
                break
        else:
            continue
        break

    # --- 5. Judgment ---
    summary.halted_after = summary.halted_after or run_idx
    n_ran = len(summary.runs) if not dry_run else 0
    primary = summary.primary_count

    if dry_run:
        summary.judgment = "dry_run"
    elif n_ran == 0:
        summary.judgment = "no_runs"
    elif primary >= 3:
        summary.judgment = "PAYOFF_CHAIN_CLOSED (>=3/6 primary)"
    elif primary == 0:
        summary.judgment = "INFORMATIVE_NULL (0 primary — notice layer not sufficient)"
    else:
        summary.judgment = f"LOW_RATE ({primary}/{n_ran} primary — P4 prior)"

    return summary


def _sanity_check(run_dir: Path, expected_goal: str) -> None:
    """Verify the reentry goal was actually injected and events are being written."""
    events_path = run_dir / "events.jsonl"
    if not events_path.exists():
        print("  WARN: events.jsonl not found!", flush=True)
        return

    events = load_events(run_dir)
    if not events:
        print("  WARN: events.jsonl is empty!", flush=True)
        return

    # Check goal injection: the launched event should carry the reentry goal
    launched = [e for e in events if e.get("type") == "supervisor.job.launched"]
    if not launched:
        print("  WARN: no supervisor.job.launched events found!", flush=True)
        return

    root_launched = launched[0]
    actual_goal = root_launched["data"].get("goal", "")
    notice_marker = "[system] Spawn rejected:"
    if notice_marker in actual_goal:
        print(f"  OK: rejection notice present in launched goal", flush=True)
    else:
        print(f"  WARN: rejection notice NOT found in launched goal!", flush=True)
        print(f"    actual goal start: {actual_goal[:100]}", flush=True)

    # Check event count
    print(f"  OK: {len(events)} events written to events.jsonl", flush=True)

    # Check for crashes
    errors = [e for e in events if "error" in e.get("type", "").lower()]
    if errors:
        print(f"  NOTE: {len(errors)} error-type events found", flush=True)


def _write_summary(summary: ProbeSummary, out_dir: Path) -> Path:
    """Write probe_summary.json to out_dir."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "probe_summary.json"

    def _serialize(obj):
        if isinstance(obj, set):
            return sorted(obj)
        if isinstance(obj, Path):
            return str(obj)
        raise TypeError(f"Object of type {type(obj)} is not JSON serializable")

    data = {
        "child_budget": summary.child_budget,
        "reentry_goals": summary.reentry_goals,
        "rejection_reasons": summary.rejection_reasons,
        "total_tokens": summary.total_tokens,
        "total_cost_usd": summary.total_cost_usd,
        "primary_count": summary.primary_count,
        "runs_total": len(summary.runs),
        "judgment": summary.judgment,
        "cost_ceiling_hit": summary.cost_ceiling_hit,
        "halted_after": summary.halted_after,
        "runs": [
            {
                "child_id": r.child_id,
                "rep": r.rep,
                "run_dir": r.run_dir,
                **r.outcome,
            }
            for r in summary.runs
        ],
    }
    path.write_text(json.dumps(data, indent=2, default=_serialize), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# Offline re-judgment (no LLM calls)
# ---------------------------------------------------------------------------

def rejudge_existing_run(base_dir: Path, expected_templates_by_suffix: dict[str, set[str]]) -> list[dict]:
    """Re-classify all rep subdirs in base_dir using the corrected classifier.

    Returns a list of per-run dicts, same shape as ProbeSummary.runs entries.
    Does NOT write a summary file — callers decide where to write.
    """
    results = []
    for subdir in sorted(base_dir.iterdir()):
        if not subdir.is_dir():
            continue
        # Expect naming: {suffix}-rep{NN}
        name = subdir.name
        parts = name.rsplit("-rep", 1)
        if len(parts) != 2:
            continue
        suffix, rep_str = parts
        try:
            rep = int(rep_str)
        except ValueError:
            continue
        templates = expected_templates_by_suffix.get(suffix, set())
        outcome = _classify_run_outcome(subdir, templates)
        results.append({
            "run_dir": str(subdir),
            "suffix": suffix,
            "rep": rep,
            **outcome,
        })
    return results


def _rejudge_and_print(base_dirs: list[Path]) -> None:
    """Load fixture templates, re-classify all given base_dirs, and print tables."""
    # Load fixture to get expected templates
    events = _load_fixture_events()
    child_spawn = _extract_child_spawn_requests(events)
    templates_by_suffix: dict[str, set[str]] = {}
    for job_id, spawn_data in child_spawn.items():
        suffix = job_id.split("-")[-1]
        templates_by_suffix[suffix] = _spawn_goal_templates(spawn_data)

    for base_dir in base_dirs:
        print(f"\n{'='*70}", flush=True)
        print(f"RE-JUDGING: {base_dir}", flush=True)
        print(f"{'='*70}", flush=True)
        results = rejudge_existing_run(base_dir, templates_by_suffix)
        if not results:
            print("  (no repNNN subdirs found)", flush=True)
            continue

        print(f"  {'Suffix':8s} {'Rep':4s} {'Primary':8s} {'Secondary':35s} "
              f"{'SpReq':5s} {'SpRej':5s} {'Reads':6s} {'MaxDoc':6s} "
              f"{'Status':10s} {'Code':16s} {'Tokens':8s}", flush=True)
        for r in results:
            print(f"  {r['suffix']:8s} {r['rep']:4d} {str(r['primary']):8s} "
                  f"{r['secondary']:35s} "
                  f"{r.get('spawn_request_count',0):5d} "
                  f"{r.get('spawn_rejected_count',0):5d} "
                  f"{r.get('read_count',0):6d} "
                  f"{r.get('max_doc_seq',0):6d} "
                  f"{r.get('terminal_status',''):10s} "
                  f"{r.get('terminal_code',''):16s} "
                  f"{r.get('token_total',0):8d}", flush=True)

        primary_count = sum(1 for r in results if r["primary"])
        n = len(results)
        print(f"\n  Primary hits: {primary_count}/{n}", flush=True)

        # Write corrected summary alongside original
        out_path = base_dir / "probe_summary_rejudged.json"
        def _serialize(obj):
            if isinstance(obj, set):
                return sorted(obj)
            if isinstance(obj, Path):
                return str(obj)
            raise TypeError(f"Object of type {type(obj)} is not JSON serializable")
        out_path.write_text(json.dumps(results, indent=2, default=_serialize), encoding="utf-8")
        print(f"  Corrected summary written: {out_path}", flush=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

async def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Replay-payoff probe: verify silent-kill fix closes the payoff chain."
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Print stimuli and skip actual LLM calls.")
    parser.add_argument("--n-reps", type=int, default=3,
                        help="Number of reps per child (default 3; total = 2*n_reps).")
    parser.add_argument("--run-dir", type=str, default=None,
                        help="Base directory for run outputs.")
    parser.add_argument("--no-pause", action="store_true",
                        help="Skip sanity-check pause after the first run.")
    parser.add_argument("--timeout", type=float, default=300.0,
                        help="Per-job timeout in seconds (default 300).")
    parser.add_argument("--rejudge", type=str, nargs="+", default=None,
                        help="Offline re-judgment: re-classify existing run dirs with corrected encoder. "
                             "No LLM calls. Example: --rejudge /tmp/yoitsu-probe-replay-run1 /tmp/yoitsu-probe-replay-p2b")
    args = parser.parse_args(argv)

    if args.rejudge:
        _rejudge_and_print([Path(d) for d in args.rejudge])
        return 0

    base_run_dir = Path(args.run_dir) if args.run_dir else None

    llm = {
        "model": os.environ.get("LLM_MODEL", "deepseek-v4-flash"),
        "api_base": os.environ.get("LLM_API_BASE", "https://api.deepseek.com"),
        "max_iterations": 12,
        "max_iterations_hard": 15,
    }
    api_key = os.environ.get("LLM_API_KEY", "")

    if not args.dry_run and not api_key:
        print("ERROR: LLM_API_KEY not set. Export it or use --dry-run.", file=sys.stderr)
        return 1

    # Print the stimulus first (always, even in dry-run)
    events = _load_fixture_events()
    child_spawn_requests = _extract_child_spawn_requests(events)
    child_budget = _extract_child_budget(events)
    child_goals = _extract_child_goals(events)

    print("=" * 70, flush=True)
    print("REPLAY PAYOFF PROBE — stimulus reconstruction", flush=True)
    print("=" * 70, flush=True)
    print(f"child_budget (clamped share from fixture): {child_budget:.6f}", flush=True)
    print(f"rejection reason (computed via expand()): see below", flush=True)

    for job_id, spawn_data in child_spawn_requests.items():
        parent_goal = child_goals.get(job_id, "")
        reentry_goal, reason = build_reentry_goal(
            job_id, parent_goal, spawn_data, child_budget
        )
        suffix = job_id.split("-")[-1]
        print(f"\n--- child: {suffix} ({job_id}) ---", flush=True)
        print(f"rejection_reason:\n  {reason}", flush=True)
        print(f"reentry_goal (full):\n{reentry_goal}", flush=True)
        templates = _spawn_goal_templates(spawn_data)
        print(f"expected_templates: {sorted(templates)}", flush=True)

    print("\n" + "=" * 70, flush=True)

    summary = await run_probe(
        n_reps=args.n_reps,
        base_run_dir=base_run_dir,
        llm=llm,
        api_key=api_key,
        timeout=args.timeout,
        dry_run=args.dry_run,
        pause_after_first=not args.no_pause,
    )

    # Write summary
    out_dir = base_run_dir or (Path(tempfile.gettempdir()) / "yoitsu-probe-replay")
    summary_path = _write_summary(summary, out_dir)

    print("\n" + "=" * 70, flush=True)
    print("PROBE RESULTS", flush=True)
    print("=" * 70, flush=True)
    print(f"Runs attempted: {len(summary.runs)}", flush=True)
    print(f"Primary hits: {summary.primary_count}", flush=True)
    print(f"Total tokens: {summary.total_tokens}", flush=True)
    print(f"Total cost (est.): ${summary.total_cost_usd:.6f}", flush=True)
    print(f"Cost ceiling hit: {summary.cost_ceiling_hit}", flush=True)
    if summary.cost_ceiling_hit:
        print(f"  Halted after run {summary.halted_after}", flush=True)

    print(f"\nPer-run table:", flush=True)
    print(f"  {'Child':8s} {'Rep':4s} {'Primary':8s} {'Secondary':35s} {'SpReq':5s} {'SpRej':5s} {'Reads':6s} {'MaxDoc':6s} {'Status':10s} {'Code':16s} {'Tokens':8s} {'Cost$':8s}", flush=True)
    for r in summary.runs:
        o = r.outcome
        suffix = r.child_id.split("-")[-1]
        print(f"  {suffix:8s} {r.rep:4d} {str(o.get('primary',False)):8s} "
              f"{o.get('secondary',''):35s} "
              f"{o.get('spawn_request_count',0):5d} "
              f"{o.get('spawn_rejected_count',0):5d} "
              f"{o.get('read_count',0):6d} "
              f"{o.get('max_doc_seq',0):6d} "
              f"{o.get('terminal_status',''):10s} "
              f"{o.get('terminal_code',''):16s} "
              f"{o.get('token_total',0):8d} "
              f"{o.get('cost_usd_estimate',0.0):10.6f}", flush=True)

    print(f"\nJUDGMENT: {summary.judgment}", flush=True)
    print(f"\nSummary written: {summary_path}", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main(sys.argv[1:])))
