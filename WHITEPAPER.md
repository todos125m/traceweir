# TraceWeir — reconstructing stale tool decisions from a versioned event stream

Technical report 0.1 · Local Python runtime · December 2026

## Abstract

A successful tool response can embody an obsolete decision. We study a failure in which concurrent workers read the same mutable value, independently derive valid updates and overwrite one another. TraceWeir records versions at dispatch and admits each returned patch only if its declared observations are still current. Its debugger reconstructs the state seen at any event boundary without contacting a model or reissuing a tool call. We provide conditional arguments for serial equivalence and prefix reconstruction, a finite schedule explorer, and an experiment on three injected fault families and one clean control. Across 120 paired trials per family the guarded executor detected each injected fault. It restored the intended outcome for duplicate edits and lost updates. It blocked an invalid publication but did not finish that task. On the healthy control the median additional running time was 1.967 ms. This is a study of local mechanisms under specified inputs. It does not estimate reliability across deployed language models.

## 1. Motivation and related systems

In a long run, the final state can disagree with the list of successful calls. If workers A and B both receive a counter at zero and return one, the tool logs look plausible. A stored final value of one leaves the investigator asking whether the second worker read an obsolete value, failed to run, or intended an assignment. Capturing the declared transition and the observed key versions separates those cases.

[Anthropic's multi-agent engineering report](https://www.anthropic.com/engineering/multi-agent-research-system) discusses judging terminal results when valid trajectories vary. [OpenAI's account of harness engineering](https://openai.com/index/harness-engineering/) motivates explicit constraints around autonomous work. [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) provides checkpoints and thread history. Those capabilities are useful alongside a tool-level record that identifies the reads invalidated by a neighboring commit. [Google Research's agent scaling study](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/) examines error propagation across coordination architectures. Our experiment isolates particular execution failures and does not reproduce that study.

The concurrency protocol follows the validation idea in [Kung and Robinson, On Optimistic Methods for Concurrency Control](https://doi.org/10.1145/319566.319567). The engineering contribution is an inspectable combination of speculative JSON proposals, dependency blocking, evidence validation and SDK bindings. We make no novelty claim about optimistic concurrency itself.

## 2. Model

Let K be a finite set of identifiers. State S is a partial map from K to JSON values. V assigns a nonnegative integer version to every key. A missing key starts at zero and a populated key at one. Each accepted write increments the corresponding version, including writes that leave the value unchanged. Values can be null. The patch language has no implicit deletion.

A step i has a tool, arguments, read set Rᵢ, write set Wᵢ, declared prerequisite steps and finite attempt and timeout limits. A step becomes eligible once every prerequisite is terminal. Any unsuccessful prerequisite blocks the step. Eligible steps with successful prerequisites receive independent copies of the selected values. An attempt captures V restricted to Rᵢ ∪ Wᵢ. Including write-only keys intentionally rejects some blind writes a weaker policy could serialize.

For a returned patch Pᵢ, the commit lane requires all observed versions to agree with current versions, exactly the declared output keys, valid finite JSON and sufficient capacity for the proposed state. A stale proposal can be retried on a fresh snapshot. An invalid proposal fails. Timeout and ordinary handler faults can consume another attempt. The application can impose an allowlist and a write-key policy. The repeat detector is a separate, explicit admission component for hosts generating plans. It can include a revision when repeating a call after state changes is meaningful.

## 3. Guarantees and assumptions

### Proposition 1 — serial equivalence of accepted patches

Assume each tool depends only on its supplied input, arguments and attempt metadata, produces a deterministic result for those inputs and causes no external effects. Assume one commit lane per run and no unrecorded state changes. The final state equals a sequential evaluation of accepted attempts in publication order with their recorded attempt metadata.

**Argument.** Initially both executions have the same S and V. Suppose they agree after k accepted attempts. For candidate k+1 the equality test rules out an intervening write to any declared read key because every such write strictly increments its version. The supplied reads therefore equal the sequential reads at this point. The tool computes the same patch by assumption. The lane verifies the output domain and constructs the full candidate state before publication. Applying that patch preserves equality of both state and version maps. Rejections and retries do not contribute a patch. Induction proves the claim.

This argument does not imply that all legal serialization orders yield the same answer. The production scheduler freezes a ready set, evaluates it concurrently, and applies decisions in declaration order. Deadlines and exceptions can vary between live runs. Input nondeterminism should be captured as data when repeatable behavior matters.

### Proposition 2 — prefix reconstruction

For an intact stream generated by this protocol, folding the initial manifest and subsequent commit records through offset j reconstructs the recorded state at j. Every successful publication has one corresponding recorded patch. All other event kinds leave S unchanged. Induction over the contiguous offsets gives the result. The persisted record defines the decision if the process stops after recording a commit and before updating its in-memory copy. A prefix without a finish event is explicitly incomplete.

The reader validates version vectors, producer references, terminal status, conflict keys, attempt sequence and final state digest. The separate schedule checker verifies candidate selection and decision order for completed streams. A deliberately reordered but semantically equivalent pair of independent steps forms a regression test for that distinction. Digests are unkeyed. A privileged writer could replace the entire record. A valid stream is not proof of an external effect or of the truth of an answer.

### Bounded execution

Each dispatch consumes one unit of the global attempt budget. Each step also has its own attempt cap. On exhaustion, ready work receives terminal decisions and failures block descendants. A finite acyclic graph has an eligible node whenever work remains between waves. Together these facts give termination provided every handler completes or cooperates with cancellation and the store returns. An infinite CPU loop, a handler suppressing cancellation, or unbounded system I/O violates those assumptions. Run untrusted work outside this process.

## 4. Implementation and observability

The registry accepts asynchronous Python functions. Incoming JSON is checked for duplicate fields, unsupported values, excessive nesting and size. The plan validator rejects unknown prerequisites and cycles. A static analyzer reports possible write races and unbound reads. A separate Python AST visitor flags examples of blocking calls, external effects and mutable defaults. Its findings are conservative hints. Alias resolution and data flow are incomplete.

SQLite stores one indexed event body per offset and a run head. A short immediate transaction checks the expected offset, inserts the event and advances the head. Readers use a consistent transaction. Multiple runs can share the database, but state versions are scoped to one run. Each commit decision incurs serialization and persistence work. The async event loop performs the local storage calls synchronously. Persistent WAL costs and writer contention should be measured before high-throughput service deployment.

The debugger follows prerequisite, producer and overwrite edges. A conflicting attempt can point to the intervening writer even when it produced no committed patch. This is operational provenance under the specified model. It does not establish a statistical causal effect. A branch uses a verified historical state to start a new execution. A recovery proposal can carry committed values across a cut with no requests in flight. A separate recheck mode invokes explicitly approved tools again to test drift against the historical inputs.

OpenTelemetry spans record attempt outcomes, tool labels and attempt numbers. The application chooses the exporter. The SDK bindings expose the engine as one MCP tool, an Agents SDK function tool or a LangGraph node. No binding can prevent another part of the host from bypassing the engine.

## 5. Experimental method

The [harness](benchmarks/run.py) runs 120 paired trials per workload after four discarded warm-up pairs. Mode order alternates. The clock is perf_counter_ns. Timing starts before workload construction and ends after serializing responses. The guarded path includes an in-memory SQLite journal and verified readback. Both modes share Python tool implementations. The baseline applies proposals directly in graph-layer order with no stale check, output contract, rejection logic or journal. This intentionally small counterfactual does not represent the default behavior of any framework.

The edit workload requests the same footer four to eight times. An explicit admission window with a repeat threshold of one stops further requests. Success requires exactly one footer. The concurrent workload dispatches two to four increments from the same value and copies the result to a report. Success requires the correct accumulated value in both locations. The cascade emits an undeclared review flag, then stages and publishes the document. Success requires valid publication with the flag unchanged. The healthy control increments a counter, adds independent metadata and takes a snapshot.

A catch requires the matching repeat, conflict or invalid-output signal. A blocked descendant alone earns no credit. The clean control has no injected fault. Token counts sum cl100k_base encodings of individual serialized patches and error notices, excluding hidden speculative output, input prompts and model reasoning. Timing excludes tokenization and grading. The output contract for this benchmark is a transcript assembled by the harness. A host sending only the final result would have different counts.

## 6. Findings and limits

The [full table](BENCHMARK_RESULTS.md) and [raw records](benchmarks/raw_metrics.json) preserve observed timings. In the duplicate-edit workload the guarded path returned 4,308 tokens against 27,988 and increased median time by 0.403 ms. In the counter workload it returned 4,800 tokens against 2,400 and added 3.490 ms at the median. Here the rejected attempts generated visible notices on very small replies. In the cascade the guarded path stopped the invalid update and its descendants. Both modes scored zero completions. A safe stop was valuable even though it did not produce the requested artifact.

The clean control completed every time in both modes. The observed p99 increased from 0.716 to 3.103 ms. Quantiles use nearest rank and the reported overhead subtracts matching quantiles. With 120 observations the 99th percentile is the second largest observation and can move considerably across machines. Repeating a deterministic fault tests implementation consistency. The 360 injected trials are not independent samples of naturally occurring incidents.

The explorer enumerates finite read and publish transitions with one attempt per step, allowing interleavings beyond production waves. It returns a stale-publication witness where one exists in the explored graph. A truncated search leaves unexplored states. Neither an empty witness nor these benchmarks establish universal safety. Broader validation would require independently collected workflows, real model decisions, a stronger baseline with matching persistence, measurements on disk and a policy for irreversible operations outside the state model.
