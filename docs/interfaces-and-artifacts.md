# OpenCode 工具、Python 接口与产物

当前 Agent 主链路是：

```text
TaskSpec v2（原始用户消息 + 独立追问问答）→ flowgraph-ir/v1
→ dsp-review/v1 → reviewer-clearance/v1
→ dsp-core-selection/v1（确定性投影的 dsp-core-ir/v1）→ dsp-core-review/v1
→ Planner 交接已知信息；Analyst 核对可信 TaskSpec、原 IR、获批核心
→ dsp-experiment/v1（测试输入源、SimulationPlan 与冻结预测）
→ dsp-experiment-review/v1 → 仿真 GRC → dsp-compile-run/v1
→ dsp-simulation-run/v1 → 原 IR GRC → compile-run/v1 → delivery.json
→ dsp-analysis/v1（放行或故障归因）
```

原 IR 在 Reviewer `plausible` 后**不会立即生成 GRC**。核心审批与测试方案审批是
独立门禁：核心 `approved` 后 Analyst 才提交测试输入和预测；实验 `approved` 后
才能生成、编译和运行仿真图。仿真与预测比较通过，才对原 IR 生成完整 GRC 并执行
`grcc`。旧的原图
`gnu-radio-grc_generate`、`gnu-radio-compile_run`、`gnu-radio-simulation_run`
仍为兼容/诊断接口，不属于 Agent 许可的主链路。

实验的预测量由 Analyst 定义：`measurement_program` 冻结 Python 测量方法和
任意名称的 typed JSON 输出合同，预测保存完整预期值 / 数组 / 对象或数值区间。
Reviewer 同时审批方法和预测，运行器保存真实测量及代码 / 结果哈希，Analyst
终结报告以 `prediction_results` 同时交付预测与实际值。旧固定指标仅为历史
文档的兼容读取路径；新方案不受固定指标名称限制。支持范围与完整协议见
[`2026-10-05-generalization-audit.md`](2026-10-05-generalization-audit.md)。

## 工具注册与任务状态

OpenCode 自定义工具名由 `.opencode/tools/<文件名>.ts` 和导出的变量名拼成，例如
`gnu-radio-dsp-experiment_submit` 定义于
`.opencode/tools/gnu-radio-dsp-experiment.ts`。工具通过 Bun 启动
`.venv/bin/python -m gnu_radio_dsp_experiment <action>`，固定设置项目 `src/`
为 `PYTHONPATH`。Planner 主会话 ID 经 `.opencode/lib/task-state.ts` 映射为
`task-<sha256前16位>`；Reviewer 与 Analyst 子会话必须使用 Planner 给出的相同
`task_id`。状态目录名与 ID 不一致会被 Python 入口拒绝。

OpenCode 插件记录主会话真正的用户消息到 `task-spec/v2.messages`，同时从主会话
Planner 已完成的提问工具调用中记录问题及用户回答到独立的 `clarifications`；
两者共同构成内容寻址的 `task-spec.json`。追问答复在呈现时带来源标记，不伪装成
原始用户消息；`event_order` 保留用户发言与追问答复的实际先后顺序，以免后来的
更正被旧答案盖住。Planner 不通过 `intent` 或工具参数提供这份可信目标。Reviewer 的
原设计上下文和许可与可信 TaskSpec、当前原 IR 版本共同绑定。Planner 再次提交不同
IR 时，任务内版本推进，历史产物保留，但当前 Review、Clearance、核心、实验及分析
指针失效；TaskSpec 更新也使授权指针失效。核心变化时，下游实验及其审批失效。
后续生成、编译、仿真和交付工具要求调用方给出预期原 IR ID、实验 ID、测试方案审批
ID，并在任务锁内核对当前获批核心，避免 Agent 持旧回执继续执行。

每个状态目录位于 `.cache/gnu-radio-agent/runs/task-<hash>/`。Block Index 与环境
快照是共享的只读事实，其 ID 被原 IR 引用；当前 IR、原设计/核心/测试方案三次 Review、核心实验、编译与
运行证据都按任务隔离。

