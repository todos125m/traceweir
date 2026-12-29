import random

import pytest

from traceweir.builder import Builder, counter_plan, select
from traceweir.codec import (
    Invalid,
    array,
    clone,
    decode,
    digest,
    encode,
    fields,
    integer,
    name,
    names,
    obj,
)
from traceweir.explore import Explorer
from traceweir.graph import Graph
from traceweir.lint import inspect_python
from traceweir.model import Plan, Step
from traceweir.policy import CallWindow, Denied, Policy

from .common import recorded


@pytest.mark.parametrize(
    "raw",
    [
        "[",
        '{"x":1,"x":2}',
        "NaN",
        "-Infinity",
        "1e10000",
        "1" * 90,
        "[" * 40 + "]" * 40,
        '"\\ud800"',
        "null null",
    ],
)
def test_malformed(raw: str) -> None:
    with pytest.raises(Invalid):
        decode(raw)


def test_random_documents() -> None:
    rng = random.Random(858)
    for _ in range(500):
        raw = "".join(rng.choices('[]{}-,:0123tx "', k=rng.randrange(1, 30)))
        try:
            data = decode(raw)
        except Invalid:
            continue
        assert decode(encode(data)) == data


def test_canonical() -> None:
    assert digest({"b": 2, "a": 1}) == digest({"a": 1, "b": 2})
    assert digest(True) != digest(1)
    assert clone({"سلام": [None, "✨"]}) == {"سلام": [None, "✨"]}


@pytest.mark.parametrize(
    "value", [object(), {2: "x"}, [None] * 50001, "\udfff", 2**256]
)
def test_incompatible(value: object) -> None:
    with pytest.raises(Invalid):
        encode(value)


def test_limits() -> None:
    with pytest.raises(Invalid):
        decode("123", 2)
    with pytest.raises(Invalid):
        encode("ن", 3)
    with pytest.raises(Invalid):
        integer(True)
    with pytest.raises(Invalid):
        array(None)
    with pytest.raises(Invalid):
        obj(True)
    with pytest.raises(Invalid):
        fields({}, {"a"})
    with pytest.raises(Invalid):
        fields({"c": 2}, set())
    with pytest.raises(Invalid):
        names(["a", "a"])
    with pytest.raises(Invalid):
        name("x/y")
    with pytest.raises(Invalid):
        name(5)


@pytest.mark.parametrize(
    "raw",
    [
        {},
        {"steps": []},
        {"steps": [{"id": "x"}]},
        {"steps": [{"id": "x", "tool": "copy", "needs": ["x"]}]},
        {"steps": [{"id": "x", "tool": "copy", "needs": ["y"]}]},
        {"steps": [{"id": "x", "tool": "copy"}] * 2},
        {"steps": [{"id": "x", "tool": "copy", "timeout_ms": 0}]},
        {"steps": [{"id": "x", "tool": "copy", "attempts": 33}]},
    ],
)
def test_invalid_plans(raw: object) -> None:
    with pytest.raises(Invalid):
        Plan.parse(raw)


def test_cycle() -> None:
    b = Builder().add("a", "copy", needs=("b",)).add("b", "copy", needs=("a",))
    with pytest.raises(Invalid, match="cycle"):
        b.build()


def test_plan_graph() -> None:
    graph = Graph(counter_plan())
    assert graph.critical_path() == ["worker_0", "validate"]
    assert graph.descendants("worker_0") == ["validate"]
    assert graph.describe()["max_width"] == 2
    assert {h.kind for h in graph.hazards()} == {"read_write", "write_write"}
    assert (
        Graph(Builder().copy("a", "x", "y").build()).hazards()[0].kind
        == "unbound_read"
    )
    with pytest.raises(Invalid):
        graph.descendants("z")


def test_composition() -> None:
    nested = (
        Builder().increment("up", "n").barrier().copy("out", "n", "v").build()
    )
    b = Builder().assign("seed", {"n": 1}).barrier().extend("sub", nested)
    assert recorded(b.build()).final.state == {"n": 2, "v": 2}
    assert len(select(b.build(), ["sub.up"]).steps) == 2
    with pytest.raises(Invalid):
        select(b.build(), ["missing"])
    with pytest.raises(Invalid):
        b.extend("sub", nested)
    with pytest.raises(Invalid):
        b.extend("sub", counter_plan())
    with pytest.raises(Invalid):
        b.assign("seed", {})


def test_builtin_tools() -> None:
    plan = (
        Builder({"title": "a", "values": []})
        .replace("edit", "title", "a", "b")
        .append("log", "values", 3)
        .add(
            "merge",
            "merge",
            writes=("meta",),
            args={"key": "meta", "values": {"x": 1}},
        )
        .build()
    )
    assert recorded(plan).final.state == {
        "title": "b",
        "values": [3],
        "meta": {"x": 1},
    }
    assert not recorded(
        Builder({"t": "aa"}).replace("a", "t", "a", "x").build()
    ).final.complete
    assert not recorded(Builder().copy("c", "x", "y").build()).final.complete


def test_window() -> None:
    calls = CallWindow(1, 4, 2)
    assert calls.admit("x", {"a": 1}) == 1
    calls.admit("y", {})
    with pytest.raises(Denied, match="repeating"):
        calls.admit("x", {"a": 1})
    calls.admit("x", {"a": 1}, 1)
    calls.admit("x", {"a": 1})
    with pytest.raises(Denied, match="budget"):
        calls.admit("z", {})
    calls.reset()
    assert calls.used == 0
    with pytest.raises(Invalid):
        CallWindow(5, 8, 3)


def test_policy() -> None:
    for policy in (
        Policy(max_steps=1),
        Policy(allowed=frozenset()),
        Policy(writable=frozenset()),
    ):
        with pytest.raises(Denied):
            policy.check(counter_plan())
    with pytest.raises(Denied):
        Policy().patch(Step("x", "assign"), {"unknown": 1})


def test_exhaustive() -> None:
    checker = Explorer(counter_plan())
    assert checker.search().discarded > 0
    assert not checker.search().witness
    assert checker.search(False).witness[-1].stale == ("counter",)
    assert checker.comparison()["exhaustive"]
    assert checker.search(limit=2).truncated
    with pytest.raises(Invalid):
        Explorer(counter_plan(20))


def test_serial_orders() -> None:
    plan = Builder(width=1).increment("a", "x").increment("b", "x").build()
    assert not Explorer(plan).search(False).witness


def test_review() -> None:
    code = """import time as clock
from random import randint as draw
async def edit(call, args=[]):
    global x
    while True:
        clock.sleep(1)
    draw(1,4)
    call.inputs.update({})
    asyncio.create_task(edit(call))
    print('oops')
    try:
        return 4
    except BaseException:
        return 5
    def inner():
        nonlocal local
        return local
"""
    findings = inspect_python(code)
    assert {f.document()["rule"] for f in findings} == {
        "TW101",
        "TW201",
        "TW202",
        "TW203",
        "TW204",
        "TW205",
        "TW206",
        "TW301",
        "TW302",
        "TW401",
        "TW402",
        "TW501",
    }
    assert not inspect_python(
        "async def f():\n while True:\n  await sleep(1)\n  break"
    )
    with pytest.raises(Invalid):
        inspect_python("???")
    with pytest.raises(Invalid):
        inspect_python("#" * 512001)
