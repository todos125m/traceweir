"""Bounded schedule exploration over finite read and write declarations."""

from dataclasses import dataclass

from .codec import Doc, Invalid, integer
from .graph import Graph
from .model import Plan


@dataclass(frozen=True)
class Transition:
    phase: str
    step: str
    stale: tuple[str, ...] = ()

    def document(self) -> Doc:
        return {
            "phase": self.phase,
            "step": self.step,
            "stale": list(self.stale),
        }


@dataclass(frozen=True)
class Configuration:
    done: frozenset[str]
    active: tuple[tuple[str, frozenset[str]], ...]
    rejected: tuple[str, ...]

    @property
    def dispatched(self) -> frozenset[str]:
        return (
            self.done
            | frozenset(self.rejected)
            | frozenset(key for key, _ in self.active)
        )


@dataclass(frozen=True)
class Exploration:
    visited: int
    transitions: int
    terminal: int
    discarded: int
    truncated: bool
    witness: tuple[Transition, ...]

    def document(self) -> Doc:
        return {
            "visited": self.visited,
            "transitions": self.transitions,
            "terminal": self.terminal,
            "discarded": self.discarded,
            "truncated": self.truncated,
            "witness": [s.document() for s in self.witness],
        }


class Explorer:
    """One attempt per step. Explore all interleavings including unlike production waves."""

    def __init__(self, plan: Plan):
        self.plan = plan
        self.graph = Graph(plan)
        if len(plan.steps) > 20:
            raise Invalid("use a subplan of at most twenty steps")

    def available(self, state: Configuration) -> list[str]:
        if len(state.active) >= self.plan.width:
            return []
        dispatched = state.dispatched
        return [
            s.key
            for s in self.plan.steps
            if s.key not in dispatched and state.done.issuperset(s.needs)
        ]

    def stale(
        self, key: str, when: frozenset[str], done: frozenset[str]
    ) -> tuple[str, ...]:
        modified: set[str] = set()
        for writer in done - when:
            modified.update(self.graph.steps[writer].writes)
        return tuple(
            sorted(modified.intersection(self.graph.steps[key].observed))
        )

    def successors(
        self, state: Configuration, guard: bool
    ) -> list[tuple[Transition, Configuration]]:
        options: list[tuple[Transition, Configuration]] = []
        for key in self.available(state):
            jobs = tuple(sorted((*state.active, (key, state.done))))
            nxt = Configuration(state.done, jobs, state.rejected)
            options.append((Transition("read", key), nxt))
        for key, when in state.active:
            stale = self.stale(key, when, state.done)
            remaining = tuple(item for item in state.active if item[0] != key)
            if stale and guard:
                rejected = tuple(sorted((*state.rejected, key)))
                nxt = Configuration(state.done, remaining, rejected)
                action = Transition("discard", key, stale)
            else:
                nxt = Configuration(
                    state.done | {key}, remaining, state.rejected
                )
                action = Transition("publish", key, stale)
            options.append((action, nxt))
        return options

    def search(self, guard: bool = True, limit: int = 5000) -> Exploration:
        from collections import deque

        integer(limit, 1, 100000)
        initial = Configuration(frozenset(), (), ())
        queue = deque([initial])
        paths: dict[Configuration, tuple[Transition, ...]] = {initial: ()}
        witness: tuple[Transition, ...] = ()
        transitions = discarded = terminal = 0
        truncated = False
        while queue:
            state = queue.popleft()
            options = self.successors(state, guard)
            if not options:
                terminal += 1
            for action, nxt in options:
                transitions += 1
                discarded += int(action.phase == "discard")
                if action.phase == "publish" and action.stale and not witness:
                    witness = (*paths[state], action)
                if nxt in paths:
                    continue
                if len(paths) >= limit:
                    truncated = True
                    continue
                paths[nxt] = (*paths[state], action)
                queue.append(nxt)
        return Exploration(
            len(paths), transitions, terminal, discarded, truncated, witness
        )

    def comparison(self, limit: int = 5000) -> Doc:
        guarded = self.search(True, limit)
        unguarded = self.search(False, limit)
        return {
            "guarded": guarded.document(),
            "unprotected": unguarded.document(),
            "exhaustive": not guarded.truncated and not unguarded.truncated,
            "assumptions": [
                "one attempt",
                "declared keys",
                "atomic publication",
                "no external writes",
            ],
        }
