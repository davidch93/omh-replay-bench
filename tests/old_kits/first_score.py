"""The first old kit's scorer, `verifier-replay/bin/score.py`, kept to hold `bench score` to it.

Its functions are the kit's, laid out by `ruff format`, with `summary.scored` copied in beside them. Only this
docstring, `HERE`, which a test points at a synthetic kit, and the removed command-line entry are new.
"""

import collections
import glob
import json
import os

HERE = ""  # the kit's directory: a test points it at a synthetic kit


def scored(d):
    """A defect the replay scores a PR reviewer on: unambiguous and visible in the PR's own diff."""
    return not d["ambiguous"] and d.get("origin") in ("introduced", "carried")


def calls():
    """The maintainer's calls on ambiguous defects, from ambiguous.md's last column."""
    out = {}
    path = os.path.join(HERE, "ambiguous.md")
    for line in open(path) if os.path.exists(path) else []:
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) == 8 and cells[7] in ("keep", "drop", "out"):
            out[(cells[0], cells[1])] = cells[7]
    return out


def counted(d, key, decided, lenient):
    call = decided.get((key, d["id"]))
    in_diff = d.get("origin") in ("introduced", "carried")
    if call:
        return call == "keep" and in_diff
    return scored(d) or (lenient and in_diff)


def main(run, lenient=False):
    decided = calls()
    tally, by = collections.Counter(), collections.defaultdict(collections.Counter)
    cost, extras, items_hit, items_run = 0.0, 0, set(), 0
    for path in sorted(glob.glob(os.path.join(HERE, "items", "*", "labels.json"))):
        lab = json.load(open(path))
        key = lab["key"]
        match_path = os.path.join(HERE, "runs", run, f"{key}.match.json")
        if not os.path.exists(match_path):
            continue
        items_run += 1
        match = json.load(open(match_path))
        verdicts = {m["id"]: m["verdict"] for m in match["defects"]}
        extras += len(match.get("extra", []))
        found = os.path.join(HERE, "runs", run, f"{key}.findings.json")
        if os.path.exists(found):
            cost += json.load(open(found)).get("cost_usd") or 0.0
        for d in lab["defects"]:
            v = verdicts.get(d["id"], "miss")
            bucket = (
                "scored"
                if counted(d, key, decided, lenient)
                else ("pre-existing" if d.get("origin") == "pre-existing" else "unscored")
            )
            tally[(bucket, v)] += 1
            if bucket == "scored":
                by[("severity", d["severity"])][v] += 1
                by[("class", d["class"])][v] += 1
                if v == "hit":
                    items_hit.add(key)
    n = sum(v for (b, _), v in tally.items() if b == "scored")
    hit, part = tally[("scored", "hit")], tally[("scored", "partial")]
    print(f"run {run} ({'lenient' if lenient else 'strict'}): items {items_run}, scored defects {n}")
    if n:
        print(f"  hit recall {hit}/{n} = {hit / n:.0%}; hit-or-partial {hit + part}/{n} = {(hit + part) / n:.0%}")
    print(
        f"  items with a hit {len(items_hit)}/{items_run}; extras {extras} ({extras / max(items_run, 1):.1f} per item)"
    )
    print(
        f"  cost ${cost:.2f} total, ${cost / max(items_run, 1):.2f} per item"
        + (f", ${cost / hit:.2f} per hit" if hit else "")
    )
    for (field, value), c in sorted(by.items()):
        total = sum(c.values())
        print(f"  {field} {value}: hit {c['hit']}/{total}, partial {c['partial']}")
    pre = {v: tally[("pre-existing", v)] for v in ("hit", "partial", "miss")}
    print(f"  pre-existing (apart): {pre}")
