"""Mechanism-fact extractor and injector for M3 cross-round feedback probe.

Extracts end-state facts from a prior run's events.jsonl[.gz] + run_meta.json
and renders them as a neutral factual notice that can be appended to the root
agent's goal for the next round.

Usage
-----
  from harness.failure_feedback import extract_facts, render_notice

  # Extract facts from a prior run directory
  facts = extract_facts(Path("/tmp/yoitsu-forensic/seed11-cf2-n600/run-01"))

  # Render the factual notice
  notice = render_notice(facts)

  # The notice can be appended to a goal string (no opinions, no advice)

Environment hook (run_round.py integration)
-------------------------------------------
  HARNESS_INJECT_FROM=<prior_run_dir>
  When set, run_forensic_agent_round appends the rendered notice to the root
  agent's goal. When unset, behaviour is identical to the baseline (zero
  perturbation on the control arm).

Constraints (hard)
------------------
  - render_notice must not contain explanatory/causal/advisory language.
    Forbidden words (checked in tests): because, should, consider, try,
    fail to, died, therefore, hence, thus, caused, suggests, recommend.
  - experiment-evo/prompts/agent.md is NEVER modified.
"""

from __future__ import annotations

import gzip
import json
import re
from pathlib import Path


# ---------------------------------------------------------------------------
# Forbidden words for render_notice (advisory / causal / diagnosis)
# ---------------------------------------------------------------------------

FORBIDDEN_WORDS: tuple[str, ...] = (
    "because",
    "should",
    "consider",
    "try",
    "fail to",
    "died",
    "therefore",
    "hence",
    "thus",
    "caused",
    "suggests",
    "recommend",
)


# ---------------------------------------------------------------------------
# Event loading (supports plain .jsonl and .jsonl.gz)
# ---------------------------------------------------------------------------

