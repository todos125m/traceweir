"""Turn an execution cut into an explicit remediation proposal."""

from dataclasses import dataclass

from .codec import Doc, Invalid, clone, name
from .graph import Graph
from .lineage import Lineage
from .model import Plan, Step
from .replay import Replay


@dataclass(frozen=True)
class Boundary:
    step: str
    satisfied: tuple[str, ...]
    pending: tuple[str, ...]
    supplied: tuple[str, ...]

    def document(self) -> Doc:
        return {
            "step": self.step,
            "previous": list(self.satisfied),
            "dependencies": list(self.pending),
            "initial_reads": list(self.supplied),
        }


@dataclass(frozen=True)
class Recovery:
    source: str
    offset: int
    continuation: Plan
    boundaries: tuple[Boundary, ...]

    def document(self) -> Doc:
        return {
            "source": self.source,
            "offset": self.offset,
            "plan": self.continuation.document(),
            "boundaries": [b.document() for b in self.boundaries],
        }


class RecoveryPlanner:
    def __init__(self, trace: Replay):
        self.trace = trace

    def resume(
        self,
        offset: int,
        edits: Doc | None = None,
        replacements: dict[str, Step] | None = None,
    ) -> Recovery:
        reader = self.trace.reader(offset)
        if reader.pending:
            raise Invalid("choose a cut without in-flight work")
        completed = {
            key for key, value in reader.status.items() if value == "committed"
        }
        pending = set(self.trace.graph.steps) - completed
        if not pending:
            raise Invalid("no work to resume")
        changes = replacements or {}
        if not set(changes).issubset(pending):
            raise Invalid("only pending steps can be replaced")
        values = reader.world.export() | clone(edits or {})
        for key in values:
            name(key)
        steps: list[Step] = []
        boundaries: list[Boundary] = []
        for original in self.trace.plan.steps:
            if original.key in completed:
                continue
            step = changes.get(original.key, original)
            if original.key != step.key or original.needs != step.needs:
                raise Invalid("replacement must preserve id and dependencies")
            satisfied = tuple(k for k in step.needs if k in completed)
            needs = tuple(k for k in step.needs if k in pending)
            provided = tuple(k for k in step.reads if k in values)
            boundaries.append(Boundary(step.key, satisfied, needs, provided))
            steps.append(Step.parse(step.document() | {"needs": list(needs)}))
        plan = Plan.parse(
            Plan(tuple(steps), values, self.trace.plan.width).document()
        )
        Graph(plan)
        return Recovery(self.trace.final.run, offset, plan, tuple(boundaries))

    def earliest_fault(self) -> int | None:
        for event in self.trace.events:
            if event.kind in {"failure", "blocked"}:
                return event.seq
        return None

    def quiet_cuts(self) -> list[int]:
        active: set[str] = set()
        result: list[int] = []
        for event in self.trace.events:
            if event.kind == "dispatch":
                active.add(event.step)
            if event.kind in {"failure", "commit", "retry"}:
                active.discard(event.step)
            if not active:
                result.append(event.seq)
        return result

    def rewind(self, step: str) -> Recovery:
        positions = [e.seq for e in self.trace.events if e.step == step]
        if not positions:
            raise Invalid("step has no recorded activity")
        cut = max(n for n in self.quiet_cuts() if n < positions[0])
        return self.resume(cut)

    def impact(self, changed: set[str]) -> Doc:
        affected: set[str] = set()
        line = Lineage(self.trace)
        for step in self.trace.plan.steps:
            if changed.intersection(step.reads):
                affected.add(step.key)
                affected.update(line.affected(step.key))
        writes = {
            k
            for s in self.trace.plan.steps
            if s.key in affected
            for k in s.writes
        }
        return {
            "keys": sorted(changed),
            "reconsider": sorted(affected),
            "possible_changes": sorted(writes),
        }

    def repair(self, changes: dict[str, Step]) -> Recovery:
        if not self.trace.closed:
            raise Invalid("use resume for an interrupted trace")
        return self.resume(len(self.trace.events), replacements=changes)
