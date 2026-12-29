import asyncio

from agents.tool_context import ToolContext
from langgraph.graph import END, START, StateGraph
from mcp.server import MCPServer
from mcp.types import CallToolResult, TextContent
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from adapters.agents_sdk import as_tool
from adapters.langgraph import Channels, node
from adapters.mcp import install
from traceweir.builder import counter_plan
from traceweir.codec import decode, encode, obj
from traceweir.engine import Engine
from traceweir.store import Store

PLAN = encode(counter_plan().document())


def test_mcp() -> None:
    with Store() as store:
        server: MCPServer[object] = MCPServer("local")
        install(server, Engine(store))
        result = asyncio.run(server.call_tool("run_plan", {"plan_json": PLAN}))
        assert isinstance(result, CallToolResult)
        item = result.content[0]
        assert isinstance(item, TextContent)
        assert obj(decode(item.text))["state"] == {"counter": 2}
        assert len(store.list_runs()) == 1


def test_agents_sdk() -> None:
    with Store() as store:
        tool = as_tool(Engine(store))
        assert tool.name == "run_plan"
        assert tool.params_json_schema["required"] == ["plan_json"]

        async def invoke() -> object:
            return await tool.on_invoke_tool(
                ToolContext(
                    context=None,
                    tool_name=tool.name,
                    tool_call_id="call_1",
                    tool_arguments=encode({"plan_json": PLAN}),
                ),
                encode({"plan_json": PLAN}),
            )

        raw = asyncio.run(invoke())
        assert isinstance(raw, str) and obj(decode(raw))["conflicts"] == 1


def test_langgraph() -> None:
    with Store() as store:
        graph = StateGraph(Channels)
        graph.add_node("evaluate", node(Engine(store)))
        graph.add_edge(START, "evaluate")
        graph.add_edge("evaluate", END)
        app = graph.compile()
        state: Channels = {"plan_json": PLAN}
        output = asyncio.run(app.ainvoke(state))
        assert output["result"]["complete"] and output["result"]["state"] == {
            "counter": 2
        }


def test_spans() -> None:
    provider = TracerProvider(shutdown_on_exit=False)
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    with Store() as store:
        asyncio.run(
            Engine(store, tracer=provider.get_tracer("integration")).run(
                counter_plan()
            )
        )
    spans = sink.get_finished_spans()
    assert len(spans) == 4
    assert all(
        set(s.attributes or {})
        == {
            "traceweir.step",
            "traceweir.tool",
            "traceweir.attempt",
            "traceweir.outcome",
        }
        for s in spans
    )
    provider.shutdown()
