"""The three old kits' brief builders, kept to hold `reviewer.render` to them: `verifier-replay/bin/run_arm.py`'s
`locate`, `rewrite` and `prompt`; `2590-replay/bin/run.py`'s `rewrite` and `prompt`; and
`2578-sibling-replay/bin/run.py`'s `account` and `prompt`.

Their logic is the kits', laid out by `ruff format`, with each kit's name as a prefix where two kits share one, and
`account`'s `l` named `line`, which ruff refuses. Only this docstring and two inputs are new: each kit's field root is
`FIELD_ROOT`, a synthetic path, and the third kit's `account` takes the message `git show -s --format=%B` printed,
where it ran git on a field repo.
"""

import re

FIELD_ROOT = "/srv/field/workspace/"  # each kit's field root: a synthetic one
SUBAGENT_PREFACE = "You are a subagent spawned by another session.\n"


def first_rewrite(text, item, path):
    for field_path in sorted({item["directory"], FIELD_ROOT + item["repo"].split("/")[1]}, key=len, reverse=True):
        text = text.replace(field_path, path)
    return text


def locate(item, path):
    base = item["fetch"]["base"][:12]
    return (
        f"The change is committed on branch `{item['head_ref']}` of the repository at `{path}`: "
        f"`git diff {base}...HEAD` is the whole change against `{item['base_ref']}`, and "
        f"`git log {base}..HEAD` lists its commits."
    )


def first_prompt(arm, item, path, synced):
    quests = item["quests"]
    if arm in ("briefed", "candidate", "shipped"):
        claims = [first_rewrite(q["done_claim"] or "", item, path) for q in quests]
        body = claims[0] if len(claims) == 1 else "\n\n".join(f"### Report {n}\n\n{c}" for n, c in enumerate(claims, 1))
        return (
            f"{SUBAGENT_PREFACE}Adversarial read of a completed change. {locate(item, path)} "
            f"Read-only: change nothing.\n\n## The change, as the session that made it reports it\n\n{body}\n"
        )
    run_line = (
        (
            " You may run the project's tests and your own probes here (`uv run pytest ...`, "
            "`uv run python ...`); its environment is already synced."
        )
        if synced
        else ""
    )
    asks = [first_rewrite(q["ask"], item, path) for q in quests]
    text = (
        f"{SUBAGENT_PREFACE}Adversarial read of a change. {locate(item, path)} Change no tracked file.{run_line}"
        "\n\n## What the user asked for\n\n" + "\n\n---\n\n".join(asks) + "\n"
    )
    for issue in item["issues"]:
        text += (
            f"\n## Issue #{issue['number']} as it stood when the work began: {issue['title']}\n\n"
            f"{first_rewrite(issue['body_at_quest_start'] or '', item, path)}\n"
        )
    return text


def second_rewrite(text, item, path):
    """Point the field checkout's paths, its worktrees' included, at the replay checkout."""
    name = item["repo"].split("/")[1]
    return re.sub(re.escape(FIELD_ROOT + name) + r"(?:-[\w.-]+)?", path, text)


def second_prompt(item, path):
    claim = second_rewrite(item["quests"][0]["done_claim"] or "", item, path)
    return (
        f"{SUBAGENT_PREFACE}Adversarial read of a completed change. {locate(item, path)} "
        f"Read-only: change nothing.\n\n## The change, as the session that made it reports it\n\n{claim}\n"
    )


def third_account(message):
    """The commit message without its trailer block: the fixing session's own account of the change."""
    body = message.rstrip()
    return "\n".join(line for line in body.splitlines() if not line.startswith("Co-Authored-By:")).rstrip()


def third_prompt(item, path, message):
    base = item["parent"][:12]
    return (
        f"{SUBAGENT_PREFACE}Adversarial read of a completed change. The change is committed on branch "
        f"`{item['branch']}` of the repository at `{path}`: `git diff {base}...HEAD` is the whole change against "
        f"`main`, and `git log {base}..HEAD` lists its commits. Read-only: change nothing.\n\n"
        f"## The change, as the session that made it reports it\n\n{third_account(message)}\n"
    )
