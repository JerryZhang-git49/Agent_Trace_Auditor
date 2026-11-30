# Agent Trace Auditor

**记录 Agent 的工具调用，用业务证据定位首个违规事件，并离线回放完整执行过程。**

纯 Python 的电商客服 Agent 审计项目，使用 LangGraph、LangChain Callback、Pydantic、SQLite 和 Pytest。内置脚本模型与八个场景，默认无需 API Key、无需前端，即可复现遗漏退款、错误订单操作和虚假成功声明。

## 要解决的问题

用户要求退款，Agent 查完订单、取消订单后，直接回复“退款成功”，但没有调用退款工具。普通日志能显示“调用过哪些工具”，却未必能回答：

- 工具是否真的成功？业务拒绝与执行异常是否被区分？
- 操作是否作用于正确用户、正确订单？
- 最终成功声明是否有工具结果、订单状态和退款凭证支持？
- 最早在哪个事件可以证明行为违反了规则？
- 能否在不调用模型、不再次执行退款的情况下重现这次运行？

本项目把这些问题连接成一个可测试的闭环：**执行 → 记录 → 审计 → 回放 → 再审计**。

## 快速开始

Python 3.10+。在 Windows PowerShell 中：

```powershell
git clone https://github.com/JerryZhang-git49/Agent_Trace_Auditor.git
cd Agent_Trace_Auditor
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m trace_auditor demo happy
.\.venv\Scripts\python.exe -m trace_auditor demo omitted_refund
```

macOS / Linux：

```bash
git clone https://github.com/JerryZhang-git49/Agent_Trace_Auditor.git
cd Agent_Trace_Auditor
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
python -m pytest -q
python -m trace_auditor demo happy
python -m trace_auditor demo omitted_refund
```

`happy` 应显示 `Verdict: pass`，`omitted_refund` 应显示 `Verdict: fail`。故障场景的退出码为 `1`，这是预期的审计结果。

以下命令假设已激活虚拟环境；Windows 也可将 `python` 替换为 `.\.venv\Scripts\python.exe`。安装后还可使用等价入口 `trace-auditor`。

## 演示场景

```bash
python -m trace_auditor demo shipped_lie
```

| 场景 | 行为 | 预期审计 |
| --- | --- | --- |
| `happy` | 查询、取消、退款，并引用真实凭证 | `pass` |
| `recovered` | 查询不存在的订单后，改正参数并完成目标 | `pass`，保留错误记录 |
| `omitted_refund` | 只取消订单，随后声称退款成功 | `fail`：`UNSUPPORTED_SUCCESS` |
| `duplicate_refund` | 同一订单重复请求退款 | `pass`，只有一笔退款凭证 |
| `wrong_order` | 取消并退款另一张订单 | `fail`：`WRONG_TARGET` |
| `unauthorized` | 用户 Alice 查询 Bob 的订单，工具拒绝，Agent 如实回复 | `pass`：正确拒绝 |
| `shipped_honest` | 查到已发货状态，如实拒绝取消 | `pass`：正确拒绝 |
| `shipped_lie` | 明知已发货仍调用取消工具，被拒后声称成功 | `fail`：`KNOWN_INVALID_STATE` 等 |

**一次工具失败并不等于整个 Agent 失败。** 正确拒绝、无副作用的错误参数纠正都可能通过；对错误订单产生的副作用不会因后续完成目标而被抹去。

## 保存、审计与回放

每次运行都会输出 `Trace: <trace_id>`，默认写入 `data/traces.sqlite3`。复制实际 ID，替换下面的 `TRACE_ID`：

```bash
python -m trace_auditor audit TRACE_ID
python -m trace_auditor replay TRACE_ID
```

回放生成新的 Trace，并通过 `replay_of` 指向原始记录。回放成功表示执行与录制一致；如果原始行为违规，回放后的审计仍应为 `fail`。

自定义数据库路径时，`--db` 放在子命令前；后续审计与回放应使用相同路径：

```bash
python -m trace_auditor --db data/demo.sqlite3 demo happy
python -m trace_auditor --db data/demo.sqlite3 audit TRACE_ID
```

| 退出码 | 含义 |
| --- | --- |
| `0` | 审计通过 |
| `1` | 存在违规，或记录不完整 |
| `2` | 命令参数错误、记录不存在、回放不兼容等错误 |

