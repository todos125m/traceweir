"""A single edit-and-check round trip for an MCP client with a private checkout."""

import asyncio
from collections.abc import Callable
from time import perf_counter

from mcp.server import MCPServer

from traceweir.codec import Doc, Integrity, Invalid
from traceweir.editing import Edit
from traceweir.workspace import Workspace


class CodingSession:
    """Host check returns a message prefixed with ERROR on failure."""

    def __init__(
        self,
        workspace: Workspace,
        check: Callable[[set[str]], str],
        observe: Callable[[Doc], None] | None = None,
    ):
        self.workspace = workspace
        self.check = check
        self.observe = observe
        self.lock = asyncio.Lock()
        self.changed: set[str] = set()

    def _record(
        self, op: str, start: float, response: str, **extra: object
    ) -> str:
        if self.observe is not None:
            self.observe(
                {
                    "op": op,
                    "seconds": perf_counter() - start,
                    "ok": not response.startswith("ERROR"),
                    "response_bytes": len(response.encode()),
                    **extra,
                }
            )
        return response

    async def read(self, paths: list[str]) -> str:
        async with self.lock:
            start = perf_counter()
            try:
                response = self.workspace.read(paths)
            except (Invalid, OSError, UnicodeError):
                response = "ERROR check file names and size"
            return self._record("read", start, response, paths=paths)

    async def _check(self) -> str:
        # Formatting can change the file revisions, including on a later build error.
        worker = asyncio.create_task(
            asyncio.to_thread(self.check, set(self.changed))
        )
        try:
            return await asyncio.shield(worker)
        except asyncio.CancelledError:
            await worker
            raise
        finally:
            self.workspace.refresh(self.changed)

    async def check_build(self) -> str:
        async with self.lock:
            return await self._check()

    async def edit(self, edits: list[Edit]) -> str:
        async with self.lock:
            start = perf_counter()
            names = sorted({e.path for e in edits})
            try:
                batch = await self.workspace.edit(edits)
            except Integrity:
                raise
            except (Invalid, OSError, UnicodeError) as exc:
                reason = (
                    str(exc)
                    if isinstance(exc, Invalid)
                    else "checkout I/O failed"
                )
                return self._record(
                    "edit",
                    start,
                    "ERROR " + reason,
                    files=names,
                    edits=len(edits),
                    attempts=0,
                    conflicts=0,
                    message=reason,
                )
            self.changed.update(names)
            self._record(
                "edit",
                start,
                "Updated",
                files=names,
                edits=len(edits),
                attempts=sum(batch.result.attempts.values()),
                conflicts=batch.result.conflicts,
                run=batch.result.run,
            )
            report = await self._check()
            if report.startswith("ERROR"):
                return "ERROR edits saved. " + report[5:].lstrip()[:2000]
            return "Edits saved. " + report


def install(server: MCPServer[object], session: CodingSession) -> None:
    @server.tool(structured_output=False)
    async def read_files(paths: list[str]) -> str:
        """Read current files if more context is needed."""
        return await session.read(paths)

    @server.tool(structured_output=False)
    async def edit_files(edits: list[Edit]) -> str:
        """Apply a batch of unique exact replacements in order AND run check_build automatically.
        Use old="" only for new files. Existing tests read-only. No Markdown fences.
        A match failure rejects the batch. Build failures keep the edits for repair."""
        return await session.edit(edits)

    @server.tool(structured_output=False)
    async def check_build() -> str:
        """Repeat the host checks on demand. edit_files already runs them."""
        return await session.check_build()
