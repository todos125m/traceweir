# One feature in one private checkout

TraceWeir 0.4 adds an opt-in Python interface for coding tasks with known source files and a local checker. The host sends a short role, the task and numbered source once. Codex proposes JSON edits and a summary. TraceWeir checks revisions, validates the patch, writes the files and runs the checker. Only a rejection or a failed check can trigger another proposal. Each task starts from its own snapshot and has its own journal.

## Use it

Install with `python -m pip install ".[integrations]"` in a Python 3.12+ environment. The bundled transport needs an authenticated Codex CLI with the flags used by [codex_args](src/traceweir_single/__init__.py). The experiment used version 0.180.0-alpha.5.1 on Windows. Verify compatibility before using a different CLI release.

Create a [Workspace](CODING.md) with a path resolver restricted to the private checkout, a read-only policy for existing tests and a checker that returns text beginning with `ERROR` on failure. Pass the repository's applicable instructions and constraints with the task. The transport runs in an empty temporary directory, so it cannot discover project-specific guidance by itself.

```python
from adapters.coding import CodingSession
from traceweir_single import SingleTask, require_change
from traceweir_single.cli import Codex

async def implement(workspace, build, task: str, existing_tests: list[str]):
    def is_new_test(name: str) -> bool:
        return name.endswith("_test.go") and name not in existing_tests

    check = require_change(build, is_new_test, "Add the missing regression test.")
    session = CodingSession(workspace, check)
    job = SingleTask.prepare(
        task, session.workspace.resolve,
        ["src/main.go", "src/audit/audit.go"], protected=existing_tests,
    )
    worker = Codex("codex.exe", "gpt-6.1-terra", effort="low")
    turns = await job.run(session, worker, max_turns=3)
    if turns[-1].status.startswith("ERROR"):
        raise RuntimeError(turns[-1].status)
    return turns
```

The optional `require_change` wrapper runs the build first, then checks whether any changed file meets the supplied predicate. A missing deliverable sends the latest snapshot back for repair. The example checks for a new test path. The Go experiment also checks for a test declaration. Independent testing is still necessary to assess quality.

For usage accounting, call `traceweir_single.cli.request` with `asyncio.to_thread` inside an async callback. Save each returned `usage_events` array and return the response text. Count every completed turn across all attempts. A custom async generator can implement the same interface by returning JSON text matching `traceweir.compact.SCHEMA`.

## Scope and safeguards

- Choose the relevant files up front. The default first snapshot budget is 16 KiB for the numbered sections. Oversized input is rejected. A repair can include changed and newly created files up to the driver's 64 KiB limit. Use the interactive editor for tasks that require discovery.
- Protected names in a prompt help avoid accidental changes. The host's resolver and read-only predicate enforce permissions. Use canonical path names and reject aliases. Put a task's journal outside the checkout. The journal contains source text.
- Each proposal uses the CLI's temporary [instruction file](https://developers.openai.com/codex/config-reference/), JSON schema, read-only sandbox and auto-review. The profile requests disabling optional tools and suppresses the automatic skill catalog for this isolated proposal process. Use the regular interactive workflow when the model must discover project guidance or use skills. The short format preserves all selected source lines, with the standard expanded format on retries. It never changes the user's global configuration. Limit the privileges of the host checker separately and inspect generated code before executing tests.
- The host accepts non-overlapping edits against original lines. A successful check ends the loop. Failed builds can leave edits in the disposable checkout for repair. Run independent behavioral tests before merging. A multi-file update has no crash-atomicity guarantee.
- There is no application cache of proposals or cross-task conversation. Provider caching may still occur. Compare actual fresh input plus output by subtracting cached input exactly once from each turn's total. Reasoning output is already included in output.

## Live measurements

On RolloutLens, 3 tasks ran 3 times per arm in separate sessions. Each pair used the same CLI version, model and effort. Direct MCP completed 9/9 and the isolated proposal workflow completed 8/9 on first evaluation. The latter used 46,299 fresh input plus output tokens versus 58,523 and took 204.77 s versus 454.17 s. A top-records implementation accessed a heap beyond its bounds despite passing build and vet. Its own regression test caught the defect.

A separate follow-up fed that test failure back to the agent without exposing the acceptance suite. The first application was rejected because the supplemental harness accidentally blocked new tests. Reapplying the identical response under the normal policy for new tests fixed the issue. All existing and submitted tests remained intact. This extra feedback was outside the original protocol.

| Results including the supplemental repair | Direct MCP | Single task |
|---|---:|---:|
| Completed tasks | 9/9 | 9/9 |
| Fresh input plus output | 58,523 | 51,888 |
| Fresh input only | 40,620 | 39,979 |
| Output | 17,903 | 11,909 |
| Standard API estimate excluding cached reads | $0.130135 | $0.099524 |
| Standard API estimate including cached reads | $0.157907 | $0.099870 |
| Summed task seconds | 454.17 | 216.83 |

The supplemental comparison counts the original failure, one additional model request and both patch application attempts. It excludes independent grading and investigator time for both workflows. In the six pairs with no cached reads on the optimized side, fresh input plus output instead rose 1.8% after repair. The provider cache was active. Output reduction accounts for 5,994 of the 6,635 saved tokens. The measurements describe these workflows on a single small project and do not establish a general improvement.

[Original observations](benchmarks/single_metrics.json) and [supplemental totals](benchmarks/single_matched.json) are separate. Estimates use the [Standard text rates](https://developers.openai.com/api/docs/models/gpt-6.1-terra). Subscription billing was not measured.
