"""Deterministic obligations over verified execution prefixes."""

from dataclasses import dataclass

from .codec import (
    Doc,
    Invalid,
    array,
    encode,
    fields,
    integer,
    name,
    names,
    text,
)
from .events import KINDS
from .lineage import Lineage
from .replay import Replay
from .review import Review
from .timeline import Query


@dataclass(frozen=True)
class Verdict:
    label: str
    accepted: bool
    evidence: Doc

    def document(self) -> Doc:
        return {
            "label": self.label,
            "accepted": self.accepted,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class Obligation:
    label: str
    rule: str
    target: str
    expected: object

    @classmethod
    def parse(cls, source: object) -> "Obligation":
        raw = fields(
            source, {"label", "rule", "expected"}, frozenset({"target"})
        )
        rule = name(raw["rule"])
        expected = raw["expected"]
        target = text(raw.get("target", ""))
        if rule in {"complete", "closed"}:
            if target or type(expected) is not bool:
                raise Invalid("boolean run assertion required")
        elif rule == "conflicts_at_most":
            if target:
                raise Invalid("run limits have no target")
            integer(expected)
        else:
            name(target)
            if rule == "status":
                if text(expected) not in {
                    "committed",
                    "failed",
                    "blocked",
                    "pending",
                }:
                    raise Invalid("invalid status")
            elif rule in {
                "attempts_at_most",
                "writes_at_most",
                "events_at_least",
            }:
                integer(expected)
                if rule == "events_at_least" and target not in KINDS:
                    raise Invalid("unknown event label")
            elif rule == "caused_by":
                name(expected)
            elif rule == "origins":
                names(expected)
            elif rule == "equals":
                encode(expected)
            else:
                raise Invalid("unsupported obligation")
        return cls(name(raw["label"]), rule, target, expected)

    def document(self) -> Doc:
        return {
            "label": self.label,
            "rule": self.rule,
            "target": self.target,
            "expected": self.expected,
        }

    def evaluate(self, replay: Replay) -> Verdict:
        final = replay.final
        actual: object
        if self.rule == "equals":
            present = self.target in final.state
            matches = present and encode(final.state[self.target]) == encode(
                self.expected
            )
            return Verdict(
                self.label, matches, {"present": present, "key": self.target}
            )
        if self.rule == "complete":
            actual = replay.closed and final.complete
        elif self.rule == "closed":
            actual = replay.closed
        elif self.rule == "status":
            actual = final.status.get(
                self.target,
                "pending" if self.target in final.attempts else "absent",
            )
        elif self.rule == "caused_by":
            if self.expected not in replay.graph.steps:
                return Verdict(self.label, False, {"path": []})
            path = Lineage(replay).path(text(self.expected), self.target)
            return Verdict(self.label, len(path) > 1, {"path": path})
        elif self.rule == "origins":
            actual = Review(replay).fault_tree().get(self.target)
            return Verdict(
                self.label,
                actual == sorted(names(self.expected)),
                {"origins": actual},
            )
        elif self.rule == "events_at_least":
            count = len(Query(kind=self.target).execute(replay))
            return Verdict(
                self.label, count >= integer(self.expected), {"count": count}
            )
        else:
            if self.rule == "attempts_at_most":
                if self.target not in final.attempts:
                    return Verdict(self.label, False, {"missing": self.target})
                n = final.attempts[self.target]
            elif self.rule == "writes_at_most":
                n = sum(seq != 1 for seq, _, _ in replay.history(self.target))
            else:
                n = final.conflicts
            return Verdict(
                self.label,
                n <= integer(self.expected),
                {"count": n, "limit": self.expected},
            )
        return Verdict(self.label, actual == self.expected, {"actual": actual})


@dataclass(frozen=True)
class Grade:
    run: str
    decisions: tuple[Verdict, ...]

    @property
    def accepted(self) -> bool:
        return all(d.accepted for d in self.decisions)

    @property
    def failures(self) -> list[str]:
        return [d.label for d in self.decisions if not d.accepted]

    def document(self) -> Doc:
        return {
            "run": self.run,
            "accepted": self.accepted,
            "failed": self.failures,
            "checks": [d.document() for d in self.decisions],
        }


class Rubric:
    def __init__(self, checks: list[Obligation]):
        labels = {c.label for c in checks}
        if not checks or len(labels) != len(checks):
            raise Invalid("rubric requires distinct, nonempty checks")
        self.checks = tuple(checks)

    @classmethod
    def parse(cls, data: object) -> "Rubric":
        return cls([Obligation.parse(row) for row in array(data)])

    def grade(self, replay: Replay) -> Grade:
        return Grade(
            replay.final.run, tuple(c.evaluate(replay) for c in self.checks)
        )

    def document(self) -> list[Doc]:
        return [c.document() for c in self.checks]
