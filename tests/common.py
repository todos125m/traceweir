import asyncio

from traceweir.builder import Builder, counter_plan
from traceweir.engine import Engine
from traceweir.model import Plan
from traceweir.replay import Replay
from traceweir.store import Store


def recorded(plan: Plan | None = None, run: str = "run") -> Replay:
    with Store() as store:
        result = asyncio.run(Engine(store).run(plan or counter_plan(), run))
        replay = Replay(store.read(run))
        assert replay.final == result
        return replay


def failed() -> Replay:
    return recorded(
        Builder({"a": 1})
        .check("bad", {"a": 2})
        .barrier()
        .assign("child", {"b": 1})
        .barrier()
        .copy("leaf", "b", "c")
        .build()
    )
