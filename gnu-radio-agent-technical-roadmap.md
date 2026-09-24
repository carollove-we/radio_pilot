# 智能体自动生成 GNU Radio 流图：技术路线

## 1. 目标与边界

系统从自然语言需求出发，读取当前 GNU Radio 安装事实，由 Planner 直接设计正式
Flowgraph IR，再由独立 Reviewer 寻找反例。Reviewer 许可后，后续阶段才把同一份 IR
确定性生成 GRC、编译并在沙箱中仿真。

本路线不建设 Capability / Fragment / Scenario 白名单，也不建设试图穷举 DSP 链合理性
的静态规则库。Block 集合可以扫描和结构化；开放的 DSP 组合由 Agent 设计和质疑，最终
由可执行证据判断。

核心原则：

1. 环境和 Block Snapshot 是安装事实来源。
2. Planner 直接产生完整 `flowgraph-ir/v1`，不存在宽松 Candidate IR 或自动语义补全层。
3. Reviewer 只审查精确 IR，不接收 Planner 的隐藏推理，也不修改 IR。
4. Planner 每次修订都重新提交完整 IR，不提交 IR Patch。
5. 确定性程序只检查能从 Schema、Snapshot 和运行结果直接证明的事实。
6. Reviewer 的 `plausible` 只结束双 Agent 循环并许可进入仿真，不表示流图已验证。
7. 每个 Reviewer 许可 IR 都必须经过 GRC 生成、编译和仿真。
8. 仿真成功前不进入真实 SDR；射频发射始终需要单独授权。

首个后端目标固定为 GNU Radio 3.10.9.2。版本差异必须显式记录在 Environment Snapshot
和 IR 的 `target` 中。

## 2. 总体流程

```mermaid
flowchart TD
    U[用户需求] --> P[Planner]
    B[Block Snapshot] --> P
    E[Environment Snapshot] --> P

    P --> IR[完整 flowgraph-ir/v1]
    IR --> RC[Schema 与目录引用检查]
    RC --> R[独立 DSP Reviewer]
    B --> R
    E --> R

    R -->|revise| P
    R -->|blocked| U
    R -->|plausible| C[Reviewer Clearance]

    C --> G[GRC 确定性生成]
    G --> CC[grcc 编译]
    CC --> S[沙箱仿真]
    S --> M[指标测量]
    M -->|失败诊断| P
    M -->|通过| V[Verification Report]
```

双 Agent 循环中的对象始终是正式 IR：

```text
Flowgraph IR old
→ Reviewer 提交问题、约束、反例和风险
→ Planner 综合用户事实与 Reviewer 结果，重新设计完整 Flowgraph IR
→ Recorder 只检查结构、目录引用、来源和身份
→ Flowgraph IR new（仍未编译和仿真）
→ Reviewer 再次独立审查
```

框架不机械限制循环次数。同一 IR 和证据状态只审查一次，避免靠重复采样等待 Reviewer
改口。

## 3. Agent 职责

### 3.1 Planner

Planner 负责：

- 读取用户目标并识别会改变拓扑的事实；
- 扫描环境并检索当前安装的 Block；
- 对每个实际使用的 Block 调用精确描述；
- 选择 DSP 拓扑、参数、资产、变量和端口连接；
- 直接输出完整 `flowgraph-ir/v1`；
- 根据 Reviewer 或后续编译/仿真诊断重新设计完整 IR；
- 在缺少不可推导的关键事实时停下询问用户。

Planner 不得发明 Block、参数、端口或设备，不得把检索分数解释为成功概率，不得把
Recorder 接受解释为 DSP 正确，也不得直接宣布流图可以编译或运行。

### 3.2 DSP Reviewer

Reviewer 在独立子会话中接收：

- 用户目标；
- 已记录的精确 Flowgraph IR；
- IR 实际引用的 Block 描述；
- 当前 Block 和 Environment Snapshot。

Reviewer 重新分析调制语义、处理顺序、采样率与带宽、频偏与同步、动态范围、文件格式、
硬件假设和替代拓扑。结论只有：

- `revise`：发现明确问题，Planner 应重设计完整 IR；
- `blocked`：缺少现有工具无法获得、且会实质改变设计的事实；
- `plausible`：没有发现阻止该 IR 进入必经仿真的明确反例。

Reviewer 不输出置信度，不产生 Patch，不设计“是否需要仿真”的条件，也不能使用
`approved` 或 `validated`。

## 4. 正式 Flowgraph IR

Planner 的唯一流图接口是 `flowgraph-ir/v1`。它至少包含：

