import asyncio
import json
from pathlib import Path

import pytest

from adapters.coding import CodingSession
from traceweir.codec import Doc, Invalid
from traceweir.workspace import Workspace
from traceweir_batch import Job, execute, prepare, schema


def job(base: Path, goal: str = "edit", data: str = "shared\n") -> Job:
    base.mkdir()
    (base / "a").write_text(data, encoding="utf-8")
    ws = Workspace(
        lambda p: base / p, lambda p: p == "protected", base / "journal.sqlite"
    )

    def check(_: set[str]) -> str:
        if (base / "a").read_text().strip() == "broken":
            return "ERROR build"
        return "checked"

    return Job(goal, CodingSession(ws, check))


def patch(value: str) -> Doc:
    return {
        "changes": [{"path": "a", "at": "1", "code": value}],
        "summary": "done",
    }


def test_independent_repairs_and_shared_reads(tmp_path: Path) -> None:
    jobs = {k: job(tmp_path / k) for k in ("a1", "b1", "c1")}
    repairs = []

    async def propose(msg: str, contract: Doc) -> str:
        assert msg.count("1 shared\n") == 1
        assert contract["required"] == list(jobs)
        assert "protected" in msg
        return json.dumps(
            {"a1": patch("ok"), "b1": patch("broken"), "c1": patch("final")}
        )

    async def repair(key: str, msg: str) -> str:
        assert key == "b1" and "1 broken" in msg and "1 final" not in msg
        repairs.append(key)
        return json.dumps(patch("fixed"))

    hist = asyncio.run(
        execute("make changes", jobs, ["a"], ["protected"], propose, repair)
    )
    assert [len(v) for v in hist.values()] == [1, 2, 1]
    assert repairs == ["b1"]
    assert [(tmp_path / k / "a").read_text().strip() for k in jobs] == [
        "ok",
        "fixed",
        "final",
    ]


def test_group_boundaries(tmp_path: Path) -> None:
    a = job(tmp_path / "one")
    b = job(tmp_path / "two", data="other")
    for group, paths, locked in [
        ({"x": a, "y": b}, ["a"], []),
        ({"x": a, "y": a}, ["a"], []),
        ({"x": a, "y": b}, [], []),
        ({"x": a, "y": b}, ["a"], ["not_locked"]),
    ]:
        with pytest.raises(Invalid):
            prepare("goal", group, paths, locked)
    with pytest.raises(Invalid):
        schema(["a", "a"])


def test_missing_job_rejects_every_change(tmp_path: Path) -> None:
    jobs = {k: job(tmp_path / k) for k in ("first", "second")}

    async def propose(msg: str, contract: Doc) -> str:
        return json.dumps({"first": patch("wrong")})

    async def repair(key: str, msg: str) -> str:
        raise AssertionError("unexpected repair")

    with pytest.raises(Invalid):
        asyncio.run(execute("edit", jobs, ["a"], [], propose, repair))
    assert all(
        (tmp_path / k / "a").read_text().strip() == "shared" for k in jobs
    )
