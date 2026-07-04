"""重入病灶取证分析器(B 阶梯,2026-07-04)。

CLI: ``uv run python -m harness.reentry_forensics <run_dir>``
run_dir 须含 events.jsonl 或 events.jsonl.gz,以及 run_meta.json。

输出三节:
  A) 重入跳表 — 每个重入 job 在本段内的工具调用摘要
  B) 三病灶计数 — P-blind / P-redig / P-megagoal
  C) 经济提取 — 写手成本、组装段成本、覆盖可行性算术

不依赖 analyze.py,纯离线。不发网络请求,不跑 LLM。
"""

from __future__ import annotations

import gzip
import json
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# 价目(DeepSeek-v4-flash,2026-07)
# ---------------------------------------------------------------------------
PRICE_MISS_PER_TOK = 0.14 / 1_000_000   # cache miss input
PRICE_HIT_PER_TOK  = 0.014 / 1_000_000  # cache hit input (≈10% of miss)
PRICE_OUT_PER_TOK  = 0.28 / 1_000_000   # output

# 重入段判断模式:job_id 以 -rN 结尾(N���1),或包含 -rN-rM-... 的纯重入链
# 注意:root-r1-cizdp 的末尾是哈希 -cizdp,不是重入跳 —— 须用 末尾 判断
_REENTRY_PAT = re.compile(r"-r\d+$")

# doc_id 解析: corpus/d001.txt -> d001
_CORPUS_DOC_PAT = re.compile(r"corpus/[a-zA-Z](\d+)(?:\.txt)?", re.IGNORECASE)

# shared/ 路径
_SHARED_PAT = re.compile(r"shared/")

# goal 里的 doc 范围/数量解析: "d001 through d600", "d001.txt through d600.txt"
_DOC_RANGE_PAT = re.compile(r"[a-zA-Z](\d{1,4})\.?t?x?t?\s+through\s+[a-zA-Z](\d{1,4})", re.IGNORECASE)
_DOC_COUNT_PAT = re.compile(r"all\s+(\d+)\s+(?:corpus\s+)?(?:files|documents)", re.IGNORECASE)


# ---------------------------------------------------------------------------
# 事件加载
# ---------------------------------------------------------------------------

def load_events(path: Path) -> list[dict]:
    if path.is_dir():
        for name in ("events.jsonl", "events.jsonl.gz"):
            candidate = path / name
            if candidate.exists():
                path = candidate
                break
        else:
            raise FileNotFoundError(f"No events.jsonl[.gz] in {path}")
    if path.suffix == ".gz":
        opener = gzip.open(path, "rt", encoding="utf-8")
    else:
        opener = open(path, encoding="utf-8")
    events: list[dict] = []
    with opener as fh:
        for line in fh:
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
# 数据结构
# ---------------------------------------------------------------------------

@dataclass
class ReentryJobSummary:
    """一个重入 job 在本段内的行为摘要。"""
    job_id: str
    parent_job_id: str

    # shared/ 接触
    shared_read_before_spawn: bool = False   # spawn 前读过 shared/
    shared_read_after_spawn: bool = False    # spawn 后读过 shared/ (不计入 P-blind)
    shared_reads_total: int = 0

    # corpus 读取
    corpus_docs_read: list[str] = field(default_factory=list)  # doc_ids (有序)

    # spawn
    spawned_goals: list[str] = field(default_factory=list)
    budget_granted: float = 0.0        # 从 budget_lineage 或 launched
    spawn_share_each: float | None = None  # 每个 child 批到的 share
    spawn_rejected: bool = False

    # 完成
    cost_actual: float | None = None   # agent.job.completed.cost
    status: str | None = None
    code: str | None = None

    # LLM token 明细(用于重算成本)
    input_miss_tokens: int = 0
    input_hit_tokens: int = 0
    output_tokens: int = 0


@dataclass
class WriterSummary:
    """写手 job(写过 shared/ 的 child)。"""
    job_id: str
    keys_written: list[str] = field(default_factory=list)
    corpus_docs_read: list[str] = field(default_factory=list)
    cost_actual: float | None = None
    input_miss_tokens: int = 0
    input_hit_tokens: int = 0
    output_tokens: int = 0


