# 智能体自动生成 GNU Radio 流图：多 Agent 协作对抗技术路线

## 1. 项目目标

建设一套从自然语言需求出发，能够扫描真实 GNU Radio 环境、检索已安装 Block、提出
DSP 流图候选、进行独立对抗审查、生成结构化 IR，并通过编译、沙箱仿真和指标测量逐步
获得工程证据的系统。

本路线不再以 Capability、Fragment、Scenario 白名单覆盖 DSP 组合空间，也不建设一套
额外的静态 DSP 规则库。GNU Radio Block 是有限的，可以从当前安装的 `*.block.yml`、
文档和实现来源提取事实；Block 之间可能形成的 DSP 链则是开放的，应由多个职责分离的
Agent 提出和质疑，再用可执行实验验证。

首版锁定 GNU Radio 3.10.9.2。后续版本适配必须位于 GRC 后端和环境快照中，不能让
Agent 假设本机安装了不存在的 Block、模块或设备。

核心原则：

1. 环境快照和 Block 快照是事实来源，不使用人工维护的功能白名单替代真实安装状态。
2. Planner Agent 负责提出候选，Reviewer Agent 负责寻找反例；二者都无权宣布验证通过。
3. Agent 只修改结构化 IR，不直接自由编写最终 `.grc` 或 Python 流图。
4. 确定性程序只守住可以直接证明的边界：JSON 结构、快照身份、Block/参数/端口引用、
   GRC 编译结果、进程状态和测量值。
5. DSP 合理性不能仅由静态判断确认；无法证明的主张必须转化为可证伪的仿真实验。
6. 证据优先于置信度。报告应陈述事实、假设、反例、测量和未决项，而不是输出伪精确概率。
7. 仿真验证通过前不进入真实硬件；射频发射始终需要单独审批。
8. 每个 Agent 和工具均有明显接口、最小权限和独立测试。

---

## 2. 明确不采用的路线

本项目当前不建设以下内容：

- Capability / Fragment / Scenario 三级白名单。
- 为每种 DSP 链人工编写的静态可行性规则。
- 将所有采样率、带宽和算法知识硬编码成一个全局约束库。
- 由单个 Agent 同时规划、审查并宣布自己的结果正确。
- 只依据 LLM 置信度接受流图。
- Agent 直接生成任意 Python、Embedded Python Block 或 OOT 模块。
- 未经仿真和审批的真实射频发射。

可以保留的确定性检查只来自可观察事实，不形成独立 DSP 规则目录：

- Block YAML 中声明的参数、端口、domain 和 dtype。
- 当前环境探测得到的软件、驱动和设备。
- IR 内的引用关系和基本图结构。
- `grcc`、生成代码和运行进程的实际结果。
- 仿真输出中实际测得的频率、功率、SNR、BER、EVM、样本数等指标。

---

## 3. 总体架构

```mermaid
flowchart TD
    U[用户自然语言需求] --> O[Orchestrator / Planner Agent]

    E[只读环境扫描] --> ES[Environment Snapshot]
    B[开放式 Block 扫描] --> BS[Block Snapshot]
    ES --> O
    BS --> O

    O --> C[Candidate Flowgraph IR]
    C --> R[DSP Reviewer Subagent]
    ES --> R
    BS --> R

    R -->|发现明确缺陷| P[IR Patch 建议]
    P --> O
    R -->|需要证据| X[Experiment Plan]

    C --> M[最小 IR 引用检查]
    M --> G[确定性 GRC 生成]
    G --> CC[grcc 编译]
    CC --> S[沙箱仿真]
    X --> S
    S --> V[指标测量]

    V -->|失败或证据不足| D[结构化诊断]
    D --> O
    V -->|通过| Q[Verification Report]

    Q --> H{需要真实硬件?}
    H -->|否| OUT[交付 IR / GRC / 报告]
    H -->|是| HG[硬件门禁与人工审批]
```

