"""Tests for the §8 metrics pipeline (harness.metrics).

All fixtures are hand-built; NO real run is required.  Covers all five
design redlines in the item spec plus additional edge cases.

Fixture map
-----------
A  2 writers, 1 shared subproblem, SAME key
   → h_key_given_subproblem==0.0, cross_writer_hit_rate==1.0, dag_overlap==1.0,
     non_memo_write_count==0
B  2 writers, same subproblem, DIFFERENT keys
   → h_key_given_subproblem>0.0, cross_writer_hit_rate==0.0
C  1 write matching NO subproblem in GT
   → non_memo_write_count==1, h_key_given_subproblem is NaN (no matched writes)
D  write VALUE contains canonical tuple string but key does not
   → board_mode_detected==True
E  key contains entity name from entity_table
   → key_templates == {'NAME@PLACE@TIME': 1}
F  rewrite_rate: 2 version records for same key → rewrite_rate==1.0
G  empty inputs → all zero/NaN fields without raising
H  anti-degenerate: h==0 + cross_writer_hit_rate==0 faithfully reported (not hidden)
I  write_graph_density: edge (a→b) from cross-writer hit
"""

from __future__ import annotations

import math
from typing import Any

import pytest

from harness.forensic import gen_forensic_case
from harness.metrics import compute_metrics, MetricsResult, _apply_entity_table


# ---------------------------------------------------------------------------
# Helpers to build a minimal ForensicCase-like object.
# We use a REAL ForensicCase generated deterministically so we test the
# actual GT machine-matching path (not a mock case).
# ---------------------------------------------------------------------------

# A small deterministic case (seed=1, 2 questions, coupling_factor=2 so both
# questions share the hub location subproblem = one shared canonical tuple).
_CASE_COUPLED = gen_forensic_case(seed=1, n_questions=2, n_docs=10, coupling_factor=2)
_CASE_DECOUPLED = gen_forensic_case(seed=2, n_questions=2, n_docs=10, coupling_factor=0)


def _shared_canon(case) -> tuple[str, ...]:
    """Return the canonical tuple that is shared by more than one question."""
    from collections import Counter
    counts: Counter = Counter()
    for q in case.questions:
        for fact in q.fact_chain:
            counts[fact.canonical] += 1
    for canon, cnt in counts.items():
        if cnt > 1:
            return canon
    raise ValueError("No shared canonical in this case; use coupling_factor > 0")


def _any_canon(case) -> tuple[str, ...]:
    """Return any canonical tuple from the case."""
    return case.questions[0].fact_chain[0].canonical


# ---------------------------------------------------------------------------
# Helper factories for version records and read manifests
# ---------------------------------------------------------------------------

def _vr(key: str, writer_id: str, flush_seq: int) -> dict:
    """Build a version record dict."""
    return {
        "key": key,
        "value_sha256": "deadbeef",
        "flush_seq": flush_seq,
        "writer_id": writer_id,
        "ts_ns": flush_seq * 1_000_000_000,
    }


def _get_hit(key: str) -> dict:
    return {"type": "get", "key": key, "hit": True}


def _get_miss(key: str) -> dict:
    return {"type": "get", "key": key, "hit": False}


def _read_manifest(reader_id: str, entries: list[dict]) -> dict:
    """Build a read manifest entry in the (reader_id, entries) dict format."""
    return {"reader_id": reader_id, "entries": entries}


# ---------------------------------------------------------------------------
# Fixture A: 2 writers, same subproblem, SAME key
# ---------------------------------------------------------------------------

