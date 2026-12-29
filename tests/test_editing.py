import asyncio
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent

from adapters.coding import CodingSession, install
from traceweir import workspace
from traceweir.codec import Doc, Invalid
from traceweir.editing import (
    Edit,
    apply_group,
    compile_edits,
    stage,
    validate_batch,
)
from traceweir.replay import Replay
from traceweir.store import Store
from traceweir.workspace import Workspace, context


def editor(tmp_path: Path) -> Workspace:
    return Workspace(
        lambda name: tmp_path / name,
        lambda name: name == "locked",
        tmp_path / "journal.sqlite",
    )


@pytest.mark.parametrize(
    ("old", "new", "before", "reason"),
    [
        ("a", "b", "aaa", "ambiguous"),
        ("aa", "b", "aaa", "ambiguous"),
        ("x", "z", "abc", "no match"),
        ("x", "z", None, "no match"),
        ("", "z", "", "exists"),
        ("", "z", "existing", "exists"),
    ],
)
def test_exact_edits(
    old: str, new: str, before: str | None, reason: str
) -> None:
    with pytest.raises(Invalid, match=reason):
        apply_group(before, [{"index": 2, "old": old, "new": new}])


def test_file_grouping() -> None:
    edits = [
        Edit("a", "cat", "dog"),
        Edit("b", "", "A"),
        Edit("a", "dog", "cat!"),
        Edit("b", "A", "B"),
    ]
    with Store() as store:
        batch = asyncio.run(stage(store, {"a": "cat\r\n", "b": None}, edits))
        assert batch.files == {"a": "cat!\n", "b": "B"}
        assert batch.result.attempts == {"file0": 1, "file1": 1}
        assert not batch.result.conflicts
        assert (
            validate_batch(Replay(store.read(batch.result.run))) == batch.files
        )
    with pytest.raises(Invalid, match="not authorized"):
        compile_edits({}, edits)


def test_32_changes_one_dispatch() -> None:
    with Store() as store:
        ops = [Edit("p", f"<{i}>", f"<{i + 1}>") for i in range(32)]
        batch = asyncio.run(stage(store, {"p": "<0>"}, ops))
        assert batch.files["p"] == "<32>"
        assert batch.result.attempts == {"file0": 1}
        with pytest.raises(Invalid):
            compile_edits({"p": "<0>"}, ops + [ops[0]])


def test_rejected_batch_is_not_written(tmp_path: Path) -> None:
    host = editor(tmp_path)
    (tmp_path / "a").write_text("cat")
    with pytest.raises(Invalid, match="edit 2"):
        asyncio.run(host.edit([Edit("new", "", "X"), Edit("a", "dog", "Y")]))
    assert not (tmp_path / "new").exists()
    assert (tmp_path / "a").read_text() == "cat"
    with pytest.raises(Invalid, match="read-only"):
        asyncio.run(host.edit([Edit("locked", "", "X")]))


def test_prefetch_is_bounded_and_stale_safe(tmp_path: Path) -> None:
    host = editor(tmp_path)
    (tmp_path / "a").write_text("123" * 60)
    b = tmp_path / "b"
    b.write_bytes("یک".encode())
    data, stamps = context(host.resolve, ["a", "b", "b"], 10)
    assert data == "--- b\nیک" and list(stamps) == ["b"]
    host.seen.update(stamps)
    b.write_bytes("یک 2".encode())
    with pytest.raises(Invalid, match="stale"):
        asyncio.run(host.edit([Edit("b", "2", "3")]))
    assert "2" in host.read(["b"])
    asyncio.run(host.edit([Edit("b", "2", "3")]))
    assert "3" in host.read(["b"])
    with pytest.raises(Invalid, match="unknown"):
        host.read(["missing"])


def test_checkout_refuses_aliases_and_directories(tmp_path: Path) -> None:
    host = Workspace(
        lambda _: tmp_path / "same", lambda _: False, tmp_path / "db"
    )
    with pytest.raises(Invalid, match="spelling"):
        asyncio.run(host.edit([Edit("a", "", "X"), Edit("b", "", "X")]))
    with pytest.raises(Invalid, match="regular file"):
        editor(tmp_path).read(["."])


def test_rollback_of_replaced_and_created_files(tmp_path: Path) -> None:
    host = editor(tmp_path)
    real = workspace._swap
    (tmp_path / "a").write_bytes(b"old")

    def flaky(file: Path, data: bytes) -> None:
        if file.name == "fail":
            raise OSError("write failed")
        real(file, data)

    with patch.object(workspace, "_swap", flaky), pytest.raises(OSError):
        asyncio.run(
            host.edit(
                [
                    Edit("a", "old", "new"),
                    Edit("b", "", "Z"),
                    Edit("fail", "", "Z"),
                ]
            )
        )
    assert (tmp_path / "a").read_bytes() == b"old"
    assert not (tmp_path / "b").exists()


def test_parallel_edit_detected_before_publication(tmp_path: Path) -> None:
    a = tmp_path / "a"
    a.write_bytes(b"external")
    with pytest.raises(Invalid, match="stale"):
        workspace._publish({a: b"old"}, {a: b"new"})
    assert a.read_bytes() == b"external"


def test_mcp_checked_edit(tmp_path: Path) -> None:
    events: list[Doc] = []
    checked: list[set[str]] = []

    def check(files: set[str]) -> str:
        checked.append(files)
        return "OK"

    server: MCPServer[object] = MCPServer("local")
    install(server, CodingSession(editor(tmp_path), check, events.append))

    def call(name: str, args: Doc) -> str:
        result = asyncio.run(server.call_tool(name, args))
        assert isinstance(result, CallToolResult)
        item = result.content[0]
        assert isinstance(item, TextContent)
        return item.text

    assert "ERROR" in call("read_files", {"paths": ["missing"]})
    assert "ERROR" in call(
        "edit_files", {"edits": [{"path": "locked", "old": "", "new": "ABC"}]}
    )
    assert not checked
    assert "saved" in call(
        "edit_files", {"edits": [{"path": "a", "old": "", "new": "ABC"}]}
    )
    assert checked == [{"a"}]
    assert "ABC" in call("read_files", {"paths": ["a"]})
    assert call("check_build", {}) == "OK"
    assert [e["ok"] for e in events] == [False, False, True, True]


def test_build_failure_can_be_repaired_after_formatting(tmp_path: Path) -> None:
    target = tmp_path / "a"

    def check(_: set[str]) -> str:
        if target.read_bytes() == b"raw":
            target.write_bytes(b"formatted")
            return "ERROR " + "x" * 3000
        return "OK"

    session = CodingSession(editor(tmp_path), check)
    response = asyncio.run(session.edit([Edit("a", "", "raw")]))
    assert response.startswith("ERROR edits saved") and len(response) < 2100
    assert "OK" in asyncio.run(session.edit([Edit("a", "formatted", "fixed")]))
