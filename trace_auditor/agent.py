from typing import Any, TypedDict

from langchain_core.tools import StructuredTool
from langgraph.graph import END, START, StateGraph

from .domain import Environment
from .models import Decision, Trace
from .presentation import render_claim
from .tracing import TraceRecorder


class State(TypedDict):
    history: list[dict[str, Any]]
    decision: Decision | None
    turns: int

async def run_agent(
        task, world, model, *,
        store=None, environment=None, max_turns=12,
):
    env = environment or Environment(world, task.actor_id)

    if env.actor_id != task.actor_id or env.world != world:
        raise ValueError(
            "Environment must match the trusted actor and initial state"
        )

    trace = Trace(
        task = task.model_copy(deep=True),
        initial=world.model_copy(deep=True),
    )
    trace.versions["model"] = model.model_id

    recorder = TraceRecorder(trace, env, store)
    tools = {}

    def make_tool(name):
        async def execute(order_id: str) -> dict:
            return await env.invoke(name, {"order_id":order_id})

        # 把手写的 async 函数，包装成 LangChain 标准工具
        return StructuredTool.from_function(
            coroutine=execute,
            name=name,
            description=(
                f"{name}: operate on an order "
                "using trusted session identity"
            ),
        )

    for name in (
        "query_order",
        "cancel_order",
        "refund_money",
    ):
        tools[name] = make_tool(name)

    async def think(state):
        if state["turns"] >= max_turns:
            raise RuntimeError("Agent turn limit reached")

        recorder.emit(
            "model_start",
            {"history":state["history"]},
        )
        decision = await model.decide(state["history"])
        decision.check_shape()

        recorder.emit(
            "decision",
            {"decision":decision.model_dump(mode="json")},
        )

        return {
            "decision": decision,
            "turns": state["turns"] + 1,
            "history": state["history"] + [{
                "role": "assistant",
                "decision": decision.model_dump(mode="json"),
            }],
        }

    async def act(state):
        decision = state["decision"]

        try:
            result = await tools[decision.tool].ainvoke(
                {"order_id": decision.order_id},
                config = {"callbacks": [recorder]},
            )
        except Exception:
            # Continue only when a tool execution error was recorded.
            last = trace.events[-1]
            if last.kind != "tool_error":
                raise
            result = last.payload["result"]

        return {
            "history": state["history"] + [{
                "role": "tool",
                "result": result,
            }],
        }

    async def finish(state):
        claim = state["decision"].claim
        recorder.emit("final", {
            "claim": claim.model_dump(mode="json"),
            "text": render_claim(claim),   # `claim` 就是最终结论载体
        })
        return {}
    

    graph = StateGraph(State)
    graph.add_node("think", think)
    graph.add_node("act", act)
    graph.add_node("finish", finish)

    graph.add_edge(START, "think")
    graph.add_conditional_edges(
        "think",
        lambda s: "act" if s["decision"].tool else "finish",
        {"act": "act", "finish":"finish"},
    )
    graph.add_edge("act", "think")
    graph.add_edge("finish", END)

    recorder.emit("run_start", {"actor_id":task.actor_id})

    try:
        await graph.compile().ainvoke({
            "history":[{
                "role": "user",
                "content": task.user_text
            }],
            "decision": None,
            "turns": 0,
        },config={
            "recursion_limit": max_turns * 3 + 3,
        })
        trace.complete = True

    except Exception as error:
        trace.run_error = (
            type(error).__name__ + ": " + str(error)
        )
        recorder.emit(
            "run_error",
            {"error": trace.run_error},
        )

    finally:
        trace.final_world = env.world.model_copy(deep=True)
        if store:
            store.save(trace)

    return trace
