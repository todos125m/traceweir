# Coding sessions with TraceWeir 0.2

This integration is opt-in. It changes the tool protocol for a coding agent working in a **private disposable checkout**. Using the default Engine alone does not alter the prompts or the number of model turns.

## Integration

Install with the integrations extra. The host selects the files, enforces access rules and supplies a trusted checker. The following example assumes a host with a fixed allowlist of relative file names. Use an isolated build environment and treat model edits as untrusted code. The check callback must return a brief result prefixed with ERROR on failure.

```python
from pathlib import Path
from mcp.server import MCPServer
from adapters.coding import CodingSession, install
from traceweir.codec import Invalid
from traceweir.workspace import Workspace, context

def connect(root: Path, journal: Path, allowed: set[str], locked: set[str],
            requested: list[str], check):
    base = root.resolve(strict=True)
    def resolve(name: str) -> Path:
        file = base / name
        if name not in allowed or file.is_symlink() or file.resolve().parent != file.parent:
            raise Invalid("path not authorized")
        if not file.resolve().is_relative_to(base):
            raise Invalid("outside checkout")
        return file

    snippet, revisions = context(resolve, requested, limit=16384)
    workspace = Workspace(resolve, locked.__contains__, journal, revisions)
    server = MCPServer("workbench")
    install(server, CodingSession(workspace, check))
    return snippet, server
```

Provide the snippet as source data alongside the task, then run the server with stdio transport. For separate processes, transfer the returned revision map to the server alongside the initial context. Only request source you intend to share with the model. Keep the journal private and outside the editable tree. It contains full text and patches.

## What changes

1. The host can put a bounded set of complete UTF-8 files into the first request. Requests exceeding the byte budget omit whole files. The agent may still use `read_files` to inspect them or refresh its snapshot.
2. `edit_files` takes up to 32 exact replacements. Use an empty old string only to create a missing file. Each old string must match uniquely, including overlapping occurrences. The editor normalizes CRLF in edited text to LF. A path resolver and a read-only policy remain the responsibility of the host.
3. One engine step per distinct file applies that file's edits in original order. Independent files can share a wave. The plan preserves the individual replacements and their original indices. Each run is replayed and its schedule and resulting contents checked before publication. Failed matching leaves all files unchanged.
4. The session invokes the check callback with the set of modified paths inside the same tool call. A failed build leaves the edits in place for repair. A failed edit skips the build. A separate `check_build` remains available. Keep check diagnostics brief and remove sensitive content.

## Limits

The default engine enforces its encoded 64 KiB per-step output limit and 512 KiB plan limit. Read and write operations assume a single trusted owner of the directory. Revisions check for changed content and a replacement is atomic per file. Ordinary write errors trigger a best-effort rollback. Concurrent external writers and process crashes can still interrupt multi-file publication. A completed journal records the staged proposal, not a durable receipt for filesystem publication, formatting or a successful build. Keep the host's check records separately.

The adapter uses the optional MCP dependency. See [tests](tests/test_editing.py) for a working call with a local MCP server, stale source checks, failed builds and rollback. The comparison with and without this integration uses separate model generations. Savings depend on the agent accepting supplied context and using the combined operation.
