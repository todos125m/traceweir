import asyncio
import io
from dataclasses import replace
from pathlib import Path

import pytest

from traceweir.catalog import Catalog, Population, Sample
from traceweir.cli import main
from traceweir.codec import Invalid, decode, encode, obj
from traceweir.engine import Engine
from traceweir.grading import Obligation, Rubric
from traceweir.store import Store
from traceweir.suite import Scorecard, Suite

from .common import failed, recorded


def example(file: str) -> object:
    return decode(Path(f"examples/{file}.json").read_text())


def test_grading() -> None:
    trace = recorded()
    rubric = Rubric.parse(example("rubric"))
    grade = Rubric.parse(rubric.document()).grade(trace)
    assert grade.document()["accepted"]
    assert rubric.grade(failed()).failures
    origins = Obligation.parse(
        {"label": "f", "rule": "origins", "target": "leaf", "expected": ["bad"]}
    )
    assert origins.evaluate(failed()).accepted
    missing = Obligation("missing", "attempts_at_most", "missing", 1)
    assert not missing.evaluate(trace).accepted


@pytest.mark.parametrize(
    ("rule", "target", "expected"),
    [
        ("closed", "x", True),
        ("complete", "", 1),
        ("conflicts_at_most", "x", 1),
        ("status", "x", "ok"),
        ("events_at_least", "bad", 1),
        ("bogus", "x", 0),
    ],
)
def test_unknown_assertions(rule: str, target: str, expected: object) -> None:
    with pytest.raises(Invalid):
        Obligation.parse(
            {"rule": rule, "target": target, "expected": expected, "label": "x"}
        )


def test_suite() -> None:
    suite = Suite.parse(example("suite"))
    with Store() as store:
        result = asyncio.run(Suite.parse(suite.document()).run(Engine(store)))
        assert result.accepted and len(store.list_runs()) == 3
        assert result.summaries()["contended"]["distinct_states"] == 1
        assert result.document(True)["trials"]
        assert Catalog(store).profile()["completed"] == 3
    with pytest.raises(Invalid):
        Scorecard([])
    with pytest.raises(Invalid):
        Suite([])
    with pytest.raises(Invalid):
        Rubric([])
    with pytest.raises(Invalid):
        Suite([replace(suite.cases[0], trials=501)])


def test_catalog() -> None:
    with Store() as store:
        pop = Catalog(store).index()
        assert pop.document()["completion_rate"] is None
        with pytest.raises(Invalid):
            pop.metric("unavailable")
        store.restore(recorded().events)
        store.restore(recorded(run="partial").events[:2])
        cat = Catalog(store)
        assert len(list(cat.streams(completed_only=True))) == 1
        assert cat.index().outliers("attempts", 2) == ["run"]
        assert cat.profile()["reasons"] == {"conflict": 1}
        item = Sample.from_trace(recorded())
        different = replace(item, state_hash="other")
        assert Population([item, different]).drift()


@pytest.mark.parametrize(
    "action",
    [
        "show example",
        "show example --at 3",
        "graph example",
        "compare example example",
        "why example worker_1",
        "timeline example --step worker_1",
        "review example",
        "stats example",
        "matrix example",
        "dot example",
        "shape example",
        "schedule example",
        "resume-plan example --before validate",
        "resume-plan example --at 1",
        "recheck example --pure increment",
        "profile",
        "verify",
        "list",
        "debug example",
        "grade example examples/rubric.json",
        "suite examples/suite.json --details",
        "tools",
        "lint src/traceweir/codec.py",
        "plan examples/counter.json",
        "explore examples/counter.json",
        "run examples/counter.json --id another",
    ],
)
def test_commands(
    action: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    args = ["--db", str(tmp_path / "cli.db")]
    monkeypatch.setattr("sys.stdin", io.StringIO("quit\n"))
    assert main([*args, "demo", "--id", "example"]) == 0
    capsys.readouterr()
    assert main([*args, *action.split()]) == 0
    text = capsys.readouterr().out
    assert text.strip()
    if action == "show example --at 3":
        assert obj(decode(text))["state"] == {"counter": 0}


def test_database_commands(tmp_path: Path) -> None:
    db = tmp_path / "traces.db"
    args = ["--db", str(db)]
    assert main([*args, "demo", "--id", "demo"]) == 0
    archive = str(tmp_path / "trace.log")
    assert main([*args, "export", "demo", archive]) == 0
    assert main(["--db", ":memory:", "import", archive]) == 0
    assert main([*args, "backup", str(tmp_path / "backup.db")]) == 0
    continuation = tmp_path / "plan.json"
    continuation.write_text(
        encode({"steps": [{"id": "noop", "tool": "assert"}]})
    )
    assert main([*args, "branch", "demo", str(continuation), "--at", "1"]) == 0
    assert main([*args, "show", "missing"]) == 2
    assert main([*args, "recheck", "demo", "--pure", "zzz"]) == 2
    oversized = tmp_path / "invalid"
    oversized.write_bytes(b"x" * (2**20 + 1))
    assert main(["plan", str(oversized)]) == 2


def test_incomplete_report(tmp_path: Path) -> None:
    db = tmp_path / "partial.db"
    with Store(db) as store:
        store.restore(recorded().events[:3])
    assert main(["--db", str(db), "verify"]) == 0
