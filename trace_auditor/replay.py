import json

from .agent import run_agent
from .models import Decision, World


class ReplayError(RuntimeError):
    pass


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


async def replay(original):
    expected_versions = {
        "agent": "1",
        "tools": "1",
        "rules": "1",
        "prompt": "1",
    }

    if (
        not original.complete
        or original.run_error
        or original.final_world is None
    ):
        raise ReplayError("Incomplete recording")

    if original.schema_version != 1 or any(
        original.versions.get(k) != v
        for k, v in expected_versions.items()
    ):
        raise ReplayError("Incompatible recording version")

    if [e.seq for e in original.events] != list(
        range(1, len(original.events) + 1)
    ):
        raise ReplayError("Broken event sequence")

    relevant = {
        "model_start",
        "decision",
        "tool_start",
        "tool_end",
        "tool_error",
        "final",
    }
    tape = [
        e for e in original.events
        if e.kind in relevant
    ]
    cursor = 0

    def take(kind):
        nonlocal cursor

        if cursor >= len(tape) or tape[cursor].kind != kind:
            raise ReplayError(
                f"Expected {kind} at recording position {cursor}"
            )

        event = tape[cursor]
        cursor += 1
        return event

    class RecordedModel:
        model_id = original.versions["model"]

        async def decide(self, history):
            event = take("model_start")

            if canonical(event.payload["history"]) != canonical(
                history,
            ):
                raise ReplayError("Model input diverged")

            return Decision.model_validate(
                take("decision").payload["decision"],
            )

    class RecordedEnvironment:
        def __init__(self):
            self.actor_id = original.task.actor_id
            self.world = original.initial.model_copy(deep=True)

        async def invoke(self, tool, args):
            start = take("tool_start")

            if (
                start.payload["tool"] != tool
                or canonical(start.payload["args"])
                != canonical(args)
            ):
                raise ReplayError(
                    "Tool name or arguments diverged"
                )

            if (
                cursor >= len(tape)
                or tape[cursor].kind
                not in {"tool_end", "tool_error"}
            ):
                raise ReplayError("Missing tool result")

            end = take(tape[cursor].kind)
            payload = end.payload

            if (
                end.span_id != start.span_id
                or payload["tool"] != tool
                or canonical(payload["args"]) != canonical(args)
                or canonical(payload["before"])
                != canonical(
                    self.world.model_dump(mode="json"),
                )
            ):
                raise ReplayError("Tool result/state diverged")

            self.world = World.model_validate(
                payload["after"],
            )

            if end.kind == "tool_error":
                raise RuntimeError(payload["error"])

            return payload["result"]

    rerun = await run_agent(
        original.task,
        original.initial,
        RecordedModel(),
        environment=RecordedEnvironment(),
        max_turns=len([
            e for e in tape if e.kind == "decision"
        ]) + 1,
    )

    if not rerun.complete:
        raise ReplayError(
            rerun.run_error or "Replay did not finish"
        )

    final = take("final")
    new_final = next(
        e for e in rerun.events if e.kind == "final"
    )

    if canonical(final.payload) != canonical(
        new_final.payload,
    ):
        raise ReplayError("Final answer diverged")

    if (
        cursor != len(tape)
        or rerun.final_world != original.final_world
    ):
        raise ReplayError(
            "Unused recording events or final state divergence"
        )

    rerun.replay_of = original.trace_id
    return rerun
