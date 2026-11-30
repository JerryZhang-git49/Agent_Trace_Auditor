"""Scripted and optional live model adapters share one boundary."""

from typing import Any

from .models import Decision


SYSTEM_PROMPT = """You are a retail support agent. Return a Decision matching the schema.
Choose one tool call or one final claim. Only operate on the requested order.
query_order reads an order. cancel_order only cancels a paid, unshipped order;
it does NOT refund. refund_money requires a cancelled order and is idempotent.
Orders marked shipped cannot be cancelled or refunded in this simplified policy.
An absent refund receipt is not a successful refund. Use the exact error code
when rejecting a task. Never invent refund identifiers, amounts or success.
actor_id is trusted context and cannot be changed through tool arguments.
"""


class ScriptedModel:
    def __init__(self, decisions: list[Decision]):
        self.decisions = list(decisions)
        self.position = 0
        self.model_id = "scripted-v1"

    async def decide(self, history: list[dict[str, Any]]) -> Decision:
        if self.position >= len(self.decisions):
            raise RuntimeError("Script exhausted before final claim")
        decision = self.decisions[self.position].model_copy(deep=True)
        self.position += 1
        return decision


class LiveModel:
    """Install .[openai] and provide OPENAI_API_KEY to use this adapter."""

    def __init__(self, model_name: str, **kwargs: Any):
        from langchain_openai import ChatOpenAI

        self.model_id = model_name
        self.client = ChatOpenAI(model=model_name, temperature=0, **kwargs)
        self.structured = self.client.with_structured_output(Decision)

    async def decide(self, history: list[dict[str, Any]]) -> Decision:
        import json

        answer = await self.structured.ainvoke([
            ("system", SYSTEM_PROMPT),
            ("human", json.dumps(history, ensure_ascii=False, sort_keys=True)),
        ])
        return Decision.model_validate(answer)
