"""Tests for the §4.4 forensic scorer (harness.forensic_scorer).

Covers all four sub-metrics:
  1. chain_recall: hit planted links / chain length, avg over K
  2. citation_validity: claimed fact must cite the doc that actually plants it
  3. precision: non-fabricated nodes / submitted nodes (validity gate)
  4. solved: answer correct AND chain_recall >= threshold

Also tests edge cases: empty deliverable, empty chain, wrong answer only.
"""

from __future__ import annotations

import copy

from harness.forensic import gen_forensic_case, build_perfect_deliverable
from harness.forensic_scorer import score_forensic, DEFAULT_RECALL_THRESHOLD


# ---------------------------------------------------------------------------
# Shared fixture: a small deterministic case
# ---------------------------------------------------------------------------

def _make_case(seed: int = 7, n_questions: int = 4, coupling_factor: int = 2):
    return gen_forensic_case(
        seed=seed,
        n_questions=n_questions,
        n_docs=200,
        coupling_factor=coupling_factor,
    )


# ---------------------------------------------------------------------------
# Perfect deliverable
# ---------------------------------------------------------------------------

def test_perfect_deliverable_all_metrics_are_one():
    case = _make_case()
    deliverable = build_perfect_deliverable(case)
    result = score_forensic(deliverable, case)

    assert result.chain_recall == 1.0, f"chain_recall={result.chain_recall}"
    assert result.citation_validity == 1.0, f"citation_validity={result.citation_validity}"
    assert result.precision == 1.0, f"precision={result.precision}"
    assert result.solved is True, f"solved={result.solved}"


def test_perfect_deliverable_per_question_all_solved():
    case = _make_case()
    deliverable = build_perfect_deliverable(case)
    result = score_forensic(deliverable, case)

    for q in case.questions:
        qs = result.per_question[q.key]
        assert qs.chain_recall == 1.0
        assert qs.citation_validity == 1.0
        assert qs.precision == 1.0
        assert qs.solved is True


# ---------------------------------------------------------------------------
# Fabricated chain node -> precision < 1.0
# ---------------------------------------------------------------------------

def test_fabricated_chain_node_reduces_precision():
    """A deliverable with one fabricated chain node (wrong canonical tuple)
    must yield precision < 1.0."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    deliverable = build_perfect_deliverable(case)

    # Inject a fabricated node into q1's chain
    q1_entry = copy.deepcopy(deliverable["q1"])
    q1_entry["chain"].append({"fact": ["fabricated", "entity", "xyz"], "doc_id": "d001"})
    deliverable = dict(deliverable)
    deliverable["q1"] = q1_entry

    result = score_forensic(deliverable, case)
    qs1 = result.per_question["q1"]
    assert qs1.precision < 1.0, (
        f"Expected precision < 1.0 with fabricated node; got {qs1.precision}"
    )


def test_all_fabricated_chain_nodes_gives_zero_precision():
    """Deliverable with ONLY fabricated chain nodes -> precision == 0.0."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    deliverable = {
        q.key: {
            "answer": q.answer,
            "chain": [{"fact": ["fake", "node"], "doc_id": "d001"}],
        }
        for q in case.questions
    }
    result = score_forensic(deliverable, case)
    assert result.precision == 0.0


# ---------------------------------------------------------------------------
# Wrong doc_id -> citation_validity < 1.0
# ---------------------------------------------------------------------------