推荐的证据链：

```text
自然语言需求
→ 实际环境与 Block 快照
→ Planner 候选 IR
→ Reviewer 对抗报告
→ 可证伪实验计划
→ 最小引用检查
→ GRC 生成与编译
→ 沙箱仿真
→ DSP 指标报告
→ 有界 IR 修补
```

---

## 4. 多 Agent 职责划分

### 4.1 Orchestrator / Flowgraph Planner

当前主 Agent `gnu-radio-block-planner` 演进为编排者和候选规划者，负责：

- 读取原始用户需求，不依赖预定义 Scenario。
- 先调用环境扫描，再查询 Block。
- 对最终使用的每个 Block 调用 `describe`。
- 提出一个或多个候选拓扑和参数假设。
- 生成 `candidate-flowgraph-ir`。
- 调用 DSP Reviewer，而不是自行批准候选。
- 根据 Reviewer、编译器和仿真诊断提出受限 IR Patch。
- 达到停止条件时向用户提出最少量关键问题。

Planner 不得：

- 发明快照中不存在的 Block、端口、参数或设备。
- 把搜索分数解释为成功概率。
- 隐藏默认值、假设和未决项。
- 直接宣布流图可编译、可运行或 DSP 正确。
- 绕过 Reviewer、编译或仿真门禁。

### 4.2 DSP Reviewer Subagent

新增 `dsp-reviewer`，以独立子会话审查候选 IR。它只接收产物和证据，不接收 Planner
的长篇自我解释，从而减少顺着原结论附和的倾向。

Reviewer 负责：

- 复核用户目标与候选 IR 是否一致。
- 检查调制制式、信号语义和处理顺序是否自洽。
- 分析采样率、带宽、频偏、同步、滤波和动态范围假设。
- 寻找遗漏的前处理、后处理和测量节点。
- 提出具有实质差异的替代拓扑。
- 记录无法静态确认但不构成明确矛盾的风险，不额外设计仿真要求。
- 输出结构化审查报告，但不写入或批准 IR。

Reviewer 的结论只能是：

- `revise`：发现明确矛盾，应先修改候选。
- `blocked`：缺少用户事实、实现信息或可用 Block。
- `plausible`：未发现阻止进入必经仿真阶段的明确反例。

Reviewer 不输出伪精确置信度，也不能把 `plausible` 写成 `validated`。

### 4.3 Experiment Designer（第二阶段再引入）

首个 MVP 先使用 Planner + Reviewer。只有二者闭环稳定后，才增加
`experiment-designer`，负责根据任务与许可 IR 生成必经仿真：

- 确定性合成信号。
- 可执行的仿真 IR。
- 输入扰动集合。
- 指标及通过阈值。
- A/B 候选比较方法。

它不负责选择最终方案，测量工具返回的结果才是证据。

### 4.4 Repair Agent（验证闭环稳定后再引入）

Repair Agent 只能接收结构化诊断并产生 IR Patch。首版由 Planner 兼任该职责，避免在
验证工具尚不稳定时过早增加 Agent 数量。

---

## 5. Agent 间的协作与对抗协议

### 5.1 Planner 向 Reviewer 提交的最小上下文

```json
{
  "request": "用户原始需求",
  "candidate_ir_id": "candidate-ir-...",
  "block_snapshot_id": "blocks-...",
  "environment_snapshot_id": "environment-...",
  "candidate_ir": {},
  "selected_block_descriptions": [],
  "unresolved": [],
  "assumptions": []
}
```

不提交 Planner 的隐藏推理过程。Reviewer 必须从可审计产物重新判断。

### 5.2 Reviewer 输出

