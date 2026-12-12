"""Which recorded brief each item of a set takes: of every session its quests started the role's agent in, across
every store searched, the one whose call came first. And the preface the host opens every dispatched brief with, which a
recorded brief, the caller's own text, does not hold.

A dated snapshot holds every quest that had begun by its date, so one dispatch is usually in several stores. They are
merged by the session it started, and each store holding it must hold the same brief.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from replay_bench.domain.checks import Problem
from replay_bench.domain.model import BriefSource, BriefsRecord, Dispatch, Item

SUBAGENT_PREFACE = "You are a subagent spawned by another session.\n"
"""How the host opens a brief to a dispatched subagent: the started session's first message is this, then the brief."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Searched:
    """One store as searched: each quest asked of it that it holds, with the dispatches that quest's messages made."""

    name: str
    """How a problem names the store: its path."""
    sha256: str
    quests: Mapping[str, tuple[Dispatch, ...]]


@dataclass(frozen=True, slots=True, kw_only=True)
class Picked:
    """The record and briefs to write, by item key, or the problems that keep them from being written."""

    record: BriefsRecord
    texts: Mapping[str, str]
    problems: tuple[Problem, ...]


@dataclass(frozen=True, slots=True)
class _Found:
    quest: str
    dispatch: Dispatch
    store: Searched
    """The store it was read from. Of one dispatch's copies, `pick` keeps the first store's."""


def pick(items: Sequence[Item], stores: Sequence[Searched], agent: str) -> Picked:
    """Each item's earliest dispatch of `agent`, by the call's time, under any of its quests in any of `stores`.

    Problems: a quest no store holds, whose dispatches no one can know, and a dispatch two stores hold with different
    briefs. An item without a quest has no brief, and none is a problem.
    """
    problems: list[Problem] = []
    sources: list[BriefSource] = []
    texts: dict[str, str] = {}
    no_dispatch: list[str] = []
    for item in items:
        problems += [
            Problem(rule="quest-missing", where=item.key, detail=f"no store holds quest {quest.id}")
            for quest in item.quests
            if not any(quest.id in store.quests for store in stores)
        ]
        found: dict[str, _Found] = {}
        for each in _dispatches(item, stores, agent):
            first = found.setdefault(each.dispatch.session, each)
            if first.dispatch.prompt != each.dispatch.prompt:
                detail = (
                    f"dispatch {first.dispatch.session}: {each.store.name} holds another brief than {first.store.name}"
                )
                problems.append(Problem(rule="dispatch-differs", where=item.key, detail=detail))
        if not found:
            no_dispatch.append(item.key)
            continue
        earliest = min(found.values(), key=lambda each: (each.dispatch.called_ms, each.dispatch.session))
        sources.append(
            BriefSource(
                key=item.key,
                quest=earliest.quest,
                dispatch=earliest.dispatch.session,
                called_ms=earliest.dispatch.called_ms,
                store_sha256=earliest.store.sha256,
            )
        )
        texts[item.key] = earliest.dispatch.prompt
    record = BriefsRecord(
        searched=tuple(store.sha256 for store in stores), briefs=tuple(sources), no_dispatch=tuple(no_dispatch)
    )
    return Picked(record=record, texts=texts, problems=tuple(problems))


def _dispatches(item: Item, stores: Sequence[Searched], agent: str) -> list[_Found]:
    """Every dispatch of `agent` under `item`'s quests, store by store in the order searched."""
    return [
        _Found(quest.id, dispatch, store)
        for store in stores
        for quest in item.quests
        for dispatch in store.quests.get(quest.id, ())
        if dispatch.agent == agent
    ]
