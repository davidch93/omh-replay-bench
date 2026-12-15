"""A stand-in for Claude Code's CLI, installed first on `PATH` as `claude` by `support.install_claude`.

It answers `--version`, and `-p` as `bench match grade` calls it: it reads the bundle from stdin, after the line
`The bundle:`, grades every side, and prints one result line as `--output-format json` does. On a side with findings
it grades every defect as its model is planted to, citing the side's first finding for each hit or partial and
listing every finding no grade cites as an extra; on a side with no findings, or a raw one, every grade cites nothing.

`fake-claude.json` beside the real file plants, by the `--model` a session names:
- `grade`: every defect's grade, `hit` by default;
- `grades`: by `<key> <defect>`, a grade in its place on every side;
- `fail`: `exit` exits 1 printing nothing, `error` prints an error result, `unaccounted` leaves a finding neither cited
  nor listed as an extra, `hang` sleeps until it is stopped;
- `cost`: what each session reports it cost, $0.25 by default.

Its `version` key plants the version `--version` answers, as an update in place would change it.

Each call appends its arguments, working directory, environment names and stdin to `fake-claude.jsonl` beside it.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
VERSION = "2.1.326"


def main() -> int:
    argv = sys.argv[1:]
    if argv == ["--version"]:
        planted = json.loads((HERE / "fake-claude.json").read_text(encoding="utf-8"))
        print(f"{planted.get('version', VERSION)} (Claude Code)")
        return 0
    stdin = sys.stdin.read()
    with (HERE / "fake-claude.jsonl").open("a", encoding="utf-8") as log:
        call = {"argv": argv, "cwd": str(Path.cwd()), "env": sorted(os.environ), "stdin": stdin}
        log.write(json.dumps(call) + "\n")
    model = argv[argv.index("--model") + 1]
    settings = json.loads((HERE / "fake-claude.json").read_text(encoding="utf-8")).get(model, {})
    cost = settings.get("cost", 0.25)
    match settings.get("fail"):
        case "exit":
            print("fake failure", file=sys.stderr)
            return 1
        case "error":
            print(
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "error_during_execution",
                        "is_error": True,
                        "result": "the fake failed",
                        "total_cost_usd": cost,
                    }
                )
            )
            return 1
        case "hang":
            time.sleep(300)
            return 1
    bundle = json.loads(stdin.split("The bundle:\n", 1)[1])
    verdict = {"sides": [grade(bundle, side, settings) for side in bundle["sides"]]}
    print(
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "structured_output": verdict,
                "total_cost_usd": cost,
                "num_turns": 3,
                "session_id": f"fake-{bundle['key']}",
                "modelUsage": {f"{model}-served": {}},
                "result": "",
            }
        )
    )
    return 0


def grade(bundle: dict[str, Any], side: dict[str, Any], settings: dict[str, Any]) -> dict[str, Any]:
    findings = [finding["id"] for finding in side.get("findings") or []]
    planted = settings.get("grades", {})
    defects = []
    for defect in bundle["defects"]:
        verdict = planted.get(f"{bundle['key']} {defect['id']}", settings.get("grade", "hit")) if findings else "miss"
        cites = [findings[0]] if verdict != "miss" else []
        defects.append({"id": defect["id"], "verdict": verdict, "findings": cites, "note": f"fake {verdict}"})
    cited = {finding for entry in defects for finding in entry["findings"]}
    extra = [
        {"finding": finding, "note": "fake extra", "assessment": "unclear", "why": "the fake"}
        for finding in findings
        if finding not in cited
    ]
    if settings.get("fail") == "unaccounted":
        extra = extra[1:]
    return {"side": side["side"], "defects": defects, "extra": extra}


if __name__ == "__main__":
    sys.exit(main())
