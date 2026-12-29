import asyncio
from io import StringIO
from pathlib import Path

import pytest

from traceweir.archive import (
    bounded_lines,
    export_file,
    export_lines,
    import_file,
    parse_lines,
)
from traceweir.builder import Builder
from traceweir.codec import Doc, Integrity, Invalid, encode
from traceweir.comparison import apply_edits, compare, difference, reconcile
from traceweir.console import Console
from traceweir.diagnostics import Diagnostics, Exposure
from traceweir.lineage import Lineage
from traceweir.model import Step
from traceweir.recheck import Recheck
from traceweir.recovery import RecoveryPlanner
from traceweir.replay import Replay
from traceweir.report import Matrix, dot
from traceweir.review import Review, Thresholds
from traceweir.schedule_check import Schedule
from traceweir.store import Store
from traceweir.timeline import Query, Timeline, statistics
from traceweir.tools import Call, Registry, builtin

from .common import failed, recorded


def test_archive_roundtrip(tmp_path: Path) -> None:
    trace = recorded()
    file = tmp_path / "data.jsonl"
    with Store() as source, Store() as target:
        source.restore(trace.events)
        assert export_file(source, "run", file) == file.stat().st_size
        assert import_file(target, file).finished
        assert target.read("run") == list(trace.events)
        with pytest.raises(FileExistsError):
            export_file(source, "run", file)
        with pytest.raises(Invalid):
            list(bounded_lines(file, 10))


def test_truncated_archive() -> None:
    lines = list(export_lines(recorded()))
    for seq in (
        [],
        lines[:-1],
        lines + lines[-1:],
        [lines[0].replace("traceweir/1", "bad"), *lines[1:]],
        [lines[0].replace('"complete":true', '"complete":false'), *lines[1:]],
    ):
        with pytest.raises(Integrity):
            parse_lines(seq)


def test_bad_encoding(tmp_path: Path) -> None:
    p = tmp_path / "archive"
    for data in (b"no newline", b"\xff\n"):
        p.write_bytes(data)
        with pytest.raises(Invalid):
            list(bounded_lines(p, 1000))


def test_compare() -> None:
    a = recorded()
    b = recorded(run="same")
    assert compare(a, b)["first_divergence"] is None
    assert compare(a, failed())["first_divergence"] == 1
    assert difference({"x": 1, "y": 2}, {"x": True, "z": 3}).document() == {
        "added": ["z"],
        "removed": ["y"],
        "updated": ["x"],
    }
    values, conflicts = reconcile(
        {"x": 1, "z": 2}, {"x": 2, "y": 3}, {"x": 5, "z": 2}
    )
    assert conflicts == ["x"] and values == {"x": 1, "y": 3}
    assert reconcile({}, {}, {"new": 1}) == ({"new": 1}, [])
    with pytest.raises(Invalid):
        apply_edits({}, {"x": 1}, ["x"])


def test_lineage() -> None:
    view = recorded()
    line = Lineage(view)
    assert line.path("worker_0", "validate") == ["worker_0", "validate"]
    assert not line.path("validate", "worker_1")
    assert line.conflict_causes == {5: ["worker_0"]}
    assert line.explain("worker_1")["upstream"] == ["worker_0"]
    with pytest.raises(Invalid):
        line.upstream("absent")
    assert line.affected("worker_0") and "overwrite" in line.render()
    assert view.history("counter") == [
        (1, "initial", 0),
        (4, "worker_0", 1),
        (7, "worker_1", 2),
    ]


def test_trace_review() -> None:
    trace = failed()
    review = Review(trace)
    assert review.fault_tree()["leaf"] == ["bad"]
    assert review.document()["alerts"]
    hot = Review(recorded(), Thresholds(2, 1, 1, 1))
    assert {a.rule for a in hot.alerts()} == {
        "attempt_pressure",
        "large_patch",
        "hot_key",
        "large_fanout",
    }
    assert hot.key_stats()["counter"]["writes"] == 2
    assert hot.tool_stats()["increment"]["conflict"] == 1


