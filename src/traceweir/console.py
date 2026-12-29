"""Local time-travel debugger with no expression evaluation."""

import shlex
from typing import TextIO

from .codec import Invalid, encode, integer
from .events import KINDS
from .lineage import Lineage
from .replay import Replay
from .review import Review
from .timeline import Query, Timeline, headline, statistics

HELP = {
    "where": "show nearby records",
    "go": "go OFFSET",
    "next": "advance by one event",
    "back": "move back one event",
    "break": "break KIND... replaces stop conditions",
    "continue": "find the next stop",
    "reverse": "find the previous stop",
    "state": "show values at the current offset",
    "pending": "show incomplete proposals",
    "record": "display the current event in full",
    "graph": "show prerequisite layers at this point",
    "edges": "show actual data and control edges at this point",
    "why": "why STEP explains input sources through this point",
    "history": "history KEY lists earlier writes",
    "diff": "diff OFFSET compares the selected prefix to that offset",
    "find": "find STEP filters the full event stream",
    "alerts": "show trace review findings through this point",
    "stats": "show counters through this point",
    "help": "list debugger commands",
    "quit": "exit the debugger",
}


def number(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise Invalid("expected an event number")
    return integer(int(value), 1)


class Console:
    def __init__(self, replay: Replay):
        self.timeline = Timeline(replay)
        self.replay = replay
        self.done = False

    def prefix(self) -> Replay:
        return Replay(self.replay.events[: self.timeline.position], False)

    def help_text(self) -> str:
        return "\n".join(f"{k:<10} {v}" for k, v in HELP.items())

    def inspect(self, command: str) -> str:
        timeline = self.timeline
        if command == "where":
            return "\n".join(timeline.window())
        if command == "record":
            return encode(timeline.current.document())
        view = self.prefix()
        if command == "graph":
            return view.graph.render(view.final.status)
        if command == "edges":
            return Lineage(view).render() or "no edges"
        if command == "stats":
            return encode(statistics(view))
        if command == "state":
            return encode(view.final.state)
        if command == "alerts":
            return encode([a.document() for a in Review(view).alerts()])
        pending = view.reader(timeline.position).pending
        return encode(
            {
                k: {"attempt": v.attempt, "versions": v.versions}
                for k, v in pending.items()
            }
        )

    def argument(self, command: str, value: str) -> str:
        if command == "go":
            return self.timeline.seek(number(value))
        if command == "diff":
            return encode(self.timeline.changes(number(value)))
        if command == "why":
            return encode(Lineage(self.prefix()).explain(value))
        if command == "history":
            return encode([list(row) for row in self.prefix().history(value)])
        rows = Query(step=value).execute(self.replay)
        return "\n".join(headline(e) for e in rows)

    def dispatch(self, line: str) -> str:
        tokens = shlex.split(line)
        if not tokens:
            return ""
        command, *args = tokens
        if command not in HELP:
            raise Invalid("unknown command")
        if command == "break":
            if not args or not KINDS.issuperset(args):
                raise Invalid("expected event kinds")
            self.timeline.stops = set(args)
            return "stops: " + ", ".join(sorted(self.timeline.stops))
        if command in {"go", "diff", "why", "history", "find"}:
            if len(args) != 1:
                raise Invalid(HELP[command])
            return self.argument(command, args[0])
        if args:
            raise Invalid("unexpected argument")
        if command == "help":
            return self.help_text()
        if command == "quit":
            self.done = True
            return "closed"
        if command in {"next", "back"}:
            return self.timeline.move(1 if command == "next" else -1)
        if command in {"continue", "reverse"}:
            return self.timeline.jump(command == "reverse")
        return self.inspect(command)

    def run(self, source: TextIO, sink: TextIO) -> None:
        print(self.inspect("graph"), file=sink)
        print(self.inspect("where"), file=sink)
        while not self.done:
            print(
                f"trace[{self.timeline.position}]> ",
                file=sink,
                end="",
                flush=True,
            )
            line = source.readline()
            if not line:
                break
            try:
                print(self.dispatch(line), file=sink)
            except ValueError as exc:
                print(f"error: {exc}", file=sink)
