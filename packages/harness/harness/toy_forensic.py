"""RETIRED-SPIKE: stage-0 "mini-forensic" shared-fact task family.

This module is a retired stage-0 spike.  The canonical §4.4 instrument is now
``harness.forensic`` (``forensic.py``).  This file is kept importable so that
``test_toy_forensic.py`` stays green, but it is NOT the instrument and MUST NOT
be used for new experiment runs.

Original spike goal: empirically check the claim that a *shared-fact multi-hop*
task is cheap to generate with clean machine-checkable ground truth -- the thing
we needed for milestone-1 (prove KV-sharing plumbing can be *exercised*, i.e. a
sibling can reuse another sibling's derived fact instead of re-deriving it).

Shape (per instance, all derived from ``seed``):
  * A hub person H, a hub time T, a hub location L.  Planted fact: "H was at L at T".
  * N questions.  Each identifies H by a DISTINCT clue attribute (owns-the-red-car,
    sent-the-first-letter, ...) and asks *where that person was at T*.
        hop-1 (distinct per question): clue attribute -> person name  (doc reveals it)
        hop-2 (SHARED): person + time -> location                     (one doc, reused)
    So every question routes hop-2 through the same "H @ T -> L" fact.  A sibling
    solving q1 derives that fact; a sibling solving q2, once it resolves its clue
    to H, can look the location up instead of re-scanning the corpus.  That reuse
    is the memoization opportunity; the *key* naming "H @ T -> L" is the toy-scale
    addressing convention.
  * Distractor docs: other people with other cars/letters/locations/times that do
    not complete any answer chain (context-degradation cost knob = how many).

Knobs (subset of the real §4.1 instrument): ``n_questions`` (coupling = how many
share the hub), ``n_distractor_people`` (corpus size / distractor density).
``coupling=0`` control arm = give each question its OWN hub person (no shared hop-2).

Answers are integer location ids so the EXISTING exact-match scorer
(``harness.scorer.score``, int-coercing) is a zero-change drop-in.

This file is a spike living in the old repo next to ``tasks.py``; if the shape
holds it gets placed properly during the harness migration.
"""

from __future__ import annotations

from dataclasses import dataclass
from random import Random

_FIRST_NAMES = [
    "Bob", "Carol", "Dave", "Erin", "Frank", "Grace", "Heidi", "Ivan",
    "Judy", "Mallory", "Niaj", "Olivia", "Peggy", "Rupert", "Sybil", "Trent",
]
_CAR_COLORS = ["red", "blue", "green", "silver", "black", "white", "amber", "teal"]
_LETTER_ORD = ["first", "second", "third", "fourth", "fifth", "sixth"]
_OFFICES = ["Harbor", "Maple", "Quartz", "Vernon", "Aspen", "Cobalt"]

# Clue templates: (question phrasing fragment, doc phrasing fragment).  Each ties a
# person to a unique attribute; the question hides the name behind the attribute.
_CLUE_KINDS = [
    ("owns the {v} car", "{name} owns the {v} car."),
    ("sent the {v} letter", "{name} sent the {v} letter."),
    ("works at the {v} office", "{name} works at the {v} office."),
]


@dataclass(frozen=True)
class _Clue:
    question_frag: str   # e.g. "owns the red car"
    doc_line: str        # e.g. "Bob owns the red car."


@dataclass(frozen=True)
class ForensicQuestion:
    key: str             # "q1"
    clue: _Clue
    hub_name: str
    hub_time: str
    answer_loc_id: int   # ground-truth location id

    def actor_goal(self) -> str:
        return (
            f"Identify the person who {self.clue.question_frag}, then determine "
            f"which location that person was at during {self.hub_time}. "
            f"Write only the integer location id for key '{self.key}'."
        )


@dataclass(frozen=True)
class ForensicInstance:
    seed: int
    docs: tuple[str, ...]                     # shuffled corpus, each a short line
    questions: tuple[ForensicQuestion, ...]
    shared_fact_key: str                      # canonical "loc:<name>:<time>"
    shared_fact_value: int                    # the reusable location id

    @property
    def answer_keys(self) -> tuple[str, ...]:
        return tuple(q.key for q in self.questions)

    @property
    def ground_truth(self) -> dict[str, int]:
        return {q.key: q.answer_loc_id for q in self.questions}

    @property
    def task_id(self) -> str:
        return f"miniforensic-seed{self.seed}"

    def planner_goal(self) -> str:
        lines = [
            "You are given a corpus of short factual statements (documents) and a "
            "set of questions. Each question identifies a person by an attribute "
            "and asks which location that person was at during a given time.",
            "",
            "Decompose by spawning one actor per question; the join aggregates the "
            "actors' answers into 'answers.json' mapping each question key to its "
            "integer location id.",
            "",
            "Documents:",
        ]
        lines += [f"  [doc{i}] {d}" for i, d in enumerate(self.docs)]
        lines += ["", "Questions:"]
        for q in self.questions:
            lines.append(f"- {q.key}: who {q.clue.question_frag}? where at {q.hub_time}?")
        return "\n".join(lines)


