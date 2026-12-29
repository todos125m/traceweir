import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest

from traceweir.builder import Builder, counter_plan
from traceweir.codec import Doc, Integrity, Invalid
from traceweir.engine import Engine
from traceweir.events import ROOT, Cursor, Event
from traceweir.model import Step
from traceweir.policy import Policy
from traceweir.replay import Replay
from traceweir.schedule_check import Schedule
from traceweir.state import World
from traceweir.store import Collision, Store
from traceweir.tools import Call, Registry, builtin

from .common import failed, recorded


def test_overlapping_updates() -> None:
    view = recorded(counter_plan(12))
    assert view.final.state == {"counter": 12}
    assert view.final.conflicts == 66
    assert view.final.attempts["worker_11"] == 12
    assert view.final.complete
    assert Schedule(view).document()["peak_width"] == 12


def test_read_isolation() -> None:
    tools = Registry()

    async def mutate(call: Call) -> Doc:
        payload = call.inputs["deep"]
        assert isinstance(payload, list)
        payload.append(True)
        call.args["secret"] = "changed"
        return {"size": len(payload)}

    tools.register("mutate", mutate)
    with pytest.raises(Invalid):
        tools.register("mutate", mutate)
    with pytest.raises(Invalid):
        tools.get("unknown")
    plan = (
        Builder({"deep": []})
        .add("job", "mutate", reads=("deep",), writes=("size",))
        .build()
    )
    with Store() as store:
        result = asyncio.run(Engine(store, tools).run(plan))
        assert result.state == {"deep": [], "size": 1}
        assert not plan.steps[0].args
        assert Replay(store.read(result.run)).final == result


def test_invalid_proposal() -> None:
    plan = (
        Builder()
        .add("bad", "assign", args={"x": 1}, writes=("y",))
        .barrier()
        .assign("child", {"z": 5})
        .build()
    )
    result = recorded(plan).final
    assert result.status == {"bad": "failed", "child": "blocked"}
    assert result.state == {}


def test_fault_retry() -> None:
    async def unstable(call: Call) -> Doc:
        if call.attempt == 1:
            raise RuntimeError("must stay private")
        return {"done": True}

    tools = Registry()
    tools.register("transient", unstable)
    with Store() as store:
        result = asyncio.run(
            Engine(store, tools).run(
                Builder().add("work", "transient", writes=("done",)).build()
            )
        )
        assert result.complete and result.attempts["work"] == 2
        assert "must stay private" not in repr(store.read(result.run))


def test_timeout() -> None:
    async def forever(call: Call) -> Doc:
        while True:
            call.inputs["yielded"] = True
            await asyncio.sleep(0)

    tools = Registry()
    tools.register("stuck", forever)
    with Store() as store:
        result = asyncio.run(
            Engine(store, tools).run(
                Builder().add("loop", "stuck", timeout_ms=3, attempts=2).build()
            )
        )
        assert not result.complete and result.attempts["loop"] == 2
        assert (
            Replay(store.read(result.run)).events[-2].data["reason"]
            == "timeout"
        )


def test_cancellation() -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        async def paused(call: Call) -> Doc:
            started.set()
            await asyncio.sleep(60)
            return {}

        tools = Registry()
        tools.register("paused", paused)
        with Store() as store:
            task = asyncio.create_task(
                Engine(store, tools).run(
                    Builder().add("sleep", "paused").build(), "cancel"
                )
            )
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            records = store.read("cancel")
            with pytest.raises(Integrity):
                Replay(records)
            assert not Replay(records, False).closed

    asyncio.run(scenario())


def test_limits() -> None:
    with Store() as store:
        result = asyncio.run(
            Engine(store, policy=Policy(max_attempts=1)).run(counter_plan())
        )
        assert (
            result.status["worker_1"] == "failed"
            and result.status["validate"] == "blocked"
        )
        assert (
            Schedule(Replay(store.read(result.run))).document()["admissions"]
            == 1
        )
        too_big = Builder().assign("fill", {"x": "123456789"}).build()
        fail = asyncio.run(
            Engine(store, policy=Policy(state_bytes=5)).run(too_big)
        )
        assert not fail.complete and not fail.state
        assert (
            Replay(store.read(fail.run)).events[-2].data["reason"] == "capacity"
        )


def test_stale_retry_limit() -> None:
    plan = (
        Builder()
        .increment("one", "n")
        .increment("two", "n", attempts=1)
        .build()
    )
    result = recorded(plan).final
    assert (
        result.conflicts == 1 and result.state["n"] == 1 and not result.complete
    )