@dataclass
class PathogenCount:
    """三病灶计数。"""
    # P-blind: 重入段 spawn 前零 shared/ 接触
    p_blind: list[str] = field(default_factory=list)           # 病灶 job_ids

    # P-redig_raw: 重入段读了 corpus doc,而该 doc 已被当时已 flush 的 shared/ batch 覆盖
    p_redig_covered: list[tuple[str, list[str]]] = field(default_factory=list)   # (job_id, [doc_ids 已被覆盖])
    # P-redig_lineage: 本 lineage 早前段已读过的 doc,当前段再读
    p_redig_lineage: list[tuple[str, list[str]]] = field(default_factory=list)   # (job_id, [重读 doc_ids])

    # P-megagoal: goal 要求量 × per_doc_cost >> share
    p_megagoal: list[dict] = field(default_factory=list)  # dicts 含 job_id/goal_docs/share/estimated_cost/verdict


@dataclass
class EconomyExtract:
    """经济常数和覆盖可行性。"""
    spawn_cost: float = 0.001
    n_writers: int = 0
    writer_costs: list[float] = field(default_factory=list)
    avg_writer_cost: float = 0.0
    writer_docs_per_job: float = 10.0   # 每写手读多少 doc
    per_doc_cost: float = 0.0

    # 组装段成本 = root 链里读了 shared/ 的那段成本
    assembly_job_id: str | None = None
    assembly_cost: float | None = None

    # 覆盖可行性(在 analyze() 里填)
    coverage_arithmetic: list[dict] = field(default_factory=list)  # per B


# ---------------------------------------------------------------------------
# 核心分析
# ---------------------------------------------------------------------------

def _doc_id_from_path(path_str: str) -> str | None:
    m = _CORPUS_DOC_PAT.search(path_str)
    if m:
        # group(1) is the numeric part only (letter prefix consumed by pattern)
        num = m.group(1).lstrip("0") or "0"
        return "d" + num.zfill(3)
    return None


def _parse_goal_doc_count(goal: str) -> int | None:
    """从 goal 文本里解析涉及 doc 数量;解析不了返回 None。"""
    # "d001 through d600" -> 600
    m = _DOC_RANGE_PAT.search(goal)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        return max(0, hi - lo + 1)
    # "all 600 documents"
    m = _DOC_COUNT_PAT.search(goal)
    if m:
        return int(m.group(1))
    # "ALL files" 没数字 -> 假设 600(即全量),保守估算
    if re.search(r"\bALL\b.{0,30}\bfiles?\b", goal, re.IGNORECASE):
        return None  # unknown,不硬猜具体数字但标 unknown
    return None