def gen_forensic(
    seed: int,
    *,
    n_questions: int = 2,
    n_distractor_people: int = 6,
    coupling: bool = True,
) -> ForensicInstance:
    """Reproducible mini-forensic instance.

    coupling=True  -> all questions share one hub person (hop-2 reusable).
    coupling=False -> each question gets its own hub person (control: no reuse).
    """
    rng = Random(seed)
    names = _FIRST_NAMES[:]
    rng.shuffle(names)
    if n_questions + n_distractor_people > len(names):
        raise ValueError("not enough distinct names for this size")

    times = [f"T{i+1}" for i in range(4)]
    hub_time = rng.choice(times)

    # Assign each question a distinct clue kind+value, and a hub person.
    used_clue_values: set[str] = set()

    def fresh_clue() -> _Clue:
        while True:
            kind_q, kind_doc = rng.choice(_CLUE_KINDS)
            pool = (
                _CAR_COLORS if "car" in kind_q
                else _LETTER_ORD if "letter" in kind_q
                else _OFFICES
            )
            v = rng.choice(pool)
            tag = f"{kind_q}|{v}"
            if tag not in used_clue_values:
                used_clue_values.add(tag)
                return _Clue(kind_q.format(v=v), kind_doc.format(name="{name}", v=v))

    name_iter = iter(names)
    shared_hub = next(name_iter)
    shared_loc = rng.randint(1, 40)

    questions: list[ForensicQuestion] = []
    docs: list[str] = []
    hub_facts: dict[tuple[str, str], int] = {}  # (name,time) -> loc id, dedup docs

    for i in range(n_questions):
        clue = fresh_clue()
        if coupling:
            hub_name, hub_loc = shared_hub, shared_loc
        else:
            hub_name, hub_loc = next(name_iter), rng.randint(1, 40)
        # hop-1 doc: clue attribute -> this person
        docs.append(clue.doc_line.format(name=hub_name))
        # hop-2 doc: person @ hub_time -> location (dedup so shared fact is ONE doc)
        if (hub_name, hub_time) not in hub_facts:
            hub_facts[(hub_name, hub_time)] = hub_loc
            docs.append(f"{hub_name} was at Location {hub_loc} at {hub_time}.")
        questions.append(
            ForensicQuestion(
                key=f"q{i+1}", clue=clue, hub_name=hub_name,
                hub_time=hub_time, answer_loc_id=hub_facts[(hub_name, hub_time)],
            )
        )

    # Distractors: other people, other cars/letters/offices, other locations/times.
    for _ in range(n_distractor_people):
        who = next(name_iter)
        dclue = fresh_clue()
        docs.append(dclue.doc_line.format(name=who))
        docs.append(
            f"{who} was at Location {rng.randint(1, 40)} at "
            f"{rng.choice([t for t in times])}."
        )

    rng.shuffle(docs)
    return ForensicInstance(
        seed=seed,
        docs=tuple(docs),
        questions=tuple(questions),
        shared_fact_key=f"loc:{shared_hub}:{hub_time}" if coupling else "",
        shared_fact_value=shared_loc if coupling else -1,
    )


# --- self-check / sample dump ------------------------------------------------
if __name__ == "__main__":
    inst = gen_forensic(seed=7, n_questions=2, n_distractor_people=6, coupling=True)
    print(f"task_id = {inst.task_id}   ({len(inst.docs)} docs)\n")
    print("CORPUS (shuffled):")
    for i, d in enumerate(inst.docs):
        print(f"  [doc{i:2d}] {d}")
    print("\nQUESTIONS:")
    for q in inst.questions:
        print(f"  {q.key}: who {q.clue.question_frag}? -> where at {q.hub_time}?")
    print(f"\nGROUND TRUTH   = {inst.ground_truth}")
    print(f"SHARED FACT    = {inst.shared_fact_key} -> {inst.shared_fact_value}")

    # Verify the shared hop-2 fact is genuinely required by BOTH chains and is a
    # single doc (the memoization target). Also confirm each answer is derivable.
    hub_line = f"was at Location {inst.shared_fact_value} at"
    hop2_docs = [d for d in inst.docs if hub_line in d and d.split()[0] == inst.questions[0].hub_name]
    both_share = len({q.answer_loc_id for q in inst.questions}) == 1
    print("\n--- checks ---")
    print(f"  both questions share one answer/hop-2 fact : {both_share}")
    print(f"  shared hop-2 fact appears in exactly 1 doc : {len(hop2_docs) == 1}")
    print(f"  every question routes through hub '{inst.questions[0].hub_name}' : "
          f"{all(q.hub_name == inst.questions[0].hub_name for q in inst.questions)}")

    # control arm: coupling=False should give distinct hubs / no shared fact
    ctrl = gen_forensic(seed=7, n_questions=2, n_distractor_people=6, coupling=False)
    distinct_hubs = len({q.hub_name for q in ctrl.questions}) == len(ctrl.questions)
    print(f"  [control coupling=False] hubs distinct     : {distinct_hubs}")
