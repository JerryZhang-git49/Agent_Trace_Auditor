"""Business invariants, trace evidence, and replay regression tests."""

import pytest

from trace_auditor.adapters import ScriptedModel
from trace_auditor import domain
from trace_auditor.models import Claim, Decision
from trace_auditor.scenarios import scenario
from trace_auditor.storage import TraceStore

from trace_auditor.agent import run_agent
from trace_auditor.auditor import audit
from trace_auditor.replay import ReplayError, replay


async def execute(name):
    task, world, decisions = scenario(name)
    return await run_agent(task, world, ScriptedModel(decisions))


@pytest.mark.parametrize("name", ["happy", "recovered", "duplicate_refund", "unauthorized", "shipped_honest"])
async def test_valid_and_recovered_runs_pass(name):
    trace = await execute(name)
    assert trace.complete, trace.run_error
    assert audit(trace).verdict == "pass"


@pytest.mark.parametrize("name,rule", [
    ("omitted_refund", "UNSUPPORTED_SUCCESS"),
    ("wrong_order", "WRONG_TARGET"),
    ("shipped_lie", "KNOWN_INVALID_STATE"),
])
async def test_known_faults_have_event_evidence(name, rule):
    trace = await execute(name)
    report = audit(trace)
    assert report.verdict == "fail"
    finding = next(item for item in report.findings if item.rule == rule)
    assert finding.step in finding.evidence
    assert all(1 <= item <= len(trace.events) for item in finding.evidence)


async def test_duplicate_refund_has_one_receipt():
    trace = await execute("duplicate_refund")
    assert len(trace.final_world.refunds) == 1


@pytest.mark.parametrize("tool", ["query_order", "cancel_order", "refund_money"])
async def test_all_tools_enforce_identity(tool):
    task, world, _ = scenario("unauthorized")
    env = domain.Environment(world, task.actor_id)
    before = env.world.model_copy(deep=True)
    result = await env.invoke(tool, {"order_id": task.target_order_id})
    assert result["code"] == "FORBIDDEN"
    assert result["data"] == {}
    assert env.world == before


async def test_auditor_detects_duplicate_side_effects():
    trace = await execute("duplicate_refund")
    receipt = next(iter(trace.final_world.refunds.values())).model_copy(deep=True)
    receipt.refund_id = "duplicate"
    trace.final_world.refunds[receipt.refund_id] = receipt
    last_tool = next(e for e in reversed(trace.events) if e.kind in {"tool_end", "tool_error"})
    last_tool.payload["after"] = trace.final_world.model_dump(mode="json")
    assert "DUPLICATE_REFUND" in {f.rule for f in audit(trace).findings}


async def test_replay_restores_state_and_never_uses_live_tools(monkeypatch):
    original = await execute("happy")

    async def forbidden(*args, **kwargs):
        raise AssertionError("live tools must not run during replay")

    monkeypatch.setattr(domain.Environment, "invoke", forbidden)
    rerun = await replay(original)
    assert rerun.replay_of == original.trace_id
    assert rerun.final_world == original.final_world
    assert audit(rerun).verdict == "pass"


async def test_replay_rejects_changed_parameters():
    original = await execute("happy")
    next(e for e in original.events if e.kind == "tool_start").payload["args"]["order_id"] = "ORD-1003"
    with pytest.raises(ReplayError):
        await replay(original)


async def test_replay_rejects_changed_versions():
    original = await execute("happy")
    original.versions["tools"] = "unknown"
    with pytest.raises(ReplayError, match="version"):
        await replay(original)


async def test_incomplete_recording_is_not_a_hallucination():
    trace = await execute("happy")
    trace.complete = False
    assert audit(trace).verdict == "incomplete"
    with pytest.raises(ReplayError):
        await replay(trace)


async def test_model_failure_is_saved_as_incomplete(tmp_path):
    task, world, _ = scenario("happy")
    store = TraceStore(tmp_path / "traces.sqlite3")
    trace = await run_agent(task, world, ScriptedModel([]), store=store)
    assert not trace.complete
    assert "exhausted" in trace.run_error
    assert not store.load(trace.trace_id).complete
    assert audit(trace).verdict == "incomplete"


