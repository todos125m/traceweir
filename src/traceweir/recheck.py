"""Opt-in drift detection. Only invoke tools the caller explicitly identifies as pure."""

from dataclasses import dataclass

from .codec import Doc, Invalid, clone, encode, integer, obj
from .comparison import difference
from .model import Step
from .policy import Policy
from .replay import Replay
from .scheduler import Job, Scheduler
from .state import World
from .tools import Registry


@dataclass(frozen=True)
class Drift:
    step: str
    offset: int
    outcome: str
    keys: tuple[str, ...]

    def document(self) -> Doc:
        return {
            "step": self.step,
            "offset": self.offset,
            "outcome": self.outcome,
            "keys": list(self.keys),
        }


class Recheck:
    def __init__(
        self,
        trace: Replay,
        registry: Registry,
        allow: frozenset[str],
        policy: Policy | None = None,
    ):
        self.trace = trace
        self.allow = allow
        self.scheduler = Scheduler(registry, policy or Policy())

    def _authorized(self, step: Step) -> bool:
        if step.tool not in self.allow:
            return False
        self.scheduler.tools.get(step.tool)
        return True

    async def _evaluate(self, job: Job, expected: Doc, seq: int) -> Drift:
        if not self._authorized(job.step):
            return Drift(job.step.key, seq, "excluded", ())
        proposal = await self.scheduler.evaluate(job)
        if proposal.error:
            return Drift(job.step.key, seq, proposal.error, ())
        delta = difference(expected, proposal.patch)
        keys = tuple(sorted(delta.added + delta.removed + delta.updated))
        return Drift(job.step.key, seq, "drift" if keys else "match", keys)

    async def run(self) -> list[Drift]:
        self.scheduler.policy.check(self.trace.plan)
        if not self.allow:
            raise Invalid("supply explicitly pure tool names")
        recorded = World(self.trace.plan.initial)
        proposed: dict[str, Job] = {}
        findings: list[Drift] = []
        for event in self.trace.events:
            if event.kind in {"start", "finish", "blocked"}:
                continue
            step = self.trace.graph.steps[event.step]
            if event.kind == "dispatch":
                proposed[event.step] = Job(
                    step,
                    integer(event.data["attempt"]),
                    recorded.snapshot(step),
                )
            elif event.kind == "commit":
                patch = clone(obj(event.data["patch"]))
                result = await self._evaluate(
                    proposed.pop(event.step), patch, event.seq
                )
                findings.append(result)
                recorded.publish(step, recorded.prepare(step, patch, 524288))
            else:
                proposed.pop(event.step, None)
        if encode(recorded.export()) != encode(self.trace.final.state):
            raise Invalid("recorded state diverged during recheck")
        return findings
