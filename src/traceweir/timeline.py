from collections import Counter
from dataclasses import dataclass

from .codec import Doc, Invalid, integer, obj, text
from .comparison import difference
from .events import KINDS, Event
from .replay import Replay


@dataclass(frozen=True)
class Query:
    step: str | None = None
    kind: str | None = None
    first: int = 1
    last: int | None = None
    reason: str | None = None

    def execute(self, replay: Replay) -> list[Event]:
        length = len(replay.events)
        lower = integer(self.first, 1, length)
        upper = integer(
            self.last if self.last is not None else length, lower, length
        )
        if self.kind is not None and self.kind not in KINDS:
            raise Invalid("unknown kind")
        if self.step is not None and self.step not in replay.graph.steps:
            raise Invalid("unknown step")
        result: list[Event] = []
        for event in replay.events[lower - 1 : upper]:
            if self.kind and event.kind != self.kind:
                continue
            if self.step and event.step != self.step:
                continue
            if self.reason and event.data.get("reason") != self.reason:
                continue
            result.append(event)
        return result


def headline(event: Event) -> str:
    detail = ""
    if event.kind == "dispatch":
        detail = f"attempt {event.data['attempt']}"
    if event.kind == "commit":
        detail = "writes " + ",".join(sorted(obj(event.data["patch"])))
    if "reason" in event.data:
        detail = text(event.data["reason"])
    return f"{event.seq:04d} {event.kind:<9} {event.step:<14} {detail}".rstrip()


def statistics(replay: Replay) -> Doc:
    kinds: Counter[str] = Counter()
    reasons: Counter[str] = Counter()
    tools: Counter[str] = Counter()
    retry: Counter[str] = Counter()
    peak = active = 0
    for event in replay.events:
        kinds[event.kind] += 1
        if event.kind == "dispatch":
            active += 1
            peak = max(active, peak)
            tools[replay.graph.steps[event.step].tool] += 1
        if (
            event.kind in {"commit", "retry", "failure"}
            and event.data.get("reason") != "budget"
        ):
            active -= 1
        if event.kind == "retry":
            retry[event.step] += 1
        if "reason" in event.data:
            reasons[text(event.data["reason"])] += 1
    return {
        "run": replay.final.run,
        "closed": replay.closed,
        "events": len(replay.events),
        "kinds": dict(kinds),
        "reasons": dict(reasons),
        "tools": dict(tools),
        "retries": dict(retry),
        "peak_inflight": peak,
        "remaining_inflight": active,
    }


class Timeline:
    def __init__(self, replay: Replay):
        self.replay = replay
        self.position = len(replay.events)
        self.stops: set[str] = {"failure", "retry", "blocked"}

    @property
    def current(self) -> Event:
        return self.replay.events[self.position - 1]

    def seek(self, value: int) -> str:
        self.position = integer(value, 1, len(self.replay.events))
        return headline(self.current)

    def move(self, delta: int) -> str:
        index = max(1, min(len(self.replay.events), self.position + delta))
        return self.seek(index)

    def jump(self, reverse: bool = False) -> str:
        delta = -1 if reverse else 1
        cursor = self.position + delta
        while 1 <= cursor <= len(self.replay.events):
            if self.replay.events[cursor - 1].kind in self.stops:
                return self.seek(cursor)
            cursor += delta
        return "no matching event"

    def window(self, radius: int = 3) -> list[str]:
        integer(radius, 0, 100)
        query = Query(
            first=max(1, self.position - radius),
            last=min(len(self.replay.events), self.position + radius),
        )
        return [
            ("> " if e.seq == self.position else "  ") + headline(e)
            for e in query.execute(self.replay)
        ]

    def changes(self, other: int) -> Doc:
        left = self.replay.at(other)
        right = self.replay.at(self.position)
        return difference(left.state, right.state).document()
