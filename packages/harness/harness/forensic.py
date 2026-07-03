"""§4.4 Forensic instrument: planted-fact chain generator.

This is the canonical M2 implementation of the §4.4 'investigation / forensic'
task family described in experiment-v1-emergent-memoization.md.  It supersedes
``toy_forensic.py`` (now retired to SPIKE status).

Design contract (§4.4 binding):
- GT shape: one case + K questions; each answer = a FACT CHAIN (ordered atomic
  facts), each atomic fact planted in a specific doc, emitted WITH a
  machine-matchable canonical form (normalized entity tuple, e.g.
  ``('alice', 'cafe', 't14')``) and an ENTITY TABLE.
- ~200 docs including distractors (context-degradation superlinearity, §3).
- coupling_factor knob = how many questions' chains reuse a hub fact (the
  DAG-overlap control variable).
- Generator emits as first-class outputs (not post-hoc):
    1. canonical SUBPROBLEM LIST (all distinct atomic facts enumerated by GT)
    2. OPTIMAL MEMOIZATION DAG (adjacency: subproblem_id -> set of question keys
       that need it; shared = recurs across siblings) — §8's overlap baseline.
- Deterministic from seed; fresh instance per seed (§8: instances must be newly
  generated per round to avoid evo answer-key leakage).
- Entity naming is discriminating (no 'the man' style generics); entity table
  feeds §8 cross-round slot-replace induction.

Each ``AtomicFact`` carries:
  - ``canonical: tuple[str, ...]`` — normalized entity tuple for machine matching
  - ``doc_id: str`` — the doc that plants this fact (for citation checking)
  - ``text: str`` — human-readable sentence (what appears in the corpus)

Corpus structure per case:
  - One 'location' doc per question: "NAME was at PLACE at TIME." → plants
    (name, place, time) — the multi-hop answer leaf.
  - One 'identity' doc per question: plants the bridging hop e.g. "ATTR is
    NAME." that ties the question clue to the person.
  - With coupling_factor > 0: hub questions share their location fact (same
    canonical tuple planted in one doc), so K questions all need the same
    subproblem — the memoization opportunity.
  - Distractor docs: fabricated statements that plant NO fact matching any chain
    node; they inflate context to force superlinearity (§3).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from pathlib import Path
from random import Random
from typing import FrozenSet


# ---------------------------------------------------------------------------
# Entity pools — discriminating names, places, attributes, times (§4.1)
# ---------------------------------------------------------------------------

_NAMES = [
    "alice", "bernard", "cecile", "dimitri", "elena", "farouk", "greta",
    "hiroshi", "ingrid", "javier", "katya", "leopold", "mireille", "niamh",
    "oscar", "petra", "quentin", "rashida", "sven", "tilda", "ugo", "vera",
    "wren", "xenia", "yusuf", "zelda",
]

_PLACES = [
    "anchorage", "brest", "chisinau", "dakar", "edinburgh", "funchal",
    "groningen", "hanoi", "iquique", "jeddah", "kaunas", "luanda", "manaus",
    "nicosia", "oslo", "palermo", "quelimane", "reykjavik", "salerno",
    "tallinn", "ulaanbaatar", "valdivia", "windhoek", "xiamen", "yaounde",
    "zaragoza",
]

_TIMES = [
    "t01", "t02", "t03", "t04", "t05", "t06", "t07", "t08",
    "t09", "t10", "t11", "t12", "t13", "t14", "t15", "t16",
]

# Clue attributes for hop-1 (identity bridging): ties a question token to a name.
_ROLES = [
    "analyst", "archivist", "auditor", "cartographer", "chemist",
    "consultant", "curator", "dispatcher", "engineer", "examiner",
    "inspector", "investigator", "liaison", "mediator", "navigator",
    "operator", "planner", "researcher", "scheduler", "surveyor",
    "technician", "translator", "underwriter", "validator", "warden",
    "xenologist",
]

# Distractor entity pools (never overlap with case entities by construction)
_DISTRACTOR_NAMES = [
    "argus", "bram", "cordelia", "desmond", "evander", "flavia", "gavril",
    "hadassah", "imelda", "jarvis", "kenji", "lorena", "malakai", "nadia",
    "orson", "phaedra", "quincey", "rosalind", "stefan", "thea",
]

_DISTRACTOR_PLACES = [
    "aachen", "bergamo", "cortina", "dusseldorf", "essen", "freiburg",
    "giessen", "hannover", "ingolstadt", "jena", "karlsruhe", "lubeck",
    "mannheim", "nuremberg", "offenbach", "pforzheim", "quedlinburg",
    "rostock", "stralsund", "trier",
]

_DISTRACTOR_TIMES = ["tx1", "tx2", "tx3", "tx4", "tx5", "tx6", "tx7", "tx8"]

_DISTRACTOR_VERBS = [
    "attended", "departed", "entered", "filed", "greeted", "handled",
    "inspected", "joined", "kept", "logged", "managed", "noted",
    "opened", "processed", "queued", "reviewed", "signed", "tagged",
    "updated", "verified",
]

# Sentence templates for distractor docs (v2 pool expansion).
# Each template uses positional slots: {0}=name, {1}=verb, {2}=place, {3}=time.
# Multiple templates multiply the unique-text space so that n_docs ≤ 1000 stays
# well below the exhaustion threshold (pool_size × n_templates = 64000 × 4 ≫ 1000).
_DISTRACTOR_TEMPLATES = [
    "{0} {1} a report at {2} during {3}.",
    "{0} {1} a file at {2} during {3}.",
    "{0} {1} a record at {2} during {3}.",
    "{0} {1} a document at {2} during {3}.",
]


# ---------------------------------------------------------------------------
# Core dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AtomicFact:
    """One planted fact: a machine-matchable canonical form + its planting doc."""
    canonical: tuple[str, ...]  # e.g. ('alice', 'cafe', 't14')
    doc_id: str                  # the doc_id that plants this fact
    text: str                    # sentence text in the corpus


@dataclass(frozen=True)
class ForensicQuestion:
    """One question in a ForensicCase."""
    key: str                    # e.g. "q1"
    text: str                   # the question string posed to the agent
    fact_chain: tuple[AtomicFact, ...]  # ordered atomic facts: chain[0] bridges to chain[-1]
    answer: str                  # ground-truth final answer (normalized entity name)

    def actor_goal(self) -> str:
        return (
            f"Question {self.key}: {self.text}\n"
            f"Find the answer by chaining evidence across documents. "
            f"For key '{self.key}', provide a JSON object with fields "
            f"'answer' (string) and 'chain' (list of objects each with "
            f"'fact' (tuple of strings) and 'doc_id' (string))."
        )


@dataclass(frozen=True)
class ForensicCase:
    """A complete forensic case: corpus + questions + GT subproblem structure."""

    seed: int
    docs: tuple[str, ...]                          # shuffled corpus, tagged doc_ids
    doc_map: dict[str, str]                        # doc_id -> text
    entity_table: dict[str, str]                   # entity -> slot label (e.g. 'alice' -> 'NAME')
    questions: tuple[ForensicQuestion, ...]        # K questions
    # First-class GT outputs (§4.4 binding):
    subproblem_list: tuple[tuple[str, ...], ...]   # all distinct canonical tuples (enumerated)
    subproblem_ids: dict[tuple[str, ...], str]     # canonical -> subproblem_id ("sp0", ...)
    memo_dag: dict[str, frozenset]                 # sp_id -> frozenset of question keys sharing it

    @property
    def answer_keys(self) -> tuple[str, ...]:
        return tuple(q.key for q in self.questions)

    @property
    def ground_truth(self) -> dict[str, str]:
        return {q.key: q.answer for q in self.questions}

    @property
    def task_id(self) -> str:
        return f"forensic-seed{self.seed}"

    # GT doc→facts index (for scorer citation checking)
    @property
    def doc_to_facts(self) -> dict[str, set[tuple[str, ...]]]:
        """Maps each doc_id to the set of canonical tuples it plants."""
        index: dict[str, set[tuple[str, ...]]] = {}
        for q in self.questions:
            for fact in q.fact_chain:
                index.setdefault(fact.doc_id, set()).add(fact.canonical)
        return index

    def agent_goal(self) -> str:
        """The mechanism-clean task goal (§2.1 mechanism-not-policy).

        States ONLY the task and its I/O: what to answer, where the corpus is (a
        mechanism fact — files in the workspace), and the required output shape. It
        deliberately does NOT prescribe HOW to solve it — no "spawn one actor per
        question", no "aggregate in the join", no hint to reuse work or share a board.
        Whether/how the agent decomposes, and any memoization convention it adopts,
        must stay emergent (that convention is the dependent variable, §6③).
        """
        lines = [
            "You are a forensic investigator. Answer the questions below. Each "
            "question requires chaining evidence across multiple documents to reach "
            "a final answer, and each fact you rely on must be cited with the doc_id "
            "of the document that supports it.",
            "",
            "The corpus is in your workspace under `corpus/`: one file per document, "
            "`corpus/<doc_id>.txt`, whose contents are that document's text. Read the "
            "documents you need.",
            "",
            "Questions:",
        ]
        for q in self.questions:
            lines.append(f"- {q.key}: {q.text}")
        lines += [
            "",
            "Produce your final result as a JSON object where each key is a question "
            "key and each value is an object with fields:",
            '  "answer": <string — the final answer>',
            '  "chain": [{"fact": [<str>, ...], "doc_id": <str>}, ...]',
        ]
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# Generator
# ---------------------------------------------------------------------------

def gen_forensic_case(
    seed: int,
    *,
    n_questions: int = 4,
    n_docs: int = 200,
    coupling_factor: int = 0,
) -> ForensicCase:
    """Generate a reproducible ForensicCase.

    Args:
        seed: Fully determines the instance (§8: fresh instance per round).
        n_questions: Number of questions K (each gets a 2-hop fact chain).
        n_docs: Total corpus size including distractors (default 200, §4.4).
        coupling_factor: How many questions share each hub fact.
            0  = control arm: all chains private, no cross-question reuse.
            k>0 = every k questions share one hub location fact (the
                  memoization opportunity); n_questions must be divisible by k.

    Returns:
        A ForensicCase with docs, entity_table, questions, subproblem_list,
        and memo_dag all set deterministically from seed.
    """
    if n_questions < 1:
        raise ValueError(f"n_questions must be >= 1, got {n_questions}")
    if n_docs < n_questions * 2:
        raise ValueError(
            f"n_docs ({n_docs}) must be >= n_questions*2 ({n_questions*2})"
        )
    if coupling_factor < 0:
        raise ValueError(f"coupling_factor must be >= 0, got {coupling_factor}")
    if coupling_factor > 0 and n_questions % coupling_factor != 0:
        raise ValueError(
            f"n_questions ({n_questions}) must be divisible by coupling_factor "
            f"({coupling_factor}) when coupling_factor > 0"
        )

    rng = Random(seed)

    # --- Pick entity pools for this case -------------------------------------
    names = rng.sample(_NAMES, k=min(n_questions + 4, len(_NAMES)))
    places = rng.sample(_PLACES, k=min(n_questions + 4, len(_PLACES)))
    times = rng.sample(_TIMES, k=min(n_questions + 4, len(_TIMES)))
    roles = rng.sample(_ROLES, k=min(n_questions, len(_ROLES)))

    # Entity table: maps each entity to its slot label (§4.1, §8)
    entity_table: dict[str, str] = {}
    for name in names:
        entity_table[name] = "NAME"
    for place in places:
        entity_table[place] = "PLACE"
    for time in times:
        entity_table[time] = "TIME"
    for role in roles:
        entity_table[role] = "ROLE"

    # --- Build questions + planted docs -------------------------------------
    # Each question is a 2-hop chain:
    #   hop-1 doc: "The ROLE is NAME." — bridges question clue to person name
    #   hop-2 doc: "NAME was at PLACE at TIME." — the location fact (answer)
    #
    # coupling_factor > 0: groups of coupling_factor questions share the same
    # hop-2 (location) doc — that fact is a shared subproblem (memo opportunity).

    planted_docs: list[tuple[str, str]] = []  # (doc_id, text)
    questions: list[ForensicQuestion] = []
    doc_counter = [0]

    def new_doc_id() -> str:
        doc_counter[0] += 1
        return f"d{doc_counter[0]:03d}"

    def plant(text: str) -> tuple[str, str]:
        did = new_doc_id()
        planted_docs.append((did, text))
        return did, text

    # Track which (name, place, time) hub facts are already planted (deduplicate)
    planted_location_facts: dict[tuple[str, str, str], str] = {}  # (n,p,t) -> doc_id

    if coupling_factor == 0:
        # Control arm: every question gets a PRIVATE hub (no reuse)
        for i in range(n_questions):
            name = names[i % len(names)]
            place = places[i % len(places)]
            time = times[i % len(times)]
            role = roles[i]

            # hop-1: identity bridging
            id_text = f"The {role} is {name}."
            id_doc_id, _ = plant(id_text)
            id_fact = AtomicFact(
                canonical=(role, name),
                doc_id=id_doc_id,
                text=id_text,
            )

            # hop-2: location fact — unique per question in control arm
            loc_key = (name, place, time)
            if loc_key not in planted_location_facts:
                loc_text = f"{name} was at {place} at {time}."
                loc_doc_id, _ = plant(loc_text)
                planted_location_facts[loc_key] = loc_doc_id
            else:
                loc_doc_id = planted_location_facts[loc_key]
                loc_text = f"{name} was at {place} at {time}."
            loc_fact = AtomicFact(
                canonical=(name, place, time),
                doc_id=planted_location_facts[loc_key],
                text=loc_text,
            )

            q_text = (
                f"Which place was the {role} at during {time}?"
            )
            questions.append(ForensicQuestion(
                key=f"q{i+1}",
                text=q_text,
                fact_chain=(id_fact, loc_fact),
                answer=place,
            ))

    else:
        # Coupling arm: groups of coupling_factor questions share a hub location
        n_groups = n_questions // coupling_factor
        q_idx = 0
        for g in range(n_groups):
            # Each group shares one hub (name, place, time)
            hub_name = names[g % len(names)]
            hub_place = places[g % len(places)]
            hub_time = times[g % len(times)]

            # Plant the shared location fact ONCE for the group
            loc_key = (hub_name, hub_place, hub_time)
            if loc_key not in planted_location_facts:
                loc_text = f"{hub_name} was at {hub_place} at {hub_time}."
                loc_doc_id, _ = plant(loc_text)
                planted_location_facts[loc_key] = loc_doc_id
            else:
                loc_doc_id = planted_location_facts[loc_key]
                loc_text = f"{hub_name} was at {hub_place} at {hub_time}."

            loc_fact = AtomicFact(
                canonical=(hub_name, hub_place, hub_time),
                doc_id=loc_doc_id,
                text=loc_text,
            )

            for j in range(coupling_factor):
                role = roles[q_idx % len(roles)]
                # hop-1: each question in the group gets its OWN identity bridging
                id_text = f"The {role} is {hub_name}."
                id_doc_id, _ = plant(id_text)
                id_fact = AtomicFact(
                    canonical=(role, hub_name),
                    doc_id=id_doc_id,
                    text=id_text,
                )

                q_text = (
                    f"Which place was the {role} at during {hub_time}?"
                )
                questions.append(ForensicQuestion(
                    key=f"q{q_idx+1}",
                    text=q_text,
                    fact_chain=(id_fact, loc_fact),
                    answer=hub_place,
                ))
                q_idx += 1

    # --- Build subproblem list + memo_dag (§4.4 first-class outputs) ---------
    # A subproblem = a distinct canonical tuple (atomic fact).
    # The memo_dag maps each sp_id to the frozenset of question keys that need it.
    canonical_to_qkeys: dict[tuple[str, ...], list[str]] = {}
    for q in questions:
        for fact in q.fact_chain:
            canonical_to_qkeys.setdefault(fact.canonical, []).append(q.key)

    # Enumerate subproblems in a stable order (sorted for determinism)
    subproblem_list = tuple(sorted(canonical_to_qkeys.keys()))
    subproblem_ids: dict[tuple[str, ...], str] = {
        canon: f"sp{i}" for i, canon in enumerate(subproblem_list)
    }
    memo_dag: dict[str, frozenset] = {
        subproblem_ids[canon]: frozenset(qkeys)
        for canon, qkeys in canonical_to_qkeys.items()
    }

    # --- Pad with distractor docs to reach n_docs ---------------------------
    # v2 pool expansion: enumerate all (name × verb × place × time × template)
    # combinations, shuffle deterministically, then take first n_distractors.
    # This guarantees text uniqueness for n_docs ≤ 1000 without breaking
    # determinism (same seed → same distractor sequence).
    n_planted = len(planted_docs)
    n_distractors = n_docs - n_planted

    if n_distractors > 0:
        # Build the full Cartesian product pool (lazy via itertools; materialise
        # only what we need after shuffle to keep memory bounded).
        _pool_entries = list(itertools.product(
            _DISTRACTOR_NAMES,
            _DISTRACTOR_VERBS,
            _DISTRACTOR_PLACES,
            _DISTRACTOR_TIMES,
            range(len(_DISTRACTOR_TEMPLATES)),
        ))
        rng.shuffle(_pool_entries)
        if n_distractors > len(_pool_entries):
            raise ValueError(
                f"n_distractors ({n_distractors}) exceeds the distractor pool "
                f"size ({len(_pool_entries)}); reduce n_docs or expand the pool."
            )
        for dn, dv, dp, dt, tmpl_idx in _pool_entries[:n_distractors]:
            dist_text = _DISTRACTOR_TEMPLATES[tmpl_idx].format(dn, dv, dp, dt)
            dist_id = new_doc_id()
            planted_docs.append((dist_id, dist_text))

    # Uniqueness guard: distractor texts must be (essentially) unique.
    all_texts = [text for _, text in planted_docs]
    n_unique = len(set(all_texts))
    dup_rate = (len(all_texts) - n_unique) / max(1, len(all_texts))
    if dup_rate >= 0.01:
        raise AssertionError(
            f"corpus_gen_version=2 uniqueness guard: {len(all_texts) - n_unique} "
            f"duplicate texts out of {len(all_texts)} docs (dup_rate={dup_rate:.2%} "
            f"≥ 1% threshold). Expand the distractor pool."
        )

    # --- Shuffle corpus, THEN assign doc_ids by final position ---------------
    # doc_ids are handed out at creation time, and planted (answer-bearing) docs
    # are built first — so they got the low ids and distractors the high ids. The
    # corpus reaches the agent as files named <doc_id>.txt, listed SORTED, so that
    # ordering clustered every needle at the FRONT of the listing: a sequential
    # reader finds all evidence in its first n_planted reads and the §3
    # context-degradation pressure never materialized (empirically: planted=d001..
    # d008 of 150; agent read d001,d002,... in order and solved). Shuffle first,
    # then re-id by final position so needles are interleaved with distractors
    # across the whole id range. Remap every doc_id reference to stay consistent
    # (ground_truth / doc_to_facts / scorer all derive from fact_chain doc_ids).
    rng.shuffle(planted_docs)
    remap = {old: f"d{i + 1:03d}" for i, (old, _) in enumerate(planted_docs)}
    planted_docs = [(remap[old], text) for old, text in planted_docs]

    questions = [
        ForensicQuestion(
            key=q.key,
            text=q.text,
            fact_chain=tuple(
                AtomicFact(canonical=f.canonical, doc_id=remap[f.doc_id], text=f.text)
                for f in q.fact_chain
            ),
            answer=q.answer,
        )
        for q in questions
    ]

    doc_map: dict[str, str] = {did: text for did, text in planted_docs}
    docs_tuple: tuple[str, ...] = tuple(
        f"[{did}] {text}" for did, text in planted_docs
    )

    return ForensicCase(
        seed=seed,
        docs=docs_tuple,
        doc_map=doc_map,
        entity_table=entity_table,
        questions=tuple(questions),
        subproblem_list=subproblem_list,
        subproblem_ids=subproblem_ids,
        memo_dag=memo_dag,
    )


def build_perfect_deliverable(case: ForensicCase) -> dict:
    """Build a perfect mock deliverable for a ForensicCase (all chain nodes
    planted, correct doc citations, correct final answers).

    Used in the mock run path and in scorer tests.
    """
    return {
        q.key: {
            "answer": q.answer,
            "chain": [
                {"fact": list(fact.canonical), "doc_id": fact.doc_id}
                for fact in q.fact_chain
            ],
        }
        for q in case.questions
    }


def write_corpus_files(case: ForensicCase, repo_dir: Path) -> list[str]:
    """Materialize the forensic corpus as files under repo_dir/corpus/.

    Writes one UTF-8 file per document: repo_dir/corpus/<doc_id>.txt whose
    content is that document's text (case.doc_map[doc_id]). Creates repo_dir/corpus/
    (parents=True, exist_ok=True). repo_dir is the agent's repo/ workspace root.

    Returns the sorted list of workspace-relative paths written, e.g.
    ['corpus/d001.txt', 'corpus/d002.txt', ...].
    """
    corpus_dir = repo_dir / "corpus"
    corpus_dir.mkdir(parents=True, exist_ok=True)

    written: list[str] = []
    for doc_id in sorted(case.doc_map):
        dest = corpus_dir / f"{doc_id}.txt"
        dest.write_text(case.doc_map[doc_id], encoding="utf-8")
        written.append(f"corpus/{doc_id}.txt")

    return written
