from dataclasses import dataclass

from .codec import Doc, Invalid, clone, encode
from .model import Step


@dataclass(frozen=True, slots=True)
class Snapshot:
    values: Doc
    versions: dict[str, int]


class World:
    def __init__(self, values: Doc):
        self._values = clone(values)
        self._versions = {key: 1 for key in values}
        self._writers: dict[str, str] = {}

    def export(self) -> Doc:
        return clone(self._values)

    def snapshot(self, step: Step) -> Snapshot:
        selected = {k: self._values[k] for k in step.reads if k in self._values}
        return Snapshot(
            clone(selected),
            {k: self._versions.get(k, 0) for k in step.observed},
        )

    def conflicts(self, versions: dict[str, int]) -> list[str]:
        return sorted(
            k for k, v in versions.items() if self._versions.get(k, 0) != v
        )

    def sources(self, step: Step) -> dict[str, str]:
        return {k: self._writers[k] for k in step.reads if k in self._writers}

    def prepare(self, step: Step, patch: Doc, limit: int) -> Doc:
        if set(patch) != set(step.writes):
            raise Invalid("bad write set")
        proposed = self._values | clone(patch)
        encode(proposed, limit)
        return proposed

    def publish(self, step: Step, prepared: Doc) -> None:
        self._values = prepared
        for k in step.writes:
            self._versions[k] = self._versions.get(k, 0) + 1
            self._writers[k] = step.key