def test_wrong_doc_id_reduces_citation_validity():
    """Valid chain node but wrong doc_id -> citation_validity < 1.0."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    deliverable = build_perfect_deliverable(case)

    # Replace the first chain node's doc_id with a wrong one
    q1_entry = copy.deepcopy(deliverable["q1"])
    first_node = dict(q1_entry["chain"][0])
    first_node["doc_id"] = "d999"  # non-existent / wrong doc
    q1_entry["chain"][0] = first_node
    deliverable = dict(deliverable)
    deliverable["q1"] = q1_entry

    result = score_forensic(deliverable, case)
    qs1 = result.per_question["q1"]
    assert qs1.citation_validity < 1.0, (
        f"Expected citation_validity < 1.0 with wrong doc_id; got {qs1.citation_validity}"
    )


# ---------------------------------------------------------------------------
# Correct chain, wrong final answer -> solved==False
# ---------------------------------------------------------------------------

def test_correct_chain_wrong_answer_not_solved():
    """Deliverable with correct chain but wrong final answer -> solved==False."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    deliverable = build_perfect_deliverable(case)

    # Corrupt the answer for q1
    q1_entry = copy.deepcopy(deliverable["q1"])
    q1_entry["answer"] = "definitely_wrong_place"
    deliverable = dict(deliverable)
    deliverable["q1"] = q1_entry

    result = score_forensic(deliverable, case)
    qs1 = result.per_question["q1"]
    # Chain is still perfect
    assert qs1.chain_recall == 1.0
    # But answer is wrong -> not solved
    assert qs1.solved is False
    # Aggregate solved must also be False (since q1 is not solved)
    assert result.solved is False


# ---------------------------------------------------------------------------
# Empty deliverable -> zeros, no crash
# ---------------------------------------------------------------------------

def test_empty_deliverable_zero_recall_and_not_solved():
    """Empty deliverable -> chain_recall==0.0, solved==False (scorer never crashes)."""
    case = _make_case()
    result = score_forensic({}, case)

    assert result.chain_recall == 0.0
    assert result.solved is False
    # Per-question entries should still be present (one per GT question)
    assert set(result.per_question.keys()) == set(case.answer_keys)
    for qs in result.per_question.values():
        assert qs.chain_recall == 0.0
        assert qs.solved is False


def test_none_deliverable_handled_gracefully():
    """None deliverable should not crash (treated as empty)."""
    case = _make_case(seed=1, n_questions=2, coupling_factor=0)
    # Pass None disguised as a non-dict; scorer must not raise
    result = score_forensic(None, case)  # type: ignore[arg-type]
    assert result.chain_recall == 0.0
    assert result.solved is False


def test_missing_question_in_deliverable():
    """Deliverable missing one question key -> that question scores zero."""
    case = _make_case(seed=7, n_questions=4, coupling_factor=2)
    deliverable = build_perfect_deliverable(case)
    # Remove q1 from deliverable
    deliverable_partial = {k: v for k, v in deliverable.items() if k != "q1"}

    result = score_forensic(deliverable_partial, case)
    qs1 = result.per_question["q1"]
    assert qs1.chain_recall == 0.0
    assert qs1.solved is False
    # Other questions should still score perfectly
    for key in ("q2", "q3", "q4"):
        assert result.per_question[key].chain_recall == 1.0


# ---------------------------------------------------------------------------
# chain_recall below threshold -> not solved even with correct answer
# ---------------------------------------------------------------------------

