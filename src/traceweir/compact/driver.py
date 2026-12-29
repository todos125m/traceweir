"""A bounded propose / validate / repair loop that delegates all I/O to a host."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from adapters.coding import CodingSession

from ..codec import Integrity, Invalid, integer
from .patch import Bundle

type Editor = CodingSession


@dataclass(frozen=True, slots=True)
class Turn:
    response: str
    applied: bool
    operations: int
    status: str


async def solve(
    task: str,
    initial: Bundle,
    session: Editor,
    ask: Callable[[str], Awaitable[str]],
    *,
    max_turns: int = 3,
    on_turn: Callable[[Turn], None] | None = None,
) -> list[Turn]:
    """One response on success. Rebuild the context after host validation failures."""
    limit = integer(max_turns, 1, 8)
    history: list[Turn] = []
    bundle = initial
    paths = list(initial.revisions)
    advice = ""
    for number in range(limit):
        session.workspace.seen.update(bundle.revisions)
        raw = await ask(task + "\n\n" + advice + bundle.prompt)
        try:
            proposal = bundle.expand(raw)
        except Invalid as exc:
            turn = Turn(raw, False, 0, "ERROR invalid changes: " + str(exc))
        else:
            result = await session.edit(list(proposal.edits))
            saved = not result.startswith("ERROR") or result.startswith(
                "ERROR edits saved."
            )
            if saved:
                paths.extend(
                    e.path for e in proposal.edits if e.path not in paths
                )
            turn = Turn(raw, saved, proposal.operations, result)
        history.append(turn)
        if on_turn is not None:
            on_turn(turn)
        if not turn.status.startswith("ERROR") or number + 1 == limit:
            return history
        bundle = Bundle(session.workspace.resolve, paths, limit=65536)
        instruction = (
            "Repair the saved edits only."
            if turn.applied
            else "Redo the rejected batch."
        )
        advice = f"{instruction} Latest check: {turn.status[:1200]}\nUse the updated line numbers below.\n"
    raise Integrity("empty generation loop")
