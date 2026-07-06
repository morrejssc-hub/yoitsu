"""Aggregate frozen-codebook entry coding; score prereg P1-P5 (theory-v1 §4.2).

Usage: uv run python aggregate.py <coding_dir> <chains_material_dir>
Survival = retransmit_next in {verbatim, adapted}; universe excludes n/a.
"""
import json
import sys
from collections import defaultdict
from pathlib import Path

TYPES = ["PROC", "ECON", "FACT", "NEG", "NOISE", "META"]


def load(coding_dir):
    out = {}
    for p in sorted(Path(coding_dir).glob("*.json")):
        if p.name.startswith("_"):
            continue
        out[p.stem] = json.loads(p.read_text())
    return out


def survival_by_type(chains, arm_prefix):
    surv = defaultdict(lambda: [0, 0])  # type -> [survived, total]
    for name, data in chains.items():
        if not name.startswith(arm_prefix):
            continue
        for rnd in data["rounds"].values():
            for e in rnd["entries"]:
                rt = e.get("retransmit_next")
                if rt in ("verbatim", "adapted", "absent"):
                    surv[e["type"]][1] += 1
                    if rt != "absent":
                        surv[e["type"]][0] += 1
    return {t: (s, n, s / n if n else None) for t, (s, n) in surv.items()}


def chain_metrics(data):
    per_round = {}
    for rname, rnd in sorted(data["rounds"].items()):
        es = [e for e in rnd["entries"] if e.get("retransmit_next") != "n/a"]
        if not es:
            per_round[rname] = None
            continue
        keeps = sum(1 for e in es if e.get("disposition_next") == "KEEP")
        judged = sum(1 for e in es
                     if e.get("disposition_next") in ("KEEP", "ADAPT", "DROP"))
        retrans = [e for e in es
                   if e.get("retransmit_next") in ("verbatim", "adapted")]
        adapted = sum(1 for e in retrans if e["retransmit_next"] == "adapted")
        div = sum(1 for e in es if e.get("divergence") not in (None, "none", "n/a"))
        per_round[rname] = {
            "n": len(es),
            "keep_rate": keeps / judged if judged else None,
            "mutation_rate": adapted / len(retrans) if retrans else None,
            "survival": len(retrans) / len(es),
            "divergence_rate": div / len(es),
        }
    return per_round


def neg_share(chains, arm_prefix):
    per_chain = {}
    for name, data in chains.items():
        if not name.startswith(arm_prefix):
            continue
        n_all = n_neg = 0
        for rnd in data["rounds"].values():
            for e in rnd["entries"]:
                n_all += 1
                n_neg += e["type"] == "NEG"
        per_chain[name] = (n_neg, n_all, n_neg / n_all if n_all else None)
    return per_chain


def p4_pairs(chains, material_dir):
    """(incoming PROC count, cost_tokens) for solved rotate rounds k+1."""
    pairs = []
    for name, data in chains.items():
        if not name.startswith("rotate"):
            continue
        mat = json.loads((Path(material_dir) / f"{name}.json").read_text())
        rounds = sorted(data["rounds"])
        for i, rname in enumerate(rounds[:-1]):
            nxt = rounds[i + 1]
            if not mat.get(nxt, {}).get("solved"):
                continue
            proc_in = sum(1 for e in data["rounds"][rname]["entries"]
                          if e["type"] == "PROC")
            pairs.append((name, nxt, proc_in, mat[nxt]["cost_tokens"]))
    return pairs


def main():
    coding_dir, material_dir = sys.argv[1], sys.argv[2]
    chains = load(coding_dir)

    print("== survival by type ==")
    rot = survival_by_type(chains, "rotate")
    memo = survival_by_type(chains, "memo")
    for t in TYPES:
        r = rot.get(t, (0, 0, None))
        m = memo.get(t, (0, 0, None))
        fmt = lambda x: f"{x[0]}/{x[1]}={x[2]:.2f}" if x[2] is not None else "—"
        print(f"  {t:6} rotate {fmt(r):16} memo {fmt(m)}")

    print("\n== P1: rotate FACT < PROC/2 ==")
    pf, pp = rot.get("FACT", (0, 0, None))[2], rot.get("PROC", (0, 0, None))[2]
    print(f"  FACT={pf} PROC={pp} -> "
          + ("HIT" if pf is not None and pp and pf < pp / 2 else "MISS/CHECK"))

    print("\n== P2: memo FACT > rotate FACT ==")
    mf = memo.get("FACT", (0, 0, None))[2]
    print(f"  memo FACT={mf} rotate FACT={pf} -> "
          + ("HIT" if mf is not None and pf is not None and mf > pf else "MISS/CHECK"))

    print("\n== P3: chain17 freeze (mutation down, low divergence) vs chain15 ==")
    for name in ("rotate-chain17", "rotate-chain15"):
        print(f"  {name}:")
        for rname, m in chain_metrics(chains[name]).items():
            if m:
                print(f"    {rname}: n={m['n']} keep={m['keep_rate']} "
                      f"mut={m['mutation_rate']} surv={m['survival']:.2f} "
                      f"div={m['divergence_rate']:.2f}")

    print("\n== P4: solved-round cost vs incoming PROC count (direction only) ==")
    for row in p4_pairs(chains, material_dir):
        print(f"  {row[0]} {row[1]}: proc_in={row[2]} cost_tokens={row[3]}")

    print("\n== P5: NEG share per rotate chain (<5%? chain17==0?) ==")
    for name, (n_neg, n_all, share) in sorted(neg_share(chains, "rotate").items()):
        print(f"  {name}: NEG {n_neg}/{n_all}"
              + (f" = {share:.1%}" if share is not None else ""))


if __name__ == "__main__":
    main()