def test_low_chain_recall_not_solved_even_with_correct_answer():
    """Deliverable with correct final answer but zero chain recall -> solved==False."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    # Provide correct answers but EMPTY chains
    deliverable = {
        q.key: {"answer": q.answer, "chain": []}
        for q in case.questions
    }
    result = score_forensic(deliverable, case)
    for qs in result.per_question.values():
        assert qs.chain_recall == 0.0
        assert qs.solved is False  # threshold is 0.5, recall is 0.0


# ---------------------------------------------------------------------------
# Precision: partial fabrication
# ---------------------------------------------------------------------------

def test_partial_fabrication_partial_precision():
    """Half fabricated, half planted -> precision == 0.5 for that question."""
    case = _make_case(seed=7, n_questions=2, coupling_factor=2)
    q = case.questions[0]

    # One real chain node + one fabricated
    real_node = {"fact": list(q.fact_chain[0].canonical), "doc_id": q.fact_chain[0].doc_id}
    fake_node = {"fact": ["completely", "fake"], "doc_id": "d001"}

    deliverable = {
        q.key: {
            "answer": q.answer,
            "chain": [real_node, fake_node],
        }
    }
    # Fill other questions with perfect answers
    for other_q in case.questions[1:]:
        deliverable[other_q.key] = build_perfect_deliverable(case)[other_q.key]

    result = score_forensic(deliverable, case)
    qs = result.per_question[q.key]
    assert qs.precision == 0.5, f"Expected 0.5, got {qs.precision}"


# ---------------------------------------------------------------------------
# Event data serialisation
# ---------------------------------------------------------------------------

def test_as_event_data_serialisable():
    """ForensicScoreResult.as_event_data must produce a plain-dict structure."""
    case = _make_case()
    result = score_forensic(build_perfect_deliverable(case), case)
    data = result.as_event_data(task_id="forensic-seed7", seed=7)

    assert data["task_id"] == "forensic-seed7"
    assert data["chain_recall"] == 1.0
    assert data["citation_validity"] == 1.0
    assert data["precision"] == 1.0
    assert data["solved"] is True
    assert data["seed"] == 7
    assert isinstance(data["per_question"], dict)
    for key, val in data["per_question"].items():
        assert "chain_recall" in val
        assert "solved" in val


# ---------------------------------------------------------------------------
# Forensic mock round (run_round integration)
# ---------------------------------------------------------------------------

def test_forensic_mock_round_scores_perfect():
    """run_forensic_round (mock path) must score chain_recall=1.0, solved=True."""
    from harness.run_round import run_forensic_round

    res = run_forensic_round(seed=7, n_questions=4, coupling_factor=2)
    sr = res.score_result

    assert sr.chain_recall == 1.0
    assert sr.citation_validity == 1.0
    assert sr.precision == 1.0
    assert sr.solved is True


# ---------------------------------------------------------------------------
# Lenient token-subset matching: agent cites the full sentence, not the tuple
# ---------------------------------------------------------------------------

def test_sentence_style_facts_score_like_canonical():
    """A real agent cites evidence as a full sentence containing the canonical
    tokens (e.g. 'oscar was at groningen at t06.') rather than the bare tuple
    (['oscar','groningen','t06']). Token-subset matching must credit it the same."""
    case = _make_case(seed=11, n_questions=3, coupling_factor=1)
    perfect = build_perfect_deliverable(case)

    # Rewrite every fact as a single sentence string that contains all canonical
    # tokens (plus filler words), mirroring what a model naturally emits.
    sentence_deliverable = {}
    for qkey, entry in perfect.items():
        chain = []
        for node in entry["chain"]:
            sentence = "the record notes " + " and ".join(node["fact"]) + " indeed"
            chain.append({"fact": [sentence], "doc_id": node["doc_id"]})
        sentence_deliverable[qkey] = {"answer": entry["answer"], "chain": chain}

    result = score_forensic(sentence_deliverable, case)
    assert result.chain_recall == 1.0, result.chain_recall
    assert result.citation_validity == 1.0, result.citation_validity
    assert result.precision == 1.0, result.precision
    assert result.solved is True


def test_sentence_missing_a_canonical_token_misses_that_node():
    """Leniency is token-subset, not token-overlap: dropping a canonical token
    from the sentence must drop that chain node (no false credit)."""
    case = _make_case(seed=11, n_questions=1, coupling_factor=0)
    q = case.questions[0]
    fact = q.fact_chain[-1]  # a multi-token canonical, e.g. (entity, place, time)
    assert len(fact.canonical) >= 2
    # Sentence that omits the FIRST canonical token entirely.
    partial = " ".join(fact.canonical[1:])
    deliverable = {
        q.key: {"answer": q.answer, "chain": [{"fact": [partial], "doc_id": fact.doc_id}]}
    }
    result = score_forensic(deliverable, case)
    # That node cannot match its canonical -> recall < 1.
    assert result.per_question[q.key].chain_recall < 1.0