| 工具 | Python 入口 | 使用者 / 作用 |
|---|---|---|
| `gnu-radio-environment_scan` | `gnu_radio_environment scan` | Planner 获取只读环境快照 |
| `gnu-radio-blocks_search` / `describe` | `gnu_radio_block_search` | Planner/Reviewer/Analyst 查询安装的 Block 契约 |
| `gnu-radio-flowgraph-ir_emit` | `gnu_radio_flowgraph_ir` | Planner 记录完整原 IR；只做结构/引用检查 |
| `gnu-radio-dsp-review_context` / `submit` / `status` / `get` / `resolve` | `gnu_radio_review` | Reviewer 审查原设计与薄许可；Planner 读取并解析精确原 IR |
| `gnu-radio-dsp-experiment_core_submit` | `gnu_radio_dsp_experiment core-submit` | Analyst 提交原 IR 节点选择，程序物化不可编辑 DSP 核心与边界 |
| `gnu-radio-dsp-experiment_core_context` | `... core-context` | Reviewer 读取精确原 IR、核心投影和当前核心审批 |
| `gnu-radio-dsp-experiment_core_review` | `... core-review` | Reviewer 独立审批核心；只有 `approved` 可继续测试方案 |
| `gnu-radio-dsp-experiment_core_status` | `... core-context` | Planner 核验当前核心和独立审批 |
| `gnu-radio-dsp-experiment_context` | `... context` | Analyst 读取可信 TaskSpec、原 IR、获批核心；Reviewer 读取精确实验 |
| `gnu-radio-dsp-experiment_submit` | `... submit` | Analyst 引用获批核心，冻结测试源、适配器、资产和运行前预测 |
| `gnu-radio-dsp-experiment_review` | `... review` | Reviewer 独立审批测试方案；只 `approved` 可继续 |
| `gnu-radio-dsp-experiment_status` | `... context` | Planner 读取当前核心、实验及两道审批 |
| `gnu-radio-dsp-experiment_generate` | `... generate` | Analyst 生成**仅仿真** GRC |
| `gnu-radio-dsp-experiment_compile` / `compile_get` | `... compile` / `compile-get` | Analyst 编译仿真图；Planner 核验报告、日志及 Python 哈希 |
| `gnu-radio-dsp-experiment_run` / `run_get` | `... run` / `run-get` | Analyst 在主机运行与预测比较；Planner 核验输入/输出/报告 |
| `gnu-radio-dsp-experiment_finalize` | `... finalize` | 仿真 `passed` 后生成并编译原图，返回交付或编译诊断 |
| `gnu-radio-dsp-experiment_report` / `analysis_get` | `... report` / `analysis-get` | Analyst 交付结构化放行/归因；Planner 核对证据与接收方 |
| `gnu-radio-compile_get` | `gnu_radio_compile get` | Planner 核验最后的原图编译报告 |

`core-submit`、`core-review`、实验 `submit` 与 `review` 的 TypeScript 参数直接从
同名 JSON Schema 生成，Python 侧再
验证一次。对于其他阶段，工具不接受 Agent 自选 GRC 或 Python 路径，只读取同一任务的
已冻结产物。Agent 的自然语言答复不能替代持久化报告。

## 产物及血缘

| 状态目录内路径 | 写入方 | 身份与意义 |
|---|---|---|
| `task-spec.json`、`task-specs/<id>.json` | OpenCode 宿主插件 | `task-spec/v2` 当前指针与内容历史：原始 `messages` 和独立 `clarifications`；不是 Planner `intent` |
| `active-ir.json` | `FlowgraphIrRecorder` CLI | 当前原 IR ID 与递增版本；旧许可不得跨版本使用 |
| `flowgraph-ir.json`、`flowgraphs/flowgraph-ir-<id>.json` | `FlowgraphIrRecorder` | Planner 原 IR 当前指针与不可变历史；内容 ID 不含系统 `artifact` |
| `dsp-review.json`、`reviews/dsp-review-<id>.json` | `DspReviewRecorder` | 原设计 Reviewer 报告，受原 IR、Snapshot、Review State 绑定 |
| `reviewer-clearance.json`、`clearances/…` | `ReviewerClearanceRecorder` | `plausible` 且无矛盾/待答时生成的薄许可，不是编译或运行证明 |
| `dsp-core.json`、`dsp-cores/<id>/core.json` | `core-submit` | Analyst 核心选择的当前指针与不可变历史；从原 IR 物化 `dsp-core-ir/v1` |
| `dsp-core-review.json`、`dsp-cores/<id>/reviews/<id>.json` | `core-review` | Reviewer 对精确核心与边界的审批；更换核心使旧审批及下游实验失效 |
| `dsp-experiment.json` | `DspExperimentWorkflow.submit` | 引用获批核心的 Analyst 测试方案与完整仿真图指针 |
| `dsp-experiments/<id>/experiment.json` | 同上 | 内容寻址实验历史；重新读取时从获批核心及原 IR 重新物化并逐字段比较 |
| `dsp-experiment-review.json`、`dsp-experiments/<id>/reviews/<id>.json` | 测试方案 Reviewer | 当前测试方案审查与历史；更换实验使旧 Review 失效 |
| `dsp-analysis.json`、`dsp-experiments/<id>/analyses/<id>.json` | Analyst | 故障阶段、自检、证据引用、接收方与剩余不确定性；系统核验引用 |
| `dsp-experiments/<id>/fixtures/` | `submit` | 必需的 Analyst 声明式实余弦/复指数输入 `.f32`/`.cf32`；生成器版本与实验 ID 绑定，文件哈希在审查前冻结 |
| `dsp-experiments/<id>/generated/<task-id>.grc` | `generate` | 仅包含核心和测试适配器的无硬件/无 GUI 图 |
| `dsp-experiments/<id>/compilation/` | `compile` | `report.json`、`compile.log`、编译 Python；不运行 Python |
| `dsp-experiments/<id>/simulation/` | `run` | `report.json`、`runtime.log`、私有输出；含冻结预测逐项比较 |
| `generated/<original-id>/<task-id>.grc` | `finalize` | 完整原 IR 的 GRC，GUI 图允许 `qt_gui` 生成选项 |
| `compilations/<original-id>/<compile-id>/` | `finalize` | 原图 `compile-run/v1`、日志、成功时的 Python |
| `dsp-experiments/<id>/delivery.json` | `finalize` | 全部通过时的关联 ID、GRC/Python 路径与哈希 |