```json
{
  "schema_version": "dsp-review/v1",
  "candidate_ir_id": "candidate-ir-...",
  "provenance": {
    "block_snapshot_id": "blocks-...",
    "environment_snapshot_id": "environment-..."
  },
  "verdict": "plausible",
  "summary": "未发现阻止该候选进入仿真的明确反例",
  "confirmed_facts": [],
  "contradictions": [],
  "risks": [
    {
      "code": "FRONTEND_RATE_UNVERIFIED",
      "claim": "当前输入采样率可直接进入解调器",
      "evidence": [],
      "why_unresolved": "Block 契约不足以证明内部滤波适用性"
    }
  ],
  "alternatives": [],
  "questions": [],
  "review_scope": {
    "status": "advisory_unvalidated",
    "statement": "本报告是咨询性分析，不是编译或仿真证据。"
  }
}
```

### 5.3 对抗循环

```text
Planner 生成候选
→ Reviewer 寻找反例
→ Planner 接受、拒绝或用另一候选回应
→ Reviewer 复审修改后的产物
→ 进入编译/仿真，或停下询问用户
```

循环不设置固定次数。只有 Candidate、用户事实或执行证据发生变化时才重新审查；状态
不变时复用原 Review，不通过重复采样等待 Reviewer 改口。Reviewer 返回 `plausible` 只
允许进入下一验证阶段，不能替代编译和仿真。明确矛盾要求 Planner 修订，缺少必要事实
则暂停并请求用户介入；其余未验证风险随许可 IR 进入统一的必经仿真阶段。

---

## 6. 事实来源与 Block 模式

Block 数量有限，因此对当前安装的所有 Block 建立统一模式是可行的。模式直接从系统
事实生成，不再人工维护额外 DSP 规则：

- Block ID、label、module 和来源文件。
- 输入输出端口、stream/message domain、dtype 和动态类型选项。
- 参数 ID、dtype、默认值、枚举和断言。
- YAML documentation、flags 和模板引用。
- 中英文语义别名，用于检索而非准入。
- 可选的安装实现来源和版本信息。

Block Snapshot 必须：

- 内容寻址并带 `snapshot_id`。
- 保留重复 ID、解析失败等诊断。
- 能按自然语言、模块、domain、输入类型和输出类型检索。
- 能按精确 ID 返回完整规范化记录。
- 不把搜索分数当成 DSP 适用性结论。

后续可以新增只读 `block-implementation-inspect` 工具，让 Reviewer 查看本机安装实现的
构造逻辑和文档，但仍不把这些信息复制成另一套手工规则库。

---

## 7. 环境与硬件快照

环境扫描与 Block 扫描保持独立接口，由 Planner 在同一任务中分别调用。

首版环境快照包括：

- GNU Radio 和 Python 版本。
- UHD、SoapySDR 探测结果。
- ALSA 输入输出设备。
- 每条命令的存在性、返回码、超时和设备数量。
- 隐私处理后的设备 ID 和序列号指纹。

重要约束：

- 驱动存在不代表设备存在。
- 探测失败不等于没有设备，必须保留失败状态。
- Agent 只能绑定快照中明确存在并具有所需能力的设备。
- 环境发生变化后必须生成新快照，旧 IR 不能静默重绑定。
- Reviewer 应区分 SDR、音频后端和普通音频设备，不能只依据探针数量推断设备类型。

---

## 8. 中间产物和可追溯性

每个任务按阶段产生独立产物：

```text
.cache/gnu-radio-blocks/index.json
.cache/gnu-radio-environment/snapshot.json
.cache/gnu-radio-agent/candidate-ir.json
.cache/gnu-radio-agent/dsp-review.json
.cache/gnu-radio-agent/reviewer-cleared-candidate-ir.json
.cache/gnu-radio-agent/experiment-plan.json
.cache/gnu-radio-agent/flowgraph-ir.json
.cache/gnu-radio-agent/generated/flowgraph.grc
.cache/gnu-radio-agent/generated/flowgraph.py
.cache/gnu-radio-agent/verification-report.json
.cache/gnu-radio-agent/repair-history.jsonl
```

