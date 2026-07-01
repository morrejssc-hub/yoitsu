"""Tests for the stage-0 mini-forensic shared-fact task generator.

Locks the two properties that make it a usable KV-sharing instrument:
  * with coupling, every question routes through one hub and shares a single
    hop-2 fact (the memoization opportunity), and ground truth is exact;
  * without coupling (control arm), questions get distinct hubs -> no shared fact.
"""

from __future__ import annotations

from harness.toy_forensic import gen_forensic


def test_coupled_instance_shares_one_hub_fact():
    inst = gen_forensic(seed=7, n_questions=2, n_distractor_people=6, coupling=True)

    # Reproducible + well-formed.
    assert inst.task_id == "miniforensic-seed7"
    assert len(inst.questions) == 2
    assert set(inst.ground_truth) == set(inst.answer_keys)

    # All questions route through one hub person and share one answer (hop-2 fact).
    hubs = {q.hub_name for q in inst.questions}
    assert len(hubs) == 1
    assert len({q.answer_loc_id for q in inst.questions}) == 1
    assert inst.shared_fact_value == next(iter(inst.questions)).answer_loc_id

    # The shared hop-2 fact ("<hub> was at Location <id> at <time>") is exactly one
    # doc -- the single memoization target a sibling can reuse.
    hub = next(iter(hubs))
    hop2 = [d for d in inst.docs if d.startswith(f"{hub} was at Location {inst.shared_fact_value} at")]
    assert len(hop2) == 1


def test_reproducible_by_seed():
    a = gen_forensic(seed=3, n_questions=2)
    b = gen_forensic(seed=3, n_questions=2)
    assert a.docs == b.docs
    assert a.ground_truth == b.ground_truth


def test_control_arm_has_distinct_hubs_and_no_shared_fact():
    ctrl = gen_forensic(seed=7, n_questions=2, n_distractor_people=6, coupling=False)
    hubs = [q.hub_name for q in ctrl.questions]
    assert len(set(hubs)) == len(hubs)  # distinct hubs => no cross-question reuse
    assert ctrl.shared_fact_key == ""
