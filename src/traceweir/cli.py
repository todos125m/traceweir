import argparse
import asyncio
import sqlite3
import sys
from pathlib import Path

from .archive import export_file, import_file
from .builder import counter_plan
from .codec import MAX_BYTES, Doc, Invalid, decode, encode, obj
from .commands import EXTRA, configure, execute_extra
from .comparison import compare
from .console import Console
from .engine import Engine
from .explore import Explorer
from .graph import Graph
from .lineage import Lineage
from .lint import inspect_python
from .model import Plan
from .replay import Replay
from .review import Review
from .schedule_check import Schedule
from .store import Store
from .timeline import Query, headline, statistics
from .tools import builtin

DESCRIPTIONS = {
    "demo": "run two overlapping counter updates",
    "run": "execute a JSON plan with built-in tools",
    "plan": "inspect dependencies and hazards",
    "explore": "search bounded read and publish interleavings",
    "lint": "review Python tool code without importing it",
    "list": "list recorded runs",
    "verify": "validate the storage layer and every event stream",
    "show": "reconstruct a result at an event boundary",
    "timeline": "filter the event log",
    "debug": "enter the interactive debugger",
    "graph": "print prerequisite layers and outcomes",
    "why": "trace actual producers for a step",
    "compare": "compare two logical executions",
    "stats": "summarize tool activity",
    "review": "report pressure, conflicts and root failures",
    "branch": "execute a continuation from a historical state",
    "export": "write one complete or partial stream to JSONL",
    "import": "import a verified stream",
    "tools": "list the local tool registry",
    "backup": "copy the SQLite database to a new file",
}


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="traceweir",
        description="Record and replay versioned tool proposals",
    )
    root.add_argument("--db", default="traceweir.sqlite", help="SQLite path")
    commands = root.add_subparsers(dest="action", required=True)
    for key, description in (DESCRIPTIONS | EXTRA).items():
        sub = commands.add_parser(key, help=description)
        if key in EXTRA:
            configure(key, sub)
            continue
        if key in {
            "show",
            "timeline",
            "debug",
            "graph",
            "why",
            "compare",
            "stats",
            "review",
            "branch",
            "export",
        }:
            sub.add_argument("run")
        if key in {
            "run",
            "plan",
            "explore",
            "lint",
            "export",
            "import",
            "backup",
            "branch",
        }:
            sub.add_argument("path", type=Path)
        if key in {"run", "demo", "branch"}:
            sub.add_argument("--id")
        if key == "demo":
            sub.add_argument("--workers", default=2, type=int)
        if key == "why":
            sub.add_argument("step")
        if key == "compare":
            sub.add_argument("other")
        if key == "explore":
            sub.add_argument("--limit", type=int, default=5000)
        if key == "branch":
            sub.add_argument("--override", default="{}")
        if key in {"show", "branch"}:
            sub.add_argument("--at", type=int, required=key == "branch")
        if key == "timeline":
            sub.add_argument("--step")
            sub.add_argument("--kind")
            sub.add_argument("--reason")
            sub.add_argument("--first", type=int, default=1)
            sub.add_argument("--last", type=int)
        if key == "import":
            sub.add_argument("--allow-partial", action="store_true")
    return root


def read_text(path: Path) -> str:
    with path.open("rb") as f:
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise Invalid("file exceeds input limit")
    return data.decode("utf-8-sig")


def inspect_input(args: argparse.Namespace) -> str:
    if args.action == "tools":
        return encode(builtin().names())
    source = read_text(args.path)
    if args.action == "lint":
        return encode([f.document() for f in inspect_python(source)])
    plan = Plan.loads(source)
    if args.action == "plan":
        return encode(Graph(plan).describe())
    return encode(Explorer(plan).comparison(args.limit))


def verify(store: Store) -> Doc:
    status = store.database_check()
    if status != ["ok"]:
        raise Invalid("SQLite integrity check failed")
    offset = 0
    incomplete: list[str] = []
    while group := store.list_runs(offset=offset):
        for head in group:
            replay = Replay(store.read(head.run), False)
            if replay.closed:
                Schedule(replay)
            else:
                incomplete.append(head.run)
        offset += len(group)
    return {"verified": offset, "incomplete": incomplete}


def run_plan(store: Store, args: argparse.Namespace) -> tuple[int, str]:
    if args.action == "demo":
        plan = counter_plan(args.workers)
    else:
        plan = Plan.loads(read_text(args.path))
    if args.action == "branch":
        replay = Replay(store.read(args.run), False)
        plan = replay.branch(args.at, plan, obj(decode(args.override)))
    result = asyncio.run(Engine(store).run(plan, args.id))
    return (0 if result.complete else 1, encode(result.document()))


def render(store: Store, args: argparse.Namespace) -> str:
    action = args.action
    if action == "list":
        return encode([h.document() for h in store.list_runs()])
    if action == "import":
        return encode(
            import_file(store, args.path, args.allow_partial).document()
        )
    if action == "export":
        return encode({"bytes": export_file(store, args.run, args.path)})
    if action == "backup":
        store.backup(args.path)
        return "backup created"
    if action == "verify":
        return encode(verify(store))
    replay = Replay(store.read(args.run), False)
    if action == "compare":
        return encode(compare(replay, Replay(store.read(args.other), False)))
    if action == "graph":
        return replay.graph.render(replay.final.status)
    if action == "why":
        return encode(Lineage(replay).explain(args.step))
    if action == "review":
        return encode(Review(replay).document())
    if action == "stats":
        return encode(statistics(replay))
    if action == "debug":
        Console(replay).run(sys.stdin, sys.stdout)
        return ""
    if action == "timeline":
        query = Query(args.step, args.kind, args.first, args.last, args.reason)
        return "\n".join(headline(e) for e in query.execute(replay))
    result = replay.final if args.at is None else replay.at(args.at)
    return encode(result.document() | {"stream_closed": replay.closed})


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    code = 0
    try:
        if args.action in {"tools", "plan", "explore", "lint"}:
            output = inspect_input(args)
        else:
            with Store(args.db) as store:
                if args.action in EXTRA:
                    code, output = execute_extra(store, args)
                elif args.action in {"demo", "run", "branch"}:
                    code, output = run_plan(store, args)
                else:
                    output = render(store, args)
        if output:
            print(output)
        return code
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"traceweir: {exc}", file=sys.stderr)
        return 2