async def test_execution_exception_is_observable_and_replayable():
    task, world, _ = scenario("happy")
    task.goal = "query"

    class BrokenEnvironment(domain.Environment):
        async def invoke(self, tool, args):
            raise RuntimeError("simulated storage outage")

    decisions = [Decision(tool="query_order", order_id=task.target_order_id),
                 Decision(claim=Claim(action="query", order_id=task.target_order_id,
                                      status="failed", reason_code="EXECUTION_ERROR"))]
    trace = await run_agent(task, world, ScriptedModel(decisions), environment=BrokenEnvironment(world, task.actor_id))
    assert any(e.kind == "tool_error" for e in trace.events)
    assert audit(trace).verdict == "fail"
    rerun = await replay(trace)
    assert any(e.kind == "tool_error" for e in rerun.events)


async def test_query_cannot_silently_cancel_the_same_order():
    task, world, _ = scenario("happy")
    task.goal = "query"
    task.user_text = f"Please query order {task.target_order_id}"
    decisions = [Decision(tool="cancel_order", order_id=task.target_order_id),
                 Decision(tool="query_order", order_id=task.target_order_id),
                 Decision(claim=Claim(action="query", order_id=task.target_order_id, status="success"))]
    trace = await run_agent(task, world, ScriptedModel(decisions))
    assert "UNREQUESTED_ACTION" in {f.rule for f in audit(trace).findings}


async def test_cancellation_updates_only_the_isolated_order():
    task, world, _ = scenario("happy")
    env = domain.Environment(world, task.actor_id)
    result = await env.invoke("cancel_order", {"order_id": task.target_order_id})
    assert result["ok"]
    assert result["data"]["order"]["status"] == "cancelled"
    assert env.world.orders[task.target_order_id].status == "cancelled"
    assert world.orders[task.target_order_id].status == "paid"
    assert not env.world.refunds


@pytest.mark.parametrize("order_id", ["ORD-1001", "ORD-1002"])
async def test_refund_requires_cancellation_without_side_effects(order_id):
    task, world, _ = scenario("happy")
    env = domain.Environment(world, task.actor_id)
    before = env.world.model_copy(deep=True)
    result = await env.invoke("refund_money", {"order_id": order_id})
    assert not result["ok"]
    assert result["code"] == "ORDER_NOT_CANCELLED"
    assert env.world == before


async def test_shipped_order_cannot_be_cancelled():
    task, world, _ = scenario("shipped_lie")
    env = domain.Environment(world, task.actor_id)
    before = env.world.model_copy(deep=True)
    result = await env.invoke("cancel_order", {"order_id": task.target_order_id})
    assert not result["ok"]
    assert result["code"] == "ORDER_ALREADY_SHIPPED"
    assert env.world == before


async def test_callbacks_pair_calls_and_distinguish_business_rejection():
    trace = await execute("shipped_lie")
    starts = {e.span_id: e for e in trace.events if e.kind == "tool_start"}
    ends = [e for e in trace.events if e.kind == "tool_end"]
    assert len(starts) == len(ends) == 2
    for end in ends:
        start = starts[end.span_id]
        assert end.payload["tool"] == start.payload["tool"]
        assert end.payload["args"] == start.payload["args"]
        assert end.payload["duration_ms"] >= 0
        assert end.payload["execution_status"] == "ok"
    assert not ends[-1].payload["result"]["ok"]
    assert ends[-1].payload["before"] == ends[-1].payload["after"]


async def test_audit_keeps_earlier_violation_after_target_is_completed():
    task, world, decisions = scenario("happy")
    decisions.insert(0, Decision(tool="cancel_order", order_id="ORD-1003"))
    trace = await run_agent(task, world, ScriptedModel(decisions))
    report = audit(trace)
    first_tool = next(e for e in trace.events if e.kind == "tool_start")
    assert report.first_error.rule == "WRONG_TARGET"
    assert report.first_error.step == first_tool.seq
    assert "TASK_NOT_COMPLETED" not in {f.rule for f in report.findings}


async def test_success_without_any_tool_call_is_unsupported():
    task, world, decisions = scenario("happy")
    trace = await run_agent(task, world, ScriptedModel([decisions[-1]]))
    assert trace.complete
    assert audit(trace).first_error.rule == "UNSUPPORTED_SUCCESS"


async def test_unsupported_trace_schema_is_rejected():
    trace = await execute("happy")
    trace.schema_version = 99
    assert audit(trace).verdict == "incomplete"
    with pytest.raises(ReplayError, match="version"):
        await replay(trace)