- `intent`：用户目标；
- `target`：后端和目标 GNU Radio 版本；
- `provenance`：Block 与环境快照 ID；
- `hardware_binding`：是否需要硬件以及设备绑定；
- `assets`：输入输出文件等外部资产；
- `variables`：带 `value_type` 的命名值；
- `nodes`：精确 Block ID、角色和参数绑定；
- `connections`：精确输出端口到输入端口；
- `unresolved` 与 `assumptions`；
- `validation.status = not_run`；
- 修订时可选的 `lineage`。

参数不允许任意 Python 或 GRC 表达式，只能使用：

- `literal`：带显式基本类型的值；
- `variable_ref`：引用 IR 变量；
- `asset_ref`：引用文件资产；
- `catalog_symbol`：引用 Block Snapshot 中记录的枚举符号。

修订 lineage 精确记录 `parent_flowgraph_ir_id`、`source_review_id` 和
`addressed_findings`。父 IR 仍保存在内容寻址历史中；只修改 lineage 而没有修改流图会
被拒绝。

## 5. 确定性组件的边界

`FlowgraphReferenceValidator` 可以直接证明并检查：

- JSON Schema 与版本；
- Snapshot 身份和目标 GNU Radio 版本；
- 资产、变量、节点 ID 唯一；
- Block、参数和端口存在；
- 无默认值参数已显式提供；
- 变量、资产和枚举引用存在；
- 端口 domain 和可解析 dtype 没有明显冲突；
- 多节点图没有孤立节点；
- 硬件 Block 与 `hardware_binding` 声明一致。

它明确不证明：

- DSP 算法和操作顺序正确；
- 采样率、带宽或增益链合理；
- GRC 可以生成；
- `grcc` 可以编译；
- 仿真指标通过；
- 运行时或硬件安全。

`FlowgraphIrRecorder` 不选择 Block、不补参数、不应用 Reviewer 建议、不重写连接。它只在
上述检查通过后，为 Planner 提交的同一份 IR 增加系统拥有的内容 ID、时间戳、检查范围，
并执行血缘和不可变历史检查。

## 6. Reviewer 协议与终止条件

审查上下文示意：

```json
{
  "schema_version": "dsp-review-context/v1",
  "request": "用户原始需求",
  "flowgraph_ir_id": "flowgraph-ir-...",
  "review_state_id": "review-state-...",
  "block_snapshot_id": "blocks-...",
  "environment_snapshot_id": "environment-...",
  "flowgraph_ir": {},
  "selected_block_descriptions": [],
  "environment": {}
}
```

Reviewer 输出 `dsp-review/v1`，并用 `flowgraph_ir_id` 绑定精确 IR。Agent task 返回的文本
不是权威结果；Planner 必须读取持久化 Review。

双 Agent 循环只在以下条件终止：

1. Review verdict 是 `plausible`；
2. `contradictions` 和 `questions` 都为空；
3. Review、Flowgraph IR 和两个 Snapshot 的内容身份一致；
4. 系统成功生成 `reviewer-clearance/v1` 薄许可。

此时 `ReviewerClearanceResolver` 使用许可中的内容 ID，从不可变 Flowgraph/Review 历史
解析并复核精确 `flowgraph_ir`，Planner 最终返回 Resolver 的结果。Resolver 不读取可变的
当前 IR 指针。状态仍是 `reviewer_cleared_for_simulation`，不是 `simulation_verified`。

`revise` 时 Planner 根据报告重新设计完整 IR。`blocked` 时只询问无法由现有工具获得的
必要事实。若 IR、用户事实和证据均未改变，则复用已有 Review，不再次调用模型。

## 7. Block 与环境事实

Block Snapshot 从当前安装的 `*.block.yml` 生成，包含：

- Block ID、label、module 和来源；
- 参数 ID、dtype、默认值、枚举和断言；
- 输入输出端口、domain、dtype 和动态类型选项；
- 文档、flags、检索概念和副作用提示；
- 重复 ID 和解析失败诊断。

语义词表只扩展搜索词，不决定 Block 是否可用或 DSP 链是否合理。搜索 score 是检索排序，
不是置信度。

Environment Snapshot 与 Block Snapshot 是独立接口。环境探针只读，并保留命令不存在、
失败和超时状态；驱动存在不代表设备存在。当前阶段的离线文件任务不要求硬件，但任何
硬件 IR 都必须绑定快照中明确存在的设备。

## 8. 权威产物与工具