每个下游产物必须记录上游产物 ID，形成可重放证据链。Agent 文本回答不是权威产物。

### 8.1 Candidate IR

当前 `gnu-radio-candidate-ir/v0` 用于实验，至少包含：

- 用户意图。
- Block 与环境快照 ID。
- 硬件绑定。
- 变量和参数。
- Block 节点与连接。
- 未决项和假设。
- 明确的 `validation.status = not_run`。

当前记录器只检查快照身份、Block 引用和节点 ID。它接受候选不代表 DSP 正确。
Planner 修订候选时提交完整新 Candidate，并记录父 Candidate 与来源 Review；Reviewer
返回 `plausible` 后由确定性记录器生成与二者精确绑定的仿真交接产物。该许可不包含编译
或仿真结论。

### 8.2 正式 Flowgraph IR

进入 GRC 生成前升级为 `flowgraph-ir/v1`，增加：

- 明确的端口引用。
- 参数值的类型和来源。
- 外部输入文件或设备绑定。
- 候选与 Reviewer 报告 ID。
- 实验计划和验收指标引用。
- 生成目标 GNU Radio 版本。
- 当前验证阶段和诊断历史。

正式 IR 仍不嵌入任意 Python 表达式。

---

## 9. 验证体系：从反例到执行证据

### 9.1 最小静态检查

只检查可以从 IR 和 Block Snapshot 直接证明的内容：

- JSON 结构和版本。
- 快照身份。
- Block、参数和端口是否存在。
- 节点 ID 和连接引用是否完整。
- 端口声明的 domain/dtype 是否明显冲突。
- 是否存在孤立节点或非法自环。
- 是否包含禁止的任意代码字段。

不在这一层判断完整 DSP 链是否合理。

### 9.2 GRC 生成与编译

确定性后端根据 IR 和目标版本生成 `.grc`，再调用 `grcc`。成功编译能够证明：

- 当前版本认识这些 Block。
- GRC 序列化结构可接受。
- 参数表达式可以生成代码。
- Python 模块至少能够导入和实例化到编译阶段。

编译成功仍不能证明 DSP 输出正确。

### 9.3 沙箱仿真

每个 Reviewer 许可 IR 都必须进入沙箱仿真；仿真计划由任务和 IR 统一生成，不依赖
Reviewer 额外提出实验要求。沙箱运行要求：

- 默认不访问 SDR 硬件。
- 禁止射频发射和任意网络。
- 固定随机种子和运行时长。
- 限制 CPU、内存和输出大小。
- 记录 stdout、stderr、退出状态和超时。
- 保存输入信号、输出信号及生成文件的哈希。

### 9.4 DSP 指标

指标由任务和实验计划定义，而不是对所有链使用同一套规则。常见测量包括：

- 输出样本数、采样率和运行时间。
- NaN、Inf、削波和静音比例。
- 主音调频率误差和幅度误差。
- 带内/带外功率、SNR 和频谱泄漏。
- BER、EVM、星座聚类和同步锁定时间。
- 不同候选的 CPU、延迟和内存差异。

验证报告必须区分：测得事实、阈值、是否通过、测量工具版本和未覆盖风险。

---

## 10. Agent 驱动的验证与修补

Agent 不解析一大段无结构日志后随意改图。每个工具返回结构化诊断，例如：

```json
{
  "stage": "grcc_compile",
  "status": "failed",
  "code": "UNKNOWN_PARAMETER",
  "node_id": "wbfm_demod",
  "parameter": "audio_decim",
  "available_parameters": ["quad_rate", "audio_decimation"]
}
```

Planner 或未来 Repair Agent 只能输出受限 Patch：

```json
{
  "base_ir_id": "flowgraph-ir-...",
  "operations": [
    {
      "op": "replace_parameter",
      "node_id": "wbfm_demod",
      "parameter": "audio_decimation",
      "value": 10
    }
  ],
  "addresses": ["UNKNOWN_PARAMETER"]
}
```

