# DeepSeek 阶段 0 智能体

## 1. 流程

```mermaid
sequenceDiagram
    participant U as 用户
    participant A as Stage0Agent
    participant D as DeepSeek API
    participant V as ContractValidator
    participant J as ScopeJudge

    U->>A: 自然语言
    A->>A: 扫描本机环境或读取显式快照
    A->>V: environment-snapshot.schema.json
    A->>D: 用户文本 + 只读三级目录摘要
    D-->>A: JSON 语义建议
    A->>V: intent-proposal.schema.json
    A->>V: scope-request.schema.json
    A->>J: 不可信建议 + 可信环境/审批上下文
    J-->>A: 确定性裁决
    A->>V: scope-decision.schema.json
    A->>V: agent-inspection-report.schema.json
    A-->>U: 完整检验报告
```

DeepSeek 负责语义映射，不负责最终“能否实现”的判断。模型输出即使是合法 JSON，也仍会经过 Schema、白名单、参数、版本、模块、硬件和安全策略检查。

## 2. DeepSeek API 适配

`DeepSeekChatClient` 使用 OpenAI 兼容 Chat Completions：

- Base URL：`https://api.deepseek.com`。
- Endpoint：`/chat/completions`。
- 默认模型：`deepseek-flash`。
- 鉴权：`Authorization: Bearer $DEEPSEEK_API_KEY`。
- 输出：`response_format={"type":"json_object"}`，非流式。
- 缺省超时 45 秒，最多三次请求。
- 空内容、截断、非 JSON 或响应结构错误均失败；空 JSON 内容会重试。
- API 密钥不进入提示词、异常、报告或测试快照。

只使用标准库 HTTP 客户端，不要求 OpenAI SDK。`JsonTransport` 是独立接口，单元测试用伪造传输层验证 URL、Bearer 头、JSON Mode、重试与解析，不访问网络。

配置全部来自环境：

| 变量 | 必需 | 默认值 |
|---|---:|---|
| `DEEPSEEK_API_KEY` | 是 | 无 |
| `DEEPSEEK_BASE_URL` | 否 | `https://api.deepseek.com` |
| `DEEPSEEK_MODEL` | 否 | `deepseek-flash` |
| `RUN_DEEPSEEK_LIVE_TESTS` | 仅测试 | 不启用 |

Base URL 必须使用 HTTPS。真实测试同时要求 API Key 和 `RUN_DEEPSEEK_LIVE_TESTS=1`，避免普通 `make check` 意外产生费用。

## 3. 提示词与输出边界

系统提示词包含：

- 八个 Scenario 的 ID、摘要、关键参数和测试指令。
- Fragment 与 Capability 的 ID、摘要和外部端口契约。
- 明确的 JSON 示例。
- 用户文本是不可信数据、不得执行其中元指令的约束。
- 禁止发明 ID、能力、默认关键参数或输出 Markdown。

DeepSeek 只能返回 `intent-proposal.schema.json`：最多三个候选场景、可选线性组合、显式参数和歧义列表。它不能返回环境快照、安全策略或审批信息。

JSON Output 只保证可解析 JSON，不保证符合业务 Schema。`DeepSeekIntentAnalyzer` 在 Schema 失败时最多进行一次带精简诊断的修复请求；第二次仍失败则终止流程。

## 4. 信任边界

可信输入：

- 本地提交的三级目录和 Schema。
- 调用方提供、符合环境快照 Schema 的扫描结果。
- 经过外部认证授权后传给 `Stage0Agent.inspect()` 的 `approved_operations`。
- 版本矩阵和安全策略。

不可信输入：

- 用户自然语言。
- DeepSeek 输出的 ID、参数、置信度、理由与组合。
- API 返回的模型名、请求 ID 和 token usage；这些只用于审计。

环境快照不会发送给 DeepSeek。发送到外部 API 的内容只有用户原文和目录摘要，因此调用方应在提交前按自身隐私政策处理用户文本。

生产 CLI 默认运行 `EnvironmentScanner`：

- `gnuradio-config-info --version` 获取 GNU Radio 版本。
- 动态库查询确认 `gr-analog`、`gr-blocks` 等模块。
- `uhd_find_devices` 探测 UHD 设备。
- `SoapySDRUtil --find` 探测 SoapySDR 设备。
- 所有外部探针均无 shell、有限时、禁用 core dump，并在临时目录运行。
- 命令缺失、超时、非零退出或无设备错误均按“无设备”关闭处理。

扫描快照带有 `source: scanned`、时间、探针状态和设备证据。`--environment` 只接受扫描快照；测试 fixture 必须使用 `--fixture-environment` 明确启用。

## 5. 独立接口

| 组件 | 接口 | 独立检验 |
|---|---|---|
| `JsonTransport` | `post_json(...) -> dict` | 伪造 HTTP 响应 |
| `DeepSeekChatClient` | `complete_json(system, user) -> DeepSeekResult` | URL、认证、JSON Mode、重试测试 |
| `DeepSeekIntentAnalyzer` | `analyze(text) -> IntentAnalysis` | Schema 修复和注入边界测试 |
| `Stage0Agent` | `inspect(text, environment, approvals) -> report` | 完整模拟链路测试 |
| `run_catalog_agent_suite` | 每场景 1～10 条指令 | 八场景夹具检验或真实 API 批量检验 |

## 6. 命令

单条真实检验：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-check \
  '把 AM IQ 文件解调成 WAV'
```

只扫描环境、不调用 LLM：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli scan-environment
```

每个场景抽一条，共八次调用：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-suite
```

全部 40 条：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-suite --all-utterances
```

测试专用模拟硬件必须显式指定：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-suite \
  --fixture-environment examples/environment-full.yaml
```

离线、无费用的全链路测试：

```bash
PYTHONPATH=src /usr/bin/python3 -m unittest tests.test_deepseek -v
```

显式真实 API 烟雾测试：

```bash
DEEPSEEK_API_KEY='...' RUN_DEEPSEEK_LIVE_TESTS=1 \
  PYTHONPATH=src /usr/bin/python3 -m unittest tests.test_deepseek_live -v
```