工具注册名、TypeScript 到 Python 的调用链以及每个 JSON 产物的读写接口详见
[`docs/interfaces-and-artifacts.md`](docs/interfaces-and-artifacts.md)。

```text
.cache/gnu-radio-blocks/index.json
.cache/gnu-radio-environment/snapshot.json
.cache/gnu-radio-agent/runs/task-<hash>/flowgraph-ir.json
.cache/gnu-radio-agent/runs/task-<hash>/flowgraphs/flowgraph-ir-<id>.json
.cache/gnu-radio-agent/runs/task-<hash>/dsp-review.json
.cache/gnu-radio-agent/runs/task-<hash>/reviews/dsp-review-<id>.json
.cache/gnu-radio-agent/runs/task-<hash>/reviewer-clearance.json
.cache/gnu-radio-agent/runs/task-<hash>/generated/flowgraph-ir-<id>/task-<hash>.grc
.cache/gnu-radio-agent/runs/task-<hash>/generated/flowgraph.py        # 后续
.cache/gnu-radio-agent/runs/task-<hash>/verification-report.json      # 后续
```

一个 OpenCode 主会话作为一个 GNU Radio 任务，其 ID 通过 SHA-256 截断映射为
`task-<hash>`。Planner 工具自动选择该目录，
Reviewer 子会话必须使用 Planner 传入的同一 `task_id`。任务目录隔离当前指针、历史和
Review 复用范围；Block 与环境 Snapshot 作为只读事实层共享。GRC Python CLI 要求显式
`--state-dir` 和同名 `--task-id`；其他旧入口仍可兼容顶层目录。

当前 OpenCode 工具：

- `gnu-radio-environment_scan`
- `gnu-radio-blocks_search`
- `gnu-radio-blocks_describe`
- `gnu-radio-flowgraph-ir_emit`
- `gnu-radio-dsp-review_context`
- `gnu-radio-dsp-review_status`
- `gnu-radio-dsp-review_get`
- `gnu-radio-dsp-review_submit`
- `gnu-radio-dsp-review_resolve`
- `gnu-radio-grc_generate`
- `gnu-radio-simulation_run`
- `gnu-radio-simulation_get`

当前已实现 GRC 生成及首个离线 `grcc`／隔离运行／WAV 测量执行器。工具描述必须
声明它能证明和不能证明什么。

## 9. 后续验证链

### 9.1 GRC 生成与编译

已实现的确定性后端通过 Clearance Resolver 从内容寻址历史复核 IR，再用本机
GNU Radio 3.10.9.2 的 GRC 对象模型生成 YAML 格式 `.grc`，保存后重新加载、校验并比较
Block、参数与连接。后端只映射 IR 中已有对象，不参与 DSP 设计；`.grc` 文件名和 GRC
内部 ID 绑定对话任务 ID，IR ID 用作版本目录。同一任务 ID、IR 和后端版本生成相同 GRC。
输出状态 `grc_generated_uncompiled` 不表示编译成功。

仿真执行器把该 `.grc` 交给 `grcc`，记录退出状态与原始日志；更细的节点级编译诊断仍待扩展。

编译诊断必须结构化，至少给出阶段、错误代码、节点、参数或连接以及原始日志引用。
编译成功只证明当前版本接受序列化并能生成/导入代码，不证明 DSP 输出正确。

### 9.2 必经沙箱仿真

每个 Reviewer 许可 IR 都进入仿真，不由 Reviewer 额外要求。首个执行后端仅支持
无硬件绑定的文件输入和 `/tmp` 下文件输出；Bubblewrap 只挂载声明的输入与只读系统库，
隔离网络和硬件设备，把 `/tmp` 映射到任务私有目录，并限制运行时长、CPU 时间、
地址空间和单文件大小。
编译/运行状态、输入输出哈希、日志和 WAV 测量记录为 `simulation-run/v1`。

当前可测 WAV 样本数、时长、峰值、RMS、削波与主频。测量事实不自动变成 DSP 通过；
Simulation Analyst 依据独立测试信号或用户事实解释结果，不能以 Planner 的 IR 假设
自证。后续再按任务扩展 SNR、带外功率、BER、EVM 等指标与阈值。

Simulation Analyst 根据持久化运行证据进行阶段分流：执行完成且没有独立预期失败时
`release` 离线仿真结果；可归因于流图的失败给出 `revise` 诊断供 Planner 重设计；
环境、输入、隔离限制或缺少必要判据等无法归因的问题标为 `blocked`。Planner 对已有
报告仍执行 `simulation_get` 身份校验，但成功分支直接放行，不再次进入设计循环。
`release` 不自动证明 DSP 正确性，也不授权真实硬件运行。

