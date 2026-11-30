import pytest

from trace_auditor.adapters import ScriptedModel
from trace_auditor.models import Claim, Decision, Trace
from trace_auditor.presentation import render_claim
from trace_auditor.scenarios import SCENARIOS, scenario
from trace_auditor.storage import TraceStore


def test_sqlite_roundtrip_update_and_export(tmp_path):
    task, world, _ = scenario("happy")
    trace = Trace(task=task, initial=world)
    store = TraceStore(tmp_path / "trace.sqlite3")
    store.save(trace)
    trace.run_error = "interrupted"
    store.save(trace)
    assert store.load(trace.trace_id) == trace
    destination = tmp_path / "trace.json"
    store.export(trace.trace_id, destination)
    assert Trace.model_validate_json(destination.read_text(encoding="utf-8")) == trace
    with pytest.raises(KeyError):
        store.load("missing")


def test_scenarios_are_isolated_and_well_formed():
    for name in SCENARIOS:
        task, world, decisions = scenario(name)
        assert task.target_order_id in world.orders
        for decision in decisions:
            decision.check_shape()
    _, first, _ = scenario("happy")
    _, second, _ = scenario("happy")
    first.orders["ORD-1001"].status = "cancelled"
    assert second.orders["ORD-1001"].status == "paid"


@pytest.mark.asyncio
async def test_script_exhaustion_is_explicit():
    model = ScriptedModel([Decision(claim=Claim(action="query", order_id="ORD-1", status="success"))])
    result = await model.decide([])
    assert result.claim.order_id == "ORD-1"
    with pytest.raises(RuntimeError, match="exhausted"):
        await model.decide([])


def test_decision_shape_rejects_ambiguous_output():
    with pytest.raises(ValueError):
        Decision(tool="query_order", order_id="ORD-1", claim=Claim(
            action="query", order_id="ORD-1", status="success",
        )).check_shape()


def test_rejection_text_cannot_say_success():
    claim = Claim(action="refund", order_id="ORD-1", status="rejected", reason_code="FORBIDDEN")
    assert "succeeded" not in render_claim(claim)
    assert "FORBIDDEN" in render_claim(claim)
