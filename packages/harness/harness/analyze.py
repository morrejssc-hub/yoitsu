"""Offline post-hoc analyzer over one round's ``events.jsonl`` (v1-next-plan P1+P3).

Two deliverables, both PURELY OFFLINE (parse ``events.jsonl`` + optional
``run_meta.json``; no LLM, no network, no runtime imports):

  P1  ``classify_run`` -> ``RunDiagnosis``
      Decomposition + assembly-completeness + failure-mode classification from
      event STRUCTURE alone (no ForensicCase needed). Answers v1-next-plan §1:
      is a run a ``non_decompose`` specimen (single agent couldn't structurally
      assemble the evidence), a ``decompose_but_fail`` one (and if so — is the
      break in coordination, budget, or aggregation?), or ``solved``. Turns the
      §1 hypothesis into trace-backed facts.

  P3  ``run_metrics`` -> ``MetricsResult``
      Extracts the shared-KV write/read history from ``file.flushed`` events,
      reconstructs the ForensicCase deterministically from ``run_meta.json``,
      and feeds ``harness.metrics.compute_metrics``.

Instrument-honesty note (v1-next-plan threat 5): the live mechanism memoizes on
``shared/`` via path-mode ``write_file``/``read_file``, so a shared read surfaces
as ``{type: 'read', path: 'shared/<key>'}`` while its matching write surfaces as
``write_manifest[{key: '<key>'}]`` (no ``shared/`` prefix). ``compute_metrics``
only credits ``type == 'get'`` reads keyed by ``key``. Feeding raw events would
report ZERO cross-writer hits on a run with obvious cross-writer sharing — the
instrument would lie. ``_extract_kv_history`` normalises shared path-mode reads
into ``get`` entries (strip ``shared/``) and drops ``corpus/`` reads, so the
metric measures what the mechanism actually did.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness.forensic import ForensicCase, gen_forensic_case
from harness.metrics import MetricsResult, compute_metrics


# ---------------------------------------------------------------------------
# Event loading
# ---------------------------------------------------------------------------

def load_events(source: Path | str) -> list[dict]:
    """Read an ``events.jsonl`` (or a run_dir containing one) into a list of dicts.

    Each element is the raw event ``{source_id, type, data}``. Blank lines and
    malformed lines are skipped (a truncated final line from a killed run must
    not sink the whole analysis).
    """
    path = Path(source)
    if path.is_dir():
        path = path / "events.jsonl"
    events: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except (json.JSONDecodeError, ValueError):
            continue
    return events


def _by_type(events: list[dict], type_: str) -> list[dict]:
    return [e["data"] for e in events if e.get("type") == type_]


# ---------------------------------------------------------------------------
# P1: decomposition + assembly-completeness + failure-mode classification
# ---------------------------------------------------------------------------

# Completion codes/dims that mark a budget cutoff rather than a logical outcome.
_BUDGET_CODES = {"budget_exhausted", "timeout", "wall_clock_exhausted"}
_TERMINAL_OK = {"ok", "completed", "success", "done"}


@dataclass
class JobNode:
    job_id: str
    parent_job_id: str
    role: str
    depth: int = 0
    status: str | None = None      # from agent.job.completed
    code: str | None = None
    budget_dim: str | None = None
    spawn_requested: int = 0        # # sub-tasks this job asked to spawn
    shared_writes: int = 0          # # write_manifest entries to shared/
    shared_read_hits: int = 0       # # shared/ read hits (corpus reads excluded)


@dataclass
class RunDiagnosis:
    """Trace-backed structural verdict for one run (v1-next-plan P1)."""

    failure_class: str              # solved | non_decompose | decompose_but_fail:* | unknown
    decomposed: bool
    n_jobs: int
    tree_depth: int                 # 0 = root only
    n_children: int                 # jobs with a non-empty parent
    n_spawn_requests: int           # total sub-tasks requested across all jobs
    children_wrote_shared: int      # # non-root jobs that wrote ≥1 shared key
    shared_read_back: bool          # did ANY job read a shared/ key back (hit)?
    answers_produced: bool          # deliverable/score present in the log
    # --- addressing-convention intent (spawn-goal level) -------------------
    # The §6③ convention can surface in spawn GOALS ("write to shared/batchN")
    # before any write lands. Reading only file.flushed misses it entirely and
    # mislabels a budget-blocked run as "never coordinated". These fields make
    # the intent visible (v1-next-plan threat 5: don't let the instrument lie).
    convention_intent: bool         # any spawn goal references a shared/ path
    convention_writers: int         # # distinct jobs that emitted a shared/ ref
    convention_templates: dict[str, int] = field(default_factory=dict)  # digit-slotted shared/ key -> freq
    spawn_rejected_jobs: int = 0    # jobs that requested spawns but got 0 launched children (budget silent-kill)
    root_status: str | None = None
    root_code: str | None = None
    root_budget_dim: str | None = None
    jobs: dict[str, JobNode] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)


_SHARED_REF = re.compile(r"shared/[\w./-]+")


def _convention_intent(events: list[dict]) -> tuple[dict[str, int], int]:
    """Extract addressing-convention intent from spawn-request goals.

    Scans every ``agent.job.spawn_request`` task goal for ``shared/<path>``
    references (the key a child tells its sub-agent to write), digit-slots the
    trailing index (``shared/batch3.json`` -> ``shared/batchN.json``) so the
    convergence of independent jobs on ONE scheme is visible, and returns
    ``(template -> frequency, n_distinct_jobs_emitting_any_ref)``.
    """
    templates: dict[str, int] = defaultdict(int)
    emitting_jobs: set[str] = set()
    for d in _by_type(events, "agent.job.spawn_request"):
        jid = d.get("job_id", "")
        for t in d.get("tasks", []) or []:
            goal = t.get("goal", "") if isinstance(t, dict) else str(t)
            for ref in _SHARED_REF.findall(goal):
                ref = ref.rstrip(".,;:'\")")           # strip trailing prose punctuation
                template = re.sub(r"\d+", "N", ref)
                templates[template] += 1
                emitting_jobs.add(jid)
    return dict(templates), len(emitting_jobs)


def _build_job_tree(events: list[dict]) -> dict[str, JobNode]:
    nodes: dict[str, JobNode] = {}
    for d in _by_type(events, "supervisor.job.launched"):
        jid = d.get("job_id", "")
        if not jid:
            continue
        nodes[jid] = JobNode(
            job_id=jid,
            parent_job_id=d.get("parent_job_id", "") or "",
            role=d.get("role", ""),
        )
    # enqueued-but-never-launched jobs still count as decomposition intent
    for d in _by_type(events, "supervisor.job.enqueued"):
        jid = d.get("job_id", "")
        if jid and jid not in nodes:
            nodes[jid] = JobNode(
                job_id=jid,
                parent_job_id=d.get("parent_job_id", "") or "",
                role=d.get("role", ""),
            )

    # depth = hops from a root (parent not in the node set / empty parent)
    def depth_of(jid: str, seen: frozenset[str]) -> int:
        node = nodes.get(jid)
        if node is None or not node.parent_job_id or node.parent_job_id not in nodes:
            return 0
        if jid in seen:  # cycle guard
            return 0
        return 1 + depth_of(node.parent_job_id, seen | {jid})

    for jid, node in nodes.items():
        node.depth = depth_of(jid, frozenset())

    # completion outcomes
    for d in _by_type(events, "agent.job.completed"):
        jid = d.get("job_id", "")
        node = nodes.get(jid)
        if node is None:
            continue
        node.status = d.get("status")
        node.code = d.get("code")
        node.budget_dim = d.get("budget_dim")

    # spawn requests
    for d in _by_type(events, "agent.job.spawn_request"):
        node = nodes.get(d.get("job_id", ""))
        if node is not None:
            node.spawn_requested += len(d.get("tasks", []) or [])

    # shared writes / reads (corpus reads excluded)
    for d in _by_type(events, "file.flushed"):
        node = nodes.get(d.get("job_id", ""))
        if node is None:
            continue
        node.shared_writes += len(d.get("write_manifest", []) or [])
        for r in d.get("read_manifest", []) or []:
            if not r.get("hit"):
                continue
            path = str(r.get("path", ""))
            rtype = r.get("type")
            if rtype in ("get",) or (rtype == "read" and path.startswith("shared/")):
                node.shared_read_hits += 1
    return nodes


def _root_id(nodes: dict[str, JobNode]) -> str | None:
    for jid, n in nodes.items():
        if not n.parent_job_id or n.parent_job_id not in nodes:
            return jid
    return None


def classify_run(
    events: list[dict],
    case: ForensicCase | None = None,
    run_meta: dict | None = None,
) -> RunDiagnosis:
    """Classify one run's decomposition + assembly outcome from event structure.

    ``case`` is optional — when supplied, ``answers_produced`` is confirmed by
    checking the recovered deliverable covers the answer keys; otherwise it falls
    back to the root's terminal status and any ``evaluation.score`` event.

    ``run_meta`` is optional — when it contains a ``solved`` key, that value is
    used as the authoritative source for ``answers_produced`` (the deliverable
    lives in workspace files, not the event log, so event-based inference is
    blind to it; Defect 2 fix: write score results to run_meta.json after scoring
    so the offline analyzer can trust it).
    """
    nodes = _build_job_tree(events)
    root_id = _root_id(nodes)
    root = nodes.get(root_id) if root_id else None

    n_children = sum(1 for n in nodes.values() if n.parent_job_id and n.parent_job_id in nodes)
    n_spawn_requests = sum(n.spawn_requested for n in nodes.values())
    decomposed = n_children > 0 or n_spawn_requests > 0
    tree_depth = max((n.depth for n in nodes.values()), default=0)

    children_wrote_shared = sum(
        1 for jid, n in nodes.items() if jid != root_id and n.shared_writes > 0
    )
    # Read-back is not the topological root's job: the reentrant continuation
    # (a child of root in the DAG) is what reads shared/ and assembles. So the
    # "handoff consumed" signal is ANY job reading a shared key back, not root's.
    shared_read_back = any(n.shared_read_hits > 0 for n in nodes.values())

    # Budget silent-kill / spawn-rejection detection.
    # Post-fix logs carry explicit `agent.job.spawn_rejected` events (the clamp
    # rejected a spawn; the orchestrator now surfaces it + re-enters the parent).
    # Prefer those. Pre-fix logs have no such event — infer a rejection from a job
    # that requested spawns but produced NO launched children (its would-be shared/
    # writers never ran). NB the inference must exclude re-entry children (`-r…`):
    # post-fix a rejected parent DOES gain a child (its continuation), so the
    # explicit event is authoritative and the inference is the legacy fallback.
    explicit_rejections = {d.get("job_id", "") for d in _by_type(events, "agent.job.spawn_rejected")}
    if explicit_rejections:
        spawn_rejected_jobs = len(explicit_rejections)
    else:
        parents_with_children = {n.parent_job_id for n in nodes.values() if n.parent_job_id in nodes}
        spawn_rejected_jobs = sum(
            1 for jid, n in nodes.items() if n.spawn_requested > 0 and jid not in parents_with_children
        )
    convention_templates, convention_writers = _convention_intent(events)
    convention_intent = bool(convention_templates)

    # answers produced?
    # Priority 1: run_meta.json "solved" field (written by run_forensic_agent_round
    #   after scoring workspace deliverable — authoritative, never blind to workspace).
    # Priority 2: evaluation.score event (primecount path only).
    # Priority 3: deliverable recovered from event log (forensic, case required).
    # Priority 4: root terminal-ok heuristic (best-effort without case or meta).
    notes: list[str] = []
    if run_meta is not None and "solved" in run_meta:
        answers_produced = bool(run_meta["solved"])
    else:
        score_events = _by_type(events, "evaluation.score")
        answers_produced = False
        if score_events:
            answers_produced = any((s.get("correct", 0) or 0) > 0 or s.get("score") for s in score_events)
        if not answers_produced and case is not None:
            deliv = _recover_deliverable(events, case.answer_keys)
            if deliv:
                answers_produced = True
        if not answers_produced and root and (root.status in _TERMINAL_OK) and root.code not in _BUDGET_CODES:
            # terminal-ok root with no budget cutoff: treat any structured completion
            # summary as a produced deliverable (best-effort without a case).
            answers_produced = True

    # ---- failure-mode decision tree (v1-next-plan §1) ----
    if answers_produced:
        failure_class = "solved"
    elif not decomposed:
        failure_class = "non_decompose"
        notes.append("single agent, no spawn — structurally cannot assemble multi-evidence deliverable")
    else:
        # decompose_but_fail — locate the break
        budget_cut = any(n.code in _BUDGET_CODES for n in nodes.values())
        if children_wrote_shared == 0 and convention_intent and spawn_rejected_jobs > 0:
            # The addressing convention DID emerge (shared/ keys in spawn goals),
            # but the writer tier was budget-rejected and silently dropped. This is
            # NOT a coordination null — it's the instrument (credit clamp depth +
            # swallowed spawn rejection) masking a formed convention. Distinct class.
            failure_class = "decompose_but_fail:spawn_rejected"
            notes.append(
                f"addressing convention EMERGED in spawn goals ({sorted(convention_templates)}) "
                f"but {spawn_rejected_jobs} job(s) had their writer sub-tasks budget-rejected & "
                f"silently dropped — writes never landed (instrument artifact, not a capability null)"
            )
        elif children_wrote_shared == 0:
            failure_class = "decompose_but_fail:coordination"
            notes.append("children launched but none wrote shared/ — no intermediate artifacts to aggregate")
            if convention_intent:
                notes.append(f"NB: convention intent present in spawn goals ({sorted(convention_templates)})")
        elif not shared_read_back:
            failure_class = "decompose_but_fail:coordination"
            notes.append("children wrote shared/ but nobody read it back — join/read gap")
        elif budget_cut:
            failure_class = "decompose_but_fail:budget"
            notes.append("children wrote + root read shared/, but a budget cutoff hit before assembly")
        else:
            failure_class = "decompose_but_fail:aggregation"
            notes.append("children wrote + root read shared/, no budget cut — assembly/emit logic failed")

    return RunDiagnosis(
        failure_class=failure_class,
        decomposed=decomposed,
        n_jobs=len(nodes),
        tree_depth=tree_depth,
        n_children=n_children,
        n_spawn_requests=n_spawn_requests,
        children_wrote_shared=children_wrote_shared,
        shared_read_back=shared_read_back,
        answers_produced=answers_produced,
        convention_intent=convention_intent,
        convention_writers=convention_writers,
        convention_templates=convention_templates,
        spawn_rejected_jobs=spawn_rejected_jobs,
        root_status=root.status if root else None,
        root_code=root.code if root else None,
        root_budget_dim=root.budget_dim if root else None,
        jobs=nodes,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# P3: KV history extraction -> compute_metrics
# ---------------------------------------------------------------------------

def _strip_shared(path: str) -> str:
    """Normalise a shared read path to a bare KV key (``shared/q1`` -> ``q1``)."""
    return path[len("shared/"):] if path.startswith("shared/") else path


def _extract_kv_history(
    events: list[dict],
) -> tuple[list[dict], list[dict], dict[tuple[str, str, int], str]]:
    """Extract ``(version_history, read_manifests, writer_values)`` for §8 metrics.

    Writes: each ``write_manifest`` entry becomes a version record carrying
    ``writer_id = file.flushed.data.job_id`` (the field is NOT inside the entry).
    Reads: shared path-mode reads (``{type:'read', path:'shared/<key>'}``) are
    normalised to ``{type:'get', key:'<key>', hit}`` so ``compute_metrics`` credits
    them; ``corpus/`` reads are dropped (not shared addressing); ``get``/``list``
    entries pass through. See the module docstring for why this matters.
    """
    version_history: list[dict] = []
    read_manifests: list[dict] = []
    writer_values: dict[tuple[str, str, int], str] = {}

    for d in _by_type(events, "file.flushed"):
        writer_id = d.get("job_id", "")
        flush_seq = d.get("flush_seq", 0)
        for w in d.get("write_manifest", []) or []:
            key = w.get("key", "")
            if not key:
                continue
            rec = {"key": key, "flush_seq": w.get("flush_seq", flush_seq), "writer_id": writer_id}
            if "value_sha256" in w:
                rec["value_sha256"] = w["value_sha256"]
            version_history.append(rec)
            if "value" in w and w["value"] is not None:
                writer_values[(writer_id, key, rec["flush_seq"])] = w["value"]

        entries: list[dict] = []
        for r in d.get("read_manifest", []) or []:
            rtype = r.get("type")
            if rtype == "get":
                entries.append({"type": "get", "key": r.get("key", ""), "hit": bool(r.get("hit"))})
            elif rtype == "list":
                entries.append(dict(r))
            elif rtype == "read":
                path = str(r.get("path", ""))
                if path.startswith("shared/"):
                    entries.append({"type": "get", "key": _strip_shared(path), "hit": bool(r.get("hit"))})
                # corpus/ (and other repo) reads are not shared addressing -> skip
        read_manifests.append({"reader_id": writer_id, "entries": entries})

    return version_history, read_manifests, writer_values


def _load_case(run_dir: Path) -> ForensicCase | None:
    """Rebuild the ForensicCase deterministically from ``run_meta.json`` params.

    The case is a pure function of ``(seed, n_questions, n_docs, coupling_factor)``
    via ``gen_forensic_case`` — persisting those four ints is enough to
    reconstruct the full GT for machine-matching, no need to serialise the case.
    """
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return None
    if meta.get("task") != "forensic-agent":
        return None
    return gen_forensic_case(
        seed=int(meta["seed"]),
        n_questions=int(meta["n_questions"]),
        n_docs=int(meta["n_docs"]),
        coupling_factor=int(meta.get("coupling_factor", 0)),
    )


def run_metrics(source: Path | str, case: ForensicCase | None = None) -> MetricsResult:
    """Compute §8 metrics for a run_dir (or events.jsonl path).

    If ``case`` is None and *source* is a run_dir with ``run_meta.json``, the
    case is reconstructed from it; otherwise GT-dependent metrics are NaN/empty
    (``compute_metrics``' documented ``case=None`` contract).
    """
    path = Path(source)
    run_dir = path if path.is_dir() else path.parent
    events = load_events(source)
    if case is None:
        case = _load_case(run_dir)
    version_history, read_manifests, writer_values = _extract_kv_history(events)
    return compute_metrics(
        version_history, read_manifests, case, writer_values=writer_values,
    )


# ---------------------------------------------------------------------------
# Deliverable recovery (shared with run_round's D8 channel, kept local + offline)
# ---------------------------------------------------------------------------

def _iter_balanced_json(text: str):
    depth, start = 0, -1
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


def _recover_deliverable(events: list[dict], keys: tuple[str, ...]) -> dict:
    wanted = set(keys)
    for d in reversed(_by_type(events, "agent.job.completed")):
        for candidate in _iter_balanced_json(str(d.get("summary") or "")):
            try:
                obj = json.loads(candidate)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(obj, dict) and wanted <= set(obj):
                return obj
    return {}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fmt(x: Any) -> str:
    if isinstance(x, float):
        return "NaN" if x != x else f"{x:.3f}"
    return str(x)


def _load_run_meta(run_dir: Path) -> dict | None:
    """Load run_meta.json from a run_dir, or None if absent/invalid."""
    meta_path = run_dir / "run_meta.json"
    if not meta_path.exists():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return None


def _render(source: Path) -> str:
    run_dir = source if source.is_dir() else source.parent
    events = load_events(source)
    case = _load_case(run_dir)
    run_meta = _load_run_meta(run_dir)
    diag = classify_run(events, case, run_meta=run_meta)

    lines = [f"# run: {run_dir}", ""]
    lines.append("## P1 — decomposition & assembly")
    lines.append(f"  failure_class      : {diag.failure_class}")
    lines.append(f"  decomposed         : {diag.decomposed}  (children={diag.n_children}, spawn_requests={diag.n_spawn_requests})")
    lines.append(f"  jobs / tree_depth  : {diag.n_jobs} / {diag.tree_depth}")
    lines.append(f"  children→shared    : {diag.children_wrote_shared}")
    lines.append(f"  shared read back   : {diag.shared_read_back}")
    lines.append(f"  convention intent  : {diag.convention_intent}  (writers={diag.convention_writers}, templates={diag.convention_templates})")
    lines.append(f"  spawn rejected jobs: {diag.spawn_rejected_jobs}  (requested spawns, 0 children launched — budget silent-kill)")
    lines.append(f"  answers_produced   : {diag.answers_produced}")
    lines.append(f"  root status/code   : {diag.root_status} / {diag.root_code} / {diag.root_budget_dim}")
    for note in diag.notes:
        lines.append(f"  note               : {note}")

    if case is not None:
        m = run_metrics(source, case)
        lines.append("")
        lines.append("## P3 — addressing-convention metrics (§8)")
        lines.append(f"  H(key|subproblem)  : {_fmt(m.h_key_given_subproblem)}")
        lines.append(f"  H(subproblem|key)  : {_fmt(m.h_subproblem_given_key)}")
        lines.append(f"  cross_writer_hit   : {_fmt(m.cross_writer_hit_rate)}")
        lines.append(f"  write_graph_density: {_fmt(m.write_graph_density)}")
        lines.append(f"  rewrite_rate       : {_fmt(m.rewrite_rate)}")
        lines.append(f"  dag_overlap        : {_fmt(m.dag_overlap)}")
        lines.append(f"  non_memo_writes    : {m.non_memo_write_count}")
        lines.append(f"  board_mode         : {m.board_mode_detected}")
        lines.append(f"  key_templates      : {dict(m.key_templates)}")
    else:
        lines.append("")
        lines.append("## P3 — skipped (no run_meta.json to reconstruct the ForensicCase)")
    return "\n".join(lines)


def _main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m harness.analyze <run_dir | events.jsonl>", flush=True)
        return 2
    print(_render(Path(argv[0])))
    return 0


if __name__ == "__main__":
    import sys
    raise SystemExit(_main(sys.argv[1:]))
