import asyncio
import json
from pathlib import Path

import pytest

from adapters.coding import CodingSession
from traceweir.codec import Invalid
from traceweir.compact import Bundle
from traceweir.compact.driver import Turn, solve
from traceweir.editing import Edit
from traceweir.workspace import Workspace


def payload(*ops: tuple[str, str, str]) -> str:
    return json.dumps(
        {
            "summary": "Changes ready. Validate them.",
            "changes": [{"path": p, "at": a, "code": c} for p, a, c in ops],
        }
    )


def sample(root: Path) -> tuple[Bundle, Workspace]:
    (root / "a").write_bytes(b"one\r\ntwo\r\nthree\r\nlast")

    def resolve(path: str) -> Path:
        if path not in ("a", "b", "c"):
            raise Invalid("unknown")
        return root / path

    return Bundle(resolve, ["a", "a"]), Workspace(
        resolve, lambda name: name == "c", root / "db"
    )


def test_batch_has_original_coordinates_and_stable_order(
    tmp_path: Path,
) -> None:
    bundle, _ = sample(tmp_path)
    assert bundle.prompt.endswith("--- a\n1 one\n2 two\n3 three\n4 last\n")
    p = bundle.expand(
        payload(
            ("a", "end", "tail"),
            ("a", "2-3", "TWO"),
            ("a", "+2", "A"),
            ("a", "+2", "B"),
            ("a", "1", ""),
            ("b", "new", "created"),
        )
    )
    assert p.operations == 6
    assert p.edits == (
        Edit("a", "one\ntwo\nthree\nlast", "A\nB\nTWO\nlast\ntail\n"),
        Edit("b", "", "created\n"),
    )


@pytest.mark.parametrize(
    "ops",
    [
        [("a", "0", "x")],
        [("a", "4-3", "x")],
        [("a", "+1-3", "x")],
        [("a", "5", "x")],
        [("a", "2-3", "x"), ("a", "3", "y")],
        [("a", "2-3", "x"), ("a", "+3", "y")],
        [("x", "3", "y")],
        [("a", "new", "x")],
        [("b", "new", "")],
        [("b", "new", "x"), ("b", "new", "x")],
        [("a", "1", "one")],
        [("a", "end", "\x00")],
        [],
    ],
)
def test_unsafe_or_empty_batch_rejected(
    tmp_path: Path, ops: list[tuple[str, str, str]]
) -> None:
    with pytest.raises(Invalid):
        sample(tmp_path)[0].expand(payload(*ops))


def test_budget_and_path(tmp_path: Path) -> None:
    _, ws = sample(tmp_path)
    for names, limit in [(["a"], 2), (["a"], 22), (["\n"], 100)]:
        with pytest.raises(Invalid):
            Bundle(ws.resolve, names, limit)


def test_repair_after_rejection_and_after_build_failure(tmp_path: Path) -> None:
    b, ws = sample(tmp_path)
    calls: list[str] = []
    reports: list[Turn] = []
    outputs = iter(
        [
            "bad",
            payload(("a", "2", "X"), ("b", "new", "added")),
            payload(("a", "2", "Y"), ("b", "1", "corrected")),
        ]
    )

    def check(_: set[str]) -> str:
        if (tmp_path / "b").read_text().strip() == "added":
            return "ERROR incomplete"
        return "OK"

    async def ask(prompt: str) -> str:
        calls.append(prompt)
        return next(outputs)

    results = asyncio.run(
        solve("edit", b, CodingSession(ws, check), ask, on_turn=reports.append)
    )
    assert reports == results
    assert [r.applied for r in results] == [False, True, True]
    assert "Redo the rejected batch" in calls[1]
    assert "Repair the saved edits" in calls[2] and "1 added" in calls[2]
    assert (tmp_path / "b").read_text() == "corrected\n"


def test_cannot_write_locked_target_even_with_new_marker(
    tmp_path: Path,
) -> None:
    b, ws = sample(tmp_path)

    async def ask(_: str) -> str:
        return payload(("c", "new", "restricted"))

    results = asyncio.run(
        solve("edit", b, CodingSession(ws, lambda _: "OK"), ask, max_turns=2)
    )
    assert len(results) == 2 and not any(r.applied for r in results)
    assert not (tmp_path / "c").exists()


def test_host_refuses_a_stale_response(tmp_path: Path) -> None:
    b, ws = sample(tmp_path)

    async def ask(_: str) -> str:
        (tmp_path / "a").write_bytes(b"modified")
        return payload(("a", "1", "x"))

    results = asyncio.run(
        solve("edit", b, CodingSession(ws, lambda _: "OK"), ask, max_turns=1)
    )
    assert "stale" in results[0].status
    assert (tmp_path / "a").read_bytes() == b"modified"