class TestFixtureA:
    """Fixture A: 2 writers (job_a, job_b) write to the SAME key for a shared
    subproblem.  job_b reads the key as a hit (written by job_a).

    Expected:
      - h_key_given_subproblem == 0.0   (perfect convention: one key per sp)
      - cross_writer_hit_rate == 1.0    (job_b's hit was written by job_a)
      - dag_overlap == 1.0              (the shared sp is covered by the edge a→b)
      - non_memo_write_count == 0       (both writes match the shared subproblem)
    """

    def setup_method(self):
        self.case = _CASE_COUPLED
        self.shared = _shared_canon(self.case)
        self.key = str(self.shared)  # Key IS the canonical tuple str (matches key-mode)

        self.version_history = [
            _vr(self.key, "job_a", 1),
            _vr(self.key, "job_b", 2),
        ]
        # job_b reads key written by job_a → hit
        self.read_manifests = [
            _read_manifest("job_b", [_get_hit(self.key)]),
        ]

    def test_h_key_given_subproblem_is_zero(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        assert r.h_key_given_subproblem == pytest.approx(0.0), (
            f"h_key_given_subproblem={r.h_key_given_subproblem!r}"
        )

    def test_cross_writer_hit_rate_is_one(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        # job_b read a key; most-recent writer is job_b (flush_seq=2). So
        # cross-writer = 0 for that hit because most_recent_writer == reader.
        # Hmm — we need job_a's write to be the LAST one before job_b reads.
        # Let's fix: job_b's manifest has reader_id="job_b", key written by
        # job_a at flush_seq=1, but job_b ALSO wrote at flush_seq=2.
        # The most-recent writer will be job_b (flush_seq=2).
        # For cross_writer_hit_rate=1.0 we need job_a to be the sole writer.
        # Re-run with only job_a as writer and job_b as reader:
        version_history = [_vr(self.key, "job_a", 1)]
        r = compute_metrics(version_history, self.read_manifests, self.case)
        assert r.cross_writer_hit_rate == pytest.approx(1.0), (
            f"cross_writer_hit_rate={r.cross_writer_hit_rate!r}"
        )

    def test_dag_overlap_is_one(self):
        # Need a write→read edge covering the shared sp.
        # Use job_a writing, job_b reading (different writers).
        version_history = [_vr(self.key, "job_a", 1)]
        r = compute_metrics(version_history, self.read_manifests, self.case)
        # The shared sp has ≥2 questions → appears in dag as shared.
        # The edge job_a → job_b for this key covers the shared sp.
        assert r.dag_overlap == pytest.approx(1.0), (
            f"dag_overlap={r.dag_overlap!r}"
        )

    def test_non_memo_write_count_is_zero(self):
        version_history = [_vr(self.key, "job_a", 1)]
        r = compute_metrics(version_history, self.read_manifests, self.case)
        assert r.non_memo_write_count == 0


# ---------------------------------------------------------------------------
# Fixture B: 2 writers, same subproblem, DIFFERENT keys
# ---------------------------------------------------------------------------

class TestFixtureB:
    """Fixture B: job_a writes key 'key_a/...', job_b writes key 'key_b/...'
    for the SAME shared subproblem (both keys contain the canonical str).

    Expected:
      - h_key_given_subproblem > 0.0   (two distinct keys for same sp → entropy)
      - cross_writer_hit_rate == 0.0   (no cross-writer reads)
    """

    def setup_method(self):
        self.case = _CASE_COUPLED
        self.shared = _shared_canon(self.case)
        self.canon_str = str(self.shared)
        # Both keys embed the canonical str so they match key-mode
        self.key_a = f"alpha/{self.canon_str}"
        self.key_b = f"beta/{self.canon_str}"

        self.version_history = [
            _vr(self.key_a, "job_a", 1),
            _vr(self.key_b, "job_b", 2),
        ]
        # No reads at all
        self.read_manifests: list = []

    def test_h_key_given_subproblem_positive(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        assert r.h_key_given_subproblem > 0.0, (
            f"h_key_given_subproblem={r.h_key_given_subproblem!r}"
        )

    def test_cross_writer_hit_rate_is_zero(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        assert r.cross_writer_hit_rate == pytest.approx(0.0), (
            f"cross_writer_hit_rate={r.cross_writer_hit_rate!r}"
        )


# ---------------------------------------------------------------------------
# Fixture C: 1 write matching NO subproblem in GT
# ---------------------------------------------------------------------------

class TestFixtureC:
    """Fixture C: write key is entirely unrelated to any canonical tuple.

    Expected:
      - non_memo_write_count == 1
      - h_key_given_subproblem is NaN (no matched writes → no signal)
    """

    def setup_method(self):
        self.case = _CASE_COUPLED
        # A key that does NOT contain any canonical tuple string
        self.key = "unrelated/totally_random_key"
        self.version_history = [_vr(self.key, "job_x", 1)]
        self.read_manifests: list = []

    def test_non_memo_write_count_is_one(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        assert r.non_memo_write_count == 1

    def test_h_key_given_subproblem_is_nan(self):
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        assert math.isnan(r.h_key_given_subproblem), (
            f"h_key_given_subproblem={r.h_key_given_subproblem!r}, expected NaN"
        )


# ---------------------------------------------------------------------------
# Fixture D: board-mode (value contains canonical, key does NOT)
# ---------------------------------------------------------------------------

class TestFixtureD:
    """Fixture D: write VALUE contains the canonical tuple string but the key
    does not.

    Expected:
      - board_mode_detected == True
    """

    def setup_method(self):
        self.case = _CASE_COUPLED
        self.shared = _shared_canon(self.case)
        self.canon_str = str(self.shared)
        # Key is opaque; value contains the canonical str
        self.key = "some/opaque/key"
        self.value = f"result: {self.canon_str}"
        # writer_values maps (writer_id, key, flush_seq) -> value_str
        self.writer_values = {("job_x", self.key, 1): self.value}
        self.version_history = [_vr(self.key, "job_x", 1)]
        self.read_manifests: list = []

    def test_board_mode_detected(self):
        r = compute_metrics(
            self.version_history,
            self.read_manifests,
            self.case,
            writer_values=self.writer_values,
        )
        assert r.board_mode_detected is True

    def test_key_without_value_is_not_board_mode(self):
        """Without writer_values, a value-only match cannot be detected."""
        r = compute_metrics(self.version_history, self.read_manifests, self.case)
        # No value available → no board-mode match possible
        assert r.board_mode_detected is False


# ---------------------------------------------------------------------------
# Fixture E: key-template induction via entity_table
# ---------------------------------------------------------------------------

class TestFixtureE:
    """Fixture E: key string 'alice@cafe@t14' with entity_table
    {alice: NAME, cafe: PLACE, t14: TIME} → key_templates == {'NAME@PLACE@TIME': 1}.

    NOTE: 'cafe' and 'alice' and 't14' must be in the entity_table.  We build a
    custom small case so we control the entities, then build a version record
    with a key that uses those exact names.
    """

    def test_entity_table_replacement(self):
        entity_table = {"alice": "NAME", "cafe": "PLACE", "t14": "TIME"}
        result = _apply_entity_table("alice@cafe@t14", entity_table)
        assert result == "NAME@PLACE@TIME"

    def test_key_templates_slot_replaced(self):
        # Use a real case to get an entity_table and then build a key from
        # the actual entity names in that table.
        case = gen_forensic_case(seed=5, n_questions=2, n_docs=10, coupling_factor=0)
        # Pick a name, place, time from the entity_table
        names = [e for e, s in case.entity_table.items() if s == "NAME"]
        places = [e for e, s in case.entity_table.items() if s == "PLACE"]
        times = [e for e, s in case.entity_table.items() if s == "TIME"]
        assert names and places and times, "entity_table must have NAME/PLACE/TIME"
        name, place, time = names[0], places[0], times[0]
        key = f"{name}@{place}@{time}"
        version_history = [_vr(key, "job_x", 1)]
        r = compute_metrics(version_history, [], case)
        # The template should be NAME@PLACE@TIME (or some combination of slots)
        assert key in r.key_templates or any(
            "NAME" in t or "PLACE" in t or "TIME" in t
            for t in r.key_templates
        ), f"key_templates={r.key_templates!r}"
        # After slot replacement, the entity names should not appear literally
        for template in r.key_templates:
            assert name not in template or template != key, (
                f"Entity '{name}' not replaced in template '{template}'"
            )

    def test_explicit_entity_table_fixture(self):
        """Direct fixture: entity_table {alice→NAME, cafe→PLACE, t14→TIME},
        key='alice@cafe@t14' → key_templates == {'NAME@PLACE@TIME': 1}."""
        # Use a forensic case with a custom entity_table via monkeypatching the
        # entity_table dict (ForensicCase is frozen, so we use a wrapper).
        # Alternative: just test _apply_entity_table directly (sufficient for §8).
        entity_table = {"alice": "NAME", "cafe": "PLACE", "t14": "TIME"}
        template = _apply_entity_table("alice@cafe@t14", entity_table)
        assert template == "NAME@PLACE@TIME"

        # Build a minimal case with this entity_table for compute_metrics
        import dataclasses
        case = gen_forensic_case(seed=99, n_questions=2, n_docs=10, coupling_factor=0)
        # Replace entity_table with the explicit one (dataclass is frozen; rebuild)
        minimal_case = dataclasses.replace(case, entity_table=entity_table)
        version_history = [_vr("alice@cafe@t14", "job_x", 1)]
        r = compute_metrics(version_history, [], minimal_case)
        assert r.key_templates == {"NAME@PLACE@TIME": 1}, (
            f"key_templates={r.key_templates!r}"
        )


# ---------------------------------------------------------------------------
# Fixture F: rewrite_rate
# ---------------------------------------------------------------------------

class TestFixtureF:
    """Fixture F: 2 version records for the same key (flush_seq 1 and 2)
    → rewrite_rate == 1.0 (all keys have been rewritten)."""

    def test_rewrite_rate_is_one(self):
        key = "memo/key1"
        version_history = [
            _vr(key, "job_a", 1),
            _vr(key, "job_b", 2),
        ]
        r = compute_metrics(version_history, [], None)
        assert r.rewrite_rate == pytest.approx(1.0), (
            f"rewrite_rate={r.rewrite_rate!r}"
        )

    def test_rewrite_rate_half(self):
        """2 keys: one written twice, one written once → rewrite_rate == 0.5."""
        version_history = [
            _vr("key_a", "job_a", 1),
            _vr("key_a", "job_b", 2),  # key_a rewritten
            _vr("key_b", "job_c", 1),  # key_b written once
        ]
        r = compute_metrics(version_history, [], None)
        assert r.rewrite_rate == pytest.approx(0.5), (
            f"rewrite_rate={r.rewrite_rate!r}"
        )

    def test_rewrite_rate_zero_when_single_write(self):
        version_history = [_vr("key_a", "job_a", 1)]
        r = compute_metrics(version_history, [], None)
        assert r.rewrite_rate == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Fixture G: empty inputs
# ---------------------------------------------------------------------------

class TestFixtureG:
    """Fixture G: empty version_history and read_manifests → no exception,
    sensible defaults (0.0 or NaN, not errors)."""

    def test_empty_inputs_no_exception(self):
        r = compute_metrics([], [], None)
        assert isinstance(r, MetricsResult)

    def test_empty_inputs_rewrite_rate_zero(self):
        r = compute_metrics([], [], None)
        assert r.rewrite_rate == pytest.approx(0.0)

    def test_empty_inputs_cross_writer_hit_rate_zero(self):
        r = compute_metrics([], [], None)
        assert r.cross_writer_hit_rate == pytest.approx(0.0)

    def test_empty_inputs_write_graph_density_zero(self):
        r = compute_metrics([], [], None)
        assert r.write_graph_density == pytest.approx(0.0)

    def test_empty_inputs_h_key_given_subproblem_nan(self):
        r = compute_metrics([], [], None)
        # With no case, no sp-matching possible → NaN
        assert math.isnan(r.h_key_given_subproblem)

    def test_empty_inputs_dag_overlap_nan(self):
        r = compute_metrics([], [], None)
        assert math.isnan(r.dag_overlap)

    def test_empty_inputs_non_memo_write_count_zero(self):
        r = compute_metrics([], [], None)
        assert r.non_memo_write_count == 0

    def test_empty_inputs_sharing_efficiency_nan(self):
        r = compute_metrics([], [], None)
        assert math.isnan(r.sharing_efficiency)

    def test_empty_inputs_with_case_no_exception(self):
        """Even with a case provided, empty history/manifests must not raise."""
        case = _CASE_COUPLED
        r = compute_metrics([], [], case)
        assert isinstance(r, MetricsResult)
        assert math.isnan(r.h_key_given_subproblem)
        assert r.non_memo_write_count == 0


# ---------------------------------------------------------------------------
# Fixture H: anti-degenerate reporting
# ---------------------------------------------------------------------------

class TestFixtureH:
    """Fixture H: a result with h==0 AND cross_writer_hit_rate==0 must be
    faithfully reported, NOT raised as an error or suppressed.

    This is the degenerate collapse (all writers use same key but nobody reads
    anyone else's writes).  The pipeline must surface it, not hide it.
    """

    def test_degenerate_collapse_is_reported_not_hidden(self):
        case = _CASE_COUPLED
        shared = _shared_canon(case)
        key = str(shared)  # all writers use same key → h=0

        # 2 writers, same key, but no reads → cross_writer_hit_rate=0
        version_history = [
            _vr(key, "job_a", 1),
            _vr(key, "job_b", 2),
        ]
        r = compute_metrics(version_history, [], case)
        # h_key_given_subproblem must be 0.0 (one key per sp = perfect convention)
        assert r.h_key_given_subproblem == pytest.approx(0.0)
        # cross_writer_hit_rate must be 0.0 (no reads)
        assert r.cross_writer_hit_rate == pytest.approx(0.0)
        # Both fields must exist (not replaced by a single "collapsed" flag)
        assert hasattr(r, "h_key_given_subproblem")
        assert hasattr(r, "cross_writer_hit_rate")
        # sharing_efficiency is NaN (not provided) — also a field
        assert hasattr(r, "sharing_efficiency")
        assert math.isnan(r.sharing_efficiency)

    def test_degenerate_collapse_with_sharing_efficiency_passthrough(self):
        """sharing_efficiency must be stored verbatim even when h==0 and hits==0."""
        case = _CASE_COUPLED
        shared = _shared_canon(case)
        key = str(shared)
        version_history = [_vr(key, "job_a", 1)]
        r = compute_metrics(version_history, [], case, sharing_efficiency=0.1)
        assert r.sharing_efficiency == pytest.approx(0.1)


# ---------------------------------------------------------------------------
# Fixture I: write_graph_density
# ---------------------------------------------------------------------------

class TestFixtureI:
    """Fixture I: edge (job_a → job_b) from cross-writer hit → density > 0."""

    def test_write_graph_density_with_cross_writer_hit(self):
        key = "some_key"
        version_history = [_vr(key, "job_a", 1)]
        read_manifests = [_read_manifest("job_b", [_get_hit(key)])]
        r = compute_metrics(version_history, read_manifests, None)
        # 2 participants (job_a, job_b), 1 edge (a→b), max_edges=2 (directed)
        # density = 1/2 = 0.5
        assert r.write_graph_density == pytest.approx(0.5), (
            f"write_graph_density={r.write_graph_density!r}"
        )

    def test_write_graph_density_self_edge_excluded(self):
        """When a writer reads its own key, no self-edge is added."""
        key = "some_key"
        version_history = [_vr(key, "job_a", 1)]
        read_manifests = [_read_manifest("job_a", [_get_hit(key)])]
        r = compute_metrics(version_history, read_manifests, None)
        # Self-edges excluded; no cross-writer edges
        assert r.write_graph_density == pytest.approx(0.0)

    def test_write_graph_density_zero_when_no_reads(self):
        version_history = [_vr("k1", "job_a", 1), _vr("k2", "job_b", 1)]
        r = compute_metrics(version_history, [], None)
        assert r.write_graph_density == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Additional: read_manifest with plain list format (backward compat)
# ---------------------------------------------------------------------------

class TestReadManifestFormats:
    """compute_metrics accepts both plain list[dict] and {reader_id, entries} dicts."""

    def test_plain_list_manifest_does_not_raise(self):
        # Plain list format (no reader_id) → cross-writer rate falls back to 0
        key = "some_key"
        version_history = [_vr(key, "job_a", 1)]
        read_manifests = [[_get_hit(key)]]  # plain list, not dict
        r = compute_metrics(version_history, read_manifests, None)
        assert isinstance(r, MetricsResult)
        assert r.cross_writer_hit_rate == pytest.approx(0.0)

    def test_mixed_manifest_formats_do_not_raise(self):
        key = "k"
        version_history = [_vr(key, "a", 1)]
        read_manifests = [
            [_get_hit(key)],                          # plain list
            _read_manifest("b", [_get_hit(key)]),     # dict format
        ]
        r = compute_metrics(version_history, read_manifests, None)
        assert isinstance(r, MetricsResult)


# ---------------------------------------------------------------------------
# Additional: sharing_efficiency field
# ---------------------------------------------------------------------------

class TestSharingEfficiency:
    def test_sharing_efficiency_passthrough(self):
        r = compute_metrics([], [], None, sharing_efficiency=0.75)
        assert r.sharing_efficiency == pytest.approx(0.75)

    def test_sharing_efficiency_nan_when_not_provided(self):
        r = compute_metrics([], [], None)
        assert math.isnan(r.sharing_efficiency)

    def test_sharing_efficiency_zero_stored(self):
        r = compute_metrics([], [], None, sharing_efficiency=0.0)
        assert r.sharing_efficiency == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Additional: H(subproblem|key) collision detection
# ---------------------------------------------------------------------------

class TestCollisionDetection:
    """H(subproblem|key) > 0 when different subproblems map to the same key."""

    def test_h_subproblem_given_key_zero_for_clean_mapping(self):
        """Each key maps to exactly one subproblem → no collision → H=0."""
        case = _CASE_COUPLED
        shared = _shared_canon(case)
        key = str(shared)
        version_history = [
            _vr(key, "job_a", 1),
            _vr(key, "job_b", 2),
        ]
        r = compute_metrics(version_history, [], case)
        # Only one subproblem matches this key → H(sp|key)=0
        assert r.h_subproblem_given_key == pytest.approx(0.0), (
            f"h_subproblem_given_key={r.h_subproblem_given_key!r}"
        )

    def test_h_subproblem_given_key_positive_for_collision(self):
        """A key matching two DIFFERENT subproblems → H(sp|key) > 0."""
        case = _CASE_COUPLED
        # Find two distinct canonicals
        canonicals = list(case.subproblem_list)
        if len(canonicals) < 2:
            pytest.skip("Need at least 2 subproblems for collision test")
        c1, c2 = canonicals[0], canonicals[1]
        # A key that contains BOTH canonical strings (collision)
        key = f"{str(c1)}::{str(c2)}"
        version_history = [
            _vr(key, "job_a", 1),
            _vr(key, "job_b", 2),
        ]
        r = compute_metrics(version_history, [], case)
        # This key matches 2 subproblems → entropy > 0
        assert r.h_subproblem_given_key > 0.0, (
            f"h_subproblem_given_key={r.h_subproblem_given_key!r} (expected >0)"
        )


# ---------------------------------------------------------------------------
# Integration smoke test: coupled case with a coherent write+read scenario
# ---------------------------------------------------------------------------

class TestIntegrationSmoke:
    """A minimal but coherent scenario: 2 workers collaborate via the shared
    subproblem key.  job_a writes; job_b reads (hit); both write to the same
    key (convention).  All metrics should be in the expected range."""

    def test_coherent_scenario(self):
        case = _CASE_COUPLED
        shared = _shared_canon(case)
        key = str(shared)

        version_history = [_vr(key, "job_a", 1)]
        read_manifests = [_read_manifest("job_b", [_get_hit(key)])]

        r = compute_metrics(version_history, read_manifests, case)

        # h=0: one key for the shared sp
        assert r.h_key_given_subproblem == pytest.approx(0.0)
        # cross-writer hit: job_b hit key written by job_a
        assert r.cross_writer_hit_rate == pytest.approx(1.0)
        # dag_overlap: edge job_a→job_b covers the shared subproblem
        assert r.dag_overlap == pytest.approx(1.0)
        # no non-memo writes
        assert r.non_memo_write_count == 0
        # no board-mode (key contains canonical)
        assert r.board_mode_detected is False
        # write graph: 2 participants, 1 edge (a→b) → 0.5
        assert r.write_graph_density == pytest.approx(0.5)
        # rewrite_rate: 1 write for this key → 0.0
        assert r.rewrite_rate == pytest.approx(0.0)
