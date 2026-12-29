"""Validate execution evidence and reconstruct a prefix without a registry."""

from collections.abc import Sequence
from dataclasses import dataclass

from .codec import (
    Doc,
    Integrity,
    Invalid,
    clone,
    digest,
    encode,
    fields,
    integer,
    names,
    obj,
    text,
)
from .events import Cursor, Event
from .graph import Graph
from .model import Plan, Result, Step
from .state import World


def ensure(condition: bool, message: str) -> None:
    if not condition:
        raise Integrity(message)


@dataclass(frozen=True)
class Pending:
    versions: dict[str, int]
    attempt: int


class Reader:
    def __init__(self, first: Event):
        self.cursor = Cursor(first.run)
        self.cursor.advance(first)
        ensure(first.kind == "start", "expected a manifest")
        manifest = fields(first.data, {"plan", "budget"})
        self.plan = Plan.parse(manifest["plan"])
        self.graph = Graph(self.plan)
        self.remaining = integer(manifest["budget"], 1, 16384)
        self.status: dict[str, str] = {}
        self.attempts = {step.key: 0 for step in self.plan.steps}
        self.pending: dict[str, Pending] = {}
        self.world = World(self.plan.initial)
        self.conflicts = 0

    def _dependencies(self, step: Step) -> list[str]:
        ensure(
            all(p in self.status for p in step.needs), "unfinished dependency"
        )
        return [p for p in step.needs if self.status[p] != "committed"]

    def _dispatch(self, step: Step, data: Doc) -> None:
        fields(data, {"attempt", "versions", "sources"})
        ensure(step.key not in self.pending, "duplicate dispatch")
        ensure(self.remaining > 0, "attempt budget exhausted")
        ensure(
            len(self.pending) < self.plan.width, "parallelism limit exceeded"
        )
        attempt = integer(data["attempt"], 1, step.attempts)
        ensure(attempt == self.attempts[step.key] + 1, "attempt out of order")
        versions = self.world.snapshot(step).versions
        ensure(
            encode(versions) == encode(data["versions"]), "snapshot mismatch"
        )
        ensure(data["sources"] == self.world.sources(step), "source mismatch")
        self.attempts[step.key] = attempt
        self.pending[step.key] = Pending(versions, attempt)
        self.remaining -= 1

    def _outcome(self, step: Step, event: Event) -> None:
        if event.kind == "failure" and event.data.get("reason") == "budget":
            ensure(
                self.remaining == 0 and step.key not in self.pending,
                "spurious budget failure",
            )
            ensure(
                event.data == {"reason": "budget", "keys": []},
                "bad budget marker",
            )
            self.status[step.key] = "failed"
            return
        active = self.pending.pop(step.key, None)
        if active is None:
            raise Integrity("decision without a dispatch")
        changes = self.world.conflicts(active.versions)
        if event.kind == "commit":
            ensure(not changes, "stale commit")
            patch = obj(fields(event.data, {"patch"})["patch"])
            values = self.world.prepare(step, patch, 524288)
            self.world.publish(step, values)
            self.status[step.key] = "committed"
            return
        ensure(event.kind in {"failure", "retry"}, "invalid outcome")
        data = fields(event.data, {"reason", "keys"})
        reason = text(data["reason"])
        ensure(
            reason in {"timeout", "fault", "invalid", "conflict", "capacity"},
            "unknown rejection",
        )
        ensure(
            list(names(data["keys"])) == changes, "inconsistent conflict keys"
        )
        ensure(
            bool(changes) == (reason == "conflict"),
            "incorrect stale classification",
        )
        self.conflicts += int(bool(changes))
        expected = (
            active.attempt < step.attempts
            and self.remaining > 0
            and reason in {"timeout", "fault", "conflict"}
        )
        ensure((event.kind == "retry") == expected, "retry rule violation")
        if not expected:
            self.status[step.key] = "failed"

    def feed(self, event: Event) -> None:
        self.cursor.advance(event)
        if event.kind == "finish":
            fields(event.data, {"status", "state_hash"})
            ensure(
                not self.pending and len(self.status) == len(self.plan.steps),
                "unfinished work",
            )
            ensure(
                event.data["status"] == self.status, "terminal status mismatch"
            )
            ensure(
                event.data["state_hash"] == digest(self.world.export()),
                "terminal state mismatch",
            )
            return
        if event.step not in self.graph.steps or event.step in self.status:
            raise Integrity("unknown or terminal step")
        step = self.graph.steps[event.step]
        failed = self._dependencies(step)
        if event.kind == "blocked":
            ensure(
                bool(failed) and event.data == {"causes": failed},
                "invalid blockage",
            )
            self.status[step.key] = "blocked"
            return
        ensure(not failed, "work after failed prerequisite")
        if event.kind == "dispatch":
            self._dispatch(step, event.data)
        else:
            self._outcome(step, event)

    def result(self) -> Result:
        return Result(
            self.cursor.run,
            self.world.export(),
            dict(self.status),
            dict(self.attempts),
            self.conflicts,
        )


class Replay:
    def __init__(self, events: Sequence[Event], require_complete: bool = True):
        if not events:
            raise Integrity("empty trace")
        self.events = tuple(events)
        reader = self.reader(len(events))
        if require_complete and not reader.cursor.closed:
            raise Integrity("incomplete stream")
        self.closed = reader.cursor.closed
        self.plan = reader.plan
        self.graph = reader.graph
        self.final = reader.result()

    def reader(self, offset: int) -> Reader:
        integer(offset, 1, len(self.events))
        reader = Reader(self.events[0])
        for event in self.events[1:offset]:
            reader.feed(event)
        return reader

    def at(self, offset: int) -> Result:
        return self.reader(offset).result()

    def branch(
        self, offset: int, continuation: Plan, override: Doc | None = None
    ) -> Plan:
        if continuation.initial:
            raise Invalid("put branch changes in override")
        values = self.at(offset).state | clone(override or {})
        return Plan.parse(continuation.document() | {"initial": values})

    def history(self, key: str) -> list[tuple[int, str, object]]:
        output: list[tuple[int, str, object]] = []
        if key in self.plan.initial:
            output.append((1, "initial", self.plan.initial[key]))
        for event in self.events:
            if event.kind == "commit":
                patch = obj(event.data["patch"])
                if key in patch:
                    output.append((event.seq, event.step, patch[key]))
        return output