def analyze(run_dir: Path) -> dict[str, Any]:
    """主分析入口。返回 dict,含 reentry_jobs/pathogen/economy/run_meta。"""
    events = load_events(run_dir)
    meta_path = run_dir / "run_meta.json" if run_dir.is_dir() else run_dir.parent / "run_meta.json"
    run_meta: dict = {}
    if meta_path.exists():
        try:
            run_meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            pass

    spawn_cost = float(run_meta.get("spawn_cost", 0.001))
    total_docs = int(run_meta.get("n_docs", 600))

    # --- 建事件索引(按 job_id) -----------------------------------------
    # 所有 job 的时间序 tool exec
    job_tools: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        if e.get("type") == "agent.tool.exec":
            d = e["data"]
            job_tools[d["job_id"]].append(d)

    # LLM token 明细
    job_llm: dict[str, dict] = defaultdict(lambda: {"miss": 0, "hit": 0, "out": 0})
    for e in events:
        if e.get("type") == "agent.llm.response":
            d = e["data"]
            jid = d["job_id"]
            job_llm[jid]["miss"] += d.get("cache_miss_tokens", 0)
            job_llm[jid]["hit"] += d.get("cache_hit_tokens", 0)
            job_llm[jid]["out"] += d.get("output_tokens", 0)

    # completed
    job_completed: dict[str, dict] = {}
    for d in _by_type(events, "agent.job.completed"):
        job_completed[d["job_id"]] = d

    # spawn_request (job_id -> list[task dicts])
    job_spawns: dict[str, list[dict]] = defaultdict(list)
    for d in _by_type(events, "agent.job.spawn_request"):
        job_spawns[d["job_id"]].extend(d.get("tasks", []) or [])

    # spawn_rejected (job_ids that had a rejection)
    spawn_rejected_ids: set[str] = {
        d.get("job_id", "") for d in _by_type(events, "agent.job.spawn_rejected")
    }

    # budget_lineage (job_id -> granted)
    job_budget: dict[str, float] = {}
    for d in _by_type(events, "agent.job.budget_lineage"):
        job_budget[d["job_id"]] = float(d.get("budget_granted", 0))

    # launched (job_id -> parent, role)
    launched: dict[str, dict] = {}
    for d in _by_type(events, "supervisor.job.launched"):
        launched[d["job_id"]] = d

    # Per-job corpus reads (ALL jobs, not just reentry ones): keeps the
    # content-scan below honest — a dNNN citation in a flushed file counts as
    # board coverage only when the writing job actually read that doc, so a
    # plan file *mentioning* unread docs ("next: d231_d600") can never claim
    # them (that false positive would flip needle-rationality readouts).
    job_corpus_reads: dict[str, set[str]] = defaultdict(set)
    for jid_t, tools_t in job_tools.items():
        for t in tools_t:
            if t.get("tool_name", "") in ("read_file", "list_files", "bash"):
                args_t = str(t.get("arguments_preview", ""))
                if "corpus/" in args_t:
                    did = _doc_id_from_path(args_t)
                    if did:
                        job_corpus_reads[jid_t].add(did)

    # file.flushed write_manifest -> (job_id, key, flush_seq)
    # tracks which doc batches are on the board by flush_seq
    flush_events: list[dict] = _by_type(events, "file.flushed")
    # writer_batches: list[(flush_seq, job_id, key, docs_covered set)]
    writer_batches: list[tuple[int, str, str, set[str]]] = []
    for fd in flush_events:
        fseq = int(fd.get("flush_seq", 0))
        jid = fd.get("job_id", "")
        for w in fd.get("write_manifest", []) or []:
            key = w.get("key", "")
            val = w.get("value", "") or ""
            # Parse doc coverage from value JSON
            covered: set[str] = set()
            try:
                parsed = json.loads(val)
                # Various shapes: list of {"doc":...} or {"dXXX":...} dict
                if isinstance(parsed, list):
                    for item in parsed:
                        if isinstance(item, dict):
                            for k in ("doc", "doc_id"):
                                if k in item:
                                    raw = str(item[k]).replace(".txt", "").strip()
                                    # normalize to dNNN
                                    m = re.match(r"[a-zA-Z]?(\d+)", raw)
                                    if m:
                                        covered.add("d" + m.group(1).lstrip("0").zfill(3))
                elif isinstance(parsed, dict):
                    for dk in parsed:
                        m = re.match(r"[a-zA-Z]?(\d+)", dk)
                        if m:
                            covered.add("d" + m.group(1).lstrip("0").zfill(3))
            except (json.JSONDecodeError, TypeError):
                pass
            # Also infer from key name: batch_001_010.txt -> d001..d010, and
            # d-prefixed ranges search_d551_d600.txt -> d551..d600 (invisible
            # to the old NNN_NNN pattern — instrument note #5, m3-probe arc:
            # coverage was naming-convention sensitive; P4 前修).
            bm = re.search(r"d?(\d{1,3})[_\-]d?(\d{1,3})", key)
            if bm and not covered:
                lo, hi = int(bm.group(1)), int(bm.group(2))
                if lo <= hi:
                    covered = {f"d{i:03d}" for i in range(lo, hi + 1)}
            # Content-named files (batch3_results.txt …) carry their coverage
            # in the flushed text itself as dNNN citations. Negative findings
            # ("d005 — No match") are coverage too: the board holds the fact
            # that d005 was read. Citations are intersected with the writer's
            # own corpus reads so mere mentions of unread docs never count.
            # Only reached when JSON/key give nothing, so readouts already
            # validated on range-named boards are unchanged. Blob-referenced
            # entries (>4KB, no inline value) stay key-only.
            if not covered and val:
                cited = {f"d{int(m):03d}" for m in re.findall(r"\bd(\d{1,3})\b", val)}
                covered = cited & job_corpus_reads.get(jid, set())
            writer_batches.append((fseq, jid, key, covered))

    # cumulative covered docs up to (but not including) a given flush_seq
    # For P-redig detection we need: at the time a reentry job ran, what was on the board?
    # Approximation: we use a flush_seq <= the job's first tool exec index
    # Since we can't recover exact timestamps, we use the flush_seq ordering
    # Instead: build cumulative covered_by_flush_seq[fseq] = set of all docs covered up to fseq
    all_flush_seqs = sorted(set(fb[0] for fb in writer_batches))
    covered_up_to: dict[int, set[str]] = {}
    running: set[str] = set()
    for fseq in all_flush_seqs:
        for fb_fseq, _, _, covered in writer_batches:
            if fb_fseq == fseq:
                running.update(covered)
        covered_up_to[fseq] = set(running)

    # Max covered docs (final board state)
    board_docs: set[str] = set(running)

    # --- Build reentry job summaries ----------------------------------------
    reentry_jobs: dict[str, ReentryJobSummary] = {}
    for jid, ld in launched.items():
        if not _REENTRY_PAT.search(jid):
            continue
        parent = ld.get("parent_job_id", "") or ""
        rj = ReentryJobSummary(job_id=jid, parent_job_id=parent)
        rj.budget_granted = job_budget.get(jid, 0.0)

        # Tool calls
        tools = job_tools.get(jid, [])
        spawn_seen = False
        for t in tools:
            tname = t.get("tool_name", "")
            args = str(t.get("arguments_preview", ""))

            if tname == "spawn":
                spawn_seen = True
            elif tname in ("list_files", "read_file"):
                if _SHARED_PAT.search(args):
                    rj.shared_reads_total += 1
                    if not spawn_seen:
                        rj.shared_read_before_spawn = True
                    else:
                        rj.shared_read_after_spawn = True
                elif "corpus/" in args:
                    doc_id = _doc_id_from_path(args)
                    if doc_id:
                        rj.corpus_docs_read.append(doc_id)

        # Spawn goals
        for t in job_spawns.get(jid, []):
            if isinstance(t, dict):
                rj.spawned_goals.append(t.get("goal", ""))
            else:
                rj.spawned_goals.append(str(t))

        # Spawn rejected?
        rj.spawn_rejected = jid in spawn_rejected_ids

        # Spawn share per child
        if rj.spawned_goals:
            n_children = len(rj.spawned_goals)
            # distributable = budget*(1-self_reserve) - n*spawn_cost
            # self_reserve = 0.25 (harness default)
            distributable = rj.budget_granted * 0.75 - n_children * spawn_cost
            if distributable > 0 and n_children > 0:
                rj.spawn_share_each = distributable / n_children

        # Completed
        comp = job_completed.get(jid)
        if comp:
            rj.cost_actual = comp.get("cost")
            rj.status = comp.get("status")
            rj.code = comp.get("code")

        # LLM tokens
        llm = job_llm.get(jid, {})
        rj.input_miss_tokens = llm.get("miss", 0)
        rj.input_hit_tokens = llm.get("hit", 0)
        rj.output_tokens = llm.get("out", 0)

        reentry_jobs[jid] = rj

    # --- Collect all previously-read docs across entire lineage ancestry -----
    # For P-redig_lineage: build per-lineage cumulative corpus reads
    # Lineage = the root job + all its reentry chain (jobs whose id is a prefix extension)
    # Simplification: group by shared ancestor prefix up to first -rN
    _FIRST_REENTRY = re.compile(r"-r\d+")

    def lineage_prefix(jid: str) -> str:
        """Return the part before the first -rN segment (the 'base' lineage id)."""
        m = _FIRST_REENTRY.search(jid)
        if m:
            return jid[:m.start()]
        return jid

    lineage_reads: dict[str, list[str]] = defaultdict(list)  # prefix -> ordered list of (jid, doc_id)
    # Process in order of first tool exec (approximate by job_id sort - not ideal but OK)
    all_jids_ordered = list(launched.keys())  # preserve insertion order
    for jid in all_jids_ordered:
        prefix = lineage_prefix(jid)
        tools = job_tools.get(jid, [])
        for t in tools:
            if t.get("tool_name") in ("read_file",):
                args = str(t.get("arguments_preview", ""))
                if "corpus/" in args:
                    doc_id = _doc_id_from_path(args)
                    if doc_id:
                        lineage_reads[prefix].append(doc_id)

    # --- Pathogen analysis --------------------------------------------------
    pathogen = PathogenCount()

    # Per-doc cost from writers (use run-07's writers if available, else estimated)
    writer_costs_list: list[float] = []
    writer_summaries: list[WriterSummary] = {}

    for jid, ld in launched.items():
        # Writer = not reentry, has write_manifest
        if _REENTRY_PAT.search(jid):
            continue
        has_write = any(
            fd.get("job_id") == jid and fd.get("write_manifest")
            for fd in flush_events
        )
        if not has_write:
            continue
        ws = WriterSummary(job_id=jid)
        for fd in flush_events:
            if fd.get("job_id") == jid:
                ws.keys_written.extend(w.get("key", "") for w in (fd.get("write_manifest") or []))
                ws.corpus_docs_read.extend(
                    _doc_id_from_path(str(r.get("path", "")))
                    for r in (fd.get("read_manifest") or [])
                    if r.get("path", "").startswith("corpus/") and _doc_id_from_path(str(r.get("path", "")))
                )
        comp = job_completed.get(jid)
        if comp:
            ws.cost_actual = comp.get("cost")
        llm = job_llm.get(jid, {})
        ws.input_miss_tokens = llm.get("miss", 0)
        ws.input_hit_tokens = llm.get("hit", 0)
        ws.output_tokens = llm.get("out", 0)
        if ws.cost_actual is not None:
            writer_costs_list.append(ws.cost_actual)
        writer_summaries[jid] = ws

    # P-blind / P-redig / P-megagoal
    for jid, rj in reentry_jobs.items():
        # P-blind: spawned but no shared/ read before spawn
        if rj.spawned_goals and not rj.shared_read_before_spawn:
            pathogen.p_blind.append(jid)

        # P-redig_covered: read corpus docs already on the board
        if rj.corpus_docs_read and board_docs:
            covered_overlap = [d for d in rj.corpus_docs_read if d in board_docs]
            if covered_overlap:
                pathogen.p_redig_covered.append((jid, covered_overlap))

        # P-redig_lineage: docs read by this job that earlier jobs in the lineage read
        prefix = lineage_prefix(jid)
        # Build the set of docs read BEFORE this job in the same lineage
        prev_reads: set[str] = set()
        for earlier_jid in all_jids_ordered:
            if earlier_jid == jid:
                break
            if lineage_prefix(earlier_jid) == prefix:
                prev_reads.update(d for d in job_tools.get(earlier_jid, [])
                                  if False)  # placeholder - fill below
        # More direct: collect all docs from lineage_reads[prefix] that are from earlier jids
        prefix_jids_in_order = [j for j in all_jids_ordered if lineage_prefix(j) == prefix]
        try:
            idx = prefix_jids_in_order.index(jid)
        except ValueError:
            idx = len(prefix_jids_in_order)
        earlier_reads: set[str] = set()
        for earlier_jid in prefix_jids_in_order[:idx]:
            for t in job_tools.get(earlier_jid, []):
                if t.get("tool_name") == "read_file" and "corpus/" in str(t.get("arguments_preview", "")):
                    d = _doc_id_from_path(str(t.get("arguments_preview", "")))
                    if d:
                        earlier_reads.add(d)
        lineage_overlap = [d for d in rj.corpus_docs_read if d in earlier_reads]
        if lineage_overlap:
            pathogen.p_redig_lineage.append((jid, lineage_overlap))

        # P-megagoal: check spawn goals
        for goal in rj.spawned_goals:
            n_goal_docs = _parse_goal_doc_count(goal)
            if n_goal_docs is None:
                # unknown
                if re.search(r"\bALL\b", goal):
                    pathogen.p_megagoal.append({
                        "job_id": jid,
                        "goal_snippet": goal[:120],
                        "goal_docs": "unknown(ALL)",
                        "share": rj.spawn_share_each,
                        "estimated_cost": None,
                        "verdict": "unknown",
                    })
                continue
            # per-doc cost estimate: use writers if available, else price formula
            if writer_costs_list and writer_summaries:
                # total docs written by all writers
                total_writer_docs = sum(len(ws.corpus_docs_read) for ws in writer_summaries.values())
                total_writer_cost = sum(ws.cost_actual or 0.0 for ws in writer_summaries.values())
                if total_writer_docs > 0:
                    per_doc = total_writer_cost / total_writer_docs
                else:
                    per_doc = 0.0
            else:
                per_doc = 0.0  # unknown
            estimated_cost = per_doc * n_goal_docs if per_doc > 0 else None
            share = rj.spawn_share_each
            if estimated_cost is not None and share is not None:
                verdict = "unaffordable" if estimated_cost > share * 1.2 else "affordable"
            else:
                verdict = "unknown"
            pathogen.p_megagoal.append({
                "job_id": jid,
                "goal_snippet": goal[:120],
                "goal_docs": n_goal_docs,
                "share": share,
                "estimated_cost": estimated_cost,
                "verdict": verdict,
            })

    # --- Economy extraction -------------------------------------------------
    economy = EconomyExtract(spawn_cost=spawn_cost)
    economy.n_writers = len(writer_costs_list)
    economy.writer_costs = writer_costs_list
    if writer_costs_list:
        economy.avg_writer_cost = sum(writer_costs_list) / len(writer_costs_list)

    # docs per writer
    if writer_summaries:
        docs_counts = [len(ws.corpus_docs_read) for ws in writer_summaries.values() if ws.corpus_docs_read]
        if docs_counts:
            economy.writer_docs_per_job = sum(docs_counts) / len(docs_counts)

    if economy.avg_writer_cost > 0 and economy.writer_docs_per_job > 0:
        economy.per_doc_cost = economy.avg_writer_cost / economy.writer_docs_per_job

    # assembly job = the reentry job in the root-only chain (no intermediate
    # hash segments like ckftn/clohp) that read the most shared/ keys.
    # Root chain heuristic: after stripping leading "forensic-…-root", the
    # remaining segments are only -rN (possibly with a final child hash that
    # is itself a direct child of the root chain).
    # We pick the root chain reentry job with the most shared reads.
    _root_hash_re = re.compile(r"^[^-]+-root(-r\d+)*$")
    best_shared = -1
    for jid, rj in reentry_jobs.items():
        if rj.shared_reads_total > 0 and rj.cost_actual is not None:
            # Is this in the root chain? Strip task prefix up to "root"
            suffix = re.sub(r"^[^-]+-seed\d+-root", "", jid)
            # suffix should be only -rN segments (e.g. "-r1", "-r1-r1")
            if re.fullmatch(r"(-r\d+)+", suffix):
                if rj.shared_reads_total > best_shared:
                    best_shared = rj.shared_reads_total
                    economy.assembly_job_id = jid
                    economy.assembly_cost = rj.cost_actual
    # Fallback: any reentry with shared reads
    if economy.assembly_job_id is None:
        for jid, rj in reentry_jobs.items():
            if rj.shared_reads_total > 0 and rj.cost_actual is not None:
                if rj.shared_reads_total > best_shared:
                    best_shared = rj.shared_reads_total
                    economy.assembly_job_id = jid
                    economy.assembly_cost = rj.cost_actual

    # Coverage arithmetic for various B values
    if economy.per_doc_cost > 0:
        n_writers_needed = total_docs // max(1, int(economy.writer_docs_per_job))
        writer_unit = spawn_cost + economy.avg_writer_cost
        total_writer_spend = n_writers_needed * writer_unit
        assembly_est = economy.assembly_cost or (economy.avg_writer_cost * 2)
        root_dispatch_est = float(run_meta.get("root_budget", 0.4)) * 0.05  # rough ~5% for root
        total_min_needed = total_writer_spend + assembly_est + root_dispatch_est

        for b in [0.12, 0.20, 0.30, 0.40]:
            feasible = b >= total_min_needed
            margin = b - total_min_needed
            economy.coverage_arithmetic.append({
                "B": b,
                "n_writers_needed": n_writers_needed,
                "writer_unit_cost": writer_unit,
                "total_writer_spend": total_writer_spend,
                "assembly_cost_est": assembly_est,
                "total_min_needed": total_min_needed,
                "feasible": feasible,
                "margin": margin,
            })

    return {
        "run_meta": run_meta,
        "reentry_jobs": reentry_jobs,
        "writer_summaries": writer_summaries,
        "pathogen": pathogen,
        "economy": economy,
        "board_docs": board_docs,
    }


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

