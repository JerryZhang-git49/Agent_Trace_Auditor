"""Render fixed claim templates so the text cannot contradict structured fields."""

from .models import AuditReport, Claim, Trace


def render_claim(claim: Claim) -> str:
    if claim.status != "success":
        return f"{claim.action} {claim.order_id}: {claim.status} ({claim.reason_code or 'UNSPECIFIED'})"
    if claim.action == "refund":
        return f"Refund succeeded for {claim.order_id}: {claim.amount_cents} cents; receipt={claim.refund_id}"
    return f"{claim.action} succeeded for {claim.order_id}"


def format_report(trace: Trace, report: AuditReport) -> str:
    lines = [f"Trace: {trace.trace_id}", f"Verdict: {report.verdict}"]
    for event in trace.events:
        details = event.payload
        text = details.get("tool", "") or details.get("text", "")
        if "result" in details:
            text += f" -> {details['result']['code']}"
        lines.append(f"  {event.seq:02} {event.kind} {text}")
    first = report.first_error
    if first:
        lines.append(f"First proven violation: event {first.step} [{first.rule}]")
    for item in report.findings:
        lines.append(f"  [{item.rule}] event={item.step}, evidence={item.evidence}: {item.message}")
    lines.extend(f"  Note: {note}" for note in report.notes)
    return "\n".join(lines)
