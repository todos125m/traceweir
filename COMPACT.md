# Sharing input across independent coding tasks

TraceWeir 0.3 adds a structured editing loop and an optional batch driver. Use the batch driver when two to eight tasks start from the same selected text, need separate deliverables and may share a single model context. The host keeps a separate disposable checkout, path policy, checker and SQLite journal for each job. Opt in explicitly. This is an application interface and leaves Codex settings unchanged.

## Integration

Install TraceWeir with the integrations extra. Use the path resolver and checker described in the [coding guide](CODING.md) to create a separate CodingSession per job. Set up the model client to return JSON text for a supplied schema.

```python
from traceweir.compact import SCHEMA
from traceweir_batch import Job, execute

async def implement(sessions, tasks, generate, sources, existing_tests):
    jobs = {key: Job(prompt, sessions[key]) for key, prompt in tasks.items()}

    async def repair(key, prompt):
        return await generate(prompt, SCHEMA)

    histories = await execute(
        "Implement each feature with its own regression test.",
        jobs, sources, existing_tests, generate, repair, max_turns=3
    )
    for key, turns in histories.items():
        if turns[-1].status.startswith("ERROR"):
            raise RuntimeError(f"{key} requires review")
    return histories
```

Here generate is an asynchronous function that receives a prompt and a JSON Schema and returns the model's JSON text. Record usage at this boundary, including retries. Select a small set of shared files. Numbered snapshots default to a 16 KiB limit, including headers and line numbers. Each job's editor checks authorization when resolving a path and again when accepting the expanded edits. The host must provide approved paths, independent work trees and a trusted build command. Keep credentials out of those trees. Protect raw journals and model output as source code.

## How it works

- The driver compares source revisions before generation, gives the model one copy of the selected files and requests one patch per job. The full batch has a strict key set. Jobs with different snapshots or shared selected paths or journals are rejected.
- Each patch addresses the original line numbers. Use a single number, an inclusive range, a plus prefix to insert before a line, end to append or new to add a file. All ranges are relative to the same snapshot. The host expands them locally, rejects overlaps, normalizes CRLF to LF and enforces the path policy. An edited nonempty source is replaced as one exact document. New content gets a final newline. Existing empty files require the ordinary editor.
- The coding session invokes the engine, validates replay, publishes the changes and runs the selected build checks. Failed individual patches can be repaired using an updated snapshot and brief diagnostics. Up to three attempts per task are allowed by default, including the shared proposal. A malformed top-level group response fails the request. Success of one job never commits a different job's patch. Multi-file publication has the same [limits](CODING.md) as the ordinary editor.
- All tasks in a batch are visible to the same model. Do not mix unrelated trust domains or tasks that need another task's output. A batch produces separate features on a common base. It does not test how the generated features interact if merged.

## Measurements on RolloutLens

One ordinary workflow, one structured workflow per task and one shared request per round each produced nine implementations of three Go features across three rounds. The first two conditions ran in nearly concurrent pairs. The shared condition was added later after inspecting the high uncached overhead of the individual structured requests. It reused the same ordinary control runs. Each round requested the same features in rotating order.

| Across nine implementations | Direct MCP | Individual structured | Shared |
|---|---:|---:|---:|
| Fresh input | 63,351 | 101,576 | 37,998 |
| Cached input | 595,825 | 19,968 | 0 |
| Output | 20,542 | 17,591 | 10,992 |
| Fresh input plus output | 83,893 | 119,167 | 48,990 |
| Estimated Standard USD | 0.19585 | 0.19053 | 0.09296 |
| Estimated Standard credits | 4.8963 | 4.7632 | 2.3240 |
| Sum of durations in seconds | 522.149 | 300.378 | 165.153 |
| Independent acceptance checks | 108/108 | 108/108 | 108/108 |
| Tasks meeting all checks | 8/9 | 9/9 | 9/9 |

The shared condition used 41.6% fewer fresh input plus output tokens. The individual structured condition used 42.0% more. A repeated prompt prefix was cached much more often in the direct sessions. One new regression test in the direct arm expected six bytes from seven bytes of input. The executable met the independent specification. The study is small and the three jobs within each batch are correlated. It measures the full workflow, including how tasks are grouped. A grouped control without TraceWeir was not tested.

The requested model was GPT-6.1 Terra at low effort. Estimated values use [Standard API pricing](https://developers.openai.com/api/docs/models/gpt-6.1-terra) and [Codex credit rates](https://developers.openai.com/codex/pricing/). Actual account charges were unavailable. All observed cache-write counts were zero. Timing includes preparation, model requests and host checks. Separate acceptance testing and verification are excluded. [Token and cost records](benchmarks/compact_costs.json) and [group outcomes](benchmarks/group_metrics.json) preserve the measured comparisons.