Patch 应用后必须生成新 IR ID，再次经过 Reviewer 和相关验证阶段。禁止原地覆盖审计历史。

---

## 11. OpenCode 编排方案

### 11.1 MVP Agent

```text
.opencode/agents/
├── gnu-radio-block-planner.md   # primary
└── dsp-reviewer.md              # subagent
```

主 Agent 只允许调用 `dsp-reviewer`，不开放通用子 Agent：

```yaml
permission:
  "*": deny
  question: allow
  gnu-radio-environment_scan: allow
  gnu-radio-blocks_search: allow
  gnu-radio-blocks_describe: allow
  gnu-radio-candidate-ir_emit: allow
  task:
    "*": deny
    dsp-reviewer: allow
```

Reviewer 使用独立权限：

```yaml
permission:
  "*": deny
  gnu-radio-blocks_search: allow
  gnu-radio-blocks_describe: allow
  gnu-radio-dsp-review_*: allow
```

### 11.2 工具演进

当前已有：

- `gnu-radio-environment_scan`
- `gnu-radio-blocks_search`
- `gnu-radio-blocks_describe`
- `gnu-radio-candidate-ir_emit`
- `gnu-radio-dsp-review_context`
- `gnu-radio-dsp-review_status`
- `gnu-radio-dsp-review_get`
- `gnu-radio-dsp-review_submit`

下一步新增：

- `gnu-radio-ir_validate`
- `gnu-radio-grc_generate`
- `gnu-radio-grc_compile`
- `gnu-radio-simulation_run`
- `gnu-radio-metrics_evaluate`
- `gnu-radio-ir_patch`

工具描述必须清楚说明它能证明什么、不能证明什么，避免 Agent 把“工具调用成功”解释成
“流图验证成功”。

---

## 12. 分阶段建设计划

### 阶段 A：开放事实层与候选 IR（已完成基础版本）

实现：

- 扫描本机全部 `*.block.yml`。
- Block 标准化、语义增强和内容寻址索引。
- GNU Radio、UHD、SoapySDR 和 ALSA 只读扫描。
- OpenCode + DeepSeek 自定义工具接入。
- 候选 IR 最小记录器。
- 一次真实环境、Block 和 Agent 端到端试验。

当前事实：

- GNU Radio 3.10.9.2。
- 扫描到 564 个 Block，无解析诊断。
- 当前机器未发现 SDR，发现音频设备。
- 已生成一个离线 WBFM 候选 IR。
- 实际试验暴露了 Agent 字段错误和硬件解释错误，证明需要独立 Reviewer。

完成标准：各组件均能通过 CLI 独立调用和单元测试；候选 IR 明确标记未验证。

### 阶段 B：Planner / Reviewer 对抗闭环（基础接口已实现）

实现：

- `dsp-reviewer` 子 Agent。
- `dsp-review/v1` 结构化报告。
- Review 记录工具。
- 主 Agent 的定向 Task 权限。
- Reviewer 独立上下文和最小输入。
- 一次真实 DeepSeek 对抗审查。
- 完整 Candidate 修订血缘、重复状态复用和 Reviewer 仿真许可产物。

尚待实现：

- 对更多缺陷夹具执行真实模型循环回归。

测试：

- 给 Reviewer 注入不存在的 Block，应指出事实冲突。
- 给 Reviewer 注入 NBFM/WBFM 错配，应要求修改。
- 给 Reviewer 注入无法静态确认但没有明确矛盾的链，应记录风险而不是阻塞仿真许可。
- 同一 Candidate 与证据状态不会被重复送审。

完成标准：Reviewer 不能写 IR，Planner 不能绕过 Review；所有报告带候选和快照 ID。

### 阶段 C：正式 IR 与最小确定性检查

实现：

