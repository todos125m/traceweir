from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from .codec import (
    Doc,
    Invalid,
    array,
    clone,
    encode,
    fields,
    integer,
    name,
    obj,
    text,
)


@dataclass(frozen=True, slots=True)
class Call:
    step: str
    attempt: int
    inputs: Doc
    args: Doc


Tool = Callable[[Call], Awaitable[Doc]]


class Registry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, key: str, tool: Tool) -> None:
        if name(key) in self._tools:
            raise Invalid("tool already registered")
        self._tools[key] = tool

    def get(self, key: str) -> Tool:
        if key not in self._tools:
            raise Invalid(f"unknown tool {key}")
        return self._tools[key]

    def names(self) -> list[str]:
        return sorted(self._tools)

    def copy(self) -> "Registry":
        result = Registry()
        result._tools.update(self._tools)
        return result


async def assign(call: Call) -> Doc:
    return clone(call.args)


async def increment(call: Call) -> Doc:
    args = fields(call.args, {"key"}, frozenset({"delta"}))
    key = name(args["key"])
    current = integer(call.inputs.get(key, 0), -(2**63))
    delta = integer(args.get("delta", 1), -(2**63))
    return {key: integer(current + delta, -(2**63))}


async def append_item(call: Call) -> Doc:
    args = fields(call.args, {"key", "item"})
    key = name(args["key"])
    return {key: [*array(call.inputs.get(key, [])), args["item"]]}


async def replace_text(call: Call) -> Doc:
    args = fields(call.args, {"key", "old", "new"})
    key = name(args["key"])
    current = text(call.inputs.get(key))
    old = text(args["old"])
    if not old or current.count(old) != 1:
        raise Invalid("expected one unambiguous match")
    return {key: current.replace(old, text(args["new"]), 1)}


async def copy_value(call: Call) -> Doc:
    args = fields(call.args, {"source", "target"})
    source = name(args["source"])
    if source not in call.inputs:
        raise Invalid("source does not exist")
    return {name(args["target"]): call.inputs[source]}


async def check_equal(call: Call) -> Doc:
    for key, expected in call.args.items():
        if key not in call.inputs or encode(call.inputs[key]) != encode(
            expected
        ):
            raise Invalid("assertion failed")
    return {}


async def merge(call: Call) -> Doc:
    args = fields(call.args, {"key", "values"})
    key = name(args["key"])
    return {key: obj(call.inputs.get(key, {})) | obj(args["values"])}


def builtin() -> Registry:
    registry = Registry()
    registry.register("assign", assign)
    registry.register("increment", increment)
    registry.register("append", append_item)
    registry.register("replace", replace_text)
    registry.register("copy", copy_value)
    registry.register("assert", check_equal)
    registry.register("merge", merge)
    return registry