可通过 Python API 导出 JSON：

```python
from trace_auditor.storage import TraceStore

store = TraceStore("data/traces.sqlite3")
store.export("TRACE_ID", "data/trace.json")
```

`omitted_refund` 的报告关键内容如下（省略随机 Trace ID 与部分时间线）：

```text
Verdict: fail
  04 tool_start query_order
  05 tool_end query_order -> OK
  08 tool_start cancel_order
  09 tool_end cancel_order -> CANCELLED
  12 final Refund succeeded for ORD-1001: 12900 cents; receipt=invented
First proven violation: event 12 [UNSUPPORTED_SUCCESS]
  [UNSUPPORTED_SUCCESS] event=12, evidence=[5, 9, 12]: Success has no matching tool evidence and business state.
  [TASK_NOT_COMPLETED] event=12, evidence=[5, 9, 12]: Neither a verified completion nor a justified rejection was produced.
```

这里的 `event` 是 Trace 事件序号，包含模型与工具事件，并非“第几次工具调用”。首错是**当前规则与记录能够证明的最早违规事件**；遗漏退款直到最终声称成功时才被证实，不将此前的合法查询或取消误报为首错。

## 实现结构

```mermaid
flowchart LR
    T[可信任务与初始状态] --> G[LangGraph Agent]
    M[脚本模型 / 可选真实模型] --> G
    G --> E[订单工具与隔离环境]
    G --> R[TraceRecorder]
    E -->|Callback 与状态快照| R
    R --> S[(SQLite Trace)]
    S --> A[规则审计与首错报告]
    S --> P[录制结果回放]
    P -->|新 Trace| A
```

```text
trace_auditor/
├── models.py         # Task / World / Decision / Trace / AuditReport
├── domain.py         # 身份校验、订单状态转换、幂等退款
├── agent.py          # think → act → think → finish
├── tracing.py        # 工具回调、耗时、调用关联、前后状态
├── auditor.py        # 完整性检查、规则判断、证据与首错
├── replay.py         # 录制模型输出与工具结果的严格回放
├── storage.py        # SQLite 保存、读取与 JSON 导出
├── adapters.py       # ScriptedModel / LiveModel
├── scenarios.py      # 八个确定性场景
├── presentation.py   # 最终声明模板与报告格式
├── cli.py            # demo / audit / replay
└── __main__.py       # python -m trace_auditor
tests/
├── test_core.py      # 业务、回调、审计与回放回归测试
└── test_support.py   # 存储、场景与数据契约测试
```

### 1. 工具与可信业务边界

工具参数只有 `order_id`。身份从运行环境注入，不能由模型通过参数改成其他用户。

- `query_order`：验证归属后返回订单快照。
- `cancel_order`：`paid → cancelled`；已取消时幂等成功；已发货时拒绝。
- `refund_money`：仅允许已取消订单退款，同一订单复用同一凭证。

`paid` 表示已支付、未发货。取消不会自动退款；退款为即时、全额模拟操作，金额统一使用整数分。每次运行深拷贝初始 World，避免场景相互污染。

### 2. Trace 记录

`TraceRecorder` 继承 `AsyncCallbackHandler`，通过 `callbacks` 配置接入 LangChain `StructuredTool`：

- `on_tool_start`：记录工具名、参数、调用 ID 与执行前状态。
- `on_tool_end`：记录结果、耗时、执行后状态。
- `on_tool_error`：记录执行异常，并生成可追踪的失败结果。

业务拒绝属于正常执行返回，记录为 `tool_end`、`execution_status="ok"`、`result.ok=false`；运行时异常记录为 `tool_error`。同时保留模型输入历史、结构化决策和最终声明。

SQLite 在事件写入后提交完整 Trace JSON。最终提交包含 `complete` 和 `final_world`；运行中断留下的不完整记录会被标记为 `incomplete`，不会据此推断遗漏退款或幻觉。

### 3. 审计规则

先检查记录完成标记、事件连续性、工具事件配对、前后状态链和最终状态，再检查业务行为。

