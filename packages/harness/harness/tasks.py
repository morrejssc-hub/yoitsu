"""Deterministic task generator for the M4 spawn-DAG experiment.

The task family is an *embarrassingly-parallel computation set*: N independent
sub-problems, each with a closed-form integer answer. Concretely each sub-problem
asks for the number of primes in an interval ``[lo, hi]``. This shape was chosen
because it satisfies every M4 constraint at once:

  * **Deterministically scoreable** -- the ground truth is a few lines of pure
    Python; the scorer is exact-match, no LLM judgement (see :mod:`harness.scorer`).
  * **Decomposes into independent sub-goals** -- the planner's obvious strategy is
    to spawn one actor per sub-problem, so the spawn-DAG has real edges to read.
  * **Light path** -- the only deliverable is a small JSON file in the run's
    scratch dir; no repo, no mount, no network.
  * **Repeatable** -- a single ``seed`` reproduces an instance, and varying the
    seed yields fresh instances for the M5 consensus-DAG runs.

Everything is derived from ``seed`` via ``random.Random(seed)`` so generation is
fully reproducible (no global RNG, no wall clock).
"""

from __future__ import annotations

from dataclasses import dataclass
from random import Random

# Interval generation bounds. Kept small enough that a real LLM can plausibly
# attempt the count in the later phase, while still being non-trivial. The mock
# phase ignores magnitudes entirely.
_MIN_VALUE = 2
_MAX_VALUE = 2000
_MIN_WIDTH = 80
_MAX_WIDTH = 300

DEFAULT_N = 3


def _primes_upto(n: int) -> list[bool]:
    """Sieve of Eratosthenes -> boolean is-prime table for 0..n inclusive."""
    if n < 2:
        return [False] * (n + 1)
    sieve = [True] * (n + 1)
    sieve[0] = sieve[1] = False
    for i in range(2, int(n**0.5) + 1):
        if sieve[i]:
            for multiple in range(i * i, n + 1, i):
                sieve[multiple] = False
    return sieve


def _count_primes(lo: int, hi: int, sieve: list[bool]) -> int:
    return sum(1 for x in range(lo, hi + 1) if sieve[x])


@dataclass(frozen=True)
class SubProblem:
    """One independent unit of work: count primes in ``[lo, hi]``."""

    key: str          # stable answer key, e.g. "q1"
    lo: int
    hi: int
    answer: int       # ground-truth count of primes in [lo, hi]

    def actor_goal(self) -> str:
        """The sub-goal text handed to the actor that solves this sub-problem."""
        return (
            f"Count how many prime numbers lie in the inclusive interval "
            f"[{self.lo}, {self.hi}]. Write only the integer result for key "
            f"'{self.key}'."
        )


@dataclass(frozen=True)
class TaskInstance:
    """A fully-specified, reproducible task instance for one experiment run."""

    seed: int
    subproblems: tuple[SubProblem, ...]

    @property
    def answer_keys(self) -> tuple[str, ...]:
        return tuple(sp.key for sp in self.subproblems)

    @property
    def ground_truth(self) -> dict[str, int]:
        """The correct ``{key: count}`` map the scorer checks against."""
        return {sp.key: sp.answer for sp in self.subproblems}

    @property
    def task_id(self) -> str:
        return f"primecount-seed{self.seed}"

    def planner_goal(self) -> str:
        """The root (planner) goal: the whole task, stated so that decomposing by
        spawning one actor per sub-problem is the obvious strategy."""
        lines = [
            "You are given a set of independent sub-problems. For each one, count "
            "the number of prime numbers in the given inclusive interval.",
            "",
            "Decompose the work by spawning one actor per sub-problem, then have "
            "the join aggregate the actors' results into a single JSON object and "
            "write it to 'answers.json' in the workspace. The JSON must map each "
            "sub-problem key to its integer prime count.",
            "",
            "Sub-problems:",
        ]
        for sp in self.subproblems:
            lines.append(f"- {sp.key}: primes in [{sp.lo}, {sp.hi}]")
        schema = ", ".join(f'"{k}": <int>' for k in self.answer_keys)
        lines += ["", f"Expected output: answers.json = {{{schema}}}"]
        return "\n".join(lines)


def gen_task(seed: int, n: int = DEFAULT_N) -> TaskInstance:
    """Generate a reproducible :class:`TaskInstance` with ``n`` sub-problems.

    Deterministic in ``seed``: same seed -> identical intervals and answers.
    """
    if n < 1:
        raise ValueError(f"n must be >= 1, got {n}")
    rng = Random(seed)

    intervals: list[tuple[int, int]] = []
    for _ in range(n):
        width = rng.randint(_MIN_WIDTH, _MAX_WIDTH)
        lo = rng.randint(_MIN_VALUE, _MAX_VALUE - width)
        intervals.append((lo, lo + width))

    sieve = _primes_upto(max(hi for _lo, hi in intervals))
    subs = tuple(
        SubProblem(key=f"q{i + 1}", lo=lo, hi=hi, answer=_count_primes(lo, hi, sieve))
        for i, (lo, hi) in enumerate(intervals)
    )
    return TaskInstance(seed=seed, subproblems=subs)
