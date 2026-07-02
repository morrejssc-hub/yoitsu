"""§4.4 Forensic scorer: chain-node recall + citation validity + precision + solved.

This is a PURELY ADDITIVE module; it does not touch ``harness.scorer`` (the
existing exact-match scalar scorer for the primecount task).  The forensic
scorer is a separate, structurally matched scorer that works on the richer
chain deliverable format produced by the §4.4 forensic task.

Scorer contract (§4.4, no LLM judge — measurement chain must carry no
capability noise):

    chain_recall:     hit planted links / chain length, averaged over K questions.
    citation_validity: fraction of submitted chain nodes whose claimed doc_id
                       actually plants the claimed canonical tuple (per GT).
    precision:        fraction of submitted chain nodes that match ANY planted
                       fact (1 - fabricated rate); reported as a validity gate.
    solved:           final answer correct AND chain_recall >= threshold (binary).

Deliverable schema (the dict fed to score_forensic):
    {
        "<question_key>": {
            "answer": str,
            "chain": [
                {"fact": [str, ...], "doc_id": str},
                ...
            ]
        },
        ...
    }
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from harness.forensic import ForensicCase

# Minimum chain recall for 'solved' to be True.
DEFAULT_RECALL_THRESHOLD = 0.5


@dataclass(frozen=True)
class QuestionScore:
    """Per-question scoring breakdown."""
    key: str
    chain_recall: float       # hit_nodes / chain_length (0.0 if chain empty)
    citation_validity: float  # correctly cited nodes / submitted nodes
    precision: float          # non-fabricated nodes / submitted nodes
    solved: bool              # answer correct AND recall >= threshold


@dataclass
class ForensicScoreResult:
    """Aggregate scoring result across K questions for one forensic deliverable."""

    chain_recall: float            # avg chain_recall over K questions
    citation_validity: float       # avg citation_validity over K questions
    precision: float               # avg precision over K questions
    solved: bool                   # True iff ALL questions are individually solved
    per_question: dict[str, QuestionScore] = field(default_factory=dict)

    def as_event_data(self, *, task_id: str, seed: int | None = None) -> dict[str, Any]:
        data: dict[str, Any] = {
            "task_id": task_id,
            "chain_recall": self.chain_recall,
            "citation_validity": self.citation_validity,
            "precision": self.precision,
            "solved": self.solved,
            "per_question": {
                k: {
                    "chain_recall": v.chain_recall,
                    "citation_validity": v.citation_validity,
                    "precision": v.precision,
                    "solved": v.solved,
                }
                for k, v in self.per_question.items()
            },
        }
        if seed is not None:
            data["seed"] = seed
        return data


def score_forensic(
    deliverable: dict[str, Any],
    case: ForensicCase,
    *,
    recall_threshold: float = DEFAULT_RECALL_THRESHOLD,
) -> ForensicScoreResult:
    """Score a forensic deliverable against a ForensicCase ground truth.

    The scorer is fully deterministic (string/structural match, no LLM).
    A degenerate or missing deliverable always returns a valid (zero) score —
    the scorer must never raise.

    Args:
        deliverable: dict mapping question_key -> {"answer": str, "chain": [...]}
        case:        the ForensicCase that generated the task
        recall_threshold: minimum chain_recall for a question to count as solved

    Returns:
        ForensicScoreResult with aggregate and per-question breakdowns.
    """
    # Build GT indexes for fast lookup
    # planted_facts: set of all canonical tuples in the case
    planted_facts: set[tuple[str, ...]] = set()
    for q in case.questions:
        for fact in q.fact_chain:
            planted_facts.add(fact.canonical)

    # doc_to_facts: doc_id -> set of canonical tuples it plants
    doc_to_facts = case.doc_to_facts

    per_question: dict[str, QuestionScore] = {}

    if not case.questions:
        return ForensicScoreResult(
            chain_recall=0.0,
            citation_validity=0.0,
            precision=0.0,
            solved=False,
            per_question={},
        )

    for q in case.questions:
        q_entry = deliverable.get(q.key) if isinstance(deliverable, dict) else None

        if not q_entry or not isinstance(q_entry, dict):
            # Missing or malformed entry: all zeros
            per_question[q.key] = QuestionScore(
                key=q.key,
                chain_recall=0.0,
                citation_validity=0.0,
                precision=0.0,
                solved=False,
            )
            continue

        submitted_answer: str = str(q_entry.get("answer") or "")
        submitted_chain: list[Any] = q_entry.get("chain") or []
        if not isinstance(submitted_chain, list):
            submitted_chain = []

        gt_chain = q.fact_chain
        gt_canonicals = [fact.canonical for fact in gt_chain]
        gt_canonicals_set = set(gt_canonicals)

        # --- chain_recall --------------------------------------------------
        # For each GT chain node, check if it appears anywhere in the submitted chain.
        # Submitted chain nodes are normalized to tuple[str, ...] for matching.
        submitted_canonicals: list[tuple[str, ...]] = []
        submitted_doc_ids: list[str] = []
        for node in submitted_chain:
            if not isinstance(node, dict):
                submitted_canonicals.append(())
                submitted_doc_ids.append("")
                continue
            fact_raw = node.get("fact") or []
            if isinstance(fact_raw, (list, tuple)):
                submitted_canonicals.append(tuple(str(x) for x in fact_raw))
            else:
                submitted_canonicals.append(())
            submitted_doc_ids.append(str(node.get("doc_id") or ""))

        chain_len = len(gt_chain)
        if chain_len == 0:
            recall = 1.0  # vacuously correct (degenerate case)
        else:
            # Count how many GT chain nodes are hit by the submission
            # (match = canonical appears anywhere in submitted chain)
            submitted_canon_set = set(submitted_canonicals)
            hits = sum(1 for c in gt_canonicals_set if c in submitted_canon_set)
            recall = hits / chain_len

        # --- citation_validity ---------------------------------------------
        # For each submitted chain node, the claimed doc_id must actually plant
        # the claimed canonical tuple (per GT doc_to_facts index).
        # Validity = fraction of submitted nodes that pass this check.
        n_submitted = len(submitted_canonicals)
        if n_submitted == 0:
            citation_val = 1.0  # vacuously valid (no claims = no false claims)
        else:
            valid_citations = 0
            for canon, doc_id in zip(submitted_canonicals, submitted_doc_ids):
                if not canon or not doc_id:
                    continue
                facts_in_doc = doc_to_facts.get(doc_id, set())
                if canon in facts_in_doc:
                    valid_citations += 1
            citation_val = valid_citations / n_submitted

        # --- precision -----------------------------------------------------
        # Fraction of submitted chain nodes that match ANY planted fact in the case.
        # 1 - fabricated_rate; reported as validity gate.
        if n_submitted == 0:
            precision = 1.0  # vacuously precise (nothing fabricated)
        else:
            non_fabricated = sum(
                1 for c in submitted_canonicals if c in planted_facts
            )
            precision = non_fabricated / n_submitted

        # --- solved --------------------------------------------------------
        answer_correct = (
            submitted_answer.strip().lower() == q.answer.strip().lower()
        )
        solved = answer_correct and recall >= recall_threshold

        per_question[q.key] = QuestionScore(
            key=q.key,
            chain_recall=recall,
            citation_validity=citation_val,
            precision=precision,
            solved=solved,
        )

    # Aggregate over questions
    n_q = len(case.questions)
    avg_recall = sum(qs.chain_recall for qs in per_question.values()) / n_q
    avg_citation = sum(qs.citation_validity for qs in per_question.values()) / n_q
    avg_precision = sum(qs.precision for qs in per_question.values()) / n_q
    all_solved = all(qs.solved for qs in per_question.values())

    return ForensicScoreResult(
        chain_recall=avg_recall,
        citation_validity=avg_citation,
        precision=avg_precision,
        solved=all_solved,
        per_question=per_question,
    )
