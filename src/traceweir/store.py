"""SQLite append protocol. One transaction per recorded decision."""

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from types import TracebackType

from .codec import Doc, Integrity, Invalid, decode, encode, integer, name
from .events import ROOT, Cursor, Event

SCHEMA = """
CREATE TABLE IF NOT EXISTS streams(
 id TEXT PRIMARY KEY,
 length INTEGER NOT NULL,
 tip TEXT NOT NULL,
 finished INTEGER NOT NULL CHECK(finished IN (0,1))
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events(
 stream TEXT NOT NULL REFERENCES streams(id),
 seq INTEGER NOT NULL CHECK(seq>0),
 kind TEXT NOT NULL,
 step TEXT NOT NULL,
 record TEXT NOT NULL,
 PRIMARY KEY(stream,seq)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS events_steps ON events(stream,step,seq);
CREATE INDEX IF NOT EXISTS events_kinds ON events(stream,kind,seq);
"""


class Collision(Invalid):
    """Position was claimed by another writer."""


@dataclass(frozen=True)
class Head:
    run: str
    length: int
    tip: str
    finished: bool

    def document(self) -> Doc:
        return {
            "run": self.run,
            "length": self.length,
            "tip": self.tip,
            "finished": self.finished,
        }


class Store:
    def __init__(self, path: Path | str = ":memory:"):
        self._lock = RLock()
        self._db = sqlite3.connect(
            path, timeout=5.0, isolation_level=None, check_same_thread=False
        )
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(SCHEMA)

    def __enter__(self) -> "Store":
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        error: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    @contextmanager
    def _transaction(self, write: bool) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield self._db
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise

    def _head(self, run: str) -> Head | None:
        row = self._db.execute(
            "SELECT length,tip,finished FROM streams WHERE id=?", (run,)
        ).fetchone()
        if row is None:
            return None
        return Head(run, row[0], row[1], bool(row[2]))

    def head(self, run: str) -> Head:
        with self._lock:
            head = self._head(name(run))
            if head is None:
                raise Invalid("run not found")
            return head

    def list_runs(self, limit: int = 100, offset: int = 0) -> list[Head]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id,length,tip,finished FROM streams ORDER BY id LIMIT ? OFFSET ?",
                (integer(limit, 1, 10000), integer(offset)),
            )
            return [Head(r, n, t, bool(f)) for r, n, t, f in rows]

    def _insert(self, event: Event) -> None:
        self._db.execute(
            "INSERT INTO events VALUES(?,?,?,?,?)",
            (
                event.run,
                event.seq,
                event.kind,
                event.step,
                encode(event.document()),
            ),
        )

    def append(
        self, run: str, expected: int, kind: str, step: str, data: Doc
    ) -> Event:
        name(run)
        integer(expected)
        with self._transaction(True) as db:
            head = self._head(run)
            if head is None:
                if expected != 0:
                    raise Collision("stream does not exist")
                db.execute("INSERT INTO streams VALUES(?,0,?,0)", (run, ROOT))
            elif head.finished or head.length != expected:
                raise Collision("stream changed or completed")
            event = Event.create(
                run, expected + 1, kind, step, data, head.tip if head else ROOT
            )
            self._insert(event)
            db.execute(
                "UPDATE streams SET length=?, tip=?, finished=? WHERE id=?",
                (event.seq, event.checksum, kind == "finish", run),
            )
            return event

    def read(self, run: str) -> list[Event]:
        events: list[Event] = []
        cursor = Cursor(run)
        with self._transaction(False) as db:
            head = self.head(run)
            rows = db.execute(
                "SELECT seq,kind,step,record FROM events WHERE stream=? ORDER BY seq",
                (run,),
            )
            for seq, kind, step, raw in rows:
                event = Event.load(decode(raw))
                if (event.seq, event.kind, event.step) != (seq, kind, step):
                    raise Integrity("record index mismatch")
                cursor.advance(event)
                events.append(event)
            cursor.verify_head(head.length, head.tip, head.finished)
        return events

    def restore(self, events: Sequence[Event]) -> Head:
        if not events:
            raise Integrity("cannot import an empty run")
        run = events[0].run
        cursor = Cursor(run)
        with self._transaction(True) as db:
            if self._head(run) is not None:
                raise Collision("run already exists")
            db.execute("INSERT INTO streams VALUES(?,0,?,0)", (run, ROOT))
            for source in events:
                event = Event.load(source.document())
                cursor.advance(event)
                self._insert(event)
            db.execute(
                "UPDATE streams SET length=?,tip=?,finished=? WHERE id=?",
                (cursor.count, cursor.checksum, cursor.closed, run),
            )
            return self.head(run)

    def backup(self, path: Path) -> None:
        with path.open("xb"):
            destination = sqlite3.connect(path)
            try:
                with self._lock:
                    self._db.backup(destination)
            finally:
                destination.close()

    def database_check(self) -> list[str]:
        with self._lock:
            messages = [
                str(row[0])
                for row in self._db.execute("PRAGMA integrity_check")
            ]
            messages.extend(
                str(row) for row in self._db.execute("PRAGMA foreign_key_check")
            )
            return messages


class Writer:
    def __init__(self, store: Store, run: str):
        self.store = store
        self.run = run
        self.count = 0

    def send(self, kind: str, step: str = "", **data: object) -> Event:
        event = self.store.append(self.run, self.count, kind, step, data)
        self.count = event.seq
        return event