### 9.3 验证失败后的重新设计

只有编译或仿真诊断表明流图存在可修复缺陷时，Planner 才产生新的完整 Flowgraph IR，
并通过 lineage 引用父 IR 和诊断来源。新 IR 再次进入 Reviewer 和后续验证。
`release` 直接结束当前离线验证阶段；`blocked` 停止并报告外部阻碍。确定性框架不根据
诊断自动修改语义字段。

## 10. 分阶段计划

### 阶段 A：事实层（已完成）

- 扫描并规范化当前安装 Block；
- 内容寻址 Block Snapshot 和自然语言检索；
- GNU Radio、SDR、音频只读环境扫描；
- OpenCode + DeepSeek 工具接入。

### 阶段 B：Planner / Reviewer 正式 IR 循环（已完成）

- Planner 直接输出 `flowgraph-ir/v1`；
- JSON Schema 同时约束 OpenCode 工具和 Python 入口；
- 目录引用、身份、血缘和不可变历史检查；
- 主会话派生的任务状态目录，隔离不同任务的当前指针和 Review Store；
- 独立 Reviewer 和 `dsp-review/v1`；
- 无固定次数的完整 IR 重设计循环；
- `reviewer-clearance/v1` 薄许可与不可变历史 Resolver。

完成标准：Reviewer 审查的 IR 与最终返回 IR 内容一致；不存在 Candidate 降级/升级或
程序语义补全过程；错误 Block、参数、端口和明显类型冲突在 GRC 生成前被拒绝。

### 阶段 C：GRC 后端（生成及基本编译已完成）

- GNU Radio 3.10.9.2 Options、Variable、Block、Connection 序列化（已完成）；
- 基础布局（由 GRC 默认值提供）；
- 确定性 `.grc` 输出与 GRC 重载检查（已完成）；
- `grcc` 编译、退出状态和日志（已完成）；节点级结构化诊断待扩展。

### 阶段 D：沙箱仿真与测量（首个文件后端已完成）

- 文件输入和文件 Sink 的离线隔离运行（已完成）；
- 网络/硬件隔离、文件大小限制与超时（已完成）；
- WAV 格式、时长、振幅、削波和主频测量（已完成）；
- 任务专属断言及其他格式指标（待扩展）；
- `simulation-run/v1` 证据报告（已完成），DSP 结论保持独立。

### 阶段 E：证据驱动闭环

- Planner 根据编译/仿真诊断重设计完整 IR；
- Reviewer 复审新 IR；
- 重复状态和无进展检测；
- 多类 DSP 缺陷的回归测试。

### 阶段 F：真实硬件门禁

- RX/TX 权限分离和设备锁；
- 仿真源到硬件源的显式替换；
- 参数边界、时长限制、TX 人工审批和紧急停止。

## 11. 停止条件

出现以下情况停止自动推进并说明原因：

- 缺少会实质改变拓扑的输入格式、采样率、中心频率或符号率；
- Planner 与 Reviewer 的分歧无法由当前事实或后续允许的仿真区分；
- Flowgraph IR、未决问题和证据状态重复，且没有新增事实；
- 设计需要快照中不存在的 Block、模块或设备；
- 下一步需要未授权文件、网络、硬件或射频发射；
- 环境或 Block Snapshot 变化导致证据链失效。

## 12. 当前目录

```text
gnu-radio-agent/
├── .opencode/
│   ├── agents/
│   │   ├── gnu-radio-block-planner.md
│   │   └── dsp-reviewer.md
│   ├── lib/
│   │   ├── json-schema.ts
│   │   └── task-state.ts
│   └── tools/
│       ├── gnu-radio-blocks.ts
│       ├── gnu-radio-environment.ts
│       ├── gnu-radio-flowgraph-ir.ts
│       └── gnu-radio-dsp-review.ts
├── config/block_semantics.yaml
├── src/
│   ├── gnu_radio_artifact_schema/
│   ├── gnu_radio_block_search/
│   ├── gnu_radio_environment/
│   ├── gnu_radio_flowgraph_ir/
│   └── gnu_radio_review/
└── tests/
    ├── test_block_search.py
    ├── test_environment_scanner.py
    ├── test_flowgraph_ir.py
    ├── test_review.py
    └── test_review_loop_cli.py
```

最终目标不是让两个 Agent 仅靠讨论形成共识，而是让 Planner 给出可执行的精确设计，
Reviewer 暴露其假设和反例，再用编译、仿真和测量把结论转换为可重放的工程证据。
