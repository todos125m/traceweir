# Live coding comparison

We requested three implementations of each of three RolloutLens features per condition. This produced 18 fresh Codex CLI sessions, using the requested model `gpt-6.1-terra`, low effort, and a fresh copy of the Go source each time. The direct arm read the two required files through MCP, applied sequential exact edits and called the build tool. TraceWeir 0.2 attached those files at startup, grouped edits per file, verified the journal and invoked the same host checker in the edit call. The instructions let agents reread files and repeat checks as needed.

| Task, three pairs each | Direct tokens | Coding adapter tokens | Direct seconds | Coding adapter seconds | Black-box checks per condition |
|---|---:|---:|---:|---:|---:|
| Streaming gzip | 209,072 | 162,478 | 167.736 | 141.013 | 36/36 |
| Multi-input merge | 226,362 | 150,662 | 176.855 | 157.657 | 36/36 |
| Largest records | 199,348 | 136,612 | 176.096 | 145.088 | 36/36 |
| **Total** | **634,782** | **449,752** | **520.687** | **443.758** | **108/108** |

In all nine pairs, total tokens and elapsed time were lower with the adapter. Summed process time fell by 76.929 seconds (14.77%). Median paired savings were 9.497 seconds and 25,851 tokens. The agents made 30 MCP calls in the direct arm and 15 in the integrated arm. Five integrated sessions still reread source. The host ran nine build checks in the direct arm and ten in the integrated arm.

The total counts input plus output at turn completion. Most of the 185,030-token difference came from cached input (553,072 versus 368,484). Excluding cached input, the combined count fell from 81,710 to 81,268, or 0.54%, and was lower in four of nine pairs. Output alone fell from 19,274 to 17,388. Neither total measures cost.

One direct edit request targeted an existing test file and the agent corrected it. All builds passed the independent checks. Both conditions completed all nine tasks. These observations do not establish a reduction in final code defects. There were 36 distinct acceptance cases repeated three times per condition. A separate local 2,253-line JSONL sample matched reference outputs for all 18 binaries.

Pairs ran concurrently on one Windows host, with staggered starts in alternating order. Time includes initial context preparation, CLI startup, approvals, model generation and host checks. Independent grading time is excluded. The model can vary, and cache hits, shared machine load and network latencies are uncontrolled. Even after omitting the first pair as a sensitivity check, the remaining eight pairs used 28.47% fewer total tokens and 11.65% less time, but the count excluding cached input increased 17.75%. The full nine pairs are the primary result.

The old per-replacement path and the new per-file path also replayed 21 successful edits from the earlier study. For one complete replay across three tasks, internal conflicts fell from 29 to zero. All six repetitions per task reproduced the earlier formatted files byte for byte. Local retries avoided here are separate from agent errors.

[Run measurements](benchmarks/coding_metrics.json) · [Matched edits](benchmarks/edit_comparison.json) · [Adapter guide](CODING.md)
