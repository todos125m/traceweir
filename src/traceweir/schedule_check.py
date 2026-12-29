"""Independent check of the engine's wave ordering contract."""

from dataclasses import dataclass

from .codec import Doc, Integrity
from .replay import Replay


@dataclass(frozen=True)
class Wave:
    start: int
    stop: int
    selected: tuple[str, ...]
    proposed: tuple[str, ...]
    invalidated: tuple[str, ...]
    accepted: tuple[str, ...]

    def document(self) -> Doc:
        return {
            "first": self.start,
            "last": self.stop,
            "selected": list(self.selected),
            "dispatched": list(self.proposed),
            "retried": list(self.invalidated),
            "committed": list(self.accepted),
        }


class Schedule:
    def __init__(self, replay: Replay):
        if not replay.closed:
            raise Integrity("schedule requires a terminal run")
        self.replay = replay
        self.waves = self._verify()

    def _verify(self) -> list[Wave]:
        trace = self.replay
        finished: set[str] = set()
        waves: list[Wave] = []
        index = 1
        while index < len(trace.events) - 1:
            candidates = tuple(
                s.key
                for s in trace.plan.steps
                if s.key not in finished and finished.issuperset(s.needs)
            )[: trace.plan.width]
            if not candidates:
                raise Integrity("no eligible work in wave")
            active: list[str] = []
            commits: list[str] = []
            retries: list[str] = []
            first = index + 1
            for key in candidates:
                if index >= len(trace.events) - 1:
                    raise Integrity("short selection phase")
                event = trace.events[index]
                index += 1
                if event.step != key:
                    raise Integrity("nondeterministic selection order")
                if event.kind == "dispatch":
                    active.append(key)
                elif (
                    event.kind == "blocked"
                    or event.data.get("reason") == "budget"
                ):
                    finished.add(key)
                else:
                    raise Integrity("unexpected event in selection")
            for key in active:
                if index >= len(trace.events) - 1:
                    raise Integrity("short decision phase")
                decision = trace.events[index]
                index += 1
                if decision.step != key or decision.kind not in {
                    "commit",
                    "retry",
                    "failure",
                }:
                    raise Integrity("unexpected decision order")
                if decision.kind == "retry":
                    retries.append(key)
                else:
                    finished.add(key)
                    if decision.kind == "commit":
                        commits.append(key)
            waves.append(
                Wave(
                    first,
                    index,
                    candidates,
                    tuple(active),
                    tuple(retries),
                    tuple(commits),
                )
            )
        if len(finished) != len(trace.plan.steps):
            raise Integrity("missing terminal decisions")
        return waves

    def document(self) -> Doc:
        admissions = sum(len(w.proposed) for w in self.waves)
        accepted = sum(len(w.accepted) for w in self.waves)
        retries = sum(len(w.invalidated) for w in self.waves)
        return {
            "waves": [w.document() for w in self.waves],
            "wave_count": len(self.waves),
            "accepted": accepted,
            "admissions": admissions,
            "retries": retries,
            "commit_fraction": accepted / admissions if admissions else 0,
            "peak_width": max(len(w.proposed) for w in self.waves),
        }

    def at(self, offset: int) -> Wave:
        for wave in self.waves:
            if wave.start <= offset <= wave.stop:
                return wave
        raise Integrity("offset outside execution waves")

    def activity(self, step: str) -> list[int]:
        return [
            index for index, w in enumerate(self.waves, 1) if step in w.selected
        ]
