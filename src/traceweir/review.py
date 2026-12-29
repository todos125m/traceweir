from collections import Counter
from dataclasses import dataclass

from .codec import Doc, encode, integer, names, obj, text
from .lineage import Lineage
from .replay import Replay


@dataclass(frozen=True)
class Alert:
    rule: str
    offset: int
    step: str
    details: Doc

    def document(self) -> Doc:
        return {
            "rule": self.rule,
            "offset": self.offset,
            "step": self.step,
            "details": self.details,
        }


@dataclass(frozen=True)
class Thresholds:
    attempts: int = 3
    payload_bytes: int = 32768
    conflict_count: int = 2
    fanout: int = 4

    def __post_init__(self) -> None:
        for value in (
            self.attempts,
            self.payload_bytes,
            self.conflict_count,
            self.fanout,
        ):
            integer(value, 1)


class Review:
    def __init__(self, replay: Replay, thresholds: Thresholds | None = None):
        self.replay = replay
        self.thresholds = thresholds or Thresholds()
        self.lineage = Lineage(replay)

    def alerts(self) -> list[Alert]:
        result: list[Alert] = []
        conflicts: Counter[str] = Counter()
        for event in self.replay.events:
            if event.kind == "dispatch":
                n = integer(event.data["attempt"])
                if n == self.thresholds.attempts:
                    result.append(
                        Alert(
                            "attempt_pressure",
                            event.seq,
                            event.step,
                            {"attempt": n},
                        )
                    )
            if event.kind == "commit":
                size = len(encode(event.data["patch"]).encode("utf-8"))
                if size >= self.thresholds.payload_bytes:
                    result.append(
                        Alert(
                            "large_patch",
                            event.seq,
                            event.step,
                            {"bytes": size},
                        )
                    )
            if event.kind == "failure":
                result.append(
                    Alert(
                        "failed_step",
                        event.seq,
                        event.step,
                        {"reason": event.data["reason"]},
                    )
                )
            if event.data.get("reason") == "conflict":
                for key in names(event.data["keys"]):
                    conflicts[key] += 1
                    if conflicts[key] == self.thresholds.conflict_count:
                        result.append(
                            Alert(
                                "hot_key", event.seq, event.step, {"key": key}
                            )
                        )
        for key, children in self.lineage.children.items():
            if len(children) >= self.thresholds.fanout:
                result.append(
                    Alert(
                        "large_fanout",
                        self.lineage.step_order.get(key, 1),
                        key,
                        {"children": len(children)},
                    )
                )
        return sorted(result, key=lambda row: row.offset)

    def fault_tree(self) -> dict[str, list[str]]:
        origins: dict[str, list[str]] = {}
        for event in self.replay.events:
            if event.kind == "failure":
                origins[event.step] = [event.step]
            if event.kind == "blocked":
                reasons = names(event.data["causes"])
                origins[event.step] = sorted(
                    {source for parent in reasons for source in origins[parent]}
                )
        return origins

    def key_stats(self) -> dict[str, Doc]:
        readers: Counter[str] = Counter()
        writes: Counter[str] = Counter()
        conflicts: Counter[str] = Counter()
        sizes: Counter[str] = Counter()
        for event in self.replay.events:
            if event.kind == "dispatch":
                readers.update(self.replay.graph.steps[event.step].reads)
            if event.kind == "commit":
                for key, item in obj(event.data["patch"]).items():
                    writes[key] += 1
                    sizes[key] += len(encode(item).encode())
            if event.data.get("reason") == "conflict":
                conflicts.update(names(event.data["keys"]))
        return {
            key: {
                "reads": readers[key],
                "writes": writes[key],
                "conflicts": conflicts[key],
                "value_bytes": sizes[key],
            }
            for key in sorted(readers.keys() | writes.keys() | conflicts.keys())
        }

    def tool_stats(self) -> dict[str, dict[str, int]]:
        stats: dict[str, Counter[str]] = {}
        for event in self.replay.events:
            if not event.step:
                continue
            label = self.replay.graph.steps[event.step].tool
            bucket = stats.setdefault(label, Counter())
            bucket[event.kind] += 1
            if "reason" in event.data:
                bucket[text(event.data["reason"])] += 1
        return {k: dict(v) for k, v in stats.items()}

    def document(self) -> Doc:
        return {
            "alerts": [a.document() for a in self.alerts()],
            "origins": self.fault_tree(),
            "keys": self.key_stats(),
            "tools": self.tool_stats(),
        }
