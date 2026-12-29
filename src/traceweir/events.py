from dataclasses import dataclass

from .codec import (
    Doc,
    Integrity,
    clone,
    digest,
    fields,
    integer,
    name,
    obj,
    text,
)

ROOT = "0" * 64
KINDS = frozenset(
    {"start", "dispatch", "retry", "failure", "blocked", "commit", "finish"}
)


@dataclass(frozen=True, slots=True)
class Event:
    run: str
    seq: int
    kind: str
    step: str
    data: Doc
    prev: str
    checksum: str

    def body(self) -> Doc:
        return {
            "run": self.run,
            "seq": self.seq,
            "kind": self.kind,
            "step": self.step,
            "data": self.data,
            "prev": self.prev,
        }

    def document(self) -> Doc:
        return self.body() | {"checksum": self.checksum}

    @classmethod
    def create(
        cls, run: str, seq: int, kind: str, step: str, data: Doc, prev: str
    ) -> "Event":
        if kind not in KINDS:
            raise Integrity("unknown event kind")
        if kind in {"start", "finish"}:
            if step:
                raise Integrity("run marker cannot have a step")
        else:
            name(step)
        if (seq == 1) != (kind == "start"):
            raise Integrity("invalid start position")
        event = cls(
            name(run), integer(seq, 1), kind, step, clone(data), prev, ""
        )
        return cls(run, seq, kind, step, event.data, prev, digest(event.body()))

    @classmethod
    def load(cls, value: object) -> "Event":
        data = fields(
            value, {"run", "seq", "kind", "step", "data", "prev", "checksum"}
        )
        event = cls.create(
            name(data["run"]),
            integer(data["seq"], 1),
            text(data["kind"]),
            text(data["step"]),
            obj(data["data"]),
            text(data["prev"]),
        )
        if data["checksum"] != event.checksum:
            raise Integrity("event digest mismatch")
        return event


class Cursor:
    def __init__(self, run: str):
        self.run = name(run)
        self.count = 0
        self.checksum = ROOT
        self.closed = False

    def advance(self, event: Event) -> None:
        if self.closed:
            raise Integrity("stream is complete")
        if event.run != self.run or self.count + 1 != event.seq:
            raise Integrity("unexpected run or offset")
        if event.prev != self.checksum:
            raise Integrity("broken event link")
        if digest(event.body()) != event.checksum:
            raise Integrity("event was mutated")
        self.count = event.seq
        self.checksum = event.checksum
        self.closed = event.kind == "finish"

    def verify_head(self, count: int, checksum: str, closed: bool) -> None:
        if (count, checksum, closed) != (
            self.count,
            self.checksum,
            self.closed,
        ):
            raise Integrity("stream head disagrees with records")
