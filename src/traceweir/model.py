from dataclasses import dataclass, field

from .codec import (
    Doc,
    Invalid,
    array,
    clone,
    decode,
    encode,
    fields,
    integer,
    name,
    names,
    obj,
)


@dataclass(frozen=True, slots=True)
class Step:
    key: str
    tool: str
    reads: tuple[str, ...] = ()
    writes: tuple[str, ...] = ()
    needs: tuple[str, ...] = ()
    args: Doc = field(default_factory=dict)
    attempts: int = 3
    timeout_ms: int = 5000

    @property
    def observed(self) -> tuple[str, ...]:
        return tuple(sorted(set(self.reads) | set(self.writes)))

    @classmethod
    def parse(cls, raw: object) -> "Step":
        data = fields(
            raw,
            {"id", "tool"},
            frozenset(
                {"reads", "writes", "needs", "args", "attempts", "timeout_ms"}
            ),
        )
        key = name(data["id"])
        needs = names(data.get("needs", []))
        if key in needs:
            raise Invalid("step depends on itself")
        return cls(
            key,
            name(data["tool"]),
            names(data.get("reads", [])),
            names(data.get("writes", [])),
            needs,
            clone(obj(data.get("args", {}))),
            integer(data.get("attempts", 3), 1, 32),
            integer(data.get("timeout_ms", 5000), 1, 300000),
        )

    def document(self) -> Doc:
        return {
            "id": self.key,
            "tool": self.tool,
            "reads": list(self.reads),
            "writes": list(self.writes),
            "needs": list(self.needs),
            "args": self.args,
            "attempts": self.attempts,
            "timeout_ms": self.timeout_ms,
        }


@dataclass(frozen=True, slots=True)
class Plan:
    steps: tuple[Step, ...]
    initial: Doc = field(default_factory=dict)
    width: int = 4

    @classmethod
    def parse(cls, raw: object) -> "Plan":
        data = fields(raw, {"steps"}, frozenset({"initial", "width"}))
        steps = array(data["steps"])
        if not 1 <= len(steps) <= 512:
            raise Invalid("plan requires 1..512 steps")
        parsed = tuple(Step.parse(s) for s in steps)
        keys = {s.key for s in parsed}
        if len(keys) != len(parsed):
            raise Invalid("duplicate step id")
        for step in parsed:
            if not keys.issuperset(step.needs):
                raise Invalid("unknown dependency")
        initial = clone(obj(data.get("initial", {})))
        for key in initial:
            name(key)
        plan = cls(parsed, initial, integer(data.get("width", 4), 1, 64))
        encode(plan.document(), 524288)
        return plan

    @classmethod
    def loads(cls, raw: str) -> "Plan":
        return cls.parse(decode(raw))

    def document(self) -> Doc:
        return {
            "steps": [step.document() for step in self.steps],
            "initial": self.initial,
            "width": self.width,
        }


@dataclass(frozen=True, slots=True)
class Result:
    run: str
    state: Doc
    status: dict[str, str]
    attempts: dict[str, int]
    conflicts: int

    @property
    def complete(self) -> bool:
        return len(self.status) == len(self.attempts) and all(
            s == "committed" for s in self.status.values()
        )

    def document(self) -> Doc:
        return {
            "run": self.run,
            "state": self.state,
            "status": self.status,
            "attempts": self.attempts,
            "conflicts": self.conflicts,
            "complete": self.complete,
        }
