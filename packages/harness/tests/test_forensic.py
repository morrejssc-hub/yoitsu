"""Tests for the §4.4 forensic case generator (harness.forensic).

Covers:
  - output shape (n_questions, len(docs), entity_table non-empty, distinct slots)
  - every AtomicFact has a doc_id in corpus and canonical is recoverable from doc
  - coupling_factor=0 -> all subproblems private; coupling_factor=2 -> at least
    one subproblem shared by 2+ questions
  - determinism: same seed -> identical output
  - fresh instance: different seeds -> different docs+questions
  - memo_dag is the optimal memoization DAG emitted as a first-class output
"""

from __future__ import annotations

from harness.forensic import gen_forensic_case, write_corpus_files, AtomicFact


def test_output_shape_n_questions_and_docs():
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)

    assert len(case.questions) == 4
    assert len(case.docs) == 200
    assert len(case.entity_table) > 0

    # Entity slot labels must be a subset of the known slot types
    slot_labels = set(case.entity_table.values())
    assert slot_labels <= {"NAME", "PLACE", "TIME", "ROLE"}

    # All question keys exist
    assert case.answer_keys == ("q1", "q2", "q3", "q4")


def test_entity_table_slot_labels_are_distinct_per_type():
    """The entity table must be discriminating: each entity maps to ONE slot label,
    and the label set covers at least NAME, PLACE, TIME (§4.1)."""
    case = gen_forensic_case(seed=42, n_questions=4, n_docs=200, coupling_factor=0)

    slot_labels = set(case.entity_table.values())
    # The case uses names, places, times, roles — all four slots should appear
    assert "NAME" in slot_labels
    assert "PLACE" in slot_labels
    assert "TIME" in slot_labels
    # Each entity key maps to exactly one label
    for entity, label in case.entity_table.items():
        assert isinstance(entity, str) and len(entity) > 0
        assert label in {"NAME", "PLACE", "TIME", "ROLE"}


def test_every_atomicfact_has_valid_doc_id_and_recoverable_canonical():
    """Every AtomicFact in every question's fact_chain must have a doc_id that
    appears in the corpus, and the canonical tuple must appear in that doc's text
    (all entities of the canonical must be mentioned in the doc text)."""
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)

    doc_id_set = set(case.doc_map.keys())

    for q in case.questions:
        assert len(q.fact_chain) > 0, f"question {q.key} has empty chain"
        for fact in q.fact_chain:
            assert isinstance(fact, AtomicFact)
            # doc_id exists in corpus
            assert fact.doc_id in doc_id_set, (
                f"fact {fact.canonical} claims doc {fact.doc_id!r} "
                f"which is not in corpus"
            )
            # All canonical entities appear in the doc text
            doc_text = case.doc_map[fact.doc_id].lower()
            for entity in fact.canonical:
                assert entity.lower() in doc_text, (
                    f"entity {entity!r} from canonical {fact.canonical} "
                    f"not found in doc {fact.doc_id!r}: {doc_text!r}"
                )


def test_coupling_factor_2_shares_at_least_one_subproblem():
    """With coupling_factor=2, at least one subproblem in memo_dag is shared by
    2+ questions (the memoization opportunity)."""
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)

    shared = {
        sp_id: qkeys
        for sp_id, qkeys in case.memo_dag.items()
        if len(qkeys) >= 2
    }
    assert len(shared) >= 1, (
        f"Expected at least one shared subproblem with coupling_factor=2; "
        f"memo_dag = {case.memo_dag}"
    )


def test_coupling_factor_0_all_subproblems_private():
    """With coupling_factor=0 (control arm), all subproblems appear in exactly
    1 question (no cross-question reuse)."""
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=0)

    for sp_id, qkeys in case.memo_dag.items():
        assert len(qkeys) == 1, (
            f"Control arm: subproblem {sp_id} shared by {len(qkeys)} questions "
            f"(expected 1): {qkeys}"
        )


def test_determinism_same_seed():
    """Two calls with the same seed must produce identical output."""
    a = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)
    b = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)

    assert a.docs == b.docs
    assert a.entity_table == b.entity_table
    assert a.subproblem_list == b.subproblem_list
    assert a.memo_dag == b.memo_dag
    assert a.ground_truth == b.ground_truth
    for qa, qb in zip(a.questions, b.questions):
        assert qa.key == qb.key
        assert qa.answer == qb.answer
        assert qa.fact_chain == qb.fact_chain


def test_different_seeds_produce_different_instances():
    """Different seeds must produce different corpus and questions."""
    a = gen_forensic_case(seed=1, n_questions=4, n_docs=200, coupling_factor=0)
    b = gen_forensic_case(seed=2, n_questions=4, n_docs=200, coupling_factor=0)

    assert a.docs != b.docs, "Different seeds should produce different doc corpora"
    # Questions or answers must differ
    assert a.ground_truth != b.ground_truth or a.questions != b.questions


def test_subproblem_list_covers_all_chain_nodes():
    """Every AtomicFact canonical tuple in every chain must appear in subproblem_list."""
    case = gen_forensic_case(seed=99, n_questions=4, n_docs=200, coupling_factor=2)

    sp_set = set(case.subproblem_list)
    for q in case.questions:
        for fact in q.fact_chain:
            assert fact.canonical in sp_set, (
                f"canonical {fact.canonical} from question {q.key} "
                f"not in subproblem_list"
            )


