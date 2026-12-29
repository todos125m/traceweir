import asyncio
import random

import pytest

from traceweir.archive import export_lines, parse_lines
from traceweir.builder import Builder
from traceweir.codec import Integrity
from traceweir.comparison import compare
from traceweir.engine import Engine
from traceweir.events import ROOT, Event
from traceweir.replay import Replay
from traceweir.schedule_check import Schedule
from traceweir.store import Store

from .common import recorded


def test_randomized_serial_oracle() -> None:
    async def check() -> None:
        rng = random.Random(2093)
        with Store() as store:
            engine = Engine(store)
            for _ in range(28):
                expected = {"a": 0, "b": 0, "c": 0}
                b = Builder(dict(expected), width=rng.randint(1, 6))
                for i in range(rng.randint(3, 10)):
                    key = rng.choice(list(expected))
                    delta = rng.randint(-20, 20)
                    expected[key] += delta
                    b.increment(f"job_{i}", key, delta, attempts=10)
                    if rng.randrange(3) == 0:
                        b.barrier()
                plan = b.build()
                result = await engine.run(plan)
                assert result.complete and result.state == expected
                trace = Replay(store.read(result.run))
                assert parse_lines(export_lines(trace)).final == result
                assert Schedule(trace).document()["accepted"] == len(plan.steps)

    asyncio.run(check())


def test_replay_never_invokes_handler() -> None:
    from traceweir.codec import Doc
    from traceweir.tools import Call, Registry

    invoked: list[str] = []

    async def stamp(call: Call) -> Doc:
        invoked.append(call.step)
        return {"n": len(invoked)}

    tools = Registry()
    tools.register("stamp", stamp)
    plan = Builder().add("first", "stamp", writes=("n",)).build()
    with Store() as store:
        result = asyncio.run(Engine(store, tools).run(plan))
        trace = Replay(store.read(result.run))
        for i in range(1, len(trace.events) + 1):
            assert trace.at(i).state == ({} if i < 3 else {"n": 1})
        assert invoked == ["first"]


def test_independent_schedule_validation() -> None:
    plan = (
        Builder().assign("first", {"a": 1}).assign("second", {"b": 2}).build()
    )
    original = recorded(plan)
    order = [0, 2, 1, 4, 3, 5]
    events: list[Event] = []
    previous = ROOT
    for i in order:
        source = original.events[i]
        event = Event.create(
            source.run,
            len(events) + 1,
            source.kind,
            source.step,
            source.data,
            previous,
        )
        events.append(event)
        previous = event.checksum
    reversed_trace = Replay(events)
    assert compare(original, reversed_trace)["same_state"]
    with pytest.raises(Integrity, match="selection"):
        Schedule(reversed_trace)