系统物化的 `dsp-core-ir/v1` 不是 Analyst 任意可编辑的第二套 DSP 图：
`dsp-core-selection/v1` 只允许选 `core_node_ids`；核心节点、参数、变量、内部边完全
从经薄许可解析的历史原 IR 深拷贝，跨核心输入/输出边也按原图记录。Reviewer
`dsp-core-review/v1` 单独审批这份核心与边界。获批后，Planner 把原始 prompt、追问
答复及已知设计信息交给 Analyst；Analyst 用 `context` 直接读取可信 TaskSpec，
结合原 IR 与获批核心设计测试源。Planner 转述应区分原文、答复和推断，不替代可信
TaskSpec。实验需引用 `core_id`、`core_review_id`，且 `core_node_ids` 与获批核心一致。
实验适配器在独立字段，不能混入核心。`FlowgraphReferenceValidator` 再验证拼合后的
仿真图。此机制防止“修好仿真 GRC 却没有修好原 IR”。

第一次 Reviewer 的 OpenCode 工具在 `status/context/submit/get/resolve` 前刷新本机环境
快照，审查上下文提供完整 IR、Block 目录和 `hardware_review_issues`。Block ID 不在目录中
会在 IR 录入时被拒；硬件 Block 虽存在但本机没有兼容设备、`hardware_binding.devices`
中的 `device_id` 不在扫描结果中，或绑定属性与扫描记录不同，则 `plausible` 和薄
Clearance 的程序门禁均不接受。当前严格策略也不允许未绑定的硬件图进入 DSP 仿真。
快照变化使旧 IR 失效，Planner 必须重提；旧版在相同快照下得到的、但违反本门禁的
`plausible` 报告不再复用。此门禁证明扫描事实与 IR 的绑定一致，仍不证明设备运行稳定、
驱动能力或射频安全。核心审批与测试方案审批前 Reviewer 都须重新扫描；若设备在其间
断开并改变快照，不能沿用旧原图许可。审批是扫描时点的事实，不是持续在线保证。

核心获批后，Analyst 从原始 prompt 和已完成追问中提取测试条件，再按获批核心的边界
端口、原 IR 中的采样率与信号格式选择输入源。`simulation_plan.input_basis` 记录当前
`task_spec_id`、支持输入设计的 `claims` 与未证实的 `assumptions`。每条 claim 有
`statement`、`source_kind` 和 `source_ref`；来源可为 `user_message`、
`clarification_answer`、`original_ir`、`planner_inference` 或 `analyst_assumption`。
原始用户消息用 `message_id` 引用；追问答复用
`<assistant_message_id>:<call_id>:<zero_based_question_index>` 引用，程序核对当前
TaskSpec 中确实存在该答复；原 IR 来源引用当前 IR ID。Planner 的推断与 Analyst 的
假设保留各自标签，不能冒充用户答复。计划至少引用第一条与最新一条用户消息，并逐条引用
当前 TaskSpec 中每个已回答的追问，避免遗失用户条件。Reviewer 在测试方案审批时核对
依据与输入参数。
`simulation_plan.fixtures` 至少包含一个
生成信号，且与每个输入资产一一匹配；输入
只能写作 `fixture://<asset_id>`。提交时工具生成实际文件、复算哈希，并检查所有进入
DSP 核心的适配器路径均可从生成输入到达。已有文件（即使在原 IR 声明且 SHA-256
已知）不能作为仿真输入；原 IR 的输入资产本身不被改动。
这一门禁收紧后，旧版使用外部 IQ 的实验 JSON 仍保留作历史记录，但不符合当前提交/
复核契约，不能在新工作流中继续生成、运行或据其 `release`。

