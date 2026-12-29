"""Emit a shareable shape report without raw names or state values."""

from dataclasses import dataclass

from .codec import Doc, integer, names, obj, text
from .events import Event
from .lineage import Lineage
from .replay import Replay
from .schedule_check import Schedule


@dataclass(frozen=True)
class Exposure:
    include_keys: bool = False
    include_tools: bool = False
    include_steps: bool = False


class Aliases:
    def __init__(self, prefix: str, visible: bool):
        self.prefix = prefix
        self.visible = visible
        self.mapping: dict[str, str] = {}

    def lookup(self, key: str) -> str:
        if self.visible:
            return key
        if key not in self.mapping:
            self.mapping[key] = f"{self.prefix}{len(self.mapping) + 1}"
        return self.mapping[key]

    def many(self, items: tuple[str, ...]) -> list[str]:
        return [self.lookup(k) for k in items]


class Diagnostics:
    """Identifier masking reduces disclosure. Structure can still identify a task."""

    def __init__(self, trace: Replay, exposure: Exposure | None = None):
        self.trace = trace
        settings = exposure or Exposure()
        self.steps = Aliases("s", settings.include_steps)
        self.tools = Aliases("t", settings.include_tools)
        self.keys = Aliases("k", settings.include_keys)
        for step in trace.plan.steps:
            self.steps.lookup(step.key)
            self.tools.lookup(step.tool)
            self.keys.many(step.observed)

    def nodes(self) -> list[Doc]:
        rows: list[Doc] = []
        for step in self.trace.plan.steps:
            rows.append(
                {
                    "id": self.steps.lookup(step.key),
                    "tool": self.tools.lookup(step.tool),
                    "reads": self.keys.many(step.reads),
                    "writes": self.keys.many(step.writes),
                    "needs": self.steps.many(step.needs),
                    "status": self.trace.final.status.get(step.key, "pending"),
                    "attempts": self.trace.final.attempts[step.key],
                }
            )
        return rows

    def event(self, event: Event) -> Doc:
        row: Doc = {"seq": event.seq, "kind": event.kind}
        if event.step:
            row["step"] = self.steps.lookup(event.step)
        if event.kind == "dispatch":
            row["attempt"] = integer(event.data["attempt"])
        if event.kind == "commit":
            row["keys"] = self.keys.many(
                tuple(sorted(obj(event.data["patch"])))
            )
        if event.kind in {"retry", "failure"}:
            row["reason"] = text(event.data["reason"])
            row["keys"] = self.keys.many(names(event.data["keys"]))
        if event.kind == "blocked":
            row["causes"] = self.steps.many(names(event.data["causes"]))
        return row

    def edges(self) -> list[Doc]:
        rows: list[Doc] = []
        for edge in sorted(Lineage(self.trace).edges):
            row: Doc = {
                "from": self.steps.lookup(edge.parent),
                "to": self.steps.lookup(edge.child),
                "kind": edge.kind,
            }
            if edge.key:
                row["key"] = self.keys.lookup(edge.key)
            rows.append(row)
        return rows

    def waves(self) -> list[Doc]:
        if not self.trace.closed:
            return []
        return [
            {
                "from": w.start,
                "through": w.stop,
                "active": self.steps.many(w.proposed),
                "discarded": self.steps.many(w.invalidated),
            }
            for w in Schedule(self.trace).waves
        ]

    def document(self) -> Doc:
        return {
            "format": "traceweir-shape/1",
            "closed": self.trace.closed,
            "nodes": self.nodes(),
            "edges": self.edges(),
            "waves": self.waves(),
            "events": [self.event(e) for e in self.trace.events],
        }