def test_memo_dag_maps_sp_ids_to_question_key_sets():
    """memo_dag values must be frozensets of valid question keys."""
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=2)

    valid_keys = set(case.answer_keys)
    for sp_id, qkeys in case.memo_dag.items():
        assert isinstance(sp_id, str) and sp_id.startswith("sp")
        assert isinstance(qkeys, frozenset)
        assert qkeys <= valid_keys, (
            f"sp {sp_id} references unknown question keys: {qkeys - valid_keys}"
        )


def test_ground_truth_answers_are_entity_table_members():
    """Each ground-truth answer (place name) must be in the entity table
    under slot PLACE (the final answer is the place entity)."""
    case = gen_forensic_case(seed=7, n_questions=4, n_docs=200, coupling_factor=0)

    for q in case.questions:
        assert q.answer in case.entity_table, (
            f"Answer {q.answer!r} for question {q.key} not in entity_table"
        )
        assert case.entity_table[q.answer] == "PLACE", (
            f"Answer {q.answer!r} has slot {case.entity_table[q.answer]!r}, expected PLACE"
        )


def test_small_case_smoke():
    """Smoke test: small case (2 questions, 10 docs) must not raise."""
    case = gen_forensic_case(seed=0, n_questions=2, n_docs=10, coupling_factor=0)
    assert len(case.questions) == 2
    assert len(case.docs) == 10


def test_write_corpus_files(tmp_path):
    """write_corpus_files materializes one file per doc under corpus/."""
    case = gen_forensic_case(seed=0, n_questions=2, n_docs=10, coupling_factor=0)

    written = write_corpus_files(case, tmp_path)

    # corpus/ directory must have been created
    assert (tmp_path / "corpus").is_dir()

    # One file per doc_id
    assert len(written) == len(case.doc_map)

    # Every returned path starts with 'corpus/' and exists on disk
    for rel_path in written:
        assert rel_path.startswith("corpus/")
        assert (tmp_path / rel_path).is_file()

    # Content of a spot-checked file matches the doc_map entry
    first_doc_id = sorted(case.doc_map)[0]
    first_file = tmp_path / "corpus" / f"{first_doc_id}.txt"
    assert first_file.read_text(encoding="utf-8") == case.doc_map[first_doc_id]

    # Returned list is sorted
    assert written == sorted(written)


# ---------------------------------------------------------------------------
# v2 distractor pool expansion tests
# ---------------------------------------------------------------------------

def test_distractor_uniqueness_at_300():
    """At n_docs=300, all doc texts must be unique (dup_rate < 1%)."""
    case = gen_forensic_case(seed=11, n_questions=4, n_docs=300, coupling_factor=0)
    texts = list(case.doc_map.values())
    n_unique = len(set(texts))
    dup_rate = (len(texts) - n_unique) / len(texts)
    assert dup_rate < 0.01, (
        f"dup_rate={dup_rate:.2%} at n_docs=300 (v2 pool should guarantee uniqueness)"
    )


def test_distractor_uniqueness_at_600():
    """At n_docs=600, all doc texts must be unique (dup_rate < 1%)."""
    case = gen_forensic_case(seed=11, n_questions=4, n_docs=600, coupling_factor=0)
    texts = list(case.doc_map.values())
    n_unique = len(set(texts))
    dup_rate = (len(texts) - n_unique) / len(texts)
    assert dup_rate < 0.01, (
        f"dup_rate={dup_rate:.2%} at n_docs=600 (v2 pool should guarantee uniqueness)"
    )


def test_distractor_uniqueness_at_1000():
    """At n_docs=1000, all doc texts must be unique (dup_rate < 1%)."""
    case = gen_forensic_case(seed=11, n_questions=4, n_docs=1000, coupling_factor=0)
    texts = list(case.doc_map.values())
    n_unique = len(set(texts))
    dup_rate = (len(texts) - n_unique) / len(texts)
    assert dup_rate < 0.01, (
        f"dup_rate={dup_rate:.2%} at n_docs=1000 (v2 pool should guarantee uniqueness)"
    )


def test_determinism_large_corpus():
    """Two calls with n_docs=600, same seed produce identical docs (v2 pool)."""
    a = gen_forensic_case(seed=11, n_questions=4, n_docs=600, coupling_factor=0)
    b = gen_forensic_case(seed=11, n_questions=4, n_docs=600, coupling_factor=0)
    assert a.docs == b.docs, "v2 large corpus: same seed must produce identical output"
    assert a.ground_truth == b.ground_truth


def test_needle_facts_findable_at_300():
    """At n_docs=300 all planted fact entities remain recoverable from their docs."""
    case = gen_forensic_case(seed=11, n_questions=4, n_docs=300, coupling_factor=0)
    doc_id_set = set(case.doc_map.keys())
    for q in case.questions:
        for fact in q.fact_chain:
            assert fact.doc_id in doc_id_set, (
                f"fact {fact.canonical} claims doc {fact.doc_id!r} not in corpus"
            )
            doc_text = case.doc_map[fact.doc_id].lower()
            for entity in fact.canonical:
                assert entity.lower() in doc_text, (
                    f"entity {entity!r} not found in doc {fact.doc_id!r}: {doc_text!r}"
                )
