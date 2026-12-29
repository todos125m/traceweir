"""Batch exact edits by file while retaining the ordered operations in the plan."""

from dataclasses import dataclass

from .builder import Builder
from .codec import Doc, Integrity, Invalid, array, fields, integer, text
from .engine import Engine
from .model import Plan, Result
from .replay import Replay
from .schedule_check import Schedule
from .store import Store
from .tools import Call, Registry


@dataclass(frozen=True, slots=True)
class Edit:
    path: str
    old: str
    new: str


@dataclass(frozen=True, slots=True)
class Batch:
    result: Result
    files: dict[str, str]


def apply_group(source: object, operations: object) -> str:
    value = None if source is None else text(source)
    for raw in array(operations):
        op = fields(raw, {"index", "old", "new"})
        i = integer(op["index"], 1, 32)
        old, new = text(op["old"]), text(op["new"])
        if not old:
            if value is not None:
                raise Invalid(f"edit {i}: file exists, use a unique old string")
            value = new
        elif value is None or old not in value:
            raise Invalid(f"edit {i}: no match, read the current file")
        elif value.find(old, value.index(old) + 1) >= 0:
            raise Invalid(f"edit {i}: ambiguous, include more context")
        else:
            value = value.replace(old, new, 1)
    return text(value)


async def _edit_file(call: Call) -> Doc:
    key = text(call.args["key"])
    return {key: apply_group(call.inputs[key], call.args["ops"])}


def compile_edits(sources: dict[str, str | None], edits: list[Edit]) -> Plan:
    """Missing files have value None. Never treat an empty file as absent."""
    integer(len(edits), 1, 32)
    groups: dict[str, list[Doc]] = {}
    for i, edit in enumerate(edits, 1):
        if edit.path not in sources:
            raise Invalid(f"edit {i}: path not authorized")
        groups.setdefault(edit.path, []).append(
            {
                "index": i,
                "old": edit.old.replace("\r\n", "\n"),
                "new": edit.new.replace("\r\n", "\n"),
            }
        )
    data: Doc = {}
    for i, path in enumerate(groups):
        source = sources[path]
        data[f"file{i}"] = (
            source.replace("\r\n", "\n") if source is not None else None
        )
    plan = Builder(data, width=min(len(groups), 8))
    for i, (path, operations) in enumerate(groups.items()):
        key = f"file{i}"
        plan.add(
            key,
            "edit_file",
            reads=(key,),
            writes=(key,),
            args={"key": key, "path": path, "ops": operations},
            attempts=1,
        )
    return plan.build()


def validate_batch(view: Replay) -> dict[str, str]:
    """Independently recompute every document from recorded initial text."""
    Schedule(view)
    verified = {}
    for step in view.plan.steps:
        key = step.key
        if step.tool != "edit_file" or step.args.get("key") != key:
            raise Integrity("not a file edit plan")
        path = text(step.args["path"])
        expected = apply_group(view.plan.initial[key], step.args["ops"])
        if path in verified or view.final.state.get(key) != expected:
            raise Integrity("file replay mismatch")
        verified[path] = expected
    if not view.final.complete:
        raise Invalid("edit failed, verify document and patch limits")
    return verified


async def stage(
    store: Store, sources: dict[str, str | None], edits: list[Edit]
) -> Batch:
    """Run pure proposals. No changes reach the checkout until all verify."""
    plan = compile_edits(sources, edits)
    registry = Registry()
    registry.register("edit_file", _edit_file)
    result = await Engine(store, registry).run(plan)
    replay = Replay(store.read(result.run))
    if result != replay.final:
        raise Integrity("result differs from recorded run")
    if not result.complete:
        for step in plan.steps:
            if result.status[step.key] != "committed":
                apply_group(plan.initial[step.key], step.args["ops"])
        raise Invalid("edit exceeds runtime limits")
    return Batch(result, validate_batch(replay))
