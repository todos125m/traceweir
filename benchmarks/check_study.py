"""Check the published paired Go study without invoking a model."""

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
MODES = ("plain", "optimized")


def require(ok: bool, what: str) -> None:
    if not ok:
        raise ValueError(what)


def main() -> None:
    audit = json.loads((HERE / "cold_audit.json").read_text())
    metrics = json.loads((HERE / "cold_metrics.json").read_text())
    prices = json.loads((HERE / "go-study/prices.json").read_text())
    pairs: dict[tuple[int, int], dict[str, Any]] = defaultdict(dict)
    for event in audit["usage"]:
        if event["phase"] == "preflight":
            continue
        seq, task, mode, attempt = event["name"].split("_")
        key = ((int(seq) + 1) // 2, int(attempt.removeprefix("attempt")))
        require(mode in MODES and mode not in pairs[key], event["name"])
        pairs[key][mode] = (int(seq), task, event)

    admitted = []
    rejected = []
    totals: dict[str, Counter[str]] = {m: Counter() for m in MODES}
    tasks: Counter[str] = Counter()
    runs = {r["id"]: r for r in metrics["individual"]}
    observed = set()
    for key, pair in sorted(pairs.items()):
        require(set(pair) == set(MODES), f"Incomplete pair {key}")
        require(len({v[1] for v in pair.values()}) == 1, f"Task mismatch {key}")
        counters = [
            event[field]
            for _, _, event in pair.values()
            for field in ("cached", "cache_write")
        ]
        require(all(type(x) is int and x >= 0 for x in counters), str(key))
        cold = not any(counters)
        phase = "primary" if cold else "excluded_pair"
        require(all(v[2]["phase"] == phase for v in pair.values()), str(key))
        if not cold:
            rejected.append(list(key))
            continue
        admitted.append(list(key))
        tasks[pair["plain"][1]] += 1
        for mode, (seq, task, event) in pair.items():
            row = runs[seq]
            require(seq not in observed, f"Repeated session {seq}")
            observed.add(seq)
            require(
                (row["pair"], row["task"], row["mode"]) == (key[0], task, mode),
                event["name"],
            )
            require(
                all(row[k] == event[k] for k in ("requests", "input", "output"))
                and row["requests"] == 1
                and row["total"] == row["input"] + row["output"]
                and row["seconds"] == round(event["seconds"], 3),
                event["name"],
            )
            result = totals[mode]
            result["tokens"] += row["total"]
            result["ms"] += round(event["seconds"] * 1000)
            for kind in ("input", "output"):
                result["micro_usd"] += row[kind] * prices[kind]
            passed = sum(status == "ok" for status in row["cases"].values())
            require(passed == row["acceptance_passed"], event["name"])
            result["checks"] += passed
            result["cases"] += len(row["cases"])
            result["solved"] += int(row["task_ok"])

    require(admitted == sorted(audit["included"]), "Inclusion mismatch")
    require(
        rejected == sorted(audit["cache_disqualified"]), "Exclusion mismatch"
    )
    require(len(observed) == len(metrics["individual"]), "Extra session")
    print(f"{len(admitted)}/{len(pairs)} pairs admitted. Tasks {dict(tasks)}")
    for mode, result in totals.items():
        print(
            f"{mode:>9}  {result['tokens']:,} tokens  "
            f"{result['ms'] / 1000:.3f} s  "
            f"USD {result['micro_usd'] / 1_000_000:.6f}  "
            f"{result['checks']}/{result['cases']} checks  "
            f"{result['solved']}/{len(admitted)} tasks"
        )
    for key_name in ("tokens", "ms", "micro_usd"):
        ratio = totals["optimized"][key_name] / totals["plain"][key_name]
        print(f"{key_name} reduction {1 - ratio:.1%}")


if __name__ == "__main__":
    main()
