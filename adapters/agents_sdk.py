"""Provide an OpenAI Agents SDK function tool with a strict plan boundary."""

from agents import FunctionTool, function_tool

from traceweir.codec import encode
from traceweir.engine import Engine
from traceweir.model import Plan


def as_tool(engine: Engine) -> FunctionTool:
    @function_tool(failure_error_function=None)
    async def run_plan(plan_json: str) -> str:
        """Evaluate a JSON proposal plan and return committed state."""
        result = await engine.run(Plan.loads(plan_json))
        return encode(result.document())

    return run_plan
