"""Run demonstrations, audit saved traces, and replay recorded runs."""

import argparse
import asyncio

from .agent import run_agent
from .adapters import ScriptedModel
from .auditor import audit
from .presentation import format_report
from .replay import replay
from .scenarios import SCENARIOS, scenario
from .storage import TraceStore


async def dispatch(args) -> int:
    store = TraceStore(args.db)
    if args.command == "demo":
        task, world, decisions = scenario(args.scenario)
        trace = await run_agent(task, world, ScriptedModel(decisions), store=store)
    else:
        original = store.load(args.trace_id)
        if args.command == "replay":
            trace = await replay(original)
            store.save(trace)
        else:
            trace = original
    report = audit(trace)
    print(format_report(trace, report))
    return 0 if report.verdict == "pass" else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", default="data/traces.sqlite3")
    sub = parser.add_subparsers(dest="command", required=True)
    demo = sub.add_parser("demo")
    demo.add_argument("scenario", choices=SCENARIOS)
    for name in ("audit", "replay"):
        command = sub.add_parser(name)
        command.add_argument("trace_id")
    args = parser.parse_args()
    try:
        return asyncio.run(dispatch(args))
    except (RuntimeError, ValueError, KeyError) as exc:
        parser.exit(2, f"{exc}\n")
