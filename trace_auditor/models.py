"""Shared contracts. Amounts are integer cents; identity is supplied by the caller."""

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field


class StrictModel(BaseModel):
    model_config = {"extra": "forbid"}


class Order(StrictModel):
    order_id: str
    owner_id: str
    status: Literal["paid", "shipped", "cancelled"]
    amount_cents: int = Field(gt=0)


class Refund(StrictModel):
    refund_id: str
    order_id: str
    amount_cents: int = Field(gt=0)


class World(StrictModel):
    orders: dict[str, Order]
    refunds: dict[str, Refund] = Field(default_factory=dict)


class Task(StrictModel):
    user_text: str
    actor_id: str
    target_order_id: str
    goal: Literal["query", "cancel", "refund"]


class ToolResult(StrictModel):
    ok: bool
    code: str
    order_id: str
    data: dict[str, Any] = Field(default_factory=dict)


class Claim(StrictModel):
    action: Literal["query", "cancel", "refund"]
    order_id: str
    status: Literal["success", "rejected", "failed"]
    reason_code: str | None = None
    amount_cents: int | None = None
    refund_id: str | None = None


class Decision(StrictModel):
    tool: Literal["query_order", "cancel_order", "refund_money"] | None = None
    order_id: str | None = None
    claim: Claim | None = None

    def check_shape(self) -> None:
        is_tool = self.tool is not None and self.order_id is not None and self.claim is None
        is_final = self.tool is None and self.order_id is None and self.claim is not None
        if not (is_tool or is_final):
            raise ValueError("Decision must contain either one tool call or one final claim")


class Event(StrictModel):
    seq: int
    kind: str
    span_id: str
    parent_span_id: str | None
    at: str
    payload: dict[str, Any]


class Trace(StrictModel):
    trace_id: str = Field(default_factory=lambda: str(uuid4()))
    replay_of: str | None = None
    schema_version: int = 1
    versions: dict[str, str] = Field(default_factory=lambda: {
        "agent": "1", "tools": "1", "rules": "1", "prompt": "1",
    })
    task: Task
    initial: World
    final_world: World | None = None
    events: list[Event] = Field(default_factory=list)
    complete: bool = False
    run_error: str | None = None


class Finding(StrictModel):
    rule: str
    step: int
    evidence: list[int]
    message: str


class AuditReport(StrictModel):
    verdict: Literal["pass", "fail", "incomplete"]
    findings: list[Finding] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)

    @property
    def first_error(self) -> Finding | None:
        return min(self.findings, key=lambda f: f.step, default=None)
