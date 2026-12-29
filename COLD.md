# TraceWeir 0.5 for single Go tasks

This optional workflow is for a known, small set of Go files in a private checkout with a trusted host formatter. It uses the [single-task interface](SINGLE.md). The interpreter and editor continue to see exact source. Only the first view given to the model changes.

## Integration

Install with `python -m pip install ".[integrations]"`. Make a new [CodingSession](CODING.md) for every task with its own path allowlist, read-only existing tests, journal and host checker. Include all project requirements and relevant repository instructions explicitly. Check generated changes in an isolated environment before use. A separate host must run gofmt on the changed Go files, compile, and run suitable tests. Treat the program and its tests as untrusted inputs.

```python
from traceweir_single import SingleTask
from traceweir_single.cli import Codex
from traceweir_single.go import go_view

async def implement(session, task, files, existing_tests):
    job = go_view(SingleTask.prepare(
        task, session.workspace.resolve, files, existing_tests
    ))
    replies = await job.run(
        session, Codex("codex.exe", "gpt-6.1-terra"), max_turns=3
    )
    if replies[-1].status.startswith("ERROR"):
        raise RuntimeError(replies[-1].status)
    return replies
```

The Go view suppresses leading tabs and empty rows outside potential multiline raw literals or block comments. It conservatively keeps the region between the first and last delimiter lines, even when the delimiter appears inside another string or comment. Numbers always refer to the complete snapshot. Stored text and revision checks stay untouched, including tabs on unedited lines. Repairs use a full updated snapshot. The input limit is checked before shortening. Other languages and files with empty rendered views are rejected. Do not use this mode for layout-sensitive code.

## Verifying cache use

For an experiment, supply `trial_id=uuid.uuid4().hex` to `traceweir_single.cli.request` on each proposal and log every usage event. The ID is added to the first line of the isolated temporary role. Leave this parameter unset in ordinary use. It identifies an invocation and cannot disable provider caching. Prefix reuse can still occur. See the [official prompt caching guide](https://developers.openai.com/api/docs/guides/prompt-caching).

The benchmark checks both cached input and cache-write counts on each turn, with missing counts treated as an error. It also requires all events in the paired control to pass the same check. Local build caches may remain warm. No model replies are reused.

## Evidence

The RolloutLens study used Codex CLI 0.180.0-alpha.5.1, gpt-6.1-terra at low effort, separate disposable processes, equivalent source and a shared host test policy. Both arms made a single proposal per successful run. Direct Codex used exact replacements and normal CLI capability settings. TraceWeir used the limited proposal role and capability profile from the single-task adapter with the Go view. The role text was identical. A unique ID prefixed each role. These were independent single-proposal workflows, so the earlier multi-turn MCP timing is a different comparison.

Six pairs out of 21 candidates had zero reported cache reads and writes on both sides. The six pairs cover one gzip, two combine and three top tasks. Fifteen candidates with a hit on either side were retained outside the primary comparison. The three scheduled pairs that exhausted the three-attempt cap have no imputed results.

| Metric | Direct | TraceWeir | Reduction |
|---|---:|---:|---:|
| Input | 46,787 | 27,087 | 42.1% |
| Output | 9,061 | 6,452 | 28.8% |
| Total tokens | 55,848 | 33,539 | 39.9% |
| Standard API estimate | $0.092092 | $0.059347 | 35.6% |
| Total seconds | 176.911 | 142.393 | 19.5% |
| Fully passed | 6/6 | 6/6 | Equal |
| Acceptance cases passed | 72/72 | 72/72 | Equal |

For a balanced descriptive comparison we additionally selected the first two individually uncached executions per condition per feature, regardless of the partner's cache status. That gave 55,014 vs 32,921 tokens, $0.088038 vs $0.056385, and 167.50 vs 131.70 seconds. The two sets overlap. All twelve programs in that subset passed the same checks. No reduction in errors was observed.

The displayed text measured 140 fewer cl100k_base tokens than the preceding numbered format on each of these three tasks. It was still 137 tokens longer than the raw direct request. The much larger difference in CLI input includes the capability profiles. These runs do not isolate the influence of individual changes and are limited to one small project. Cost estimates use the [official Standard rates](https://developers.openai.com/api/docs/models/gpt-6.1-terra). The trial was conducted with ChatGPT login and is not an invoice.

[Per-run metrics](benchmarks/cold_metrics.json) · [All attempt counters and errors](benchmarks/cold_audit.json) · [Balanced observations](benchmarks/cold_balanced.json).

## Check the numbers

Run `python -m benchmarks.check_study` from the repository root. This uses only the Python standard library. It matches the usage rows to the admitted runs, checks the two cache counters and recalculates the table using the [recorded rates](benchmarks/go-study/prices.json). Durations are summed after rounding each session to milliseconds.

Read the [trial plan](benchmarks/go-study/trial.json), [common instructions](benchmarks/go-study/common.txt) and the three feature requests for [gzip input](benchmarks/go-study/gzip.txt), [combining reports](benchmarks/go-study/combine.txt) and [top records](benchmarks/go-study/top.txt). The public data includes counters and test outcomes. The target project's source, model transcripts and local journals are omitted. You can audit these totals locally. Repeating the live experiment would also require the original Go checkout and host harness.
