from collections import deque
from dataclasses import dataclass

from .codec import Doc, Invalid, obj, text
from .replay import Replay


@dataclass(frozen=True, order=True)
class Edge:
    parent: str
    child: str
    kind: str
    key: str = ""

    def document(self) -> Doc:
        return {
            "parent": self.parent,
            "child": self.child,
            "kind": self.kind,
            "key": self.key,
        }


class Lineage:
    """Explain actual inputs, including the losing attempt of a stale write."""

    def __init__(self, replay: Replay):
        self.nodes = list(replay.graph.steps)
        self.edges: set[Edge] = set()
        self.step_order: dict[str, int] = {}
        self.attempt_sources: dict[str, list[dict[str, str]]] = {}
        self.last_writer: dict[str, str] = {}
        self.conflict_causes: dict[int, list[str]] = {}
        for step in replay.plan.steps:
            for parent in step.needs:
                self.edges.add(Edge(parent, step.key, "control"))
        for event in replay.events:
            if event.kind == "dispatch":
                sources = {
                    k: text(v) for k, v in obj(event.data["sources"]).items()
                }
                self.attempt_sources.setdefault(event.step, []).append(sources)
            if event.kind == "commit":
                self.step_order[event.step] = event.seq
                for key, parent in self.attempt_sources[event.step][-1].items():
                    self.edges.add(Edge(parent, event.step, "value", key))
                for key in obj(event.data["patch"]):
                    if key in self.last_writer:
                        self.edges.add(
                            Edge(
                                self.last_writer[key],
                                event.step,
                                "overwrite",
                                key,
                            )
                        )
                    self.last_writer[key] = event.step
            if event.data.get("reason") == "conflict":
                step = replay.graph.steps[event.step]
                self.conflict_causes[event.seq] = sorted(
                    {
                        self.last_writer[k]
                        for k in step.observed
                        if k in self.last_writer and k in list_keys(event.data)
                    }
                )
        self.parents: dict[str, set[str]] = {n: set() for n in self.nodes}
        self.children: dict[str, set[str]] = {n: set() for n in self.nodes}
        for edge in self.edges:
            self.parents[edge.child].add(edge.parent)
            self.children[edge.parent].add(edge.child)

    def _walk(self, start: str, forward: bool) -> dict[str, str]:
        if start not in self.parents:
            raise Invalid("no such step")
        queue = deque([start])
        via = {start: ""}
        adjacency = self.children if forward else self.parents
        while queue:
            current = queue.popleft()
            for nxt in sorted(adjacency[current]):
                if nxt not in via:
                    via[nxt] = current
                    queue.append(nxt)
        return via

    def path(self, start: str, end: str) -> list[str]:
        via = self._walk(start, True)
        if end not in via:
            return []
        route = [end]
        while route[-1] != start:
            route.append(via[route[-1]])
        return route[::-1]

    def upstream(self, step: str) -> list[str]:
        return [n for n in self._walk(step, False) if n != step]

    def affected(self, step: str) -> list[str]:
        return [n for n in self._walk(step, True) if n != step]

    def explain(self, step: str) -> Doc:
        ancestors = self.upstream(step)
        return {
            "step": step,
            "upstream": ancestors,
            "downstream": self.affected(step),
            "attempt_inputs": self.attempt_sources.get(step, []),
            "committed_at": self.step_order.get(step),
            "incoming": [
                e.document() for e in sorted(self.edges) if e.child == step
            ],
        }

    def render(self) -> str:
        output = []
        for edge in sorted(self.edges):
            label = edge.kind + (":" + edge.key if edge.key else "")
            output.append(f"{edge.parent} --{label}--> {edge.child}")
        return "\n".join(output)


def list_keys(data: Doc) -> set[str]:
    from .codec import names

    return set(names(data["keys"]))