Planner 因下游失败重写完整原 IR 时，`lineage.source_review_id` 仍绑定原设计
Reviewer 报告；`lineage.source_failure` 指向真正触发修订的核心审批、测试方案审批、
DSP 仿真报告或原图编译报告。Recorder 通过当前任务历史重新核验该证据及其原 IR
身份，不能仅靠 Agent 声称的失败 ID。
若失败来自核心或测试方案审批，`lineage.addressed_findings` 还必须引用该份已核验
报告中实际存在的 finding code，不能自造一个已解决问题。

`dsp-core-review/v1` 和 `dsp-experiment-review/v1` 的 verdict 都是
`approved`、`revise_analyst`、`revise_planner` 或 `blocked`。编译/运行报告分别绑定
实验 ID 和测试方案 Review ID，并核对其获批核心。`dsp-experiment/v1` 的每个预测
指定输出资产、指标、上下界和解析推导文字。实验 ID 绑定整个计划，因此输入与预测
先于运行冻结；运行成功时 `outcome=passed` 还要求所有预测比较通过。
Analyst 的 `dsp-analysis/v1` 另行记录其故障归因；程序检查引用的证据和路由必要条件，
但不自动推断故障的物理根因。

## 调用时序与失败路由

```mermaid
sequenceDiagram
    participant P as Planner
    participant R as Reviewer
    participant A as Analyst
    participant X as DSP Experiment Tool
    participant C as Compiler / Sandbox
    P->>P: 读取可信 TaskSpec、扫描事实、emit 原 IR
    P->>R: 审查原 IR
    R-->>P: plausible + Reviewer Clearance
    P->>A: 获批原 IR ID + parent task_id
    A->>X: core-submit 核心节点选择
    A-->>P: 冻结核心 ID，等待独立审批
    P->>R: 审查核心投影及边界
    R->>X: core-context / core-review
    R-->>P: 核心审批 ID 与结论
    alt revise_analyst
        P->>A: 修订核心并重新审批
    else revise_planner
        P->>P: 改原 IR，重走原设计及下游审批
    else blocked
        R-->>P: 报告缺少的条件或不可归因阻碍
    else approved
        P->>A: 原始 prompt、追问问答、已知信息及来源
        A->>X: context 读取可信 TaskSpec、原 IR、获批核心
        A->>X: submit 测试源、适配器、冻结预测
        A-->>P: 冻结实验 ID，等待独立审批
        P->>R: 审查测试方案（顶层发起）
        R->>X: review
        R-->>P: 持久化审查 ID 与结论
        alt revise_analyst
            P->>A: findings；改测试方案并再次交回 Planner 审查
        else revise_planner
            P->>P: 改原 IR，重走原设计、核心和测试方案审批
        else blocked
            R-->>P: 报告缺少的条件或不可归因阻碍
        else approved
            P->>A: 获批实验 ID + 审查 ID
            A->>X: generate 仅仿真 GRC
            A->>X: compile DSP 图
            X->>C: 主机 grcc（限时/资源）
            A->>X: run 确定输入与冻结预测
            X->>C: 主机直接执行（限时/资源）
            alt prediction_mismatch
                X-->>A: 先分析预测/输入源/边界；原图缺陷才报 Planner
            else passed
                A->>X: finalize 原 IR GRC + grcc
                X-->>P: 完整 GRC/Python 或归因诊断
            end
        end
    end
```

`blocked` 表示缺少必要输入、环境或依赖不可用，或故障无法归因；不应自动重写原 IR。
`compiled` 只证明 Python 生成；DSP `passed` 只证明固定输入下的离线实验与解析预测
匹配；完整图编译成功只证明代码生成。即使三者都成立，仍未验证真实 SDR 设备、
驱动、时钟、射频安全或 QT 窗口。

## Schema 与兼容入口

位于 `src/gnu_radio_artifact_schema/schemas/` 的现行 Schema：
`flowgraph-ir-v1`、`dsp-review-v1`、`reviewer-clearance-v1`、
`dsp-core-selection-v1`、`dsp-core-review-v1`、`dsp-experiment-v1`、
`dsp-experiment-review-v1`、`dsp-compile-run-v1`、
`dsp-simulation-run-v1`、`dsp-analysis-v1` 和原图 `compile-run-v1`。旧的
`simulation-run-v1` 是原图 file-to-file 兼容入口使用的报告格式，不参与新门禁。

原图旧入口仍可单独调试，但不会由当前 Agent 权限调用。它们没有核心审批、测试方案审批与
预测比较门禁，不能将其结果冒充当前主链路的交付许可。
