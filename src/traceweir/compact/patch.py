"""Expand line-addressed patches against an immutable source snapshot."""

import re
from collections.abc import Callable, Iterable
from copy import copy
from dataclasses import dataclass

from ..codec import Doc, Invalid, array, decode, fields, integer, text
from ..editing import Edit
from ..workspace import Resolve, context

SCHEMA: Doc = {
    "type": "object",
    "additionalProperties": False,
    "required": ["changes", "summary"],
    "properties": {
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["path", "at", "code"],
                "properties": {
                    n: {"type": "string"} for n in ("path", "at", "code")
                },
            },
        },
        "summary": {"type": "string"},
    },
}

FORMAT = """Return a JSON changes array and a two-sentence summary. The host applies the batch and runs checks. No tool calls.
Each change has path, at, code. Use at="12" or "12-15" to replace whole original lines inclusive, "+12" to insert before original line 12, "end" to append, "new" to create a new file. All coordinates refer to the displayed snapshot. Don't repeat unchanged lines. Code excludes line numbers. Empty code deletes a range. A final newline is added automatically. No overlapping changes. Source data follows.
"""


BRIEF_FORMAT = """JSON changes plus two-sentence summary. Coordinates on ORIGINAL lines only.
at: "12" or "12-15" replaces whole lines inclusive, "+12" inserts before 12, "end" appends, "new" creates file.
No overlap, reversed ranges or line numbers in code. Empty code deletes. Host adds final newline and builds.
"""


def lines_of(body: str) -> list[str]:
    parts = body.split("\n")
    return [line + "\n" for line in parts[:-1]] + (
        [parts[-1]] if parts[-1] else []
    )


@dataclass(frozen=True, slots=True)
class Proposal:
    edits: tuple[Edit, ...]
    operations: int
    summary: str


@dataclass(frozen=True, slots=True)
class Span:
    start: int
    stop: int
    body: str


def _span(at: str, code: str, count: int) -> Span:
    if at == "end":
        return Span(count, count, code)
    m = re.fullmatch(r"(\+?)([1-9][0-9]{0,6})(?:-([1-9][0-9]{0,6}))?", at)
    if not m or (m[1] and m[3]):
        raise Invalid("use a line, range, +line, end or new")
    start = integer(int(m[2]), 1, count) - 1
    stop = start if m[1] else integer(int(m[3] or m[2]), start + 1, count)
    return Span(start, stop, code)


def _replace(body: str, spans: list[Span]) -> str:
    original = lines_of(body)
    out: list[str] = []
    pos = 0
    for span in sorted(spans, key=lambda s: (s.start, s.stop)):
        if span.start < pos:
            raise Invalid("overlapping changes on original lines")
        out.extend(original[pos : span.start])
        if span.body:
            if out and not out[-1].endswith("\n"):
                out.append("\n")
            out.append(span.body)
        pos = span.stop
    out.extend(original[pos:])
    return "".join(out)


class Bundle:
    """Only caller-selected paths are readable. New paths still require host authorization."""

    def __init__(
        self,
        resolve: Resolve,
        paths: Iterable[str],
        limit: int = 16384,
        *,
        concise: bool = False,
    ):
        self._sources: dict[str, str] = {}
        self.revisions: dict[str, str] = {}
        self.prompt = BRIEF_FORMAT if concise else FORMAT
        remaining = integer(limit, 1, 524288)
        for path in dict.fromkeys(paths):
            if not path or "\n" in path or "\r" in path:
                raise Invalid("invalid name")
            section, revision = context(resolve, [path], limit)
            if not section:
                raise Invalid("source exceeds budget")
            body = section.split("\n", 1)[1]
            block = (
                f"--- {path}\n"
                + "".join(
                    f"{i} {s}" for i, s in enumerate(lines_of(body), 1)
                ).rstrip("\n")
                + "\n"
            )
            remaining -= len(block.encode())
            if remaining < 0:
                raise Invalid("numbered source exceeds budget")
            self._sources[path] = body
            self.revisions.update(revision)
            self.prompt += block

    def with_display(
        self, render: Callable[[str, str], str], note: str
    ) -> "Bundle":
        """Project the model-visible text only, keeping exact source and revision checks."""
        parts = [BRIEF_FORMAT, note]
        for name, content in self._sources.items():
            block = render(name, content)
            if not block:
                raise Invalid("empty display")
            parts.extend([f"--- {name}\n", block])
        view = copy(self)
        view.revisions = dict(self.revisions)
        view.prompt = "".join(parts)
        return view

    def expand(self, raw: str) -> Proposal:
        value = fields(decode(raw, 262144), {"changes", "summary"})
        changes = array(value["changes"])
        integer(len(changes), 1, 32)
        spans: dict[str, list[Span]] = {}
        new: dict[str, str] = {}
        for change in changes:
            item = fields(change, {"path", "at", "code"})
            path = text(item["path"])
            at = text(item["at"])
            body = text(item["code"]).replace("\r\n", "\n")
            if "\x00" in body or "\r" in body:
                raise Invalid("invalid text")
            if body and not body.endswith("\n"):
                body += "\n"
            if at == "new":
                if path in new or path in self._sources or not body:
                    raise Invalid(
                        "new requires a distinct missing path and content"
                    )
                new[path] = body
            elif path in self._sources:
                lines = lines_of(self._sources[path])
                spans.setdefault(path, []).append(_span(at, body, len(lines)))
            else:
                raise Invalid("only attached files can be changed by line")
        edits = []
        for name, parts in spans.items():
            source = self._sources[name]
            updated = _replace(source, parts)
            if not source or source == updated:
                raise Invalid("expected a change to a nonempty file")
            edits.append(Edit(name, source, updated))
        return Proposal(
            tuple(edits + [Edit(k, "", v) for k, v in new.items()]),
            len(changes),
            text(value["summary"]),
        )
