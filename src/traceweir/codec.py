"""JSON boundary shared by plans, tools and interchange records."""

import hashlib
import json
import math
import re

type Doc = dict[str, object]
MAX_BYTES = 2**20
MAX_NODES = 50000
MAX_DEPTH = 32
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,95}")


class Invalid(ValueError):
    """The input violates a runtime invariant."""


class Integrity(Invalid):
    """Stored evidence is incomplete or inconsistent."""


def text(value: object, label: str = "value") -> str:
    if not isinstance(value, str):
        raise Invalid(f"{label} must be text")
    return value


def name(value: object) -> str:
    ident = text(value, "identifier")
    if not IDENTIFIER.fullmatch(ident):
        raise Invalid("invalid identifier")
    return ident


def integer(value: object, minimum: int = 0, maximum: int = 2**63 - 1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise Invalid(f"expected integer between {minimum} and {maximum}")
    return value


def obj(value: object) -> Doc:
    if not isinstance(value, dict) or any(
        not isinstance(k, str) for k in value
    ):
        raise Invalid("expected a JSON object")
    return value


def array(value: object) -> list[object]:
    if not isinstance(value, list):
        raise Invalid("expected a JSON array")
    return value


def fields(
    value: object, required: set[str], optional: frozenset[str] = frozenset()
) -> Doc:
    data = obj(value)
    if required - data.keys():
        raise Invalid(
            "missing required fields: "
            + ", ".join(sorted(required - data.keys()))
        )
    if data.keys() - required - optional:
        raise Invalid("unexpected fields")
    return data


def names(value: object) -> tuple[str, ...]:
    items = tuple(name(k) for k in array(value))
    if len(set(items)) != len(items):
        raise Invalid("duplicate identifier")
    return items


def unique(pairs: list[tuple[str, object]]) -> Doc:
    output: Doc = {}
    for key, value in pairs:
        if key in output:
            raise Invalid("duplicate JSON field")
        output[key] = value
    return output


def validate(root: object) -> None:
    stack = [(root, 0)]
    remaining = MAX_NODES
    while stack:
        value, level = stack.pop()
        remaining -= 1
        if level > MAX_DEPTH or remaining < 0:
            raise Invalid("JSON structure too complex")
        if value is None or isinstance(value, (str, bool)):
            continue
        if isinstance(value, int):
            if value.bit_length() > 256:
                raise Invalid("integer too large")
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise Invalid("non-finite number")
        elif isinstance(value, (list, dict)):
            if len(value) > remaining:
                raise Invalid("too many items")
            values = obj(value).values() if isinstance(value, dict) else value
            stack.extend((item, level + 1) for item in values)
        else:
            raise Invalid("unsupported JSON value")


def encode(value: object, limit: int = MAX_BYTES) -> str:
    validate(value)
    try:
        result = json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            ensure_ascii=False,
        )
        size = len(result.encode("utf-8"))
    except (UnicodeError, ValueError, TypeError) as exc:
        raise Invalid("invalid JSON representation") from exc
    if size > limit:
        raise Invalid("JSON too large")
    return result


def decode(raw: str, limit: int = MAX_BYTES) -> object:
    try:
        if len(raw.encode("utf-8")) > limit:
            raise Invalid("input too large")
        data: object = json.loads(raw, object_pairs_hook=unique)
    except Invalid:
        raise
    except (ValueError, RecursionError) as exc:
        raise Invalid("malformed JSON") from exc
    encode(data, limit)
    return data


def clone(data: Doc) -> Doc:
    return obj(decode(encode(data)))


def digest(value: object) -> str:
    return hashlib.sha256(encode(value).encode("utf-8")).hexdigest()
