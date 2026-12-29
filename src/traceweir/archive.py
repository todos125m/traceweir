"""Bounded JSONL interchange with an explicit terminal checksum."""

from collections.abc import Iterable, Iterator
from pathlib import Path

from .codec import (
    MAX_BYTES,
    Doc,
    Integrity,
    Invalid,
    decode,
    encode,
    fields,
    integer,
)
from .events import Event
from .replay import Replay
from .store import Head, Store

FORMAT = "traceweir/1"


def manifest(events: tuple[Event, ...]) -> Doc:
    last = events[-1]
    return {
        "format": FORMAT,
        "run": last.run,
        "events": last.seq,
        "tip": last.checksum,
        "complete": last.kind == "finish",
    }


def export_lines(replay: Replay) -> Iterator[str]:
    yield encode(manifest(replay.events)) + "\n"
    for event in replay.events:
        yield encode(event.document()) + "\n"


def export_file(store: Store, run: str, path: Path) -> int:
    replay = Replay(store.read(run), require_complete=False)
    count = 0
    with path.open("x", encoding="utf-8", newline="\n") as target:
        for line in export_lines(replay):
            target.write(line)
            count += len(line.encode("utf-8"))
    return count


def bounded_lines(path: Path, max_bytes: int) -> Iterator[str]:
    total = 0
    with path.open("rb") as source:
        while line := source.readline(MAX_BYTES + 2):
            total += len(line)
            if total > max_bytes:
                raise Invalid("archive budget exceeded")
            if not line.endswith(b"\n"):
                raise Integrity("overlong or unterminated record")
            try:
                yield line.decode("utf-8").rstrip("\r\n")
            except UnicodeError as error:
                raise Invalid("archive must be UTF-8") from error


def parse_lines(lines: Iterable[str], allow_partial: bool = False) -> Replay:
    it = iter(lines)
    first = next(it, None)
    if first is None:
        raise Integrity("missing archive header")
    header = fields(
        decode(first), {"format", "run", "events", "tip", "complete"}
    )
    if header["format"] != FORMAT:
        raise Integrity("unsupported archive version")
    total = integer(header["events"], 1, 65536)
    events: list[Event] = []
    for line in it:
        if len(events) >= total:
            raise Integrity("trailing archive data")
        events.append(Event.load(decode(line)))
    if len(events) != total:
        raise Integrity("incomplete archive")
    if encode(header) != encode(manifest(tuple(events))):
        raise Integrity("archive header mismatch")
    return Replay(events, require_complete=not allow_partial)


def import_file(
    store: Store,
    path: Path,
    allow_partial: bool = False,
    max_bytes: int = 64 * 1024 * 1024,
) -> Head:
    replay = parse_lines(bounded_lines(path, max_bytes), allow_partial)
    return store.restore(replay.events)
