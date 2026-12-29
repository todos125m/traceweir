import asyncio
from dataclasses import dataclass

from opentelemetry import trace
from opentelemetry.trace import StatusCode, Tracer

from .codec import Doc, Invalid, clone
from .model import Step
from .policy import Policy
from .state import Snapshot
from .tools import Call, Registry


@dataclass(frozen=True)
class Job:
    step: Step
    attempt: int
    snapshot: Snapshot


@dataclass(frozen=True)
class Proposal:
    job: Job
    patch: Doc
    error: str = ""


class Scheduler:
    def __init__(
        self, registry: Registry, policy: Policy, tracer: Tracer | None = None
    ):
        self.tools = registry.copy()
        self.policy = policy
        self.tracer = tracer or trace.get_tracer("traceweir.scheduler")

    async def evaluate(self, job: Job) -> Proposal:
        step = job.step
        call = Call(
            step.key, job.attempt, job.snapshot.values, clone(step.args)
        )
        tool = self.tools.get(step.tool)
        with self.tracer.start_as_current_span(
            "traceweir.attempt",
            record_exception=False,
            set_status_on_exception=False,
        ) as span:
            span.set_attribute("traceweir.step", step.key)
            span.set_attribute("traceweir.tool", step.tool)
            span.set_attribute("traceweir.attempt", job.attempt)
            try:
                async with asyncio.timeout(step.timeout_ms / 1000):
                    raw = await tool(call)
                result = Proposal(job, clone(self.policy.patch(step, raw)))
            except TimeoutError:
                result = Proposal(job, {}, "timeout")
            except Invalid:
                result = Proposal(job, {}, "invalid")
            except Exception:
                result = Proposal(job, {}, "fault")
            span.set_attribute("traceweir.outcome", result.error or "proposed")
            span.set_status(StatusCode.ERROR if result.error else StatusCode.OK)
            return result

    async def wave(self, jobs: list[Job]) -> list[Proposal]:
        tasks: list[asyncio.Task[Proposal]] = []
        async with asyncio.TaskGroup() as group:
            for job in jobs:
                tasks.append(
                    group.create_task(self.evaluate(job), name=job.step.key)
                )
        return [task.result() for task in tasks]
