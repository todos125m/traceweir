from uuid import uuid4

from opentelemetry.trace import Tracer

from .codec import Invalid, digest, name
from .graph import Graph
from .model import Plan, Result, Step
from .policy import Policy
from .scheduler import Job, Proposal, Scheduler
from .state import World
from .store import Store, Writer
from .tools import Registry, builtin


class Execution:
    """The commit lane is synchronous. Await only while proposals are private."""

    def __init__(self, run: str, plan: Plan, store: Store, policy: Policy):
        self.run = run
        self.plan = plan
        self.graph = Graph(plan)
        self.world = World(plan.initial)
        self.policy = policy
        self.writer = Writer(store, run)
        self.status: dict[str, str] = {}
        self.counts = {step.key: 0 for step in plan.steps}
        self.remaining = policy.max_attempts
        self.conflicts = 0

    def dispatch(self, step: Step) -> Job | None:
        failed = [k for k in step.needs if self.status[k] != "committed"]
        if failed:
            self.writer.send("blocked", step.key, causes=failed)
            self.status[step.key] = "blocked"
            return None
        if self.remaining == 0:
            self.writer.send("failure", step.key, reason="budget", keys=[])
            self.status[step.key] = "failed"
            return None
        self.remaining -= 1
        self.counts[step.key] += 1
        job = Job(step, self.counts[step.key], self.world.snapshot(step))
        self.writer.send(
            "dispatch",
            step.key,
            attempt=job.attempt,
            versions=job.snapshot.versions,
            sources=self.world.sources(step),
        )
        return job

    def reject(self, job: Job, reason: str, keys: list[str]) -> None:
        retry = (
            reason in {"conflict", "timeout", "fault"}
            and job.attempt < job.step.attempts
            and self.remaining > 0
        )
        self.writer.send(
            "retry" if retry else "failure",
            job.step.key,
            reason=reason,
            keys=keys,
        )
        if not retry:
            self.status[job.step.key] = "failed"

    def consume(self, proposal: Proposal) -> None:
        job = proposal.job
        step = job.step
        stale = self.world.conflicts(job.snapshot.versions)
        if stale:
            self.conflicts += 1
            self.reject(job, "conflict", stale)
            return
        if proposal.error:
            self.reject(job, proposal.error, [])
            return
        try:
            prepared = self.world.prepare(
                step, proposal.patch, self.policy.state_bytes
            )
        except Invalid:
            self.reject(job, "capacity", [])
            return
        self.writer.send("commit", step.key, patch=proposal.patch)
        self.world.publish(step, prepared)
        self.status[step.key] = "committed"

    async def execute(self, scheduler: Scheduler) -> Result:
        self.writer.send(
            "start", plan=self.plan.document(), budget=self.policy.max_attempts
        )
        while len(self.status) < len(self.plan.steps):
            ready = self.graph.ready(self.status)
            jobs = [
                j for step in ready if (j := self.dispatch(step)) is not None
            ]
            for result in await scheduler.wave(jobs):
                self.consume(result)
        state = self.world.export()
        self.writer.send("finish", status=self.status, state_hash=digest(state))
        return Result(self.run, state, self.status, self.counts, self.conflicts)


class Engine:
    def __init__(
        self,
        store: Store,
        tools: Registry | None = None,
        policy: Policy | None = None,
        tracer: Tracer | None = None,
    ):
        self.store = store
        self.policy = policy or Policy()
        self.scheduler = Scheduler(tools or builtin(), self.policy, tracer)

    async def run(self, plan: Plan, run: str | None = None) -> Result:
        frozen = Plan.parse(plan.document())
        self.policy.check(frozen)
        for step in frozen.steps:
            self.scheduler.tools.get(step.tool)
        run_id = name(run) if run is not None else "r_" + uuid4().hex
        instance = Execution(run_id, frozen, self.store, self.policy)
        return await instance.execute(self.scheduler)