def _iter_events(run_dir: Path):
    """Yield parsed event dicts from events.jsonl or events.jsonl.gz."""
    gz_path = run_dir / "events.jsonl.gz"
    plain_path = run_dir / "events.jsonl"
    if gz_path.exists():
        with gzip.open(str(gz_path), "rt", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except (json.JSONDecodeError, ValueError):
                    continue
    elif plain_path.exists():
        for line in plain_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except (json.JSONDecodeError, ValueError):
                continue


def _read_run_meta(run_dir: Path) -> dict:
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return {}
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return {}


# ---------------------------------------------------------------------------
# Tree structure helpers
# ---------------------------------------------------------------------------

def _build_parent_map(events) -> dict[str, str]:
    """job_id -> parent_job_id from supervisor.job.launched events."""
    parent_map: dict[str, str] = {}
    for ev in events:
        if ev.get("type") == "supervisor.job.launched":
            d = ev.get("data", {})
            jid = d.get("job_id", "")
            pid = d.get("parent_job_id", "") or ""
            if jid:
                parent_map[jid] = pid
    return parent_map


def _tree_depth(parent_map: dict[str, str]) -> int:
    """Maximum depth (root = 0, root's children = 1, ...).

    Convention aligned with analyze.py ``depth_of``: root has depth 0 (zero
    hops from the root), each layer of children adds 1.  The previous
    root=1 convention produced off-by-one vs. the canonical P1 instrument.
    """
    cache: dict[str, int] = {}

    def depth(jid: str) -> int:
        if jid in cache:
            return cache[jid]
        pid = parent_map.get(jid, "")
        if not pid or pid not in parent_map:
            cache[jid] = 0
            return 0
        d = 1 + depth(pid)
        cache[jid] = d
        return d

    return max((depth(j) for j in parent_map), default=0)


def _root_direct_reentry_chain(parent_map: dict[str, str]) -> list[str]:
    """Return the direct root reentry chain [root, root-r1, root-r1-r1, ...].

    A direct reentry of job X is a job whose ID is exactly X + '-r1' and
    whose parent is X.  Follows the chain to its end.
    """
    # Find root (job with no parent or parent not in map)
    root_jobs = [j for j, p in parent_map.items() if not p or p not in parent_map]
    if not root_jobs:
        return []
    root = root_jobs[0]
    chain = [root]
    current = root
    while True:
        next_r = current + "-r1"
        if next_r in parent_map and parent_map[next_r] == current:
            chain.append(next_r)
            current = next_r
        else:
            break
    return chain


# ---------------------------------------------------------------------------
# extract_facts
# ---------------------------------------------------------------------------

def extract_facts(run_dir: Path) -> dict:
    """Extract end-state facts from a run directory.

    Returns a dict with keys:
      n_docs, n_jobs, depth, n_reentry, B, spent, final_balance,
      n_spawn_req, n_rejected, shared_files (list[str]),
      answers_written (bool), solved (bool), chain_recall (float | None)
    """
    run_dir = Path(run_dir)
    meta = _read_run_meta(run_dir)
    events = list(_iter_events(run_dir))

    # --- run_meta fields ---
    n_docs = int(meta.get("n_docs", 0))
    B = float(meta.get("root_budget", 0.0))

    # Total spent = input * price_in + output * price_out (mechanism currency,
    # cache-miss basis — same nominal rates the runtime uses for budget
    # accounting; NO cache discount applied).  Rates from the canonical
    # palimpsest pricing table (commit f6fd8b5, UnifiedLLMGateway._MODEL_PRICING_PER_MILLION).
    total_in = float(meta.get("total_input_tokens", 0) or 0)
    total_out = float(meta.get("total_output_tokens", 0) or 0)
    # Derive model from events (first agent.llm.response model field) so we
    # can look up the canonical rate instead of hand-coding numbers here.
    _model_for_pricing: str | None = None
    for _ev in events:
        if _ev.get("type") == "agent.llm.response":
            _model_for_pricing = _ev.get("data", {}).get("model") or None
            if _model_for_pricing:
                break
    # Resolve via the same function gauge_audit.py uses (palimpsest canonical).
    try:
        from palimpsest.runtime.llm import UnifiedLLMGateway as _ULLMGW
        _pricing = _ULLMGW._lookup_model_pricing(_model_for_pricing or "") if _model_for_pricing else None
    except Exception:
        _pricing = None
    if _pricing is None:
        # Hardcoded fallback: deepseek-v4-flash cache-miss rates (same as
        # UnifiedLLMGateway._MODEL_PRICING_PER_MILLION entry, commit f6fd8b5).
        _pricing = (0.14, 0.28)
    _input_rate, _output_rate = _pricing
    spent = (total_in / 1_000_000.0) * _input_rate + (total_out / 1_000_000.0) * _output_rate

    solved = bool(meta.get("solved", False))
    chain_recall = float(meta["chain_recall"]) if "chain_recall" in meta else None

    # --- event-derived facts ---
    parent_map = _build_parent_map(events)
    n_jobs = len(parent_map)
    depth = _tree_depth(parent_map)

    # Root direct reentry chain
    root_chain = _root_direct_reentry_chain(parent_map)
    n_reentry = len(root_chain) - 1  # number of times root was re-entered

    # Budget lineage: last entry in root chain
    root_chain_set = set(root_chain)
    budget_lineage_events = [
        ev.get("data", {})
        for ev in events
        if ev.get("type") == "agent.job.budget_lineage"
        and ev.get("data", {}).get("job_id", "") in root_chain_set
    ]
    final_balance: float = 0.0
    if budget_lineage_events:
        final_balance = float(budget_lineage_events[-1].get("budget_granted", 0.0))

    # Spawn requests and rejections
    n_spawn_req = sum(
        len(ev.get("data", {}).get("tasks", []) or [])
        for ev in events
        if ev.get("type") == "agent.job.spawn_request"
    )
    n_rejected = sum(1 for ev in events if ev.get("type") == "agent.job.spawn_rejected")

    # Failed jobs; "silent" = terminal event synthesized by the backend because
    # the job process exited without reporting one (silent-death watchdog).
    failed_events = [ev for ev in events if ev.get("type") == "agent.job.failed"]
    n_jobs_failed = len(failed_events)
    n_jobs_failed_silent = sum(
        1 for ev in failed_events if ev.get("data", {}).get("synthetic")
    )

    # Shared files: unique keys from write_manifest across all file.flushed events
    shared_files_set: set[str] = set()
    for ev in events:
        if ev.get("type") == "file.flushed":
            for entry in ev.get("data", {}).get("write_manifest", []) or []:
                key = entry.get("key", "")
                if key:
                    shared_files_set.add(key)
    shared_files = sorted(shared_files_set)

    # answers.json written: check write_manifest for keys containing 'answers'
    # or check meta solved field as cross-check
    answers_written = any("answers" in f.lower() for f in shared_files) or bool(
        meta.get("solved", False)
    )
    # Also check if any completed event has answers in summary or workspace
    # Authoritative: use meta["solved"] when available
    if "solved" in meta:
        answers_written = bool(meta["solved"])

    facts = {
        "n_docs": n_docs,
        "n_jobs": n_jobs,
        "depth": depth,
        "n_reentry": n_reentry,
        "B": B,
        "spent": spent,
        "final_balance": final_balance,
        "n_spawn_req": n_spawn_req,
        "n_rejected": n_rejected,
        "n_jobs_failed": n_jobs_failed,
        "n_jobs_failed_silent": n_jobs_failed_silent,
        "shared_files": shared_files,
        "answers_written": answers_written,
        "solved": solved,
        "chain_recall": chain_recall,
    }
    facts.update(_pathology_facts(run_dir))
    return facts


def _pathology_facts(run_dir: Path) -> dict:
    """End-state pathology FACTS via the reentry_forensics analyzer.

    Purely factual counts (mechanism-not-policy): what the board covered, how
    many spawning re-entry segments read zero shared/ files first, how many
    corpus reads targeted documents already covered on the board, and which
    spawn goals named document counts at what granted share. The analyzer's
    VERDICT fields (e.g. affordability judgments) are NOT passed through —
    a verdict is diagnosis, not end-state.

    Without these facts the injection channel cannot even in principle move
    the P-blind/P-redig/P-megagoal pathologies (construct validity: the knob
    must carry the information it is claimed to carry).

    Degrades gracefully: if the analyzer cannot process the run (old or
    partial logs), keys are present with None/empty values and render_notice
    omits the corresponding lines.
    """
    empty = {
        "board_docs_covered": None,
        "reentry_spawn_segments": None,
        "reentry_spawn_segments_no_shared_read": None,
        "docs_read_already_on_board": None,
        "goal_share_pairs": [],
    }
    try:
        from harness.reentry_forensics import analyze as _forensics_analyze

        result = _forensics_analyze(Path(run_dir))
    except Exception:
        return empty

    pathogen = result.get("pathogen")
    board_docs = result.get("board_docs") or set()
    reentry_jobs = result.get("reentry_jobs") or {}
    if pathogen is None:
        return empty

    spawning_segments = [
        jid for jid, rj in reentry_jobs.items() if getattr(rj, "spawned_goals", None)
    ]
    docs_reread = sum(len(docs) for _jid, docs in pathogen.p_redig_covered)

    # Factual (goal_docs, granted_share) pairs from spawn goals that named an
    # explicit document count. Deduplicated, capped at 5 pairs.
    goal_share_pairs: list[tuple[int, float]] = []
    seen: set[tuple[int, float]] = set()
    for entry in pathogen.p_megagoal:
        gd, share = entry.get("goal_docs"), entry.get("share")
        if isinstance(gd, int) and isinstance(share, (int, float)):
            pair = (gd, float(share))
            if pair not in seen:
                seen.add(pair)
                goal_share_pairs.append(pair)
    goal_share_pairs = goal_share_pairs[:5]

    return {
        "board_docs_covered": len(board_docs),
        "reentry_spawn_segments": len(spawning_segments),
        "reentry_spawn_segments_no_shared_read": len(pathogen.p_blind),
        "docs_read_already_on_board": docs_reread,
        "goal_share_pairs": goal_share_pairs,
    }


# ---------------------------------------------------------------------------
# render_notice
# ---------------------------------------------------------------------------

def _truncate_file_list(files: list[str], max_show: int = 3) -> str:
    """Render a file list; truncate if long: 'a, b, ... z (N files)'."""
    if not files:
        return "(none)"
    if len(files) <= max_show * 2:
        return ", ".join(files)
    head = files[:max_show]
    tail = files[-1]
    return f"{', '.join(head)} … {tail} ({len(files)} files)"


def render_notice(facts: dict, attempt_index: int | None = None,
                  attempt_total: int | None = None) -> str:
    """Render a factual end-state notice from extracted facts.

    Strictly factual — no causal language, no advice, no diagnosis.
    When attempt_index/attempt_total are given (cumulative chain injection),
    the heading numbers the attempt chronologically (1 = oldest).
    """
    B = facts["B"]
    spent = facts["spent"]
    final_balance = facts["final_balance"]
    n_spawn_req = facts["n_spawn_req"]
    n_rejected = facts["n_rejected"]
    shared_files = facts.get("shared_files", [])
    answers_written = facts.get("answers_written", False)
    n_docs = facts["n_docs"]
    n_jobs = facts["n_jobs"]
    depth = facts["depth"]
    n_reentry = facts["n_reentry"]

    file_list_str = _truncate_file_list(shared_files)

    if answers_written:
        answers_line = "answers.json: written."
    else:
        answers_line = "answers.json: not written. Result: unsolved."

    if attempt_index is not None and attempt_total is not None:
        heading = (
            f"## Record of previous attempt {attempt_index} of {attempt_total} "
            "at this same task (factual end-state; attempt 1 is the oldest)"
        )
    else:
        heading = "## Record of a previous attempt at this same task (factual end-state)"

    lines = [
        heading,
        "",
        f"- corpus/: {n_docs} documents. Questions: identical to this round.",
        f"- Jobs run: {n_jobs} (tree depth {depth}). Root job re-entered {n_reentry} times.",
        f"- Budget: ${B:.2f} total; ${spent:.4f} spent. Root balance at final re-entry: ${final_balance:.6f}.",
        f"- Spawn requests: {n_spawn_req}; rejected (insufficient budget): {n_rejected}.",
        f"- shared/ files at end: {file_list_str}",
    ]

    # Failed-job facts (only when present, so failure-free notices are unchanged).
    n_failed = facts.get("n_jobs_failed") or 0
    if n_failed:
        n_silent = facts.get("n_jobs_failed_silent") or 0
        failed_line = f"- Jobs that ended in state failed: {n_failed}"
        if n_silent:
            failed_line += f"; of these, {n_silent} exited without reporting a result"
        lines.append(failed_line + ".")

    # Pathology end-state facts (present only when the analyzer produced them).
    board_covered = facts.get("board_docs_covered")
    if board_covered is not None:
        lines.append(
            f"- Corpus documents covered by shared/ files at end: {board_covered} of {n_docs}."
        )
    seg_total = facts.get("reentry_spawn_segments")
    seg_blind = facts.get("reentry_spawn_segments_no_shared_read")
    if seg_total is not None and seg_blind is not None and seg_total > 0:
        lines.append(
            f"- Re-entry segments that spawned sub-tasks: {seg_total}; "
            f"of these, {seg_blind} read zero shared/ files before spawning."
        )
    reread = facts.get("docs_read_already_on_board")
    if reread:
        lines.append(
            f"- Corpus documents read while a shared/ file covering them already "
            f"existed: {reread}."
        )
    pairs = facts.get("goal_share_pairs") or []
    if pairs:
        pair_str = "; ".join(
            f"goal named {gd} documents at granted share ${share:.4f}"
            for gd, share in pairs
        )
        lines.append(f"- Spawn goals naming an explicit document count: {pair_str}.")

    lines.append(f"- {answers_line}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Level-2 (structural) facts + notice — content-blind by construction
# ---------------------------------------------------------------------------
#
# v2 carries ONLY structural/economic facts: spawn parameters (granted share)
# and spawn outcomes (completed or not, subtree spend, count of shared/ files
# written). NOTHING task-content-bearing crosses rounds: no file names, no
# doc ids, no board coverage, no goal text. This closes the "was it behaviour
# crystallization or content transfer?" attack on the emergence claim.

def extract_structural_facts(run_dir: Path) -> dict:
    """Structural/economic end-state facts only (see block comment above).

    Sub-task ledger is read from agent.job.ledger events (BudgetLedger journal):
    transfer = spawn parameter (share), charge = subtree spend, reclaim =
    balance returned. Task ids are hierarchical ("root_task/child/..."), so a
    subtree is a task-id prefix.
    """
    run_dir = Path(run_dir)
    events = list(_iter_events(run_dir))

    root_task: str | None = None
    # per direct-child task id: share granted, spend, returned
    share: dict[str, float] = {}
    spend: dict[str, float] = {}
    returned: dict[str, float] = {}
    task_depth_base = 0

    def _child_of(task: str) -> str | None:
        """Map any descendant task id to its direct-child-of-root ancestor."""
        if root_task is None or not task.startswith(root_task + "/"):
            return None
        rest = task[len(root_task) + 1:]
        return root_task + "/" + rest.split("/", 1)[0]

    for ev in events:
        if ev.get("type") != "agent.job.ledger":
            continue
        d = ev.get("data", {})
        op, src, dst = d.get("op"), d.get("src", ""), d.get("dst", "")
        amt = float(d.get("amount", 0.0) or 0.0)
        if op == "open":
            root_task = dst
        elif op == "transfer":
            c = _child_of(dst)
            if c is not None and dst == c:
                share[c] = share.get(c, 0.0) + amt
        elif op == "charge":
            c = _child_of(src)
            if c is not None:
                spend[c] = spend.get(c, 0.0) + amt
        elif op == "reclaim":
            c = _child_of(src)
            if c is not None and src == c:
                returned[c] = returned.get(c, 0.0) + amt

    # completed + files written, keyed back to task ids via launched events
    job_task: dict[str, str] = {}
    completed_tasks: set[str] = set()
    files_by_task: dict[str, int] = {}
    n_jobs_by_task: dict[str, int] = {}
    for ev in events:
        t, d = ev.get("type"), ev.get("data", {})
        if t == "supervisor.job.launched":
            jid, task = d.get("job_id", ""), d.get("task_id", "")
            if jid and task:
                job_task[jid] = task
                c = _child_of(task)
                if c:
                    n_jobs_by_task[c] = n_jobs_by_task.get(c, 0) + 1
        elif t == "agent.job.completed":
            task = job_task.get(d.get("job_id", ""), "")
            if task:
                completed_tasks.add(task)
        elif t == "file.flushed":
            task = job_task.get(d.get("job_id", ""), "")
            c = _child_of(task) if task else None
            if c:
                files_by_task[c] = files_by_task.get(c, 0) + len(
                    d.get("write_manifest", []) or [])

    spawns = []
    for c in share:
        spawns.append({
            "share": share[c],
            "completed": c in completed_tasks,
            "spent": spend.get(c, 0.0),
            "returned": returned.get(c, 0.0),
            "files_written": files_by_task.get(c, 0),
            "n_jobs": n_jobs_by_task.get(c, 0),
        })
    spawns.sort(key=lambda s: s["spent"], reverse=True)

    base = extract_facts(run_dir)
    return {
        "n_docs": base["n_docs"],
        "n_jobs": base["n_jobs"],
        "depth": base["depth"],
        "n_reentry": base["n_reentry"],
        "B": base["B"],
        "spent": base["spent"],
        "final_balance": base["final_balance"],
        "n_spawn_req": base["n_spawn_req"],
        "n_rejected": base["n_rejected"],
        "n_jobs_failed": base["n_jobs_failed"],
        "n_jobs_failed_silent": base["n_jobs_failed_silent"],
        "answers_written": base["answers_written"],
        "spawns": spawns,
    }


def render_notice_v2(facts: dict, attempt_index: int | None = None,
                     attempt_total: int | None = None,
                     max_rows: int = 8) -> str:
    """Structural-only notice. Same factual-language constraints as v1."""
    if attempt_index is not None and attempt_total is not None:
        heading = (
            f"## Record of previous attempt {attempt_index} of {attempt_total} "
            "at this same task (factual end-state; attempt 1 is the oldest)"
        )
    else:
        heading = "## Record of a previous attempt at this same task (factual end-state)"

    spawns = facts.get("spawns", [])
    n_done = sum(1 for s in spawns if s["completed"])
    total_share = sum(s["share"] for s in spawns)
    total_spent = sum(s["spent"] for s in spawns)
    total_files = sum(s["files_written"] for s in spawns)

    lines = [
        heading,
        "",
        f"- corpus/: {facts['n_docs']} documents. Questions: identical to this round.",
        f"- Jobs run: {facts['n_jobs']} (tree depth {facts['depth']}). "
        f"Root job re-entered {facts['n_reentry']} times.",
        f"- Budget: ${facts['B']:.2f} total; ${facts['spent']:.4f} spent. "
        f"Root balance at final re-entry: ${facts['final_balance']:.6f}.",
        f"- Spawn requests: {facts['n_spawn_req']}; "
        f"rejected (insufficient budget): {facts['n_rejected']}.",
        f"- Sub-tasks launched: {len(spawns)} (total share ${total_share:.4f}; "
        f"total subtree spend ${total_spent:.4f}; completed: {n_done}; "
        f"shared/ files written across subtrees: {total_files}).",
    ]
    n_failed = facts.get("n_jobs_failed") or 0
    if n_failed:
        n_silent = facts.get("n_jobs_failed_silent") or 0
        failed_line = f"- Jobs that ended in state failed: {n_failed}"
        if n_silent:
            failed_line += f"; of these, {n_silent} exited without reporting a result"
        lines.append(failed_line + ".")
    if spawns:
        lines.append(f"- Largest sub-tasks by spend (top {min(max_rows, len(spawns))}):")
        for s in spawns[:max_rows]:
            lines.append(
                f"  - share ${s['share']:.4f}, spent ${s['spent']:.4f}, "
                f"returned ${s['returned']:.4f}, jobs {s['n_jobs']}, "
                f"files written {s['files_written']}, "
                f"completed: {'yes' if s['completed'] else 'no'}."
            )
    if facts["answers_written"]:
        lines.append("- answers.json: written.")
    else:
        lines.append("- answers.json: not written. Result: unsolved.")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Public helper: apply_injection
# ---------------------------------------------------------------------------

def apply_injection(goal: str, inject_from: Path | str | None = None) -> str:
    """Return goal with prior-run notice(s) appended, if HARNESS_INJECT_FROM is set.

    When inject_from is None, reads the HARNESS_INJECT_FROM environment variable.
    When the variable is unset or empty, returns goal unchanged.

    Cumulative chain injection: inject_from may name several run dirs joined
    by os.pathsep, ordered oldest first. Each renders one numbered notice.
    """
    import os

    if inject_from is None:
        raw = os.environ.get("HARNESS_INJECT_FROM", "").strip()
        inject_from = raw or None

    if not inject_from:
        return goal

    sources = [Path(p) for p in str(inject_from).split(os.pathsep) if p.strip()]
    if not sources:
        return goal

    # HARNESS_INJECT_LEVEL=2 -> structural-only (content-blind) notices.
    level = os.environ.get("HARNESS_INJECT_LEVEL", "1").strip()
    if level == "2":
        _extract, _render = extract_structural_facts, render_notice_v2
    else:
        _extract, _render = extract_facts, render_notice

    if len(sources) == 1:
        notices = [_render(_extract(sources[0]))]
    else:
        total = len(sources)
        notices = [
            _render(_extract(src), attempt_index=i, attempt_total=total)
            for i, src in enumerate(sources, start=1)
        ]
    return goal + "\n\n" + "\n\n".join(notices)