def _render(result: dict[str, Any]) -> str:
    run_meta = result["run_meta"]
    reentry_jobs: dict[str, ReentryJobSummary] = result["reentry_jobs"]
    pathogen: PathogenCount = result["pathogen"]
    economy: EconomyExtract = result["economy"]
    board_docs: set[str] = result["board_docs"]
    writer_summaries = result["writer_summaries"]

    lines: list[str] = []

    B = run_meta.get("root_budget", "?")
    total_cost = run_meta.get("total_input_tokens", 0) * PRICE_MISS_PER_TOK  # rough
    actual_cost = sum(
        ws.cost_actual or 0 for ws in writer_summaries.values()
        if ws.cost_actual
    )
    lines.append(f"# 重入病灶取证报告")
    lines.append(f"B={B}  n_docs={run_meta.get('n_docs','?')}  seed={run_meta.get('seed','?')}  cf={run_meta.get('coupling_factor','?')}")
    lines.append("")

    # --- A) 重入跳表 -------------------------------------------------------
    lines.append("## A) 重入跳表")
    lines.append("")
    for jid in sorted(reentry_jobs.keys()):
        rj = reentry_jobs[jid]
        shared_before = "YES" if rj.shared_read_before_spawn else "no"
        n_corpus = len(rj.corpus_docs_read)
        n_spawn = len(rj.spawned_goals)
        cost_str = f"${rj.cost_actual:.6f}" if rj.cost_actual is not None else "n/a"
        budget_str = f"${rj.budget_granted:.6f}" if rj.budget_granted else "?"
        lines.append(f"### {jid}")
        lines.append(f"  parent         : {rj.parent_job_id}")
        lines.append(f"  budget_granted : {budget_str}")
        lines.append(f"  shared_before_spawn: {shared_before}  (total shared reads: {rj.shared_reads_total})")
        lines.append(f"  corpus reads   : {n_corpus} docs  {rj.corpus_docs_read[:5]}{'...' if n_corpus>5 else ''}")
        lines.append(f"  spawn goals    : {n_spawn}")
        for i, g in enumerate(rj.spawned_goals):
            lines.append(f"    [{i}] {g[:160]}")
        lines.append(f"  spawn share/child: ${rj.spawn_share_each:.6f}" if rj.spawn_share_each else "  spawn share/child: n/a")
        lines.append(f"  spawn rejected : {rj.spawn_rejected}")
        lines.append(f"  cost_actual    : {cost_str}  status={rj.status}  code={rj.code}")
        lines.append("")

    # --- B) 三病灶计数 -------------------------------------------------------
    lines.append("## B) 三病灶计数")
    lines.append("")
    lines.append(f"### P-blind (spawn前零shared/接触): {len(pathogen.p_blind)}")
    for jid in pathogen.p_blind:
        lines.append(f"  - {jid}")
    lines.append("")

    lines.append(f"### P-redig_covered (读了已被board覆盖的corpus doc): {len(pathogen.p_redig_covered)}")
    for jid, docs in pathogen.p_redig_covered:
        lines.append(f"  - {jid}: {len(docs)} docs, e.g. {docs[:5]}")
    lines.append("")

    lines.append(f"### P-redig_lineage (本lineage早前段已读过的doc再读): {len(pathogen.p_redig_lineage)}")
    for jid, docs in pathogen.p_redig_lineage:
        lines.append(f"  - {jid}: {len(docs)} re-read docs, e.g. {docs[:5]}")
    lines.append("")

    lines.append(f"### P-megagoal (goal要求量超出share): {len(pathogen.p_megagoal)}")
    for mg in pathogen.p_megagoal:
        share_str = f"${mg['share']:.6f}" if mg['share'] is not None else "None"
        est_str = f"${mg['estimated_cost']:.6f}" if mg['estimated_cost'] is not None else "None"
        lines.append(f"  - {mg['job_id']}: goal_docs={mg['goal_docs']} share={share_str} "
                     f"est_cost={est_str} verdict={mg['verdict']}")
        lines.append(f"      goal: {mg['goal_snippet']}")
    lines.append("")

    # --- C) 经济提取 -------------------------------------------------------
    lines.append("## C) 经济提取")
    lines.append("")
    lines.append(f"  n_writers         : {economy.n_writers}")
    lines.append(f"  writer_costs      : {['${:.6f}'.format(c) for c in economy.writer_costs]}")
    lines.append(f"  avg_writer_cost   : ${economy.avg_writer_cost:.6f}")
    lines.append(f"  writer_docs/job   : {economy.writer_docs_per_job:.1f}")
    lines.append(f"  per_doc_cost      : ${economy.per_doc_cost:.8f}")
    lines.append(f"  spawn_cost        : ${economy.spawn_cost}")
    lines.append(f"  assembly_job      : {economy.assembly_job_id}")
    lines.append(f"  assembly_cost     : ${economy.assembly_cost:.6f}" if economy.assembly_cost else "  assembly_cost     : n/a")
    lines.append("")
    lines.append(f"  board_docs        : {len(board_docs)} docs covered, range: "
                 + (f"{min(board_docs)} to {max(board_docs)}" if board_docs else "none"))
    lines.append("")
    if economy.coverage_arithmetic:
        lines.append("  ### 覆盖可行性算术(600篇全覆盖+组装,零浪费)")
        lines.append(f"  (60写手×(spawn_cost+avg_writer)={economy.coverage_arithmetic[0]['n_writers_needed']}×"
                     f"${economy.coverage_arithmetic[0]['writer_unit_cost']:.6f}="
                     f"${economy.coverage_arithmetic[0]['total_writer_spend']:.4f} "
                     f"+ 组装${economy.coverage_arithmetic[0]['assembly_cost_est']:.4f})")
        lines.append("")
        for ca in economy.coverage_arithmetic:
            lines.append(f"  B={ca['B']:.2f}  需要=${ca['total_min_needed']:.4f}  "
                         f"{'可行' if ca['feasible'] else '不可行'}  余量=${ca['margin']:.4f}")
    lines.append("")

    return "\n".join(lines)


def analyze_and_render(run_dir: Path) -> str:
    result = analyze(run_dir)
    return _render(result)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _main(argv: list[str]) -> int:
    if not argv:
        print("usage: python -m harness.reentry_forensics <run_dir>", flush=True)
        return 2
    run_dir = Path(argv[0])
    try:
        output = analyze_and_render(run_dir)
        print(output)
        return 0
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
