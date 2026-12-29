"""Share a read snapshot across independent coding tasks on separate checkouts."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from traceweir.codec import Doc, Invalid, decode, encode, fields, integer, name
from traceweir.compact import SCHEMA, Bundle
from traceweir.compact.driver import Editor, Turn, solve


@dataclass(frozen=True, slots=True)
class Job:
    goal: str
    editor: Editor


def schema(keys: list[str]) -> Doc:
    """Generate a strict response schema with exactly one result per task."""
    integer(len(keys), 2, 8)
    if len({name(k) for k in keys}) != len(keys):
        raise Invalid("distinct task identifiers required")
    return {
        "type": "object",
        "properties": {k: SCHEMA for k in keys},
        "required": list(keys),
        "additionalProperties": False,
    }


def prepare(
    shared: str, jobs: dict[str, Job], paths: list[str], locked: list[str]
) -> tuple[str, dict[str, Bundle]]:
    schema(list(jobs))
    if not paths:
        raise Invalid("expected selected files")
    snapshots: dict[str, Bundle] = {}
    seen: set[Path] = set()
    for key, job in jobs.items():
        workspace = job.editor.workspace
        if any(not workspace.readonly(p) for p in locked):
            raise Invalid("different protected-file policies")
        sources = {workspace.resolve(p).resolve() for p in paths}
        log = workspace.journal.resolve()
        if (sources | {log}) & seen:
            raise Invalid("jobs must have independent roots and journals")
        seen.update(sources | {log})
        snapshot = Bundle(workspace.resolve, paths)
        if (
            snapshots
            and snapshot.revisions != next(iter(snapshots.values())).revisions
        ):
            raise Invalid("jobs require identical source revisions")
        snapshots[key] = snapshot
    prompt = shared + "\n\n"
    prompt += "Each job starts from a separate clean copy of the same original source. "
    prompt += "Return one independent patch per key in the response schema. Never combine features. "
    prompt += "Each patch must include its own new regression test file named for that job. "
    if locked:
        prompt += "Existing protected paths: " + ", ".join(locked) + ". "
    prompt += "Keep code concise. The host runs formatting and checks.\n"
    for key, item in jobs.items():
        prompt += f"\nJob {key}\n{item.goal}\n"
    prompt += "\nFor each job separately, use these rules and the same source snapshot.\n"
    prompt += next(iter(snapshots.values())).prompt
    return prompt, snapshots


async def execute(
    shared: str,
    jobs: dict[str, Job],
    paths: list[str],
    locked: list[str],
    propose: Callable[[str, Doc], Awaitable[str]],
    repair: Callable[[str, str], Awaitable[str]],
    max_turns: int = 3,
) -> dict[str, list[Turn]]:
    """No cross-job fallback. Rebuild failed jobs individually, counting the original attempt."""
    integer(max_turns, 1, 8)
    prompt, bundles = prepare(shared, jobs, paths, locked)
    raw = await propose(prompt, schema(list(jobs)))
    document = fields(decode(raw, 1048576), set(jobs))
    histories: dict[str, list[Turn]] = {}
    for key, job in jobs.items():

        async def run_one(k: str, current: Job) -> list[Turn]:
            supplied = False

            async def ask(msg: str) -> str:
                nonlocal supplied
                if supplied:
                    return await repair(k, msg)
                supplied = True
                return encode(document[k])

            return await solve(
                shared + "\n\n" + current.goal,
                bundles[k],
                current.editor,
                ask,
                max_turns=max_turns,
            )

        histories[key] = await run_one(key, job)
    return histories