def test_snapshot_order() -> None:
    async def scenario() -> None:
        release = asyncio.Event()

        async def worker(call: Call) -> Doc:
            if call.step == "slow":
                await release.wait()
            else:
                release.set()
            return {"value": call.step}

        tools = Registry()
        tools.register("stamp", worker)
        plan = (
            Builder()
            .add("slow", "stamp", writes=("value",))
            .add("fast", "stamp", writes=("value",))
            .build()
        )
        with Store() as store:
            result = await asyncio.wait_for(Engine(store, tools).run(plan), 2)
            assert (
                result.state["value"] == "fast" and result.attempts["fast"] == 2
            )

    asyncio.run(scenario())


def test_parallel_runs() -> None:
    async def batch() -> None:
        with Store() as store:
            engine = Engine(store)
            results = await asyncio.gather(
                *(engine.run(counter_plan(3)) for _ in range(20))
            )
            assert len({r.run for r in results}) == 20
            assert all(
                Replay(store.read(r.run)).final == r and r.complete
                for r in results
            )

    asyncio.run(batch())


def test_sqlite_contention(tmp_path: Path) -> None:
    file = tmp_path / "stress.sqlite"
    with Store(file) as store:

        def submit(_: int) -> bool:
            with Store(file) as contender:
                try:
                    contender.append("race", 0, "start", "", {})
                    return True
                except Collision:
                    return False

        with ThreadPoolExecutor(max_workers=6) as pool:
            assert sum(pool.map(submit, range(24))) == 1
        assert store.head("race").length == 1
        assert store.database_check() == ["ok"]


def test_rollback() -> None:
    with Store() as db:
        with pytest.raises(Invalid):
            db.append("invalid", 0, "commit", "x", {})
        assert not db.list_runs()
        with pytest.raises(Collision):
            db.append("x", 1, "finish", "", {})
        with pytest.raises(Invalid):
            db.head("x")
        with pytest.raises(Integrity):
            db.restore([])
        rows = recorded().events
        with pytest.raises(Integrity):
            db.restore([rows[0], rows[2]])
        assert db.list_runs() == []
        assert db.restore(rows).finished
        with pytest.raises(Collision):
            db.restore(rows)
        with pytest.raises(Collision):
            db.append("run", len(rows), "finish", "", {})


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE events SET step='other' WHERE seq=2",
        "UPDATE streams SET length=99",
        "UPDATE events SET record=replace(record,'counter','tampered') WHERE seq=1",
        "DELETE FROM events WHERE seq=3",
    ],
)
def test_storage_corruption(tmp_path: Path, statement: str) -> None:
    file = tmp_path / "evidence.sqlite"
    with Store(file) as store:
        store.restore(recorded().events)
        raw = sqlite3.connect(file)
        raw.execute(statement)
        raw.commit()
        raw.close()
        with pytest.raises(Integrity):
            store.read("run")


def test_chain_mutations() -> None:
    first = recorded().events[0]
    for changed in (
        replace(first, prev="bad"),
        replace(first, data={}),
        replace(first, run="alt"),
    ):
        with pytest.raises(Integrity):
            Cursor("run").advance(changed)
    with pytest.raises(Integrity):
        Event.create("x", 1, "unknown", "", {}, ROOT)
    with pytest.raises(Integrity):
        Event.create("x", 1, "start", "foo", {}, ROOT)
    with pytest.raises(Integrity):
        Replay([])
    with pytest.raises(Invalid):
        World({}).prepare(Step("a", "b"), {"z": 3}, 100)
    row = failed().events[-1]
    cursor = Cursor("run")
    cursor.closed = True
    with pytest.raises(Integrity):
        cursor.advance(row)


def test_semantic_rewrite() -> None:
    rows = recorded().events
    mutated = Event.create(
        "run",
        2,
        "dispatch",
        "worker_0",
        rows[1].data | {"versions": {"counter": 10}},
        rows[0].checksum,
    )
    with pytest.raises(Integrity, match="snapshot"):
        Replay([rows[0], mutated])
    with pytest.raises(Integrity):
        Replay(
            [
                rows[0],
                Event.create(
                    "run",
                    2,
                    "commit",
                    "worker_1",
                    {"patch": {}},
                    rows[0].checksum,
                ),
            ]
        )
    with pytest.raises(Integrity):
        Replay(
            [
                rows[0],
                Event.create(
                    "run", 2, "commit", "unseen", {}, rows[0].checksum
                ),
            ]
        )
    assert builtin().names() == sorted(builtin().names())
