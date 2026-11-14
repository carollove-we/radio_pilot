# Analyst 推理耗尽的控制变量实验

## 固定任务

使用 `task-aba9ba933b93821b` 第一次中断前的状态。设计为 epoch `2`、IR `flowgraph-ir-cb69a1579afa8d82`，原图审核已通过，Analyst 正处于 `experiment_design`。子会话是 `ses_e8e57f8e8ffe3gfOCnc1hm3FYe`。

原始 SQLite 记录位于 `.cache/opencode-data/opencode/opencode.db`，第一次中断的消息 ID 为 `msg_171aa6f7e00117DcrNycE5moWp`。该调用有 91,712 个输入 token（含缓存）、32,000 个推理 token 和 0 个其他输出 token，返回 `length`。历史重放在 65,536 输出上限时也用尽推理，在 393,216 上限时以 74,505 个总输出 token 返回了 `tool_calls`。两份重放的 `messages` 有差异，这些结果用于选档。 [历史排查与重放记录](2026-10-25-analyst-output-limit.md)

每组独立重复 3 次，分三轮交错运行。同一轮使用相同的 DeepSeek 端点、`deepseek-flash` 模型、推理与采样设置及超时。每次从同一快照开始，以首次 Analyst 请求的结果为准。超时、网络错误与重试单独记录。工具名和参数只检查是否完整，本实验止于模型调用，不进入仿真或硬件执行。

## 一、固定输入，改变输出上限

