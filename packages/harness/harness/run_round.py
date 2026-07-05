"""Driver: run one agent -> {agent x N} -> reentrant-agent round and score it.

This is the experiment's outermost shell. It wires the real pieces together --
the in-process EventBus (JSONL sink), the LocalProcessBackend (each job is a real
``palimpsest`` subprocess writing events back over a pipe), and the
LocalOrchestrator (fork/join + spawn-DAG edge stamping + join rehydration) -- and
drives a single deterministic task to completion.

Data flow for one round (C1 single-role, §2.5):

  1. The root agent subprocess is launched with the task goal. Its (scripted) mock
     LLM emits one ``spawn`` carrying N agent sub-tasks (leaf agents, one per
     sub-problem).
  2. The orchestrator fans out N leaf agent subprocesses. Each leaf agent's mock
     emits a ``write_file`` to ``shared/<key>`` (shared-dir write) then idles
     with its answer summary.
  3. record-then-act means each leaf agent's ``agent.job.completed`` is on disk
     before the orchestrator reacts, so when all leaf agents are terminal the
     orchestrator launches the ROOT AGENT's next scriptio (reentrant, §11.4),
     rehydrating the children's outcomes from the JSONL into its context.
  4. The reentrant agent scriptio emits a ``read_file`` from ``shared/<key>``
     (shared-dir read) then aggregates the children's answers and writes
     ``answers.json``.
  5. This shell scores ``answers.json`` against the task ground truth and
     publishes one ``evaluation.score`` event onto the same lineage plane -- so
     the DAG edges and the score land in one log.

Mock phase: the answers are scripted correct, so the score is 1.0 by construction
-- proving the plumbing. Swapping the mock for a real LLM (unset the script, set
an API key) reuses every line below.

Monorepo note: this package is a uv workspace member, so trenni / palimpsest /
yoitsu_contracts resolve via the shared venv -- no sys.path juggling. The
LocalProcessBackend moved to ``palimpsest.job`` (the unit I/O boundary), and the
palimpsest binary is found via ``shutil.which`` under ``uv run`` (or the
PALIMPSEST_BIN env override), so no hardcoded venv path.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from trenni.config import PodmanRuntimeConfig, RuntimeConfig, TrenniConfig
from trenni.event_bus import EventBus, JsonlSink
from trenni.event_log import JsonlEventLog
from trenni.local_orchestrator import LocalOrchestrator
from trenni.runtime_builder import build_runtime_defaults
from palimpsest.job.local_process_backend import LocalProcessBackend

from harness.scorer import publish_score, read_answers_file, score
from harness.tasks import TaskInstance, gen_task
from harness.forensic import gen_forensic_case, build_perfect_deliverable, ForensicCase, write_corpus_files
from harness.forensic_scorer import score_forensic, ForensicScoreResult

# The experiment-evo bundle supplies roles/, prompts/, contexts/, tools/ to the
# child. It is a sibling package directory (not importable as a module -- the
# runner adds it to sys.path and loads roles by path).
EVO_WORKSPACE = Path(__file__).resolve().parent.parent.parent / "experiment-evo"


@dataclass
class RoundResult:
    task: TaskInstance
    answers: dict
    score_value: float
    log_path: Path
    answers_path: Path


def _build_mock_script(task: TaskInstance, answers_path: Path) -> dict:
    """The task-agnostic replay script the child mock LLM consumes.

    - ``spawn_tasks``: one agent per sub-problem (C1 single-role, §2.5); the key
      rides role-internal ``params`` (never task semantics), the interval rides the
      goal text.
    - ``actor_answers``: the correct answer per key (mock phase => score 1.0).
      The dict name is kept for backward compat; it maps sub-problem key -> answer.
    - ``answers_path``: absolute path the reentrant agent writes the aggregated JSON to.
    """
    return {
        "spawn_tasks": [
            {"goal": sp.actor_goal(), "role": "agent", "params": {"key": sp.key}}
            for sp in task.subproblems
        ],
        "actor_answers": dict(task.ground_truth),
        "answers_path": str(answers_path),
    }


_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)
_BARE_JSON = re.compile(r"\{[^{}]*\}")


def _extract_answer_object(text: str, keys: tuple[str, ...]) -> dict | None:
    """Pull the first JSON object that carries every answer key out of free text.

    Tries fenced ```json blocks first (what a model usually emits), then any bare
    ``{...}``. Returns None if no candidate covers the keys."""
    wanted = set(keys)
    for candidate in (*_FENCED_JSON.findall(text), *_BARE_JSON.findall(text)):
        try:
            obj = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and wanted <= set(obj):
            return obj
    return None


def _recover_answers_from_log(log_path: Path, keys: tuple[str, ...]) -> dict:
    """Recover the aggregated answers from a completion summary in the log.

    The join states the final ``answers.json`` content in its summary; the root
    planner usually echoes it too. Scan terminal events newest-first (the join
    completes last) and return the first object that covers all keys."""
    log = JsonlEventLog(log_path)
    completed = log.read(type_="agent.job.completed")
    for ev in reversed(completed):
        obj = _extract_answer_object(str(ev.data.get("summary") or ""), keys)
        if obj is not None:
            return obj
    return {}


def _trenni_config(default_llm: dict | None = None) -> TrenniConfig:
    # Local light path: no pasloe, subprocess runtime. With default_llm empty the
    # contract defaults apply (model claude-* with no key in the child env => the
    # runner selects the mock gateway); the real phase passes model/api_base here.
    return TrenniConfig(
        pasloe_url="",
        runtime=RuntimeConfig(kind="local", podman=PodmanRuntimeConfig()),
        default_llm=dict(default_llm or {}),
    )


# OpenAI-compatible env var the child reads for the key (LLMConfig.api_key_env).
_REAL_KEY_ENV = "OPENAI_API_KEY"


async def run_round(
    seed: int,
    n: int = 3,
    run_dir: Path | None = None,
    timeout: float = 180.0,
    llm: dict | None = None,
    api_key: str | None = None,
) -> RoundResult:
    """Drive one round. ``llm=None`` => scripted mock phase (answers are correct by
    construction). Pass an ``llm`` config dict + ``api_key`` to run the real-LLM
    phase against an OpenAI-compatible endpoint; the same wiring is reused, only the
    child's gateway selection differs."""
    task = gen_task(seed=seed, n=n)

    run_dir = run_dir or (Path(tempfile.gettempdir()) / "yoitsu-runs" / f"seed{seed}-n{n}")
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "events.jsonl"
    answers_path = run_dir / "answers.json"
    script_path = run_dir / "mock_script.json"
    work_root = run_dir / "work"
    for stale in (log_path, answers_path):
        stale.unlink(missing_ok=True)

    real_mode = llm is not None
    if real_mode:
        # Real-LLM phase: no script (the runner must NOT select the mock gateway),
        # and the key must be visible in the child env under LLMConfig.api_key_env.
        os.environ.pop("PALIMPSEST_MOCK_SCRIPT", None)
        os.environ.pop("ANTHROPIC_API_KEY", None)
        if api_key:
            os.environ[_REAL_KEY_ENV] = api_key
        default_llm = {"api_key_env": _REAL_KEY_ENV, **llm}
    else:
        # Mock phase: point the child mock at the replay script and make sure no real
        # API key is visible, or the runner would bypass the mock gateway.
        script_path.write_text(
            json.dumps(_build_mock_script(task, answers_path), indent=2), encoding="utf-8"
        )
        os.environ["PALIMPSEST_MOCK_SCRIPT"] = str(script_path)
        for key_env in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            os.environ.pop(key_env, None)
        default_llm = None

    config = _trenni_config(default_llm)
    defaults = build_runtime_defaults(config)
    bus = EventBus(JsonlSink(log_path))
    backend = LocalProcessBackend(
        defaults,
        work_root=str(work_root),
        bus=bus,
    )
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
            task_id=task.task_id,
            goal=task.planner_goal(),
            role="agent",
            bundle="",
            repo="",
            timeout=timeout,
        )
        # All jobs are terminal; score the deliverable and publish on the SAME bus
        # (before stop, per the persistence contract) so the score is in the log.
        # Primary channel: the answers.json file (the scripted mock writes it to a
        # known path). Fallback: a real join LLM writes answers.json into its own
        # ephemeral workspace (cleaned up on exit) but reliably restates the final
        # JSON in its completion summary -- recover it from the log so the run is
        # scoreable without depending on the model writing to an exact host path.
        answers = read_answers_file(answers_path)
        if not answers:
            answers = _recover_answers_from_log(log_path, task.answer_keys)
        # Materialize the resolved answers as the canonical run deliverable at a
        # known path. The agent writes its deliverable inside its own workspace
        # (and rides the summary channel, D8); the harness owns run_dir and the
        # agent cannot write here (SharedDirCapability path confinement), so the
        # harness persists the recovered answers itself.
        if answers:
            answers_path.write_text(json.dumps(answers))
        result = score(answers, task.ground_truth)
        publish_score(bus, result, task_id=task.task_id, seed=seed)
    finally:
        await bus.stop()
        await backend.close()

    return RoundResult(
        task=task,
        answers=answers,
        score_value=result.scalar,
        log_path=log_path,
        answers_path=answers_path,
    )


@dataclass
class ForensicRoundResult:
    case: ForensicCase
    deliverable: dict
    score_result: ForensicScoreResult
    run_dir: Path | None = None
    log_path: Path | None = None
    harness_token_ceiling_hit: bool = False  # set when round tokens exceed HARNESS_TOKEN_CEILING


def _tally_round_tokens(log_path: Path) -> tuple[int, int]:
    """Return (total_input_tokens, total_output_tokens) across all agent.llm.response events.

    MUST read llm.response (per-call, immediate), NOT agent.job.completed: an
    in-flight job's spend is invisible to completed-based tallies until it
    terminates, so the live token watcher would systematically undercount and
    fire late — P4 pilot thrash rounds overshot the ceiling ~2× this way
    (rounds reported ~$0.65 were actually ~$1.2 on disk; 2026-07-03).
    """
    if not log_path or not log_path.exists():
        return 0, 0
    total_in = total_out = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if ev.get("type") == "agent.llm.response":
            d = ev.get("data", {}) or {}
            total_in += int(d.get("input_tokens", 0) or 0)
            total_out += int(d.get("output_tokens", 0) or 0)
    return total_in, total_out


def _tally_cache_tokens(log_path: Path) -> tuple[int, int]:
    """Return (total_cache_hit_tokens, total_cache_miss_tokens) from agent.llm.response events.

    These are the provider-side context-cache split fields (DeepSeek: prompt_cache_hit/miss_tokens).
    Hit tokens are billed at ~1/10 rate; miss tokens at full input rate.  Used for post-hoc
    real-wallet accounting: wallet_cost = hit×price_in×0.1 + miss×price_in + out×price_out.
    Returns (0, 0) when the log is absent or the provider does not report cache splits."""
    if not log_path or not log_path.exists():
        return 0, 0
    total_hit = total_miss = 0
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if ev.get("type") == "agent.llm.response":
            d = ev.get("data", {}) or {}
            total_hit += int(d.get("cache_hit_tokens", 0) or 0)
            total_miss += int(d.get("cache_miss_tokens", 0) or 0)
    return total_hit, total_miss


def _allocate_forensic_run_dir(seed: int, coupling_factor: int, n_docs: int) -> Path:
    """A fresh, non-clobbering persisted run_dir for one forensic-agent round.

    The old default (``yoitsu-forensic/seed{seed}``) put every repetition of the
    same seed on the SAME path and unlinked the log at start, so N reps clobbered
    down to one survivor (v1-next-plan threat 8: without per-run persistence the
    放量 logs are lost and nothing is bisectable). Namespace by the knobs that
    define the cell, then auto-increment a ``run-NN`` leaf so reps coexist."""
    base = Path(tempfile.gettempdir()) / "yoitsu-forensic" / f"seed{seed}-cf{coupling_factor}-n{n_docs}"
    base.mkdir(parents=True, exist_ok=True)
    existing = [int(p.name[4:]) for p in base.glob("run-*") if p.name[4:].isdigit()]
    return base / f"run-{(max(existing) + 1) if existing else 1:02d}"


def _bundle_provenance() -> dict:
    """Fingerprint the experiment-evo bundle so each run self-describes its arm.

    A run's behaviour depends on the prompt it was given, but the four case ints
    don't capture it — P2's old-vs-washed arms differ ONLY by prompts/agent.md.
    Record the prompt's content hash + the repo git SHA (dirty-flagged) so an
    analyzer never has to guess which arm a run belongs to (v1-next-plan threat 8:
    engineering-level attribution is the prerequisite for statistical attribution)."""
    import hashlib
    import subprocess

    prov: dict = {}
    prompt_path = EVO_WORKSPACE / "prompts" / "agent.md"
    try:
        prov["prompt_sha256"] = hashlib.sha256(prompt_path.read_bytes()).hexdigest()[:16]
    except OSError:
        prov["prompt_sha256"] = ""
    try:
        sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(EVO_WORKSPACE),
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--", "prompts/agent.md"], cwd=str(EVO_WORKSPACE),
            capture_output=True, text=True, timeout=5,
        ).stdout.strip()
        prov["bundle_git_sha"] = sha
        prov["prompt_dirty"] = bool(dirty)
    except (OSError, subprocess.SubprocessError):
        prov["bundle_git_sha"] = ""
        prov["prompt_dirty"] = None
    return prov


def run_forensic_round(
    seed: int,
    *,
    coupling_factor: int = 0,
    n_questions: int = 4,
    n_docs: int = 200,
) -> ForensicRoundResult:
    """Drive one offline forensic round (mock path only — no real LLM calls).

    Generates a ForensicCase, builds a perfect mock deliverable (all planted
    chain nodes with correct doc citations and correct final answers), scores
    it, and returns the result.

    This function is synchronous because the mock forensic path is fully
    in-process (no subprocess orchestration needed for the mock).  The caller
    can use it directly to prove the forensic pipeline end-to-end.
    """
    case = gen_forensic_case(
        seed=seed,
        n_questions=n_questions,
        n_docs=n_docs,
        coupling_factor=coupling_factor,
    )
    deliverable = build_perfect_deliverable(case)
    score_result = score_forensic(deliverable, case)
    return ForensicRoundResult(
        case=case,
        deliverable=deliverable,
        score_result=score_result,
    )


def _iter_balanced_json(text: str):
    """Yield each top-level balanced ``{...}`` substring in *text*.

    Unlike the flat ``_BARE_JSON`` regex, this handles NESTED objects — the
    forensic deliverable is ``{q1: {answer, chain:[...]}, ...}`` (nested), which a
    non-nesting regex cannot capture."""
    depth = 0
    start = -1
    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                yield text[start:i + 1]
                start = -1


def _extract_deliverable(text: str, keys: tuple[str, ...]) -> dict:
    """First balanced JSON object in *text* whose keys cover every answer key."""
    wanted = set(keys)
    for candidate in _iter_balanced_json(text or ""):
        try:
            obj = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and wanted <= set(obj):
            return obj
    return {}


def _read_deliverable_from_workspace(work_root: Path, keys: tuple[str, ...]) -> dict:
    """Harvest the deliverable from the root agent's repo/ workspace (D3 channel).

    The root writes its final answers.json into repo/ (its workspace); the harness
    owns run_dir/work/ but not the exact ephemeral container dir, so glob for
    answers.json, prefer the root job's workspace, and accept the first valid JSON
    object covering all answer keys. This is the primary channel; the completion
    summary (which a real model may render as prose/markdown, not JSON) is fallback."""
    wanted = set(keys)
    candidates = sorted(work_root.rglob("answers.json"))
    # Prefer the root job's workspace (container name contains '-root').
    candidates.sort(key=lambda p: (0 if "-root" in str(p) else 1, len(str(p))))
    for path in candidates:
        try:
            obj = json.loads(path.read_text())
        except (json.JSONDecodeError, ValueError, OSError):
            continue
        if isinstance(obj, dict) and wanted <= set(obj):
            return obj
    return {}


def _recover_forensic_deliverable(log_path: Path, keys: tuple[str, ...]) -> dict:
    """Recover the forensic deliverable from the root's completion summary (D8).

    The forensic deliverable rides the terminal completion summary (the agent's
    repo/ workspace is ephemeral). Scan completions newest-first (the reentrant
    root completes last) and return the first object covering all answer keys."""
    log = JsonlEventLog(log_path)
    completed = log.read(type_="agent.job.completed")
    for ev in reversed(completed):
        obj = _extract_deliverable(str(ev.data.get("summary") or ""), keys)
        if obj:
            return obj
    return {}


async def run_forensic_agent_round(
    seed: int,
    *,
    coupling_factor: int = 0,
    n_questions: int = 4,
    n_docs: int = 200,
    run_dir: Path | None = None,
    timeout: float = 300.0,
    llm: dict | None = None,
    api_key: str | None = None,
    root_budget: float = 1.0,
) -> ForensicRoundResult:
    """Drive one forensic round with REAL spawned agents (§4.4).

    Unlike ``run_forensic_round`` (offline: perfect deliverable, no agents), this
    runs the mechanism-clean ``agent_goal`` through the orchestrator with real
    subprocess agents. The corpus is materialized as files in a host dir and seeded
    into every agent's ``repo/corpus/`` by CorpusCapability (D3: corpus lives in
    repo/). The deliverable is recovered from the root's completion summary (D8) and
    scored with ``score_forensic``.

    ``llm`` selects the real-LLM phase (OpenAI-compatible ``llm`` config + ``api_key``).
    The mock phase for the forensic agent-round is not wired yet — use the offline
    ``run_forensic_round`` for a no-agent deterministic pass.
    """
    if llm is None:
        raise NotImplementedError(
            "run_forensic_agent_round currently requires a real llm config; the "
            "forensic mock LLM is not wired yet. Use run_forensic_round for the "
            "offline (no-agent) deterministic path."
        )

    case = gen_forensic_case(
        seed=seed, n_questions=n_questions, n_docs=n_docs, coupling_factor=coupling_factor
    )

    run_dir = run_dir or _allocate_forensic_run_dir(seed, coupling_factor, n_docs)
    run_dir.mkdir(parents=True, exist_ok=True)
    log_path = run_dir / "events.jsonl"
    log_path.unlink(missing_ok=True)
    work_root = run_dir / "work"

    # Persist the four ints that deterministically reconstruct the ForensicCase
    # (gen_forensic_case is pure), so the offline analyzer (harness.analyze) can
    # rebuild the GT for §8 machine-matching without re-serialising the case.
    # Also record the three economic knobs (root_budget/min_cost/spawn_cost) so
    # every run self-describes its arm — bisect and cross-arm comparison are only
    # reliable when the knob values are in the log, not inferred from code state.
    from palimpsest.runtime.roles import RoleManager as _RoleManager
    _rm = _RoleManager(str(EVO_WORKSPACE))
    _agent_meta = _rm.get_definition("agent")
    _min_cost_knob = _agent_meta.min_cost if _agent_meta else None
    from trenni.config import TrenniConfig as _TC
    _spawn_cost_knob = _TC().spawn_cost
    from trenni.local_orchestrator import _ledger_reclaim_enabled as _lre
    (run_dir / "run_meta.json").write_text(
        json.dumps({
            "task": "forensic-agent", "seed": seed, "n_questions": n_questions,
            "n_docs": n_docs, "coupling_factor": coupling_factor,
            # Corpus generation version (v1 = rng.choice with replacement,
            # v2 = exhaustive product shuffle without replacement — guaranteed unique;
            # runs without this field = v1; cross-version comparison invalid).
            "corpus_gen_version": 2,
            # Economic knobs (P4 B* scan — record at run start for bisect traceability)
            "root_budget": root_budget,
            "min_cost": _min_cost_knob,
            "spawn_cost": _spawn_cost_knob,
            # Credit-gate semantics version: "predictive-v1" projects the next
            # call at the last call's cost (debt ① slack 收紧, 2026-07-05).
            # Runs without this field used the post-hoc gate (slack 4–9.5%).
            "cost_gate": "predictive-v1",
            # Settle-reclaim switch state at run time (HARNESS_LEDGER_RECLAIM env,
            # default ON). OFF reproduces the stranded-share economy (control arm).
            # Replaces the removed HARNESS_SHARE_REFUND ("share_refund" in older
            # run_meta — that implementation had the inflight leak).
            "ledger_reclaim": _lre(),
            **_bundle_provenance(),
        }, indent=2),
        encoding="utf-8",
    )

    # Materialize the corpus to a host dir; CorpusCapability copies it into each
    # agent's repo/corpus/ (inherited across the spawn-tree via YOITSU_CORPUS_ROOT).
    corpus_src = run_dir / "corpus_src"
    write_corpus_files(case, corpus_src)                 # -> corpus_src/corpus/<doc_id>.txt
    corpus_root = str(corpus_src / "corpus")

    # Real-LLM phase: no mock script; key visible under LLMConfig.api_key_env.
    os.environ.pop("PALIMPSEST_MOCK_SCRIPT", None)
    os.environ.pop("ANTHROPIC_API_KEY", None)
    if api_key:
        os.environ[_REAL_KEY_ENV] = api_key
    # Endgame/legacy watchdog: the 30 s LLMConfig default self-SIGKILLs the
    # scriptio when one final no-tools call runs long — under channel load this
    # killed 7/22 legacy-chain rounds (terminal event AND legacy note lost).
    # 120 s keeps the hang bound while surviving the provider's slow tail.
    _endgame_timeout = float(os.environ.get("HARNESS_ENDGAME_TIMEOUT", "120"))
    default_llm = {"api_key_env": _REAL_KEY_ENV,
                   "endgame_timeout_seconds": _endgame_timeout, **llm}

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

    # --- M3 cross-round failure feedback injection (minimal hook) -------------
    # HARNESS_INJECT_FROM=<prior_run_dir>: append factual end-state notice to
    # the root agent's goal for the treatment arm of the M3 probe.
    # When unset (control arm), goal is unchanged — zero perturbation.
    _agent_goal = case.agent_goal()
    from harness.failure_feedback import apply_injection as _apply_injection
    _agent_goal = _apply_injection(_agent_goal)
    # HARNESS_LEGACY_FROM=<prior_round_dir>: append predecessor root's legacy
    # note + reader-side disposition instruction (legacy-chain primary arm).
    from harness.legacy_chain import apply_legacy_injection as _apply_legacy
    _agent_goal = _apply_legacy(_agent_goal)

    # --- Online token guardrail (Defect 1 fix) --------------------------------
    # The event log is per-batch flushed (JsonlSink._write_sync calls fh.flush()
    # after every batch write), so _tally_round_tokens can safely read a live log.
    # We poll every 10 s and abort the round if the running total exceeds the
    # ceiling BEFORE the round ends naturally — preventing 4x+ cost overruns.
    # This is harness-side only; the agent never sees it (no event, no signal).
    _token_ceiling = int(os.environ.get("HARNESS_TOKEN_CEILING", "2000000"))
    _ceiling_hit_online = False

    async def _token_watcher() -> None:
        nonlocal _ceiling_hit_online
        if _token_ceiling <= 0:
            return
        while True:
            await asyncio.sleep(10)
            _in, _out = _tally_round_tokens(log_path)
            if _in + _out > _token_ceiling:
                _ceiling_hit_online = True
                # Signal the orchestrator that the round is done so run_round()
                # returns; record-then-act invariant is preserved (existing events
                # are already on disk via the JsonlSink flush).
                orch._done.set()
                return

    _watcher_task = asyncio.create_task(_token_watcher())
    try:
        await orch.run_round(
            task_id=case.task_id,
            goal=_agent_goal,
            role="agent",
            bundle="",
            repo="",
            budget=root_budget,
            corpus_root=corpus_root,
            timeout=timeout,
        )
        # Primary: the deliverable the root wrote into its repo/ workspace (D3).
        # Fallback: recover from the completion summary (D8) if the workspace copy
        # is absent (e.g. cleaned up, or the model only restated it in prose).
        deliverable = _read_deliverable_from_workspace(work_root, case.answer_keys)
        if not deliverable:
            deliverable = _recover_forensic_deliverable(log_path, case.answer_keys)
    finally:
        _watcher_task.cancel()
        try:
            await _watcher_task
        except asyncio.CancelledError:
            pass
        await bus.stop()
        await backend.close()

    score_result = score_forensic(deliverable, case)

    # Final tally (the watcher has 10 s granularity; run the definitive count
    # at round end to complement it — the final tally may catch the last batch).
    _total_in, _total_out = _tally_round_tokens(log_path)
    _total_tokens = _total_in + _total_out
    _ceiling_hit = _ceiling_hit_online or bool(_token_ceiling > 0 and _total_tokens > _token_ceiling)
    # Cache split for real-wallet accounting: wallet ≈ hit×price_in×0.1 + miss×price_in + out×price_out
    _cache_hit, _cache_miss = _tally_cache_tokens(log_path)

    # Persist token ceiling flag + score results to run_meta.json so the offline
    # analyzer (harness.analyze) can use them as authoritative sources.
    _meta_path = run_dir / "run_meta.json"
    try:
        _meta = json.loads(_meta_path.read_text(encoding="utf-8")) if _meta_path.exists() else {}
        # Always record token totals (not just on ceiling hit) for post-hoc wallet accounting
        _meta["total_input_tokens"] = _total_in
        _meta["total_output_tokens"] = _total_out
        # Cache split (provider context-cache; 0 when provider does not report)
        _meta["cache_hit_tokens"] = _cache_hit
        _meta["cache_miss_tokens"] = _cache_miss
        if _ceiling_hit:
            _meta["harness_token_ceiling_hit"] = True
        # Defect 2 fix: write score results back so classify_run can use them
        # as the authoritative source for answers_produced (workspace deliverable
        # lives in work_root, not the event log, so event inference can't see it).
        _meta["solved"] = score_result.solved
        _meta["chain_recall"] = score_result.chain_recall
        _meta["citation_validity"] = score_result.citation_validity
        _meta["precision"] = score_result.precision
        _meta_path.write_text(json.dumps(_meta, indent=2), encoding="utf-8")
    except OSError:
        pass

    return ForensicRoundResult(
        case=case, deliverable=deliverable, score_result=score_result,
        run_dir=run_dir, log_path=log_path,
        harness_token_ceiling_hit=_ceiling_hit,
    )


def _summarise(res: RoundResult) -> str:
    log = JsonlEventLog(res.log_path)
    launched = log.read(type_="supervisor.job.launched")
    edges = [(e.data.get("parent_job_id", ""), e.data.get("job_id", ""), e.data.get("role", "")) for e in launched]
    scores = log.read(type_="evaluation.score")
    lines = [
        f"task={res.task.task_id}  score={res.score_value}",
        f"answers={res.answers}",
        f"ground_truth={res.task.ground_truth}",
        "spawn-DAG (parent -> job [role]):",
    ]
    for parent, job, role in edges:
        lines.append(f"  {parent or '(root)'} -> {job} [{role}]")
    lines.append(f"evaluation.score events: {[s.data.get('score') for s in scores]}")
    return "\n".join(lines)


async def _main() -> int:
    # usage: run_round [seed] [n]                         -> primecount mock phase
    #        run_round real [seed] [n]                     -> real-LLM phase, reads
    #          LLM_API_BASE / LLM_MODEL / LLM_API_KEY from the env (keys stay out
    #          of the codebase).
    #        run_round forensic [seed] [n_questions]       -> forensic mock phase
    #        run_round forensic-agent [seed] [n_q] [n_docs] [coupling] -> forensic
    #          REAL-agent round, reads LLM_API_BASE / LLM_MODEL / LLM_API_KEY from
    #          the env. coupling defaults 0; §2 calibration runs 0 vs 1.
    argv = sys.argv[1:]

    # Forensic REAL-agent round (§4.4): spawns real subprocess agents against the
    # forensic task with the corpus materialized into repo/ (CorpusCapability).
    if bool(argv) and argv[0] == "forensic-agent":
        argv = argv[1:]
        seed = int(argv[0]) if len(argv) > 0 else 11
        n_questions = int(argv[1]) if len(argv) > 1 else 2
        n_docs = int(argv[2]) if len(argv) > 2 else 20
        # coupling_factor: shared sub-facts across questions = memoization
        # opportunity. v1-roadmap §2 calibration runs coupling=0 vs 1 as the A/B,
        # so it must be reachable from the CLI (was hardcoded to 0 before).
        coupling_factor = int(argv[3]) if len(argv) > 3 else 0
        # max_iterations_hard=0 disables the hard iteration cap; cost gate is the
        # primary runaway-loop bound (each iter resends history → tokens grow).
        # Re-enable via HARNESS_MAX_ITER env (any positive int).
        _hard_env = os.environ.get("HARNESS_MAX_ITER", "0")
        _hard = int(_hard_env) if _hard_env.strip() else 0
        # soft limit: scale proportionally when hard cap is set; 0 when disabled
        _soft = max(1, int(_hard * 0.8)) if _hard > 0 else 0

        # Fail-loud cost-tracking guard: if cost budget is in play (root budget
        # will be set via trenni → max_total_cost) and the model has no pricing
        # entry AND no env override, the run would silently degrade to unconstrained.
        _model = os.environ.get("LLM_MODEL", "")
        _price_in_env = os.environ.get("LLM_PRICE_INPUT_PER_M")
        _price_out_env = os.environ.get("LLM_PRICE_OUTPUT_PER_M")
        if _price_in_env is None or _price_out_env is None:
            # Check if built-in table has an entry for this model
            from palimpsest.runtime.llm import UnifiedLLMGateway
            _table_pricing = UnifiedLLMGateway._lookup_model_pricing(_model)
            if _table_pricing is None:
                raise RuntimeError(
                    f"run_forensic_agent_round: model {_model!r} has no pricing entry in the "
                    "built-in table and no env override is set. Cost tracking would be degraded "
                    "(total_cost always 0 → cost gate disabled → no runaway-loop bound). "
                    "Fix: add pricing to _MODEL_PRICING_PER_MILLION, or set env vars: "
                    "LLM_PRICE_INPUT_PER_M=<$/M> LLM_PRICE_OUTPUT_PER_M=<$/M>"
                )

        llm = {
            "model": _model,
            "api_base": os.environ.get("LLM_API_BASE", ""),
            "max_iterations": _soft,
            "max_iterations_hard": _hard,
        }
        # HARNESS_ROOT_BUDGET: root job budget (= max_total_cost for the root agent).
        # Knob for P4 B* scan: vary budget to find the threshold where independent
        # solving (wolf) becomes infeasible and decomposition becomes viable.
        # Default 1.0 preserves prior behavior; set lower to manufacture scarcity.
        _root_budget_env = os.environ.get("HARNESS_ROOT_BUDGET", "1.0")
        _root_budget = float(_root_budget_env) if _root_budget_env.strip() else 1.0
        res_fa = await run_forensic_agent_round(
            seed=seed, n_questions=n_questions, n_docs=n_docs,
            coupling_factor=coupling_factor,
            llm=llm, api_key=os.environ.get("LLM_API_KEY", ""), timeout=1200.0,
            root_budget=_root_budget,
        )
        sr = res_fa.score_result
        print(
            f"task={res_fa.case.task_id}  deliverable_keys={sorted(res_fa.deliverable)}  "
            f"chain_recall={sr.chain_recall:.3f}  citation_validity={sr.citation_validity:.3f}  "
            f"precision={sr.precision:.3f}  solved={sr.solved}"
        )
        print(f"run_dir={res_fa.run_dir}")
        print(f"knobs: root_budget={_root_budget}  (min_cost/spawn_cost in run_meta.json)")
        print(f"analyze: uv run python -m harness.analyze {res_fa.run_dir}")
        if res_fa.harness_token_ceiling_hit:
            print("HARNESS: harness_token_ceiling_hit — round token budget exceeded; stopping.")
            return 1
        print("RESULT:", "PASS" if sr.solved else "FAIL")
        return 0

    # Check for 'forensic' task flag first (additive; primecount path unchanged).
    forensic_mode = bool(argv) and argv[0] == "forensic"
    if forensic_mode:
        argv = argv[1:]
        seed = int(argv[0]) if len(argv) > 0 else 11
        n_questions = int(argv[1]) if len(argv) > 1 else 3
        res_f = run_forensic_round(seed=seed, n_questions=n_questions)
        sr = res_f.score_result
        print(
            f"task={res_f.case.task_id}  "
            f"chain_recall={sr.chain_recall:.3f}  "
            f"citation_validity={sr.citation_validity:.3f}  "
            f"precision={sr.precision:.3f}  "
            f"solved={sr.solved}"
        )
        ok = sr.chain_recall == 1.0 and sr.citation_validity == 1.0 and sr.solved
        print("RESULT:", "PASS" if ok else "FAIL")
        return 0 if ok else 1

    real = bool(argv) and argv[0] == "real"
    if real:
        argv = argv[1:]
    seed = int(argv[0]) if len(argv) > 0 else 11
    n = int(argv[1]) if len(argv) > 1 else 3

    if real:
        _hard_r = int(os.environ.get("HARNESS_MAX_ITER", "200"))
        _soft_r = max(1, int(_hard_r * 0.8))
        llm = {
            "model": os.environ.get("LLM_MODEL", ""),
            "api_base": os.environ.get("LLM_API_BASE", ""),
            # Bound each job's loop: a single leaf computes its count in a handful of
            # calls, so a tight ceiling lets a runaway worker (one that over-decomposes
            # or bash-loops every candidate) die fast instead of blowing the wall clock.
            "max_iterations": _soft_r,
            "max_iterations_hard": _hard_r,
        }
        # Real models are far slower than the mock (tens of seconds per call across
        # 5 jobs), so the round needs a generous wall-clock ceiling.
        res = await run_round(
            seed=seed, n=n, llm=llm, api_key=os.environ.get("LLM_API_KEY", ""), timeout=1200.0
        )
    else:
        res = await run_round(seed=seed, n=n)
    print(_summarise(res))
    ok = res.score_value == 1.0
    print("RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
