"""The second old kit's scorer, `2590-replay/bin/score.py`, kept to hold `bench score` to it.

Its functions are the kit's, laid out by `ruff format`, down to `score_run`. Only this docstring, `HERE` and
`ITEMS`, which a test points at a synthetic kit, are new; the report and command-line entry after `score_run`, and the
two constants only they read, are dropped.
"""

import collections
import json
import os
import statistics
import sys

HERE = ""  # the kit's directory: a test points it at a synthetic kit
ITEMS = ""  # the labelled items beside it: likewise
IN_DIFF = ("introduced", "carried")


def key_defects():
    """{(item, defect id): row} for every labelled defect, with the bucket the kit scores it in."""
    out = {}
    for item in sorted(os.listdir(ITEMS)):
        labels = json.load(open(os.path.join(ITEMS, item, "labels.json")))
        source = {c["oid"][:12]: c["source"] for c in labels["commits"]}
        for d in labels["defects"]:
            fixers = {source.get(f[:12], "?") for f in d["fixed_by"]}
            if "maintainer" not in fixers:
                bucket = "qa-only"
            elif d["origin"] == "pre-existing":
                bucket = "pre-existing"
            elif d["origin"] in IN_DIFF:
                bucket = "lenient-only" if d["ambiguous"] else "strict"
            else:
                raise ValueError(f"{item} {d['id']}: origin {d['origin']!r}")
            out[(item, d["id"])] = {"bucket": bucket, "class": d["class"], "severity": d["severity"]}
    return out


def verdicts(run, key):
    """{(item, id): verdict} for one run, and per item its extras and findings file; exits on a gap."""
    got, extras, files = {}, {}, {}
    for item in sorted(os.listdir(ITEMS)):
        match = os.path.join(HERE, "runs", run, f"{item}.match.json")
        found = os.path.join(HERE, "runs", run, f"{item}.findings.json")
        if not os.path.exists(match) or not os.path.exists(found):
            sys.exit(f"{run}: {item} has no match or findings yet")
        m = json.load(open(match))
        for d in m["defects"]:
            got[(item, d["id"])] = d["verdict"]
        extras[item] = m.get("extra", [])
        files[item] = json.load(open(found))
    missing = set(key) - set(got)
    if missing:
        sys.exit(f"{run}: no verdict for {sorted(missing)}")
    return got, extras, files


def tally(key, got, buckets):
    rows = [k for k, v in key.items() if v["bucket"] in buckets]
    hit = sum(got[k] == "hit" for k in rows)
    either = sum(got[k] in ("hit", "partial") for k in rows)
    return {"n": len(rows), "hit": hit, "hit_or_partial": either}


def by(key, got, buckets, field):
    out = collections.defaultdict(lambda: {"n": 0, "hit": 0, "hit_or_partial": 0})
    for k, v in key.items():
        if v["bucket"] in buckets:
            row = out[v[field]]
            row["n"] += 1
            row["hit"] += got[k] == "hit"
            row["hit_or_partial"] += got[k] in ("hit", "partial")
    return dict(sorted(out.items()))


def score_run(run, key):
    got, extras, files = verdicts(run, key)
    strict, lenient = ("strict",), ("strict", "lenient-only")
    cost = sum(f.get("cost_usd") or 0 for f in files.values())
    steps = [f.get("steps") or 0 for f in files.values()]
    hits = tally(key, got, strict)["hit"]
    assessed = collections.Counter(e.get("assessment") for ex in extras.values() for e in ex)
    return {
        "run": run,
        "strict": tally(key, got, strict),
        "lenient": tally(key, got, lenient),
        "pre_existing": tally(key, got, ("pre-existing",)),
        "qa_only": tally(key, got, ("qa-only",)),
        "strict_by_class": by(key, got, strict, "class"),
        "lenient_by_class": by(key, got, lenient, "class"),
        "strict_by_severity": by(key, got, strict, "severity"),
        "items_with_strict_hit": sorted(
            {i for (i, d), v in got.items() if v == "hit" and key[(i, d)]["bucket"] == "strict"}
        ),
        "extras": sum(len(x) for x in extras.values()),
        "extras_by_assessment": dict(assessed),
        "empty_verdicts": sorted(i for i, f in files.items() if f.get("findings") == []),
        "unparsed": sorted(i for i, f in files.items() if "findings" not in f),
        "read_incomplete": sorted(i for i, f in files.items() if "read is incomplete" in (f.get("raw") or "").lower()),
        "leaks": sorted(i for i, f in files.items() if f.get("leak_paths")),
        "cost_usd": round(cost, 2),
        "cost_per_item": round(cost / len(files), 2),
        "cost_per_strict_hit": round(cost / hits, 2) if hits else None,
        "steps_p50": statistics.median(steps),
        "steps_max": max(steps),
        "got": {f"{i}/{d}": v for (i, d), v in got.items()},
    }
