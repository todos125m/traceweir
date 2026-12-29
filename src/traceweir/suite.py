"""Run multiple independent plans against the same registry and compare outcomes."""

import asyncio
from collections import Counter
from dataclasses import dataclass

from .codec import Doc, Invalid, array, encode, fields, integer, name
from .engine import Engine
from .grading import Grade, Rubric
from .graph import Graph
from .model import Plan
from .replay import Replay


@dataclass(frozen=True)
class Case:
    key: str
    plan: Plan
    rubric: Rubric
    trials: int

    @classmethod
    def parse(cls, source: object) -> "Case":
        raw = fields(source, {"id", "plan", "checks"}, frozenset({"trials"}))
        plan = Plan.parse(raw["plan"])
        Graph(plan)
        return cls(
            name(raw["id"]),
            plan,
            Rubric.parse(raw["checks"]),
            integer(raw.get("trials", 1), 1, 100),
        )

    def document(self) -> Doc:
        return {
            "id": self.key,
            "plan": self.plan.document(),
            "checks": self.rubric.document(),
            "trials": self.trials,
        }


@dataclass(frozen=True)
class Trial:
    case: str
    index: int
    grade: Grade
    state_hash: str
    conflicts: int
    attempts: int

    def document(self) -> Doc:
        return {
            "case": self.case,
            "trial": self.index,
            "grade": self.grade.document(),
            "state_hash": self.state_hash,
            "conflicts": self.conflicts,
            "attempts": self.attempts,
        }


class Scorecard:
    def __init__(self, trials: list[Trial]):
        if not trials:
            raise Invalid("empty trial list")
        self.trials = tuple(trials)

    @property
    def accepted(self) -> bool:
        return all(t.grade.accepted for t in self.trials)

    def group(self) -> dict[str, list[Trial]]:
        by_case: dict[str, list[Trial]] = {}
        for t in self.trials:
            by_case.setdefault(t.case, []).append(t)
        return by_case

    def summaries(self) -> dict[str, Doc]:
        result: dict[str, Doc] = {}
        for key, group in self.group().items():
            passed = sum(t.grade.accepted for t in group)
            failures = Counter(f for t in group for f in t.grade.failures)
            states = {t.state_hash for t in group}
            result[key] = {
                "trials": len(group),
                "accepted": passed,
                "acceptance_rate": passed / len(group),
                "all_accepted": passed == len(group),
                "any_accepted": passed > 0,
                "distinct_states": len(states),
                "conflicts": sum(t.conflicts for t in group),
                "attempts": sum(t.attempts for t in group),
                "failures": dict(failures),
            }
        return result

    def document(self, details: bool = False) -> Doc:
        report: Doc = {"accepted": self.accepted, "cases": self.summaries()}
        if details:
            report["trials"] = [t.document() for t in self.trials]
        return report


class Suite:
    def __init__(self, cases: list[Case], parallel: int = 1):
        self.parallel = integer(parallel, 1, 16)
        self.cases = tuple(cases)
        if not cases or len({case.key for case in cases}) != len(cases):
            raise Invalid("distinct cases required")
        if sum(c.trials for c in cases) > 500:
            raise Invalid("too many trials")

    @classmethod
    def parse(cls, value: object) -> "Suite":
        raw = fields(value, {"cases"}, frozenset({"parallel"}))
        return cls(
            [Case.parse(c) for c in array(raw["cases"])],
            integer(raw.get("parallel", 1)),
        )

    def document(self) -> Doc:
        return {
            "parallel": self.parallel,
            "cases": [c.document() for c in self.cases],
        }

    def validate(self, engine: Engine) -> None:
        encode(self.document())
        for case in self.cases:
            engine.policy.check(case.plan)
            for step in case.plan.steps:
                engine.scheduler.tools.get(step.tool)

    async def one(self, engine: Engine, case: Case, index: int) -> Trial:
        from .codec import digest

        result = await engine.run(case.plan)
        replay = Replay(engine.store.read(result.run))
        return Trial(
            case.key,
            index,
            case.rubric.grade(replay),
            digest(replay.final.state),
            result.conflicts,
            sum(result.attempts.values()),
        )

    async def run(self, engine: Engine) -> Scorecard:
        self.validate(engine)
        results: list[Trial] = []
        jobs = [
            (case, index)
            for case in self.cases
            for index in range(1, case.trials + 1)
        ]
        for start in range(0, len(jobs), self.parallel):
            tasks: list[asyncio.Task[Trial]] = []
            async with asyncio.TaskGroup() as group:
                for case, index in jobs[start : start + self.parallel]:
                    tasks.append(
                        group.create_task(self.one(engine, case, index))
                    )
            results.extend(task.result() for task in tasks)
        return Scorecard(results)
