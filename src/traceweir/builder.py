"""Convenience interface for explicit plans and namespaced subplans."""

from .codec import Doc, Invalid, clone, name
from .graph import Graph
from .model import Plan, Step


class Builder:
    def __init__(self, initial: Doc | None = None, width: int = 4):
        self.initial = clone(initial or {})
        self.width = width
        self._steps: dict[str, Step] = {}
        self._barrier: tuple[str, ...] = ()

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(self._steps)

    def add(
        self,
        identifier: str,
        tool: str,
        *,
        reads: tuple[str, ...] = (),
        writes: tuple[str, ...] = (),
        needs: tuple[str, ...] = (),
        args: Doc | None = None,
        attempts: int = 3,
        timeout_ms: int = 5000,
    ) -> "Builder":
        if name(identifier) in self._steps:
            raise Invalid("duplicate step")
        parents = tuple(dict.fromkeys(self._barrier + needs))
        candidate = Step(
            identifier,
            tool,
            reads,
            writes,
            parents,
            args or {},
            attempts,
            timeout_ms,
        )
        self._steps[identifier] = Step.parse(candidate.document())
        return self

    def barrier(self) -> "Builder":
        consumed = {k for step in self._steps.values() for k in step.needs}
        self._barrier = tuple(k for k in self.keys if k not in consumed)
        return self

    def assign(self, identifier: str, values: Doc) -> "Builder":
        return self.add(identifier, "assign", writes=tuple(values), args=values)

    def increment(
        self, identifier: str, key: str, delta: int = 1, attempts: int = 3
    ) -> "Builder":
        return self.add(
            identifier,
            "increment",
            reads=(key,),
            writes=(key,),
            args={"key": key, "delta": delta},
            attempts=attempts,
        )

    def append(self, identifier: str, key: str, value: object) -> "Builder":
        return self.add(
            identifier,
            "append",
            reads=(key,),
            writes=(key,),
            args={"key": key, "item": value},
        )

    def copy(self, identifier: str, source: str, target: str) -> "Builder":
        return self.add(
            identifier,
            "copy",
            reads=(source,),
            writes=(target,),
            args={"source": source, "target": target},
        )

    def check(self, identifier: str, expected: Doc) -> "Builder":
        return self.add(
            identifier, "assert", reads=tuple(expected), args=expected
        )

    def replace(
        self, identifier: str, key: str, old: str, new: str
    ) -> "Builder":
        return self.add(
            identifier,
            "replace",
            reads=(key,),
            writes=(key,),
            args={"key": key, "old": old, "new": new},
        )

    def extend(self, namespace: str, plan: Plan) -> "Builder":
        if plan.initial:
            raise Invalid("subplans must use shared initial state")
        prefix = name(namespace) + "."
        staged = self._steps.copy()
        for step in plan.steps:
            key = name(prefix + step.key)
            if key in staged:
                raise Invalid("subplan name collision")
            parents = (
                tuple(prefix + parent for parent in step.needs) or self._barrier
            )
            staged[key] = Step.parse(
                step.document() | {"id": key, "needs": list(parents)}
            )
        self._steps = staged
        return self

    def build(self) -> Plan:
        plan = Plan.parse(
            Plan(
                tuple(self._steps.values()), self.initial, self.width
            ).document()
        )
        Graph(plan)
        return plan


def select(plan: Plan, targets: list[str]) -> Plan:
    graph = Graph(plan)
    kept: set[str] = set()
    for key in targets:
        if key not in graph.steps:
            raise Invalid("unknown target")
        kept.update(graph.ancestors[key])
        kept.add(key)
    return Plan.parse(
        {
            "steps": [s.document() for s in plan.steps if s.key in kept],
            "initial": plan.initial,
            "width": plan.width,
        }
    )


def counter_plan(workers: int = 2) -> Plan:
    from .codec import integer

    count = integer(workers, 1, 32)
    builder = Builder({"counter": 0}, width=count)
    for index in range(count):
        builder.increment(f"worker_{index}", "counter", attempts=count)
    return builder.barrier().check("validate", {"counter": count}).build()