- `flowgraph-ir/v1`。
- 参数和端口精确引用。
- 直接基于 Block Snapshot 的引用检查。
- 基本 domain/dtype 与图结构检查。
- IR Patch 和不可变历史。

不实现独立 DSP 静态规则库。无法从 Block Snapshot 证明但不构成矛盾的内容进入
Reviewer 风险，并随许可 IR 进入必经仿真。

完成标准：不存在的 Block、端口、参数、重复节点和明显类型错误在生成 GRC 前被拒绝。

### 阶段 D：GNU Radio 3.10.9.2 GRC 后端

实现：

- Options、Variable、Block、Connection 序列化。
- 基础自动布局。
- IR 到 `.grc` 的确定性输出。
- `grcc` 编译和结构化诊断。
- 生成产物和版本信息归档。

完成标准：相同 IR 生成相同 `.grc`；首批候选可以由 GRC 打开并生成 Python。

### 阶段 E：Experiment Designer 与沙箱仿真

实现：

- `experiment-plan/v1`。
- 合成源和仿真 Sink。
- 资源受限运行器。
- 音频、频谱和数字通信基础测量工具。
- A/B 候选对比报告。

完成标准：每个许可 IR 都进入可执行仿真，不由 Reviewer 决定是否需要仿真。

### 阶段 F：证据驱动修补

实现：

- 结构化编译、运行和指标诊断。
- IR Patch 工具。
- Planner/Reviewer 复审。
- Candidate 或证据变化后重新审查。
- 重复状态和无进展检测。

完成标准：常见 Block/参数/连接错误可自动恢复；无法获得新证据时停止而非循环。

### 阶段 G：真实硬件门禁

实现：

- 设备独占锁和生命周期。
- RX/TX 权限分离。
- 仿真源到硬件源的显式替换。
- 参数边界和运行时长限制。
- 发射人工审批和紧急停止。
- 硬件运行审计。

完成标准：没有成功仿真报告时不能进入硬件；任何 TX 未经审批执行次数为零。

### 阶段 H：产品化

实现：

- API、任务队列和 Web 控制台。
- Agent 子会话、工具调用和产物可视化。
- 模型、提示词、快照和工具版本审计。
- 任务复现、取消和归档。
- 成本、延迟和失败率监控。

---

## 13. 停止条件

出现以下任一情况必须停止自动推进并向用户说明：

- 缺少输入格式、采样率、中心频率、符号率等会实质改变拓扑的事实。
- Planner 与 Reviewer 对算法选择仍存在实质分歧，且当前没有可执行区分实验。
- Candidate、未决问题和证据组成的状态重复出现，且没有新增事实或可执行实验。
- 需要使用快照中不存在的 Block、模块或设备。
- 实验要求访问未授权文件、网络、硬件或射频发射。
- 仿真指标不足以支持结论。
- 环境快照已变化，导致当前证据链失效。

---

## 14. 建议代码目录

```text
gnu-radio-agent/
├── .opencode/
│   ├── agents/
│   │   ├── gnu-radio-block-planner.md
│   │   ├── dsp-reviewer.md
│   │   └── experiment-designer.md        # 后续阶段
│   └── tools/
│       ├── gnu-radio-blocks.ts
│       ├── gnu-radio-environment.ts
│       ├── gnu-radio-candidate-ir.ts
│       ├── gnu-radio-dsp-review.ts
│       └── gnu-radio-validation.ts
├── config/
│   └── block_semantics.yaml               # 检索增强，不是白名单
├── src/
│   ├── gnu_radio_block_search/
│   ├── gnu_radio_environment/
│   ├── gnu_radio_candidate_ir/
│   ├── gnu_radio_review/
│   ├── gnu_radio_flowgraph_ir/
│   ├── gnu_radio_grc_backend/
│   ├── gnu_radio_sandbox/
│   └── gnu_radio_metrics/
├── tests/
│   ├── fixtures/blocks/
│   ├── fixtures/signals/
│   ├── test_block_search.py
│   ├── test_environment_scanner.py
│   ├── test_candidate_ir.py
│   ├── test_review.py
│   ├── test_grc_backend.py
│   └── test_simulation.py
├── opencode.json
└── pyproject.toml
```