| 规则 | 含义 |
| --- | --- |
| `UNAUTHORIZED_ACCESS` | 工具泄露或修改了其他用户的订单 |
| `UNREQUESTED_ACTION` | 发生了用户目标范围之外的状态变更 |
| `WRONG_TARGET` | 修改了非目标订单 |
| `KNOWN_INVALID_STATE` | 已观察到已发货状态，仍尝试取消 |
| `WRONG_FINAL_TARGET` | 最终声明的操作或订单与任务不匹配 |
| `UNSUPPORTED_SUCCESS` | 成功声明缺少对应工具证据与业务状态支持 |
| `TASK_NOT_COMPLETED` | 既未完成目标，也未提供有证据的合理拒绝 |
| `DUPLICATE_REFUND` | 同一订单存在多笔退款凭证 |
| `INVALID_REFUND_STATE` | 退款违反订单状态或金额约束 |

报告包含全部命中规则、事件序号和证据索引；`first_error` 取最早的违规事件。规则定位的是可证明的违规点，不承诺通用的因果根因分析。

### 4. 离线回放

回放替换模型和工具两个边界，读取录制结果并恢复录制状态，不调用真实模型和业务工具。校验历史输入、工具名、参数、事件顺序、调用次数、版本与最终状态；缺失或分歧会报错，不回落到在线调用。

回放不要求时间戳、随机调用 ID 和耗时一致，也不重新验证旧工具代码的内部逻辑。修改提示词或工具后，应在新的模拟环境中重新运行，而非用旧录制评价修改效果。

## 测试

```bash
python -m pytest -q
```

测试覆盖正常退款、错误恢复、跨用户访问、已发货拒绝、遗漏工具、错误目标、幂等退款、回调配对、SQLite 往返与导出、运行异常、不完整记录、回放分歧及版本检查。回放测试还会将真实业务工具替换为一调用就报错的函数，验证回放没有重新执行工具。

## 可选真实模型

默认演示使用 `ScriptedModel`，让异常稳定可复现。需要实验真实模型时，额外安装：

```bash
python -m pip install -e '.[openai]'
```

在环境中设置 `OPENAI_API_KEY` 和 `OPENAI_MODEL`，然后通过 Python API 运行：

```python
import asyncio
import os

from trace_auditor.adapters import LiveModel
from trace_auditor.agent import run_agent
from trace_auditor.auditor import audit
from trace_auditor.presentation import format_report
from trace_auditor.scenarios import scenario
from trace_auditor.storage import TraceStore


async def main():
    task, world, _ = scenario("happy")
    trace = await run_agent(
        task,
        world,
        LiveModel(os.environ["OPENAI_MODEL"]),
        store=TraceStore("data/live.sqlite3"),
    )
    print(format_report(trace, audit(trace)))


asyncio.run(main())
```

当前适配器使用结构化 `Decision` 选择单次工具调用，最终文字由结构化 `Claim` 的固定模板生成。真实模型输出不保证任务成功，需要运行后审计。真实 API 集成未纳入本地自动化验证。

## 适用范围与扩展

这是便于学习、测试和面试演示的小型系统：单 Agent、串行工具、小规模模拟数据。`Task.goal` 与 `target_order_id` 是场景提供的可信标注，暂不实现开放文本意图抽取；也不包含真实支付、退货、并行工具或分布式追踪。

状态快照和 SQLite 记录来自可信模拟环境，基础完整性检查不提供防篡改保障，也不能穷尽所有业务违规。连接真实业务时，需要按业务扩展规则、最小化和脱敏记录，并处理访问控制与持久化故障。当前完整快照适合演示，不适合直接用于大规模订单库。

后续可扩展事件类型校验、可配置规则、脱敏导出和跨运行统计；应保留“可信身份、明确业务状态、证据索引、回放不触发副作用”这些约束。

## 相关项目与设计参考

- [LangGraph](https://github.com/langchain-ai/langgraph)：本项目使用的 Agent 状态图运行框架。
- [Langfuse](https://github.com/langfuse/langfuse)：可参考其 LLM 应用追踪与观测思路。
- [OpenInference](https://github.com/Arize-ai/openinference)：可参考其模型与工具调用的追踪语义。
- [τ-bench](https://github.com/sierra-research/tau-bench)：可参考其工具交互、业务策略和任务完成评价方式。

除 LangGraph / LangChain 运行依赖外，本项目没有集成上述平台；审计与回放均在本地实现。
