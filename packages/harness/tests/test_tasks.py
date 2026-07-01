"""Tests for the deterministic task generator."""

from __future__ import annotations

from harness.tasks import DEFAULT_N, SubProblem, gen_task


def _brute_count(lo: int, hi: int) -> int:
    def is_prime(x: int) -> bool:
        if x < 2:
            return False
        d = 2
        while d * d <= x:
            if x % d == 0:
                return False
            d += 1
        return True

    return sum(1 for x in range(lo, hi + 1) if is_prime(x))


def test_default_n_is_three():
    task = gen_task(seed=1)
    assert len(task.subproblems) == DEFAULT_N == 3
    assert task.answer_keys == ("q1", "q2", "q3")


def test_reproducible_from_seed():
    a = gen_task(seed=42)
    b = gen_task(seed=42)
    assert a == b
    assert a.ground_truth == b.ground_truth


def test_different_seeds_differ():
    # Not a hard guarantee, but these two seeds must produce distinct instances.
    assert gen_task(seed=1) != gen_task(seed=2)


def test_ground_truth_matches_brute_force():
    task = gen_task(seed=7)
    for sp in task.subproblems:
        assert isinstance(sp, SubProblem)
        assert sp.answer == _brute_count(sp.lo, sp.hi), sp


def test_intervals_within_bounds_and_ordered():
    task = gen_task(seed=123)
    for sp in task.subproblems:
        assert 2 <= sp.lo <= sp.hi <= 2000


def test_custom_n():
    task = gen_task(seed=5, n=4)
    assert task.answer_keys == ("q1", "q2", "q3", "q4")
    assert set(task.ground_truth) == set(task.answer_keys)


def test_task_id_encodes_seed():
    assert gen_task(seed=99).task_id == "primecount-seed99"


def test_planner_goal_mentions_every_subproblem():
    task = gen_task(seed=3)
    goal = task.planner_goal()
    for sp in task.subproblems:
        assert sp.key in goal
        assert str(sp.lo) in goal and str(sp.hi) in goal
    assert "answers.json" in goal


def test_actor_goal_is_scoped_to_one_subproblem():
    sp = gen_task(seed=3).subproblems[0]
    goal = sp.actor_goal()
    assert sp.key in goal
    assert str(sp.lo) in goal and str(sp.hi) in goal