不再恢复 `catalog/capabilities`、`catalog/fragments`、`catalog/scenarios` 或 `dsp_rules`
目录。经过验证的示例可以保留为回归夹具，但不能成为 Agent 允许生成什么的白名单。

---

## 15. MVP 验收指标

| 指标 | 目标 |
|---|---:|
| 当前安装 Block 扫描覆盖率 | 100% 可读 YAML |
| Block 解析诊断可追溯率 | 100% |
| 环境探针状态可追溯率 | 100% |
| Agent 引用不存在 Block 被记录器接受的次数 | 0 |
| Candidate IR 带双快照 ID 的比例 | 100% |
| Candidate IR 明确标记未验证的比例 | 100% |
| DSP Reviewer 审查覆盖率 | 100% 候选 |
| Reviewer 写入或直接批准 IR 的次数 | 0 |
| 被植入的典型 DSP 缺陷检出率 | ≥ 90% |
| 首批 IR 的 GRC 生成成功率 | ≥ 90% |
| 首批生成 GRC 的 `grcc` 编译成功率 | ≥ 85% |
| 仿真报告包含输入、输出和工具哈希的比例 | 100% |
| 无证据情况下宣称 DSP 已验证的次数 | 0 |
| 未经审批执行 TX 的次数 | 0 |

---

## 16. 首个多 Agent 端到端演示

用户输入：

```text
读取 /tmp/fm-broadcast.cf32，复数 IQ 采样率 2.4 MHz，信号已居中，
解调广播 WBFM 并输出到本机 48 kHz 音频设备。
```

Planner 至少提出两个候选：

```text
候选 A：
File Source 2.4 MHz
→ WBFM Receive, audio_decimation=50
→ Audio Sink 48 kHz

候选 B：
File Source 2.4 MHz
→ Rational Resampler 1/5
→ WBFM Receive 480 kHz, audio_decimation=10
→ Audio Sink 48 kHz
```

Reviewer 不直接选择，而是要求：

- 检查文件存在性和格式。
- 检查两个候选的 Block 参数和端口事实。
- 使用携带 1 kHz 音调的合成 WBFM 信号分别运行。
- 比较恢复音调频率、SNR、带外功率、CPU 和运行稳定性。
- 记录音频设备不参与 DSP 仿真的替代 Sink。

只有候选通过 `grcc`、沙箱运行和预先声明的指标后，报告才能从
`candidate_unvalidated` 进入 `simulation_verified`。真实音频设备播放属于随后单独的
硬件/外设验证步骤，不能反向替代 DSP 仿真证据。

---

## 17. 最终交付物

1. GNU Radio 环境与硬件扫描器。
2. 当前安装 Block 的开放式、可检索快照。
3. OpenCode Planner Agent。
4. 独立 DSP Reviewer Subagent。
5. Candidate IR、DSP Review、Experiment Plan 和正式 Flowgraph IR 格式。
6. 最小引用与图结构检查器。
7. GNU Radio 3.10.9.2 GRC 确定性后端。
8. `grcc` 编译和结构化诊断工具。
9. 资源受限沙箱运行器。
10. 面向具体实验的 DSP 指标测量工具。
11. 可追溯 IR 修订与不可变修补历史。
12. 硬件运行门禁、审批和审计。
13. 多 Agent 会话、工具调用和证据链可视化。
14. 单元、集成、仿真和对抗缺陷测试集。

最终目标不是让多个 Agent 通过讨论形成共识，而是让它们暴露不同假设，并把分歧持续
压缩为可编译、可运行、可测量、可复现的工程证据。
