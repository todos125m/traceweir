"""Operator commands that consume verified streams or grade whole suites."""

import argparse
import asyncio
from pathlib import Path

from .catalog import Catalog
from .codec import MAX_BYTES, Doc, Invalid, decode, encode
from .diagnostics import Diagnostics
from .engine import Engine
from .grading import Rubric
from .recheck import Recheck
from .recovery import RecoveryPlanner
from .replay import Replay
from .report import Matrix, dot
from .schedule_check import Schedule
from .store import Store
from .suite import Suite
from .tools import builtin

EXTRA = {
    "grade": "check the obligations in a rubric file",
    "suite": "execute a collection of graded plans",
    "profile": "aggregate counts across stored runs",
    "matrix": "render one column per execution wave",
    "dot": "export causal edges as Graphviz DOT",
    "shape": "omit payloads and mask state identifiers",
    "schedule": "verify the deterministic ordering contract",
    "resume-plan": "generate a proposed continuation, without invoking tools",
    "recheck": "invoke selected pure built-ins to detect result drift",
}


def configure(key: str, sub: argparse.ArgumentParser) -> None:
    if key not in {"suite", "profile"}:
        sub.add_argument("run")
    if key in {"suite", "grade"}:
        sub.add_argument("path", type=Path)
    if key == "suite":
        sub.add_argument("--details", action="store_true")
    if key == "profile":
        sub.add_argument("--limit", type=int, default=1000)
    if key == "resume-plan":
        group = sub.add_mutually_exclusive_group(required=True)
        group.add_argument("--before")
        group.add_argument("--at", type=int)
    if key == "recheck":
        sub.add_argument("--pure", action="append", required=True)


def read_config(path: Path) -> object:
    with path.open("rb") as source:
        return decode(source.read(MAX_BYTES + 1).decode("utf-8"))


def inspect_view(view: Replay, args: argparse.Namespace) -> str:
    if args.action == "matrix":
        return Matrix(view).render()
    if args.action == "dot":
        return dot(view)
    if args.action == "shape":
        return encode(Diagnostics(view).document())
    if args.action == "schedule":
        return encode(Schedule(view).document())
    planner = RecoveryPlanner(view)
    recovery = (
        planner.rewind(args.before) if args.before else planner.resume(args.at)
    )
    return encode(recovery.document())


def execute_extra(store: Store, args: argparse.Namespace) -> tuple[int, str]:
    if args.action == "profile":
        profile = Catalog(store).profile(args.limit)
        return 0, encode(profile)
    if args.action == "suite":
        suite = Suite.parse(read_config(args.path))
        score = asyncio.run(suite.run(Engine(store)))
        return int(not score.accepted), encode(score.document(args.details))
    view = Replay(store.read(args.run), False)
    if args.action == "grade":
        rubric = Rubric.parse(read_config(args.path))
        grade = rubric.grade(view)
        return int(not grade.accepted), encode(grade.document())
    if args.action == "recheck":
        registry = builtin()
        pure = frozenset(args.pure)
        if not pure.issubset(registry.names()):
            raise Invalid("expected built-in tool names")
        runner = Recheck(view, registry, pure)
        results = asyncio.run(runner.run())
        failed = any(r.outcome not in {"match", "excluded"} for r in results)
        report: Doc = {
            "checked": sum(r.outcome != "excluded" for r in results),
            "results": [r.document() for r in results],
        }
        return int(failed), encode(report)
    return 0, inspect_view(view, args)
