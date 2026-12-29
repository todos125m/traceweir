"""A LangGraph node with a single output channel."""

from typing import NotRequired, TypedDict

from langchain_core.runnables import RunnableLambda

from traceweir.codec import Doc
from traceweir.engine import Engine
from traceweir.model import Plan


class Channels(TypedDict):
    plan_json: str
    result: NotRequired[Doc]


def node(engine: Engine) -> RunnableLambda[Channels, dict[str, Doc]]:
    async def evaluate(state: Channels) -> dict[str, Doc]:
        result = await engine.run(Plan.loads(state["plan_json"]))
        return {"result": result.document()}

    return RunnableLambda[Channels, dict[str, Doc]](evaluate)
