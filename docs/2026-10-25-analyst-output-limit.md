# task-aba9ba933b93821b 的 Analyst 输出中断

## 已确认的现场

设计的有效绑定为 epoch 2、原图 `flowgraph-ir-cb69a1579afa8d82`、原审查
`dsp-review-0849e4832b8b7b29`。原审查已通过，实验尚未提交。
Analyst 会话为 `ses_e8e57f8e8ffe3gfOCnc1hm3FYe`。

从本地 OpenCode 数据库只读查询得到：

| Assistant 消息 | finish | 输入（含缓存读取） | 推理输出 | 正文／工具参数输出 |
| --- | --- | ---: | ---: | ---: |
| `msg_171aa6f7e00117DcrNycE5moWp` | length | 91,712 | 32,000 | 0 |
| `msg_171ad6d53001ZAsBDxxhAUfP67` | length | 131,442 | 32,000 | 0 |

第三次恢复被用户停止，记录为 `MessageAbortedError`，不是第三次完整的 length 响应。
两次 length 均发生在 `gnu-radio-dsp-experiment_submit` 调用之前，不能归因于提交 JSON
截断或前端渲染。此前一次错误的块名查询已修正，之后还有多次成功读取，亦不是中断触发点。

## 根因与恢复反馈缺口

OpenCode 1.18.31 的 `OUTPUT_TOKEN_MAX` 是 32,000，
`maxOutputTokens(model, ceiling)` 使用 `min(model.limit.output, ceiling) || ceiling`。
本地二进制中也能找到相同常量与函数。当前自定义模型没有声明容量，宿主解析结果为
`limit.context=0, limit.output=0`，所以每次实际请求都带 `max_tokens=32000`。

DeepSeek Flash 默认开启 thinking，默认 effort 为 high。预算包括推理输出；这两次预算
在模型开始输出提交参数前已耗尽。官方 `/models` 接口实测返回
`context_window=1048576, max_output_tokens=393216`，因此 32,000 来自本地宿主限制，
并非此模型服务支持的最大值。现场输入量也不能证明输入窗口耗尽。

原插件仅向父 Agent 返回 `Missing persisted experiment`。库内虽有
`interruptedDelegate()`，委派完成处理没有调用它，导致父 Agent 无法区分输出中断与
未按交接要求提交，又恢复了相同 Analyst、相同阶段与相同预算。

依据：

- [OpenCode 1.18.31 输出预算计算](https://github.com/anomalyco/opencode/blob/v1.18.31/packages/opencode/src/provider/transform.ts)
- [OpenCode 请求参数与 chat.params 钩子](https://github.com/anomalyco/opencode/blob/v1.18.31/packages/opencode/src/session/llm/request.ts)
- [DeepSeek thinking 模式与默认 effort](https://api-docs.deepseek.com/guides/thinking_mode/)
- [DeepSeek 模型容量元数据](https://api-docs.deepseek.com/api/list-models/)

## 隔离验证方法

`scripts/replay_analyst_output_limit.py` 复制任务产物及 OpenCode SQLite 快照，
仅在副本中截断第一次 length 及后续 Analyst 消息。通过原生会话 API 恢复 subagent；
CLI 的 `run --agent simulation-analyst` 会退回主 Agent，不能用于本例复现。
副本独立使用数据库、插件、任务状态和本地代理；核对原任务文件哈希不变。

```bash
.venv/bin/python scripts/replay_analyst_output_limit.py \
  --output .cache/analyst-limit-new/capture-original --original-budget
.venv/bin/python scripts/replay_analyst_output_limit.py \
  --output .cache/analyst-limit-new/capture-65536 --output-budget 65536
.venv/bin/python scripts/replay_analyst_output_limit.py \
  --output .cache/analyst-limit-new/handoff --test-handoff --original-budget
```

前两个测试使用本地模拟接口捕获真实宿主请求，实测原预算 32,000、调整后 65,536。
交接测试通过真实父子会话、原生 task 工具及插件钩子，注入模拟 length 响应，验证返回
`agent_interruption.reason=model_output_limit`、用量及禁止原样重试的说明。
模拟测试不验证模型能否完成实验设计。

真实验证使用 `--real`，最多只向已配置的 DeepSeek 官方端点转发一次 Analyst 请求，
后续模型请求由本地模拟接口终止。工具只在副本内执行，不调用硬件。
API key 不写入副本配置、请求记录或报告。

## 65,536 预算测试结果与停止点

隔离副本中的 `outputTokenBudget: 65536` 由 `chat.params` 钩子应用，绕过宿主默认 32,000；
显式声明的模型输出容量和运行进程的 `OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX`
仍作为上限。其他 Agent 的默认预算不变。自定义字段在发送前删除，不泄漏为厂商参数。

在首次中断前的快照上发起一次真实请求，并明确要求提交后停止。返回结果：

| 输入 | 推理输出 | 正文／工具参数输出 | finish |
| ---: | ---: | ---: | --- |
| 91,778 | 65,536 | 0 | length |

实际仅发送一次真实模型请求，没有调用实验提交或硬件工具；原任务文件哈希全部不变。
这说明宿主预算确实截断了生成，而本次提高到 65,536 仍未让模型生成工具调用。
它只能证明这一次测试中的 65,536 预算仍不足，不能推出“继续增加预算无效”，也不能
据此认定模型存在推理循环或必须降低推理强度。此前对此作出的普遍结论过强，现予纠正。

DeepSeek 官方最大输出为 384K，即 393,216 token；65,536 仅为其六分之一。
推理和工具调用参数共享这份输出预算，若推理先耗尽预算，本次生成便无法继续输出
完整工具调用，宿主自然无法执行它。尚未验证使用官方最大预算后该任务能否提交成功。

按照用户“哪一步不确定应当停下来”的要求，停止恢复。撤回 Analyst 的 65,536 默认值，
原任务保持停止、实验未提交。没有改动需求、IR、epoch、审批、用户模型配置或生产进程。
保留可显式配置预算的钩子、准确的委派中断反馈，以及隔离复现脚本；均未重启部署。

下一步应优先补齐模型容量元数据，核验宿主实际发送的预算与官方容量一致，并保持原推理
强度在隔离副本中复测。降低推理强度或分步产出可作为后续方案，当前证据不足以要求这些
改变。此处仅纠正结论，没有再次调用模型或恢复原任务。

本地证据位于 `.cache/analyst-limit-20261025/`：
`capture-original-api/`、`capture-fixed-api/`、`handoff-limit/`、`real-fixed-api/`。
其中 `real-fixed-api/response.sse`、`final-message.json`、`summary.json` 记录真实失败；
请求／响应原文仅保存在本地缓存，文档不复述推理内容。
