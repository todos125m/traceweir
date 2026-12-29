from dataclasses import dataclass

from .codec import Doc, Invalid
from .model import Plan, Step


@dataclass(frozen=True)
class Hazard:
    left: str
    right: str
    keys: tuple[str, ...]
    kind: str

    def document(self) -> Doc:
        return {
            "left": self.left,
            "right": self.right,
            "keys": list(self.keys),
            "kind": self.kind,
        }


class Graph:
    def __init__(self, plan: Plan):
        self.plan = plan
        self.steps = {step.key: step for step in plan.steps}
        self.children: dict[str, list[str]] = {key: [] for key in self.steps}
        for step in plan.steps:
            for parent in step.needs:
                self.children[parent].append(step.key)
        self.layers = self._layers()
        self.ancestors: dict[str, set[str]] = {}
        self.depth: dict[str, int] = {}
        for rank, layer in enumerate(self.layers):
            for key in layer:
                parents = self.steps[key].needs
                closure = set(parents)
                for parent in parents:
                    closure.update(self.ancestors[parent])
                self.ancestors[key] = closure
                self.depth[key] = rank

    def _layers(self) -> list[list[str]]:
        counts = {key: len(step.needs) for key, step in self.steps.items()}
        result: list[list[str]] = []
        while counts:
            ready = [key for key, n in counts.items() if n == 0]
            if not ready:
                raise Invalid(
                    "cycle or unresolved prerequisites: " + ", ".join(counts)
                )
            result.append(ready)
            for key in ready:
                del counts[key]
                for child in self.children[key]:
                    counts[child] -= 1
        return result

    def ready(self, status: dict[str, str]) -> list[Step]:
        return [
            s
            for s in self.plan.steps
            if s.key not in status and all(n in status for n in s.needs)
        ][: self.plan.width]

    def hazards(self) -> list[Hazard]:
        output: list[Hazard] = []
        for i, step in enumerate(self.plan.steps):
            sources = set(self.plan.initial)
            for parent in self.ancestors[step.key]:
                sources.update(self.steps[parent].writes)
            missing = set(step.reads) - sources
            if missing:
                output.append(
                    Hazard(
                        step.key,
                        step.key,
                        tuple(sorted(missing)),
                        "unbound_read",
                    )
                )
            for other in self.plan.steps[i + 1 :]:
                if (
                    other.key in self.ancestors[step.key]
                    or step.key in self.ancestors[other.key]
                ):
                    continue
                both = set(step.writes) & set(other.writes)
                reads = (set(step.writes) & set(other.reads)) | (
                    set(step.reads) & set(other.writes)
                )
                for kind, keys in (
                    ("write_write", both),
                    ("read_write", reads),
                ):
                    if keys:
                        output.append(
                            Hazard(
                                step.key, other.key, tuple(sorted(keys)), kind
                            )
                        )
        return output

    def critical_path(self) -> list[str]:
        end = max(self.depth, key=self.depth.__getitem__)
        path = [end]
        while self.steps[end].needs:
            end = max(self.steps[end].needs, key=self.depth.__getitem__)
            path.append(end)
        return path[::-1]

    def descendants(self, key: str) -> list[str]:
        if key not in self.steps:
            raise Invalid("unknown step")
        return [k for k in self.steps if key in self.ancestors[k]]

    def describe(self) -> Doc:
        return {
            "layers": self.layers,
            "critical_path": self.critical_path(),
            "max_width": max(map(len, self.layers)),
            "hazards": [h.document() for h in self.hazards()],
        }

    def render(self, status: dict[str, str]) -> str:
        rows: list[str] = []
        for i, layer in enumerate(self.layers):
            for key in layer:
                step = self.steps[key]
                parents = ", ".join(step.needs) or "root"
                rows.append(
                    f"{i:02}  {parents} -> {key} ({step.tool}) [{status.get(key, 'pending')}]"
                )
        return "\n".join(rows)
