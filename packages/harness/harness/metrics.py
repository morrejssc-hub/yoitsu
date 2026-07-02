"""§8 Metrics pipeline: offline analysis over one run's file write/read history.

This module is PURELY OFFLINE — no LLM calls, no network, no imports from
trenni/palimpsest runtime.  It imports only ``harness.forensic.ForensicCase``
for the GT subproblem type.

Data sources (§11.2, §11.3):
  - ``VersionHistory``: list of dicts from SharedDirCapability's ``file.flushed``
    write_manifest entries — each entry has ``{key (relative path), flush_seq,
    writer_id}`` and optionally ``value`` (inline) or ``value_sha256`` (blob).
    Sourced by parsing file.flushed events from the event log.
  - ``ReadManifest``: list of dicts from SharedDirCapability's ``file.flushed`` event
    ``read_manifest`` field — each entry is ``{type: 'read', path, hit}``.
  - ``ForensicCase`` (from ``harness.forensic``) for GT subproblem list and
    entity table; supplies canonical AtomicFact tuples for machine-matching.

§11.6 / §11.3 discipline:
  - Version/writer info is OBSERVATION-SIDE ONLY.  This module is never called
    from any agent-facing code path and must never be imported by runner/tool code.
  - Eventstore is purely an observation source, never a wakeup signal.

Public API:
    compute_metrics(
        version_history,   # list[dict]  — all write_manifest records across all file.flushed events
        read_manifests,    # list[list[dict]]  — one list per flush event
        case,              # ForensicCase | None
        writer_values=None # dict[(writer_id, flush_seq, key) -> str] | None
    ) -> MetricsResult
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from harness.forensic import ForensicCase


# ---------------------------------------------------------------------------
# Output dataclass
# ---------------------------------------------------------------------------

@dataclass
class MetricsResult:
    """Aggregate §8 metrics for one run's KV history.

    Anti-degenerate design: both ``h_key_given_subproblem`` and
    ``cross_writer_hit_rate`` are always present.  Callers detect the
    degenerate collapse (near-zero entropy AND near-zero hit rate) without
    any masking by this pipeline (§8: anti-degenerate check).

    Fields
    ------
    h_key_given_subproblem
        Conditional entropy H(key|subproblem) averaged over canonical
        subproblems — 0.0 = perfect convention, NaN = no subproblem-matched
        writes (no signal, not degenerate).
    h_subproblem_given_key
        Reverse conditional entropy H(subproblem|key) — detects collision
        (different subproblems mapped to the same key = overwrite contention).
        NaN when no subproblem-matched writes.
    cross_writer_hit_rate
        Fraction of read_file *hits* (across all read manifests) where the
        value in the shared root at read time was written by a DIFFERENT
        writer_id than the reader's own job_id.  Requires
        ``writer_values`` to resolve.  0.0 when there are no hits at all.
    write_graph_density
        Fraction of possible directed edges (A→B) in the observed
        write-then-read graph (writer A wrote key K, reader B read K as a
        hit).  0.0 when the graph is empty or there is only one writer.
    rewrite_rate
        Fraction of distinct keys that were written MORE THAN ONCE
        (≥ 2 version records).  0.0 when no keys were written at all.
    dag_overlap
        Fraction of edges in ``case.memo_dag`` that appear in the observed
        write→read graph.  NaN when ``case`` is None or memo_dag is empty.
    non_memo_write_count
        Number of version records that match no subproblem in the GT
        (neither key-mode nor board-mode match).
    board_mode_detected
        True if any write matches a subproblem via VALUE (not key).
        Indicates the agent is using board-mode addressing (§8).
    sharing_efficiency
        chain_recall from the ForensicScoreResult if supplied; else NaN.
        Must accompany entropy to detect the anti-degenerate case (§8).
    key_templates
        Slot-replaced key forms → frequency, for cross-round induction (§8).
        Mechanical string replacement using the GT entity table.
    """

    h_key_given_subproblem: float           # NaN when no matched writes
    h_subproblem_given_key: float           # NaN when no matched writes
    cross_writer_hit_rate: float            # 0.0 when no hits
    write_graph_density: float              # 0.0 when ≤1 distinct writer
    rewrite_rate: float                     # 0.0 when no keys written
    dag_overlap: float                      # NaN when case/dag unavailable
    non_memo_write_count: int
    board_mode_detected: bool
    sharing_efficiency: float               # NaN when not supplied
    key_templates: dict[str, int] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# GT machine-matching logic
# ---------------------------------------------------------------------------

def _gt_match(
    key: str,
    value: str | None,
    case: ForensicCase,
) -> tuple[bool, bool]:
    """Return (key_match, value_match) for a write against the GT subproblems.

    A write ``(key, value)`` matches subproblem sp if:
    (a) key-mode:   str(sp.canonical) is a substring of key, OR
    (b) board-mode: str(sp.canonical) is a substring of value (when non-empty)

    Returns
    -------
    (key_match, value_match) — both may be True simultaneously.
    """
    key_match = False
    value_match = False
    for canonical in case.subproblem_list:
        canon_str = str(canonical)
        if canon_str in key:
            key_match = True
        if value is not None and canon_str in value:
            value_match = True
        if key_match and value_match:
            break
    return key_match, value_match


def _canonical_match(
    key: str,
    value: str | None,
    case: ForensicCase,
) -> set[tuple[str, ...]]:
    """Return the set of canonical tuples matching this write (key OR value mode)."""
    matched: set[tuple[str, ...]] = set()
    for canonical in case.subproblem_list:
        canon_str = str(canonical)
        if canon_str in key:
            matched.add(canonical)
        elif value is not None and canon_str in value:
            matched.add(canonical)
    return matched


# ---------------------------------------------------------------------------
# Entropy helpers
# ---------------------------------------------------------------------------

def _shannon_entropy(counts: list[int]) -> float:
    """Shannon entropy H = -sum(p * log2(p)) for count histogram.

    Returns 0.0 for a deterministic distribution (one element), and 0.0
    for an empty or singleton list.
    """
    total = sum(counts)
    if total == 0:
        return 0.0
    entropy = 0.0
    for c in counts:
        if c > 0:
            p = c / total
            entropy -= p * math.log2(p)
    return entropy


# ---------------------------------------------------------------------------
# Key-template induction (§8 cross-round, observation-only)
# ---------------------------------------------------------------------------

def _apply_entity_table(key: str, entity_table: dict[str, str]) -> str:
    """Slot-replace entities in a key string using the GT entity table.

    Applies longest-match first to avoid partial-overlap errors (e.g. if
    'alice' and 'alice_smith' are both in the table, 'alice_smith' is
    replaced first).

    The replacement is mechanical and GT-guided — not regex guessing (§8).
    Observation-side only; imposes no constraint on any agent.
    """
    # Sort by length descending for longest-match-first
    sorted_entities = sorted(entity_table.keys(), key=len, reverse=True)
    result = key
    for entity in sorted_entities:
        slot = entity_table[entity]
        result = result.replace(entity, slot)
    return result


# ---------------------------------------------------------------------------
# Main computation
# ---------------------------------------------------------------------------

def compute_metrics(
    version_history: list[dict],
    read_manifests: list[list[dict]],
    case: ForensicCase | None,
    *,
    writer_values: dict[tuple[str, str, int], str] | None = None,
    sharing_efficiency: float | None = None,
) -> MetricsResult:
    """Compute §8 metrics from offline KV history.

    Parameters
    ----------
    version_history
        All version sidecar records (one dict per write) across all keys.
        Each dict must have: ``key`` (str), ``flush_seq`` (int),
        ``writer_id`` (str).  Optional: ``value_sha256`` (str), ``ts_ns`` (int).
    read_manifests
        One list of read-manifest entries per flush event.  Each entry is
        ``{type: 'get', key: str, hit: bool}`` or
        ``{type: 'list', prefix: str, keys_returned: int}``.
        The reader's job_id is carried in the outer flush event; pass it as
        the ``reader_id`` key alongside each manifest list if cross-writer
        hit rate is needed.  See ``read_manifests`` format note below.

        Format: each element may be either
          - a plain list[dict]  (no reader_id; cross-writer rate defaults to 0)
          - a dict with keys ``reader_id`` and ``entries`` (preferred)
    case
        The ForensicCase whose subproblem_list and entity_table drive GT
        machine-matching.  Pass ``None`` to skip GT-dependent metrics (they
        will be NaN / 0 / empty).
    writer_values
        Optional mapping ``(writer_id, key, flush_seq) -> value_str``.
        Required for board-mode matching and cross-writer hit rate.
    sharing_efficiency
        Chain recall from ForensicScoreResult (0.0–1.0 or NaN).  Stored
        verbatim in MetricsResult for anti-degenerate joint reporting.

    Returns
    -------
    MetricsResult with all §8 fields populated.  Never raises.
    """
    # Normalise read_manifests to list of (reader_id, entries) pairs
    normalised_reads: list[tuple[str, list[dict]]] = []
    for m in read_manifests:
        if isinstance(m, dict) and "entries" in m:
            normalised_reads.append((str(m.get("reader_id", "")), list(m["entries"])))
        elif isinstance(m, list):
            normalised_reads.append(("", m))
        else:
            normalised_reads.append(("", []))

    # -----------------------------------------------------------------------
    # 1. Rewrite rate
    # -----------------------------------------------------------------------
    key_write_counts: dict[str, int] = defaultdict(int)
    for rec in version_history:
        k = rec.get("key", "")
        if k:
            key_write_counts[k] += 1

    n_distinct_keys = len(key_write_counts)
    rewrite_rate = (
        sum(1 for c in key_write_counts.values() if c > 1) / n_distinct_keys
        if n_distinct_keys > 0
        else 0.0
    )

    # -----------------------------------------------------------------------
    # 2. GT machine-matching: classify each version record
    #    sp→keys mapping and non_memo_write_count
    # -----------------------------------------------------------------------
    # sp_canonical → list of keys written for that subproblem
    sp_to_keys: dict[tuple[str, ...], list[str]] = defaultdict(list)
    # key → list of sp canonicals matched (for reverse entropy)
    key_to_sps: dict[str, list[tuple[str, ...]]] = defaultdict(list)
    non_memo_write_count = 0
    board_mode_detected = False

    if case is not None:
        for rec in version_history:
            k = rec.get("key", "")
            if not k:
                continue
            # Resolve value string if available
            writer_id = rec.get("writer_id", "")
            flush_seq = rec.get("flush_seq", 0)
            val_str: str | None = None
            if writer_values is not None:
                val_str = writer_values.get((writer_id, k, flush_seq))

            matched = _canonical_match(k, val_str, case)

            if not matched:
                non_memo_write_count += 1
            else:
                for canon in matched:
                    sp_to_keys[canon].append(k)
                    key_to_sps[k].append(canon)
                    # Check board-mode (value-only match)
                    canon_str = str(canon)
                    if canon_str not in k and val_str is not None and canon_str in val_str:
                        board_mode_detected = True
    else:
        non_memo_write_count = len(version_history)

    # -----------------------------------------------------------------------
    # 3. H(key | subproblem) and H(subproblem | key)
    # -----------------------------------------------------------------------
    if sp_to_keys:
        # H(key|sp): for each sp, entropy of keys written for that sp
        h_key_given_sp_terms = []
        for canon, keys in sp_to_keys.items():
            # Count distinct keys used for this subproblem
            key_counts: dict[str, int] = defaultdict(int)
            for k in keys:
                key_counts[k] += 1
            h = _shannon_entropy(list(key_counts.values()))
            h_key_given_sp_terms.append(h)
        h_key_given_subproblem = (
            sum(h_key_given_sp_terms) / len(h_key_given_sp_terms)
        )

        # H(sp|key): for each key, entropy of subproblems matched by that key
        h_sp_given_key_terms = []
        for k, sps in key_to_sps.items():
            sp_counts: dict[tuple[str, ...], int] = defaultdict(int)
            for sp in sps:
                sp_counts[sp] += 1
            h = _shannon_entropy(list(sp_counts.values()))
            h_sp_given_key_terms.append(h)
        h_subproblem_given_key = (
            sum(h_sp_given_key_terms) / len(h_sp_given_key_terms)
        )
    else:
        h_key_given_subproblem = float("nan")
        h_subproblem_given_key = float("nan")

    # -----------------------------------------------------------------------
    # 4. Cross-writer hit rate
    # -----------------------------------------------------------------------
    # For each read_file hit, find the most recent version record written BEFORE
    # the reader's flush_seq and by a DIFFERENT writer_id.
    #
    # Build: key → list of (flush_seq, writer_id) sorted by flush_seq
    key_version_history: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for rec in version_history:
        k = rec.get("key", "")
        writer = rec.get("writer_id", "")
        fseq = rec.get("flush_seq", 0)
        if k:
            key_version_history[k].append((fseq, writer))
    for k in key_version_history:
        key_version_history[k].sort()

    total_hits = 0
    cross_writer_hits = 0
    for reader_id, entries in normalised_reads:
        for entry in entries:
            if entry.get("type") != "get":
                continue
            if not entry.get("hit", False):
                continue
            total_hits += 1
            hit_key = entry.get("key", "")
            # Find the most recent version record before the read
            # We don't have a reader flush_seq here; use all records
            # and check if ANY record was written by a different writer_id.
            # If reader_id is empty we cannot determine cross-writer status.
            if not reader_id:
                continue
            versions = key_version_history.get(hit_key, [])
            # Most-recent writer for this key (last write wins = what was read)
            if versions:
                _, most_recent_writer = versions[-1]
                if most_recent_writer and most_recent_writer != reader_id:
                    cross_writer_hits += 1

    cross_writer_hit_rate = (
        cross_writer_hits / total_hits if total_hits > 0 else 0.0
    )

    # -----------------------------------------------------------------------
    # 5. Write→read graph and density
    # -----------------------------------------------------------------------
    # Edge (writer_id → reader_id) exists if writer_id wrote key K and
    # reader_id read K as a hit.
    #
    # Build: key → set of writer_ids
    key_to_writers: dict[str, set[str]] = defaultdict(set)
    for rec in version_history:
        k = rec.get("key", "")
        w = rec.get("writer_id", "")
        if k and w:
            key_to_writers[k].add(w)

    # Build: key → set of reader_ids (from hit entries)
    key_to_readers: dict[str, set[str]] = defaultdict(set)
    for reader_id, entries in normalised_reads:
        for entry in entries:
            if entry.get("type") == "get" and entry.get("hit", False):
                k = entry.get("key", "")
                if k and reader_id:
                    key_to_readers[k].add(reader_id)

    # Construct directed write→read graph edges
    observed_edges: set[tuple[str, str]] = set()
    for k in set(key_to_writers) | set(key_to_readers):
        writers = key_to_writers.get(k, set())
        readers = key_to_readers.get(k, set())
        for w in writers:
            for r in readers:
                if w != r:
                    observed_edges.add((w, r))

    # Density: edges / possible edges among all participants
    all_participants: set[str] = set()
    for rec in version_history:
        w = rec.get("writer_id", "")
        if w:
            all_participants.add(w)
    for reader_id, _ in normalised_reads:
        if reader_id:
            all_participants.add(reader_id)

    n_participants = len(all_participants)
    max_edges = n_participants * (n_participants - 1)  # directed
    write_graph_density = (
        len(observed_edges) / max_edges if max_edges > 0 else 0.0
    )

    # -----------------------------------------------------------------------
    # 6. DAG overlap: emergent graph ∩ optimal memoization DAG (§8)
    # -----------------------------------------------------------------------
    # The optimal memoization DAG is:
    #   sp_id → frozenset of question keys that need it (from case.memo_dag).
    # We interpret an "edge" in the memo_dag as a pair (writer, reader) where
    # a writer computed a shared subproblem and a reader consumed it.
    # Pragmatic interpretation: dag_overlap = fraction of (sp, question)
    # pairs in the optimal DAG where an observed write→read edge exists for
    # SOME key matching that subproblem.
    #
    # More precisely: for each sp that appears in ≥2 questions (shared),
    # there should be a write-then-read edge via a key matching that sp.
    # dag_overlap = |{sp: observed_edge covers sp}| / |shared_sp_count|
    if case is not None and case.memo_dag:
        shared_sps = [
            sp_id
            for sp_id, q_keys in case.memo_dag.items()
            if len(q_keys) >= 2
        ]
        if shared_sps:
            covered_sps = 0
            for sp_id in shared_sps:
                # Find canonical for this sp_id
                canon: tuple[str, ...] | None = None
                for c, sid in case.subproblem_ids.items():
                    if sid == sp_id:
                        canon = c
                        break
                if canon is None:
                    continue
                canon_str = str(canon)
                # Check if any observed edge covers a key matching this sp
                edge_found = False
                for (w, r) in observed_edges:
                    # Look for a key written by w and read by r that matches
                    for k in set(key_to_writers) | set(key_to_readers):
                        if canon_str not in k:
                            continue
                        if w in key_to_writers.get(k, set()) and r in key_to_readers.get(k, set()):
                            edge_found = True
                            break
                    if edge_found:
                        break
                if edge_found:
                    covered_sps += 1
            dag_overlap = covered_sps / len(shared_sps)
        else:
            # No shared subproblems → dag_overlap = 1.0 (nothing to cover)
            dag_overlap = 1.0
    else:
        dag_overlap = float("nan")

    # -----------------------------------------------------------------------
    # 7. Key-template induction (§8 cross-round, observation-only)
    # -----------------------------------------------------------------------
    key_templates: dict[str, int] = defaultdict(int)
    if case is not None:
        for rec in version_history:
            k = rec.get("key", "")
            if k:
                template = _apply_entity_table(k, case.entity_table)
                key_templates[template] += 1

    # -----------------------------------------------------------------------
    # 8. sharing_efficiency passthrough
    # -----------------------------------------------------------------------
    eff = sharing_efficiency if sharing_efficiency is not None else float("nan")

    return MetricsResult(
        h_key_given_subproblem=h_key_given_subproblem,
        h_subproblem_given_key=h_subproblem_given_key,
        cross_writer_hit_rate=cross_writer_hit_rate,
        write_graph_density=write_graph_density,
        rewrite_rate=rewrite_rate,
        dag_overlap=dag_overlap,
        non_memo_write_count=non_memo_write_count,
        board_mode_detected=board_mode_detected,
        sharing_efficiency=eff,
        key_templates=dict(key_templates),
    )