所有组使用 `.cache/analyst-limit-20261025/real-fixed-api/request-1.json` 的副本。该文件 SHA-256 为 `d4d24ce7f2cc9be3ae7163844bbec3dc835e73a30ef88f35357934b77a3f9daf`。将每份副本顶层 `max_tokens` 改为表中整数，向同一 `POST /chat/completions` 重放并保存终止 SSE。对照时移除 `max_tokens` 后，所有请求 JSON 应完全相等。保留原来的 31 条消息、10 个工具、流式 usage，以及推理和采样字段的缺省状态。 [DeepSeek Chat Completions API](https://api-docs.deepseek.com/api/create-chat-completion/)

| 组别 | 请求 `max_tokens` | 选值依据 |
| --- | ---: | --- |
| O32 | 32,000 | 原始中断的输出上限 |
| O64 | 65,536 | 历史重放仍截断的上限 |
| O96 | 98,304 | 比已有完整工具调用的总输出多约 24,000 token |
| O384 | 393,216 | 服务商声明的输出上限，用作宽预算对照 |

DeepSeek 历史记录的服务端上下文窗口为 1,048,576 token。正式执行时用同一端点的 `GET /models` 复核模型容量，并从每次 SSE 中记录返回的模型名和 `system_fingerprint`。约 92,000 个输入加最大的 393,216 个输出预算，仍处在该窗口内。四组直接重放 HTTP 请求，绕过本地会话压缩。 [DeepSeek 模型容量字段](https://api-docs.deepseek.com/api/list-models/)

## 二、固定输出上限，改变 OpenCode 上下文窗口

从同一历史会话的副本启动 OpenCode 1.18.31。各组的 Analyst 输出上限固定为 98,304。OpenCode 在请求前使用**上一条已完成响应的总 token**判断是否需要压缩，这个快照中该值为 78,905。显式设置 `limit.input` 后，触发阈值等于 `limit.input - compaction.reserved`。表中的 `limit.input` 由上下文窗口减去 98,304 输出预留、再加 20,000 压缩预留得到。 [阈值计算](https://github.com/anomalyco/opencode/blob/v1.18.31/packages/opencode/src/session/overflow.ts) · [请求前检查](https://github.com/anomalyco/opencode/blob/v1.18.31/packages/opencode/src/session/prompt.ts#L1100)

| 组别 | `limit.context` | `limit.input` | 压缩触发阈值 | 首次 Analyst 请求前的预期 |
| --- | ---: | ---: | ---: | --- |
| C160 | 163,840 | 85,536 | 65,536 | 先压缩，再请求 Analyst |
| C192 | 196,608 | 118,304 | 98,304 | 先请求 Analyst，返回后可能触发压缩 |
| C1024 | 1,048,576 | 970,272 | 950,272 | 直接请求 Analyst，作为宽窗口对照 |

只修改隔离副本中的配置。每次在同一绝对路径重建副本并顺序运行，以免工作目录写入模型提示词后成为额外变量。结果保存在副本之外。

1. 复制 `.cache/analyst-limit-20261025/real-fixed-api/host/`。这个快照内有原任务和根对话的产物，且尚无 `dsp-experiment.json`。在副本的 `data/opencode/opencode.db` 中，只清除该 Analyst 子会话 `time_created >= 1792908357502` 的消息及其 parts（旧重放新增的消息）。保留此前的工具结果、任务产物和会话 ID。将副本中 `session.directory` 与 `project.worktree` 的旧宿主绝对路径改成该副本路径。历史 `src`、`.venv` 和 `.opencode/node_modules` 的软链接指向搬迁前的工作区，在副本中把 `src` 指向历史版本 `d2fb13b` 的源码，补齐相同的 Python 环境和锁定的 Node 依赖。 [已有快照隔离操作](../scripts/replay_analyst_output_limit.py#L145)
2. 在副本 `opencode.json` 的 `provider.deepseek1.models.deepseek-flash.limit` 填本组 `context`、`input` 和固定的 `output: 98304`。顶层 `compaction` 固定为 `{"auto": true, "prune": false, "reserved": 20000}`。在副本 `.opencode/agents/simulation-analyst.md` 的 YAML 头部将 `outputTokenBudget` 改为 `98304`。压缩角色单独计数，统一将 `agent.compaction.options.outputTokenBudget` 设为 `98304`。清除启动环境中的旧 `OPENCODE_EXPERIMENTAL_OUTPUT_TOKEN_MAX` 和覆盖用的 `OPENCODE_CONFIG_CONTENT`。使用同一个已配置的 DeepSeek 端点和认证，替换历史配置中用于抓包的旧本机地址。
3. 每次以副本为工作目录启动宿主，`GRA_ROOT` 指向副本，`XDG_DATA_HOME`、`XDG_STATE_HOME` 和 `XDG_CACHE_HOME` 分别指向副本的 `data`、`state` 和 `cache`。以 `POST /session/{子会话 ID}/message?directory={副本路径}` 提交历史重放脚本中的相同恢复消息（Agent 为 `simulation-analyst`，模型为 `deepseek1/deepseek-flash`）。记录是否先出现 `compaction`、压缩结果及 Analyst 的请求与响应。核对两个预期不先压缩的组实际发送了相同的消息和工具。如果使用请求代理，需允许原生压缩调用通过，随后采集第一个 Analyst 响应及完整 usage；旧脚本的真实转发只覆盖 Analyst。 [历史恢复入口和请求内容](../scripts/replay_analyst_output_limit.py#L361)

这里改变的是 **OpenCode 的有效上下文窗口**。DeepSeek 服务端窗口由模型决定。上下文组固定的是压缩前的会话状态，压缩生成的摘要会改变实际送给 Analyst 的消息，这是该组要观察的效应。

## 怎么判定瓶颈

各组保存实际 `max_tokens`、`prompt_tokens`（含缓存）、`completion_tokens`、`reasoning_tokens`、其余输出（总输出减推理）、`finish_reason`、HTTP 错误、压缩相对 Analyst 请求的先后和是否返回可解析的 `gnu-radio-dsp-experiment_submit`。工具参数的业务校验结果与截断分开看。 [DeepSeek token 统计](https://api-docs.deepseek.com/api/create-chat-completion/#responses)

- **输出瓶颈**。在固定请求上，小预算组反复出现 `length` 且 `completion_tokens = max_tokens`，输入加输出远未达到服务端窗口，而高预算组返回完整工具调用。
- **宿主上下文影响**。在同样的输出上限下，只有较窄窗口在 Analyst 请求前触发压缩，且对应首个 Analyst 请求的输入或工具输出有可复现的变化。如果只在响应后压缩，该次压缩无法解释已结束的响应。
- **服务端上下文瓶颈**。需要服务商明确报告上下文超限，或总 token 已接近实际窗口且输出仍低于设置的预算。单独出现 `length` 不足以区分边界。以本任务约 92,000 个输入的规模，预期不会碰到服务端 1,048,576 的边界。 [DeepSeek 关于 `length` 的说明](https://api-docs.deepseek.com/api/create-chat-completion/)

本方案尚未执行。
