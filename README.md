# TraceWeir

**Catch stale tool calls and replay the decisions behind them.**

![Two workers read 0. TraceWeir retries a stale write at event 5, then the counter reaches 2 at event 7. Replay shows both states.](docs/counter-replay.gif)

[Try the demo locally](#see-the-collision) · 16-second animation of a recorded CLI run · No API key needed

Two workers read a counter at zero. Each writes one. Both tools succeed, but you lose an increment.

TraceWeir checks the versions each worker saw before it accepts a write. It retries stale proposals and stores every decision in SQLite. You can step back to the conflicting read without running either tool again.

[Go coding study](COLD.md) · [Technical paper](WHITEPAPER.md) · [Offline benchmarks](BENCHMARK_RESULTS.md) · [Release notes](https://github.com/todos125m/traceweir/releases/tag/v0.5.0) · [MIT](LICENSE)

## See the collision

Use Python 3.12+ in an active virtual environment. The demo uses a local SQLite file and needs no model or API key. Choose a fresh run ID if you repeat it.

```sh
python -m pip install "https://github.com/todos125m/traceweir/releases/download/v0.5.0/traceweir-0.5.0-py3-none-any.whl"
traceweir demo --id sample
traceweir matrix sample
```

From a source checkout, you can install with `python -m pip install .` instead. The demo detects one conflict and finishes with `counter = 2`.

```text
step     |  1  2  3
worker_0 |  +  .  .
worker_1 |  ~  +  .
validate |  .  .  +
+ committed   ~ retry   ! failed   - blocked   . idle
```

The first wave launched both increments. At event 4 the first write advanced the counter. The second proposal still referred to its previous version. Event 5 records the conflict. Worker 1 reads again at event 6 and commits at event 7.

```sh
traceweir timeline sample
traceweir show sample --at 4
traceweir show sample --at 5
traceweir show sample --at 7
traceweir why sample worker_1
traceweir debug sample
```

Inside the debugger try `go 3`, `pending`, `continue`, `state`, `go 7`, `diff 3` and `why worker_1`. The debugger reads recorded events. The distinct `recheck` command executes only the built-ins you explicitly select.

## What's new in 0.5.0

The optional [Go coding workflow](COLD.md) gives a coding agent a compact numbered view of selected files. It keeps edit coordinates tied to the original revisions. A host you control formats, builds and tests the patch.

We ran three features on one Go CLI with direct Codex and TraceWeir. **Six of 21 candidate pairs** reported zero cache reads and writes on both sides. In those six pairs, the TraceWeir workflow used **39.9% fewer total tokens**.

| Across the six matched pairs | Direct Codex | TraceWeir |
|---|---:|---:|
| Input + output tokens | 55,848 | 33,539 |
| Total elapsed time | 176.91 s | 142.39 s |
| Estimated API cost | $0.092092 | $0.059347 |
| Acceptance checks passed | 72/72 | 72/72 |

Both paths passed all checks. The comparison includes a smaller CLI tool configuration as well as changes to the source view and edit format. It cannot isolate the effect of the formatter or predict savings on other projects. [Inspect all attempts](benchmarks/cold_audit.json) or [check the arithmetic locally](COLD.md#check-the-numbers).

## Execution model

```mermaid
flowchart LR
    P[JSON plan] --> G[Policy and DAG validation]
    G --> S[Private versioned snapshots]
    S --> A[Async proposals]
    A --> C{Fresh at commit?}
    C -->|stale, within budget| S
    C -->|valid| W[Record patch, publish state]
    C -->|terminal rejection| B[Block dependent steps]
    W --> J[(SQLite journal)]
    B --> J
    J --> R[Replay and wave verification]
    R --> T[Terminal debugger]
    R --> E[Rubric and recovery plan]
    A --> O[OpenTelemetry spans]
```

The program records each selection and decision. A single writer resolves ready work in plan order, regardless of coroutine completion order. It can retry pure proposals. Never register tools that perform irreversible I/O. The engine cannot roll back external effects. Timeouts require cooperative Python code. Trace content stays in a local database and may include sensitive inputs.

## Offline engine benchmarks

120 measured pairs per workload on Windows with Python 3.14. Each pair ran the same local tool functions with and without checks. Timings include in-memory SQLite journaling and readback for TraceWeir. The baseline directly applied proposals. These are deterministic fault injections and a healthy control.

| Workload | Completed, baseline → guarded | p50 ms, baseline → guarded | p99 ms, baseline → guarded | Reply tokens, baseline → guarded |
|---|---:|---:|---:|---:|
| Duplicate edits | 0% → 100% | 0.688 → 1.091 | 1.440 → 2.710 | 27,988 → 4,308 |
| Lost update | 0% → 100% | 0.489 → 3.980 | 0.879 → 6.966 | 2,400 → 4,800 |
| Invalid cascade | 0% → 0% | 0.424 → 1.792 | 0.622 → 2.379 | 11,484 → 1,800 |
| Clean control | 100% → 100% | 0.414 → 2.381 | 0.716 → 3.103 | 1,800 → 1,800 |

Every injected fault triggered its expected detector. The cascade stopped before publication and scored incomplete. Conflict notices doubled response tokens on the tiny counter workload. Tokens are counted on serialized outputs using cl100k_base. There were no model calls. See the [protocol and limitations](WHITEPAPER.md).

## Bring an execution plan

The [counter example](examples/counter.json) declares reads, writes and prerequisites. Tools return an object with exactly their declared writes. Each attempt receives a fresh copy of the arguments and inputs. See [built-ins](src/traceweir/tools.py) for the call signature.

```sh
traceweir plan examples/counter.json
traceweir explore examples/counter.json
traceweir run examples/counter.json --id repeat
traceweir compare sample repeat
traceweir grade sample examples/rubric.json
traceweir suite examples/suite.json --details
traceweir verify
```

`explore` searches a bounded abstraction with one attempt per step. Check `exhaustive` before interpreting the result. `verify` checks SQLite, event links, semantic transitions and ordering of finished runs. It lists unfinished streams separately. Exit 1 represents a failed run or evaluation. Exit 2 indicates an input, database or operational error.

## Connect a host

Install `python -m pip install ".[integrations]"`. Create a shared engine and keep the store open for the lifetime of the host. Close the store on shutdown.

```python
from traceweir.store import Store
from traceweir.engine import Engine
engine = Engine(Store("agent.sqlite"))
```

### MCP Python SDK 2

```python
from mcp.server import MCPServer
from adapters.mcp import install
server = MCPServer("plans")
install(server, engine)
```

The host owns transport startup. The registered tool accepts `plan_json` as a string. For a fully configured server, use its existing instance in the call to `install`.

### OpenAI Agents SDK

```python
from agents import Agent
from adapters.agents_sdk import as_tool
agent = Agent(name="Planner", tools=[as_tool(engine)])
```

### LangGraph

```python
from langgraph.graph import StateGraph, START, END
from adapters.langgraph import Channels, node
app = StateGraph(Channels).add_node("run", node(engine)).add_edge(START,"run").add_edge("run",END).compile()
```

The bindings expose one plan per invocation. They do not intercept unrelated framework tools. [SDK tests](tests/test_integrations.py) invoke the MCP server method, Agents SDK tool context, compiled LangGraph and an in-memory OpenTelemetry exporter.

## Inspect and recover

| Goal | Command |
|---|---|
| Review Python source without importing it | `traceweir lint my_tools.py` |
| See which writes invalidated proposals | `traceweir review sample` |
| Verify deterministic wave order | `traceweir schedule sample` |
| Print a graph for Graphviz | `traceweir dot sample` |
| Print masked structural evidence | `traceweir shape sample` |
| Check for tool drift by explicitly re-executing | `traceweir recheck sample --pure increment` |
| Generate a continuation from a quiet cut | `traceweir resume-plan sample --at 5` |
| Export a complete record to a new file | `traceweir export sample sample.jsonl` |
| Load into a separate database | `traceweir --db other.sqlite import sample.jsonl` |

Exported JSONL includes raw inputs and patches. Review masked output before sharing because graph shape can still identify a task. Checksums detect accidental changes. They provide no authentication against a database writer.

## Previous coding studies

### Single tasks

[Single-task coding in 0.4](SINGLE.md) sends explicitly selected source to a short-lived patch generator. The host checks the requested changes and can request a repair if the build fails or a required test file is missing.

### Batch requests

[Version 0.3 can share one source snapshot across independent tasks](COMPACT.md). On three rounds of three Go tasks, fresh input plus output fell 41.6% with grouped requests. Separate structured requests used 42.0% more than direct MCP.

### Coding adapter

[The opt-in coding adapter](CODING.md) can supply selected source at startup and combine a batch of edits with a build check. Each file gets a single ordered edit step. Existing engine and framework integrations keep their previous behavior.

[18 live Codex sessions](AGENT_RESULTS.md) on three Go tasks used 29.15% fewer total tokens and 14.77% less time with this integration. Removing cached input leaves a 0.54% difference. Both arms passed the same checks.

## Run the checks

From a clean source checkout in a virtual environment, run the following commands. The [dependency snapshot](requirements-lock.txt) records the reference setup on Windows with CPython 3.14.

```sh
python -m pip install ".[dev,integrations]"
python -m ruff check src adapters tests benchmarks
python -m mypy --strict src adapters tests benchmarks
python -m pytest -q --cov=traceweir --cov=traceweir_batch --cov=traceweir_single --cov=adapters tests
python -m benchmarks.run --verify
python -m benchmarks.check_study
```

The first tokenization run downloads a public tokenizer vocabulary. The offline benchmark reruns 960 local executions and compares outcomes, serialized replies, token counts and hashes. It retains historical timings. The study check recomputes the totals from recorded usage and calls no model.

[MIT license](LICENSE) · [Regression tests](tests) · [Benchmark data](benchmarks)
