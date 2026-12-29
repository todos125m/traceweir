import json
from pathlib import Path

import pytest

from traceweir.codec import Invalid
from traceweir_single import ROLE, SingleTask, codex_args
from traceweir_single.go import go_view, numbered_go


def test_render_keeps_raw_literals_comments_and_line_numbers() -> None:
    tick = chr(96)
    body = (
        "package example\n\n\tfunc demo() {\n\tv := "
        + tick
        + "hello\n\tcontent\n\n\tend"
        + tick
        + "\n"
        "\t/* comment\n\t  line\n\t*/\n\tprint(v)\n}\n"
    )
    out = numbered_go("a.go", body)
    assert "\n2 " not in out
    assert "3 func demo() {" in out
    assert "5 \tcontent\n6 \n7 \tend" in out
    assert "9 \t  line\n10 \t*/" in out
    assert "11 print(v)\n12 }\n" in out


def test_full_source_and_view_expand_identically(tmp_path: Path) -> None:
    source = tmp_path / "feature.go"
    source.write_bytes(
        b"package demo\r\n\r\nfunc example() {\r\n\tprintln(0)\r\n}\r\n"
    )
    job = SingleTask.prepare(
        "edit", lambda name: tmp_path / name, ["feature.go"]
    )
    view = go_view(job)
    assert "4 println(0)" in view.prompt
    assert "4 \tprintln(0)" in job.prompt
    assert view.snapshot.revisions == job.snapshot.revisions
    assert view.snapshot.revisions is not job.snapshot.revisions
    raw = json.dumps(
        {
            "summary": "edit",
            "changes": [
                {"path": "feature.go", "at": "4", "code": "println(2)"}
            ],
        }
    )
    assert job.snapshot.expand(raw) == view.snapshot.expand(raw)
    assert "\tprintln(0)" in view.snapshot.expand(raw).edits[0].old
    assert source.read_bytes().endswith(b"\tprintln(0)\r\n}\r\n")


def test_go_display_rejects_other_languages_and_empty(tmp_path: Path) -> None:
    with pytest.raises(Invalid):
        numbered_go("test.py", "a\n\tb")
    (tmp_path / "empty.go").write_bytes(b"\n\n")
    with pytest.raises(Invalid):
        go_view(
            SingleTask.prepare("task", lambda p: tmp_path / p, ["empty.go"])
        )
    assert numbered_go("x.go", "\tpackage test") == "1 package test\n"


@pytest.mark.parametrize(
    "token", ["", "X" * 32, "ab\n" * 11, "f" * 31, "f" * 33]
)
def test_validate_trial_id_before_writing(tmp_path: Path, token: str) -> None:
    with pytest.raises(Invalid):
        codex_args(tmp_path, "example", trial_id=token)
    assert list(tmp_path.iterdir()) == []


def test_temporary_id_is_optional(tmp_path: Path) -> None:
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    token = "ab" * 16
    flags = codex_args(one, "example", trial_id=token, brief=True)
    assert flags[-2:] == ["--verbosity", "low"]
    assert (one / "role.md").read_text() == f"Job {token}.\n" + ROLE
    assert "--verbosity" not in codex_args(two, "example")
    assert (two / "role.md").read_text() == ROLE
