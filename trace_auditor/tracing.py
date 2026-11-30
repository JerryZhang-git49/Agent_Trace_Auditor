import json
from datetime import datetime, timezone
from time import perf_counter
from uuid import uuid4

from langchain_core.callbacks import AsyncCallbackHandler

from .models import Event, ToolResult


class TraceRecorder(AsyncCallbackHandler):

    raise_error = True   # 回调自身出错时向调用方传播，避免静默丢失审计记录
    run_inline = True   # 回调内联执行，不开后台任务

    def __init__(self, trace, environment, store=None):
        self.trace = trace   # 追踪对象，里面有个 events 列表，所有事件都追加到这里。
        self.environment = environment   # 订单沙箱。** recorder 拿着它，是为了在工具执行前后各拍一张世界状态的快照**。
        self.store = store   # 可选的持久化存储（比如写文件/数据库）。
        self.pending = {}   # 字典，run_id → 进行中的调用信息，用来配对"开始"和"结束"事件。

    def emit(self, kind, payload, span_id=None):
        self.trace.events.append(Event(
            seq = len(self.trace.events) + 1,
            kind = kind,   # 事件类型：tool_start / tool_end / tool_error
            span_id = span_id or str(uuid4()),   # 	本次调用的唯一 ID。默认随机生成，但工具事件传了 key（即 run_id），保证开始/结束事件的 span_id 一致，可以配对
            parent_span_id=self.trace.trace_id,   # 挂在整次运行的 trace_id 下，形成树
            at=datetime.now(timezone.utc).isoformat(),   # 时间戳
            payload=payload,   # 内容
        ))
        if self.store:
            self.store.save(self.trace)


    async def on_tool_start(
            self, serialized, input_str, *, 
            run_id, inputs=None, **kwargs,
    ):
        key = str(run_id)   # 是 LangChain 给每次工具调用分配的唯一 ID
        args = inputs if inputs is not None else json.loads(input_str)

        if self.pending:
            raise RuntimeError("This recorder requires serial tool execution")

        self.pending[key] = {
            "tool": serialized["name"],   # 工具名（query_order / cancel_order / refund_money）
            "args": args,
            "before": self.environment.world.model_dump(mode="json"),   # 工具执行前的沙箱快照
            "started": perf_counter(),   # 记录起始时间
        }

        self.emit("tool_start",{
            "tool": serialized["name"],
            "args": args,
        }, key)

    def finish(self, run_id, result, execution_status, error=None):
        key = str(run_id)
        pending = self.pending.pop(key)   # 取出并删除这条进行中记录。取完即删，pending 回到空，下一次调用才能通过串行检查

        payload = {
            "tool": pending["tool"],
            "args": pending["args"],
            "result": result,
            "execution_status": execution_status,
            "duration_ms": round(
                (perf_counter() - pending["started"]) * 1000, 3,
            ),
            "before": pending["before"],
            "after": self.environment.world.model_dump(mode="json"),
        }
        if error:
            payload["error"] = error

        self.emit(
            "tool_error" if error else "tool_end",
            payload,
            key,
        )

    async def on_tool_end(self, output, *, run_id, **kwargs):
        content = getattr(output, "content", output)
        if isinstance(content, str):
            content = json.loads(content)

        result = ToolResult.model_validate(content).model_dump(mode="json")
        self.finish(run_id, result, "ok")

    async def on_tool_error(self, error, *, run_id, **kwargs):
        pending = self.pending[str(run_id)]
        result = ToolResult(
            ok=False,
            code="EXECUTION_ERROR",
            order_id=pending["args"]["order_id"],
        ).model_dump()

        self.finish(
            run_id,
            result,
            "error",
            type(error).__name__ + ": " + str(error),
        )