def test_time_travel() -> None:
    trace = recorded()
    at = Timeline(trace)
    assert "retry" in at.jump(True)
    assert "counter" in str(at.changes(1))
    assert at.jump() == "no matching event"
    assert "start" in at.move(-50)
    assert "finish" in at.move(500)
    assert len(Query(kind="retry", reason="conflict").execute(trace)) == 1
    assert not Query(step="validate", reason="fault").execute(trace)
    for q in (Query(kind="other"), Query(step="other"), Query(first=0)):
        with pytest.raises(Invalid):
            q.execute(trace)
    assert statistics(trace)["remaining_inflight"] == 0


def test_console() -> None:
    shell = Console(recorded())
    for cmd in [
        "where",
        "go 3",
        "pending",
        "next",
        "back",
        "continue",
        "reverse",
        "break commit",
        "continue",
        "record",
        "go 10",
        "state",
        "graph",
        "edges",
        "why worker_1",
        "history counter",
        "diff 1",
        "find validate",
        "alerts",
        "stats",
        "help",
    ]:
        assert shell.dispatch(cmd)
    for bad in ["unknown", "go -1", "next now", "diff", "break nonsense"]:
        with pytest.raises(Invalid):
            shell.dispatch(bad)
    output = StringIO()
    shell.run(StringIO("\ninvalid\nquit\n"), output)
    assert "error" in output.getvalue() and shell.done
    Console(recorded()).run(StringIO(), StringIO())


def test_recovery() -> None:
    trace = recorded()
    planner = RecoveryPlanner(trace)
    assert planner.earliest_fault() is None
    assert planner.impact({"counter"})["possible_changes"] == ["counter"]
    with pytest.raises(Invalid):
        planner.resume(3)
    with pytest.raises(Invalid):
        planner.resume(10)
    with pytest.raises(Invalid):
        planner.rewind("unknown")
    assert planner.rewind("validate").continuation.initial == {"counter": 2}
    with pytest.raises(Invalid):
        planner.resume(5, replacements={"worker_0": Step("x", "y")})
    with pytest.raises(Invalid):
        planner.resume(5, replacements={"worker_1": Step("x", "y")})
    assert recorded(planner.resume(5).continuation).final.complete
    broken = RecoveryPlanner(failed())
    assert broken.earliest_fault() == 3
    repair = broken.repair(
        {"bad": Step("bad", "assert", ("a",), args={"a": 1})}
    )
    assert repair.document()["boundaries"]
    assert recorded(repair.continuation).final.complete
    partial = RecoveryPlanner(Replay(trace.events[:3], False))
    with pytest.raises(Invalid):
        partial.repair({})
    assert (
        trace.branch(1, Builder().assign("x", {}).build(), {"y": 1}).initial[
            "y"
        ]
        == 1
    )
    with pytest.raises(Invalid):
        trace.branch(1, trace.plan)


def test_recheck() -> None:
    trace = recorded()
    result = asyncio.run(
        Recheck(trace, builtin(), frozenset({"increment"})).run()
    )
    assert [r.document()["outcome"] for r in result] == [
        "match",
        "match",
        "excluded",
    ]
    with pytest.raises(Invalid):
        asyncio.run(Recheck(trace, builtin(), frozenset()).run())

    async def wrong(call: Call) -> Doc:
        if call.step == "worker_1":
            raise Invalid("regression")
        return {"counter": 100}

    tools = Registry()
    tools.register("increment", wrong)
    replayed = asyncio.run(
        Recheck(trace, tools, frozenset({"increment"})).run()
    )
    assert replayed[0].keys == ("counter",) and replayed[1].outcome == "invalid"


def test_shape_and_schedule() -> None:
    trace = recorded()
    shape = encode(Diagnostics(trace).document())
    assert (
        "counter" not in shape
        and "worker_0" not in shape
        and "increment" not in shape
    )
    assert "counter" in encode(
        Diagnostics(trace, Exposure(True, True, True)).document()
    )
    assert Diagnostics(failed()).document()["waves"]
    assert Schedule(trace).activity("worker_1") == [1, 2]
    assert Schedule(trace).at(4).accepted == ("worker_0",)
    with pytest.raises(Integrity):
        Schedule(trace).at(1)
    partial = Replay(trace.events[:3], False)
    assert not Diagnostics(partial).waves()
    with pytest.raises(Integrity):
        Schedule(partial)
    assert Matrix(trace).document()["cells"] and "~" in Matrix(trace).render()
    assert "!" in Matrix(failed()).render() and "digraph" in dot(trace)
