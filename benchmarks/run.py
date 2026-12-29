"""Paired offline tool experiments. Verify by re-executing every workload."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import platform
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter_ns
from typing import TypedDict

import tiktoken

from traceweir.builder import Builder
from traceweir.codec import Doc, clone, digest, encode, text
from traceweir.engine import Engine
from traceweir.graph import Graph
from traceweir.model import Plan, Step
from traceweir.policy import CallWindow, Denied
from traceweir.store import Store
from traceweir.tools import Call, Registry, builtin

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "benchmarks/raw_metrics.json"
TABLE = ROOT / "BENCHMARK_RESULTS.md"
CASES = ("Edit loop", "Lost update", "Invalid cascade", "Clean control")
TRIALS = 120
os.environ.setdefault("TIKTOKEN_CACHE_DIR", str(ROOT / ".tokens"))


@dataclass(frozen=True)
class Row:
    index: int
    elapsed_ns: int
    tokens: int
    caught: bool
    completed: bool
    state_hash: str
    responses: list[str]
    attempts: int
    conflicts: int


class Scenario(TypedDict):
    name: str
    baseline: list[Row]
    guarded: list[Row]


async def append_footer(call: Call) -> Doc:
    return {"doc": text(call.inputs["doc"]) + text(call.args["suffix"])}


def workload(
    label: str, index: int, protected: bool
) -> tuple[Plan, Doc, list[str]]:
    doc = f"Release {index}\n" + "entry: reviewed\n" * (2 + index % 7)
    warnings: list[str] = []
    if label == "Edit loop":
        b = Builder({"doc": doc})
        args: Doc = {"suffix": "Signed off\n"}
        gate = CallWindow(repeat=1)
        for n in range(4 + index % 5):
            if protected:
                try:
                    gate.admit("footer", args)
                except Denied:
                    warnings.append(encode({"error": "repeat"}))
                    break
            b.add(
                f"edit{n}", "footer", reads=("doc",), writes=("doc",), args=args
            ).barrier()
        return b.build(), {"doc": doc + "Signed off\n"}, warnings
    if label == "Lost update":
        count = 2 + index % 3
        b = Builder({"n": index})
        for i in range(count):
            b.increment(f"worker{i}", "n", attempts=count)
        b.barrier().copy("snapshot", "n", "report")
        return (
            b.build(),
            {"n": index + count, "report": index + count},
            warnings,
        )
    if label == "Invalid cascade":
        b = Builder({"draft": doc, "reviewed": False})
        b.add(
            "edit",
            "assign",
            writes=("draft",),
            args={"draft": doc + "revised", "reviewed": True},
        )
        b.barrier().copy("stage", "draft", "staged").barrier().copy(
            "publish", "staged", "public"
        )
        return (
            b.build(),
            {"reviewed": False, "public": doc + "revised"},
            warnings,
        )
    b = Builder({"n": index})
    b.increment("bump", "n").assign("meta", {"source": "bench"}).barrier().copy(
        "summarize", "n", "report"
    )
    return (
        b.build(),
        {"n": index + 1, "report": index + 1, "source": "bench"},
        warnings,
    )


async def unprotected(plan: Plan, tools: Registry) -> tuple[Doc, list[str]]:
    graph = Graph(plan)
    state = clone(plan.initial)
    output: list[str] = []

    async def evaluate(step: Step) -> Doc:
        args = clone(step.args)
        inputs = clone({key: state[key] for key in step.reads if key in state})
        return await tools.get(step.tool)(Call(step.key, 1, inputs, args))

    for wave in graph.layers:
        results = await asyncio.gather(
            *(evaluate(graph.steps[key]) for key in wave)
        )
        for patch in results:
            state.update(patch)
            output.append(encode(patch))
    return state, output


async def measure(
    label: str,
    i: int,
    guarded: bool,
    encoder: tiktoken.Encoding,
    store: Store,
    tools: Registry,
) -> Row:
    start = perf_counter_ns()
    plan, expected, alerts = workload(label, i, guarded)
    conflicts = 0
    if guarded:
        result = await Engine(store, tools).run(plan)
        state = result.state
        attempts = sum(result.attempts.values())
        conflicts = result.conflicts
        responses: list[str] = []
        for event in store.read(result.run):
            if event.kind == "commit":
                responses.append(encode(event.data["patch"]))
            if event.kind in {"failure", "retry", "blocked"}:
                alerts.append(
                    encode({"error": event.data.get("reason", event.kind)})
                )
        responses.extend(alerts)
    else:
        state, responses = await unprotected(plan, tools)
        attempts = len(responses)
    elapsed = perf_counter_ns() - start
    detector = {
        "Edit loop": "repeat",
        "Lost update": "conflict",
        "Invalid cascade": "invalid",
    }
    caught = (
        encode({"error": detector[label]}) in alerts
        if label in detector
        else bool(alerts)
    )
    count = sum(len(encoder.encode_ordinary(s)) for s in responses)
    complete = all(
        key in state and state[key] == value for key, value in expected.items()
    )
    return Row(
        i,
        elapsed,
        count,
        caught,
        complete,
        digest(state),
        responses,
        attempts,
        conflicts,
    )


async def paired(n: int) -> list[Scenario]:
    if not any((ROOT / ".tokens").glob("*")):
        import truststore

        truststore.inject_into_ssl()
    tokenizer = tiktoken.get_encoding("cl100k_base")
    tools = builtin()
    tools.register("footer", append_footer)
    results: list[Scenario] = []
    with Store() as store:
        for label in CASES:
            case: Scenario = {"name": label, "baseline": [], "guarded": []}
            for i in range(-4, n):
                for guarded in (False, True) if i % 2 == 0 else (True, False):
                    row = await measure(
                        label, i, guarded, tokenizer, store, tools
                    )
                    if i >= 0:
                        if guarded:
                            case["guarded"].append(row)
                        else:
                            case["baseline"].append(row)
            results.append(case)
    return results


def quantile(data: Sequence[Row], q: float) -> float:
    return (
        sorted(r.elapsed_ns for r in data)[math.ceil(len(data) * q) - 1] / 1e6
    )


def rate(value: int, n: int) -> str:
    return f"{100 * value / n:.1f}%"


def summary(scenarios: list[Scenario]) -> str:
    rows = [
        "# TraceWeir paired benchmark",
        "",
        f"{TRIALS} measured pairs per workload after four warm-up pairs. Each row counts a complete workflow.",
        "",
        "| Workload | Mode | Catch | Completion | p50 ms | p99 ms | Tokens total |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    deltas = [
        "",
        "| Workload | Added p50 ms | Added p99 ms | Token reduction |",
        "|---|---:|---:|---:|",
    ]
    for case in scenarios:
        a, b = case["baseline"], case["guarded"]
        label = case["name"]
        for mode, values in [("baseline", a), ("guarded", b)]:
            caught = (
                rate(sum(r.caught for r in values), len(values))
                if label != CASES[-1]
                else "n/a"
            )
            completed = rate(sum(r.completed for r in values), len(values))
            rows.append(
                f"| {label} | {mode} | {caught} | {completed} | {quantile(values, 0.5):.3f} | {quantile(values, 0.99):.3f} | {sum(r.tokens for r in values)} |"
            )
        base = sum(r.tokens for r in a)
        savings = rate(base - sum(r.tokens for r in b), base)
        deltas.append(
            f"| {label} | {quantile(b, 0.5) - quantile(a, 0.5):+.3f} | {quantile(b, 0.99) - quantile(a, 0.99):+.3f} | {savings} |"
        )
    return "\n".join(
        rows
        + deltas
        + [
            "",
            "Nearest-rank quantiles. Deltas compare corresponding quantiles, not paired difference quantiles.",
            "Tokens count serialized tool replies and error notices with cl100k_base. Negative reduction means more tokens.",
            "No model calls, wall-clock network waits or billed-token estimates. Inputs are synthetic and deterministic.",
            "The guarded path includes journal writes and verified readback in memory. The baseline applies raw patches in layer order.",
            "The invalid cascade requires a valid publish with the review flag unchanged. Both paths fail that completion predicate.",
            "See [raw trials](benchmarks/raw_metrics.json) and [method](WHITEPAPER.md).",
            "",
        ]
    )


def fingerprint() -> str:
    hasher = hashlib.sha256()
    for file in sorted((ROOT / "src").rglob("*.py")) + [Path(__file__)]:
        hasher.update(file.read_text(encoding="utf-8").encode())
    return hasher.hexdigest()


def validate(fresh: list[Scenario]) -> None:
    raw = json.loads(RAW.read_text(encoding="utf-8"))
    if raw["source"] != fingerprint():
        raise ValueError("benchmark source drift")
    historical: list[Scenario] = []
    for actual, saved in zip(fresh, raw["scenarios"], strict=True):
        if actual["name"] != saved["name"]:
            raise ValueError("scenario order changed")
        old: Scenario = {"name": actual["name"], "baseline": [], "guarded": []}
        for new_rows, key, dest in [
            (actual["baseline"], "baseline", old["baseline"]),
            (actual["guarded"], "guarded", old["guarded"]),
        ]:
            for new, original in zip(new_rows, saved[key], strict=True):
                record = Row(**original)
                if (
                    record.elapsed_ns <= 0
                    or asdict(new) | {"elapsed_ns": record.elapsed_ns}
                    != original
                ):
                    raise ValueError("trial did not reproduce")
                dest.append(record)
        historical.append(old)
    if TABLE.read_text(encoding="utf-8") != summary(historical):
        raise ValueError("summary out of date")
    print(
        f"Reproduced {TRIALS * 2 * len(fresh)} outcomes and token counts. Historical timings retained."
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    data = asyncio.run(paired(TRIALS))
    if args.verify:
        validate(data)
        return
    raw = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "encoding": "cl100k_base",
        "utc": datetime.now(UTC).isoformat(),
        "source": fingerprint(),
        "scenarios": [
            {
                "name": c["name"],
                "baseline": [asdict(r) for r in c["baseline"]],
                "guarded": [asdict(r) for r in c["guarded"]],
            }
            for c in data
        ],
    }
    RAW.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    TABLE.write_text(summary(data), encoding="utf-8")
    print(summary(data))


if __name__ == "__main__":
    main()
