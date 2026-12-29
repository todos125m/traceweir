"""Offline aggregation by tool, outcome and logical workload."""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from .codec import Doc, Invalid, digest, integer, text
from .replay import Replay
from .review import Review
from .store import Store
from .timeline import statistics


@dataclass(frozen=True)
class Sample:
    run: str
    plan_hash: str
    state_hash: str
    closed: bool
    complete: bool
    attempts: int
    conflicts: int
    failures: int
    blocked: int
    events: int
    peak: int

    @classmethod
    def from_trace(cls, trace: Replay) -> "Sample":
        result = trace.final
        counts = Counter(result.status.values())
        return cls(
            result.run,
            digest(trace.plan.document()),
            digest(result.state),
            trace.closed,
            trace.closed and result.complete,
            sum(result.attempts.values()),
            result.conflicts,
            counts["failed"],
            counts["blocked"],
            len(trace.events),
            integer(statistics(trace)["peak_inflight"]),
        )

    def document(self) -> Doc:
        return {
            "run": self.run,
            "plan_hash": self.plan_hash,
            "state_hash": self.state_hash,
            "closed": self.closed,
            "complete": self.complete,
            "attempts": self.attempts,
            "conflicts": self.conflicts,
            "failed": self.failures,
            "blocked": self.blocked,
            "events": self.events,
            "peak": self.peak,
        }


@dataclass
class Population:
    samples: list[Sample] = field(default_factory=list)

    def metric(self, key: str) -> list[int]:
        if key not in {
            "attempts",
            "conflicts",
            "failed",
            "blocked",
            "events",
            "peak",
        }:
            raise Invalid("unsupported metric")
        return [integer(s.document()[key]) for s in self.samples]

    def distribution(self, key: str) -> Doc:
        values = sorted(self.metric(key))
        if not values:
            return {"n": 0}
        n = len(values)
        return {
            "n": n,
            "min": values[0],
            "max": values[-1],
            "sum": sum(values),
            "mean": sum(values) / n,
            "p50": values[(n - 1) // 2],
            "p99": values[(99 * n - 1) // 100],
        }

    def outliers(self, key: str, minimum: int) -> list[str]:
        threshold = integer(minimum)
        return [
            s.run
            for s, v in zip(self.samples, self.metric(key), strict=True)
            if v >= threshold
        ]

    def drift(self) -> dict[str, list[str]]:
        states: dict[str, set[str]] = {}
        for sample in self.samples:
            if sample.closed:
                states.setdefault(sample.plan_hash, set()).add(
                    sample.state_hash
                )
        return {
            key: sorted(values)
            for key, values in states.items()
            if len(values) > 1
        }

    def document(self) -> Doc:
        total = len(self.samples)
        complete = sum(s.complete for s in self.samples)
        return {
            "runs": total,
            "closed": sum(s.closed for s in self.samples),
            "completed": complete,
            "completion_rate": complete / total if total else None,
            "metrics": {
                k: self.distribution(k)
                for k in (
                    "events",
                    "attempts",
                    "failed",
                    "blocked",
                    "conflicts",
                    "peak",
                )
            },
            "state_drift": self.drift(),
        }


class Catalog:
    def __init__(self, store: Store):
        self.store = store

    def streams(
        self, limit: int = 1000, completed_only: bool = False
    ) -> Iterator[Replay]:
        integer(limit, 1, 100000)
        visited = 0
        while visited < limit:
            heads = self.store.list_runs(min(100, limit - visited), visited)
            if not heads:
                break
            for head in heads:
                if not completed_only or head.finished:
                    yield Replay(self.store.read(head.run), False)
            visited += len(heads)

    def index(self, limit: int = 1000) -> Population:
        return Population(
            [Sample.from_trace(view) for view in self.streams(limit)]
        )

    def profile(self, limit: int = 1000) -> Doc:
        tools: dict[str, Counter[str]] = {}
        problems: Counter[str] = Counter()
        samples: list[Sample] = []
        for trace in self.streams(limit):
            samples.append(Sample.from_trace(trace))
            for tool, signals in Review(trace).tool_stats().items():
                tools.setdefault(tool, Counter()).update(signals)
            for event in trace.events:
                if "reason" in event.data:
                    problems[text(event.data["reason"])] += 1
        return Population(samples).document() | {
            "tools": {t: dict(c) for t, c in tools.items()},
            "reasons": dict(problems),
        }
