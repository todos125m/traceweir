from collections import Counter, deque
from dataclasses import dataclass

from .codec import Doc, Invalid, digest, encode, integer, name, obj
from .model import Plan, Step


class Denied(Invalid):
    """A configured resource boundary was reached."""


@dataclass(frozen=True, slots=True)
class Policy:
    allowed: frozenset[str] | None = None
    writable: frozenset[str] | None = None
    max_steps: int = 256
    max_attempts: int = 2048
    patch_bytes: int = 65536
    state_bytes: int = 524288

    def __post_init__(self) -> None:
        integer(self.max_steps, 1, 512)
        integer(self.max_attempts, 1, 16384)
        integer(self.patch_bytes, 1, 262144)
        integer(self.state_bytes, 1, 524288)

    def check(self, plan: Plan) -> None:
        if len(plan.steps) > self.max_steps:
            raise Denied("step budget exceeded")
        encode(plan.initial, self.state_bytes)
        for step in plan.steps:
            if self.allowed is not None and step.tool not in self.allowed:
                raise Denied("tool not admitted")
            if self.writable is not None and not self.writable.issuperset(
                step.writes
            ):
                raise Denied("write access denied")

    def patch(self, step: Step, raw: object) -> Doc:
        data = obj(raw)
        if set(data) != set(step.writes):
            raise Denied("proposal differs from declared writes")
        encode(data, self.patch_bytes)
        return data


class CallWindow:
    """Per-conversation admission, including periodic rather than only adjacent loops."""

    def __init__(self, repeat: int = 2, total: int = 64, history: int = 8):
        self.repeat = integer(repeat, 1, 10000)
        self.total = integer(total, 1, 1000000)
        self.history = integer(history, self.repeat, 10000)
        self._seen: deque[str] = deque()
        self._counts: Counter[str] = Counter()
        self.used = 0

    def admit(self, tool: str, arguments: Doc, revision: int = 0) -> int:
        key = digest([name(tool), arguments, integer(revision)])
        if self.used >= self.total:
            raise Denied("call budget exceeded")
        if self._counts[key] >= self.repeat:
            raise Denied("repeating call")
        if len(self._seen) == self.history:
            expired = self._seen.popleft()
            self._counts[expired] -= 1
            if self._counts[expired] == 0:
                del self._counts[expired]
        self._seen.append(key)
        self._counts[key] += 1
        self.used += 1
        return self.used

    def reset(self) -> None:
        self._seen.clear()
        self._counts.clear()
        self.used = 0
