import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from adapters.coding import CodingSession
from traceweir.codec import Invalid
from traceweir.compact import SCHEMA
from traceweir.workspace import Workspace
from traceweir_single import (
    OPTIONAL,
    ROLE,
    SingleTask,
    codex_args,
    require_change,
)
from traceweir_single.cli import Codex, request


def test_isolated_inputs(tmp_path: Path) -> None:
    def resolve(name: str) -> Path:
        assert name == "unit"
        return tmp_path / name

    src = resolve("unit")
    src.write_text("alpha")
    first = SingleTask.prepare("one", resolve, ["unit"] * 2, ["z", "b", "z"])
    src.write_text("bravo")
    second = SingleTask.prepare("two", resolve, ["unit"])
    assert first.prompt.count("1 alpha") == 1
    assert '["b","z"]' in first.prompt
    assert "ORIGINAL lines" in second.prompt
    assert "alpha" not in second.prompt and "bravo" in second.prompt
    assert first.snapshot.revisions != second.snapshot.revisions
    assert "read-only files" not in second.prompt
    with pytest.raises(Invalid):
        SingleTask.prepare("two", resolve, ["unit"], limit=1)


@pytest.mark.parametrize(
    "task,files,locked",
    [
        ("", ["a"], []),
        ("t", [], []),
        ("t", ["a"], ["a"]),
        ("t", ["a"], [""]),
        ("t", ["a"], ["a\nb"]),
        ("t", ["a"], ["b\0"]),
    ],
)
def test_invalid_inputs(task: str, files: list[str], locked: list[str]) -> None:
    with pytest.raises(Invalid):
        SingleTask.prepare(task, Path, files, locked)


def test_temporary_profile(tmp_path: Path) -> None:
    args = codex_args(tmp_path, "test-model")
    assert "skills.include_instructions=false" in args
    assert "skills.max_context_tokens=1" in args
    assert "skills.bundled.enabled=false" in args
    assert args[args.index("--sandbox") + 1] == "read-only"
    assert args[args.index("--approvals-reviewer") + 1] == "auto-review"
    assert {
        "--ephemeral",
        "--ignore-user-config",
        "--no-subagents",
        "--no-read-memories",
    } <= set(args)
    assert args[args.index("-m") + 1] == "test-model"
    assert args[args.index("--effort") + 1] == "low"
    assert [
        args[i + 1] for i, k in enumerate(args) if k == "--disable"
    ] == list(OPTIONAL)
    assert (tmp_path / "role.md").read_text() == ROLE
    assert (
        json.loads(Path(args[args.index("--output-schema") + 1]).read_text())
        == SCHEMA
    )
    with pytest.raises(FileExistsError):
        codex_args(tmp_path, "again")


def test_only_retry_on_error(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.write_text("one\n")

    def resolve(name: str) -> Path:
        if name not in {"src", "locked"}:
            raise Invalid("unknown path")
        return tmp_path / name

    ws = Workspace(resolve, lambda p: p == "locked", tmp_path / "journal")
    session = CodingSession(
        ws, lambda changed: "OK" if changed == {"src"} else "ERROR"
    )
    task = SingleTask.prepare("replace", resolve, ["src"], ["locked"])
    sent: list[str] = []

    async def ask(prompt: str) -> str:
        sent.append(prompt)
        path, at = ("locked", "new") if len(sent) == 1 else ("src", "1")
        return json.dumps(
            {
                "changes": [{"path": path, "at": at, "code": "two"}],
                "summary": "edit",
            }
        )

    runs = asyncio.run(task.run(session, ask))
    assert sent[0] == task.prompt
    assert len(sent) == 2 and "Redo the rejected batch" in sent[1]
    assert [t.applied for t in runs] == [False, True]
    assert not (tmp_path / "locked").exists()
    assert src.read_text() == "two\n"


def test_records_all_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    locations: list[Path] = []

    def fake(
        args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        folder = Path(kwargs["cwd"])
        locations.append(folder)
        assert args[0] == "local" and args[-1] == "-"
        assert (folder / "role.md").is_file()
        lines = [
            "non-json CLI text",
            json.dumps({"type": "thread.started"}),
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": "fallback"},
                }
            ),
        ]
        for n in [7, 13]:
            lines.append(
                json.dumps(
                    {"type": "turn.completed", "usage": {"input_tokens": n}}
                )
            )
        if kwargs["input"] == "file":
            Path(args[-2]).write_text("file answer", encoding="utf-8-sig")
        return subprocess.CompletedProcess(args, 0, "\n".join(lines), "")

    monkeypatch.setattr(subprocess, "run", fake)
    metrics = request("local", "test", "file")
    assert metrics["response"] == "file answer" and metrics["exit"] == 0
    assert metrics["usage_events"] == [
        {"input_tokens": 7},
        {"input_tokens": 13},
    ]
    assert metrics["events"][0]["type"] == "agent_message"
    assert asyncio.run(Codex("local", "test")("no file")) == "fallback"
    assert len(set(locations)) == 2 and not any(p.exists() for p in locations)


@pytest.mark.parametrize("rc", [0, 1])
def test_fail_closed_on_missing_usage_or_cli_failure(
    monkeypatch: pytest.MonkeyPatch, rc: int
) -> None:
    def fake(
        args: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[str]:
        result = (
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 2}})
            if rc
            else ""
        )
        return subprocess.CompletedProcess(args, rc, result, "failed")

    monkeypatch.setattr(subprocess, "run", fake)
    with pytest.raises(RuntimeError, match="Codex proposal failed"):
        request("local", "test", "prompt")


def test_require_change_build_failure_first() -> None:
    with pytest.raises(Invalid):
        require_change(lambda _: "OK", bool, " ")
    checked = require_change(lambda _: "ERROR builder", bool, "missing")
    assert checked(set()) == "ERROR builder"


def test_require_change_calls_with_private_set() -> None:
    changed = {"a"}

    def build(files: set[str]) -> str:
        files.add("test")
        return "OK"

    checked = require_change(build, lambda name: name == "test", "add test")
    assert checked(changed) == "ERROR add test"
    assert changed == {"a"}
    assert checked({"a", "test"}) == "OK"


def test_missing_test_requests_repair_and_rechecks_tree(tmp_path: Path) -> None:
    (tmp_path / "example").write_text("initial")

    def resolve(path: str) -> Path:
        if path not in {"example", "test"}:
            raise Invalid("unexpected")
        return tmp_path / path

    calls: list[str] = []
    replies = iter([("example", "1", "updated"), ("test", "new", "regression")])

    async def generate(prompt: str) -> str:
        calls.append(prompt)
        path, at, code = next(replies)
        return json.dumps(
            {
                "summary": "changes",
                "changes": [{"path": path, "at": at, "code": code}],
            }
        )

    ws = Workspace(resolve, lambda _: False, tmp_path / "journal")
    check = require_change(
        lambda _: "OK",
        lambda name: (
            name == "test" and resolve(name).read_text().strip() == "regression"
        ),
        "add a test",
    )
    task = SingleTask.prepare("edit", resolve, ["example"])
    runs = asyncio.run(task.run(CodingSession(ws, check), generate))
    assert len(runs) == 2 and all(t.applied for t in runs)
    assert runs[0].status.startswith("ERROR edits saved.")
    assert "add a test" in calls[1] and "1 updated" in calls[1]
    assert runs[1].status == "Edits saved. OK"
