from dataclasses import dataclass
from itertools import zip_longest

from .codec import Doc, encode
from .events import Event
from .replay import Replay


@dataclass(frozen=True)
class Delta:
    added: list[str]
    removed: list[str]
    updated: list[str]

    @property
    def empty(self) -> bool:
        return not (self.added or self.removed or self.updated)

    def document(self) -> Doc:
        return {
            "added": self.added,
            "removed": self.removed,
            "updated": self.updated,
        }


def difference(left: Doc, right: Doc) -> Delta:
    return Delta(
        sorted(right.keys() - left.keys()),
        sorted(left.keys() - right.keys()),
        sorted(
            k
            for k in left.keys() & right.keys()
            if encode(left[k]) != encode(right[k])
        ),
    )


def signature(event: Event | None) -> str:
    if event is None:
        return ""
    return encode([event.kind, event.step, event.data])


def first_divergence(left: Replay, right: Replay) -> int | None:
    for index, (a, b) in enumerate(zip_longest(left.events, right.events), 1):
        if signature(a) != signature(b):
            return index
    return None


def compare(left: Replay, right: Replay) -> Doc:
    first = first_divergence(left, right)
    states = difference(left.final.state, right.final.state)
    step_ids = sorted(left.final.attempts.keys() | right.final.attempts.keys())
    changed: Doc = {}
    for step in step_ids:
        a = (left.final.status.get(step), left.final.attempts.get(step))
        b = (right.final.status.get(step), right.final.attempts.get(step))
        if a != b:
            changed[step] = {"before": list(a), "after": list(b)}
    return {
        "left": left.final.run,
        "right": right.final.run,
        "first_divergence": first,
        "same_state": states.empty,
        "state_changes": states.document(),
        "steps": changed,
        "conflict_delta": right.final.conflicts - left.final.conflicts,
    }


def apply_edits(base: Doc, edits: Doc, remove: list[str]) -> Doc:
    overlapping = edits.keys() & set(remove)
    if overlapping:
        from .codec import Invalid

        raise Invalid("a key cannot be changed and removed together")
    return {k: v for k, v in base.items() if k not in remove} | edits


def reconcile(base: Doc, left: Doc, right: Doc) -> tuple[Doc, list[str]]:
    """Three-way merge of independent keys. Keep base values for disagreements."""
    edits: Doc = {}
    removed: list[str] = []
    conflicts: list[str] = []
    for key in sorted(base.keys() | left.keys() | right.keys()):

        def read(source: Doc, k: str = key) -> str:
            return encode(source[k]) if k in source else ""

        a, b, c = read(base), read(left), read(right)
        if a == b:
            selected = right
        elif a == c or b == c:
            selected = left
        else:
            conflicts.append(key)
            continue
        if key in selected:
            edits[key] = selected[key]
        else:
            removed.append(key)
    return apply_edits(base, edits, removed), conflicts
