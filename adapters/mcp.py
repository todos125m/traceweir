"""Register a validated proposal plan as an MCP tool."""

from mcp.server import MCPServer

from traceweir.codec import encode
from traceweir.engine import Engine
from traceweir.model import Plan


def install(server: MCPServer[object], engine: Engine) -> None:
    @server.tool(name="run_plan", structured_output=False)
    async def run_plan(plan_json: str) -> str:
        """Run a TraceWeir plan and return its recorded result as JSON."""
        result = await engine.run(Plan.loads(plan_json))
        return encode(result.document())
