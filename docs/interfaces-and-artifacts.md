# OpenCode 工具、Python 接口与 Agent 产物连接

本文描述当前 `experiment/block-search-agent` 分支的实际接口连接。权威链路是
`flowgraph-ir/v1 → dsp-review/v1 → reviewer-clearance/v1 → resolved flowgraph-ir/v1 → .grc → simulation-run/v1`；
旧 Candidate 文件只是迁移前的缓存，不再参与运行。

## 1. OpenCode 工具名如何产生

OpenCode 自定义工具位于 `.opencode/tools/`。注册名由“文件名去掉 `.ts`”和“导出的
变量名”拼接而成：

```text
.opencode/tools/gnu-radio-flowgraph-ir.ts
export const emit = tool(...)

                    ↓

gnu-radio-flowgraph-ir_emit
```

因此 `gnu-radio-flowgraph-ir_emit` 的直接定义在
`.opencode/tools/gnu-radio-flowgraph-ir.ts`，不是 Python 函数名。该 TypeScript 工具：

1. 导入 `flowgraph-ir-v1.schema.json`；
2. 通过 `.opencode/lib/json-schema.ts` 将 JSON Schema 转成模型可见的 Zod 参数；
3. 接受一个完整的 `document` 对象；
4. 使用 Bun 启动以下命令，其中状态目录由当前主会话确定：

```text
/usr/bin/python3 -m gnu_radio_flowgraph_ir --document <JSON> --state-dir <TASK_DIR>
```

5. 在 Python receipt 上增加非持久化的 `task_id` 后返回 Planner；Python 非零退出时，将
   stderr 作为工具错误返回。

Python 侧的连接为：

```text
src/gnu_radio_flowgraph_ir/__main__.py
→ src/gnu_radio_flowgraph_ir/cli.py
→ FlowgraphIrRecorder
→ FlowgraphReferenceValidator
→ validate_flowgraph_draft
→ src/gnu_radio_artifact_schema/schemas/flowgraph-ir-v1.schema.json
```

这条链不会选择 Block、补参数或修改连接。Planner 传入什么正式 IR，Recorder 就在检查
通过后记录同一份 IR，只增加系统拥有的 `artifact` 元数据。

## 2. 任务状态隔离

一个 OpenCode 主会话被定义为一个 GNU Radio 任务。`.opencode/lib/task-state.ts` 将
Planner 主会话的 `sessionID` 映射为
`task-<sha256前16位>`，状态根目录为：

```text
.cache/gnu-radio-agent/runs/task-<hash>/
```

Flowgraph emit、Review status/get/resolve 自动使用主会话对应目录。Reviewer 是独立子会话，
因此 Planner 必须把 emit 返回的 `task_id` 放入 task assignment；Reviewer 再把它作为
`gnu-radio-dsp-review_context` 和 `gnu-radio-dsp-review_submit` 的显式参数。工具只接受
`task-[0-9a-f]{16}`，不会把 Agent 文本直接拼成任意路径。

该边界隔离 Flowgraph 当前指针、Review、Clearance 及三类历史。Block Index 与环境快照仍
共享，因为它们是只读事实，并且每份 IR 都绑定其 Snapshot ID。相同 IR 可在两个任务中
拥有相同 `flowgraph_ir_id`，但 `ReviewArtifactStore` 不跨任务查找。

## 3. 所有 OpenCode 接口

| OpenCode 工具 | TypeScript 定义 | Python 入口 | 读取 | 写入/返回 |
|---|---|---|---|---|
| `gnu-radio-environment_scan` | `.opencode/tools/gnu-radio-environment.ts` 的 `scan` | `python -m gnu_radio_environment scan` | 系统只读探针 | 写 `gnu-radio-environment/snapshot.json`，返回环境快照 |
| `gnu-radio-blocks_search` | `.opencode/tools/gnu-radio-blocks.ts` 的 `search` | `python -m gnu_radio_block_search search` | Block Index；不存在时扫描 Block YAML | 返回排序结果，不写 Agent 产物 |
| `gnu-radio-blocks_describe` | 同文件的 `describe` | `python -m gnu_radio_block_search describe` | Block Index | 返回一个完整 Block 契约 |
| `gnu-radio-flowgraph-ir_emit` | `.opencode/tools/gnu-radio-flowgraph-ir.ts` 的 `emit` | `python -m gnu_radio_flowgraph_ir --state-dir ...` | Planner document、Block/环境快照；修订时读取任务内当前 IR 和 Review | 写任务内当前 IR 与版本历史，返回 `task_id` |
| `gnu-radio-dsp-review_context` | `.opencode/tools/gnu-radio-dsp-review.ts` 的 `context` | `python -m gnu_radio_review context --state-dir ...` | 显式 `task_id` 对应的当前 IR、Block/环境快照、Review 历史 | 返回冻结 Reviewer 上下文 |
| `gnu-radio-dsp-review_status` | 同文件的 `status` | `python -m gnu_radio_review status --state-dir ...` | 主会话任务目录及共享快照 | 返回是否需要审查及已有 Review receipt |
| `gnu-radio-dsp-review_submit` | 同文件的 `submit` | `python -m gnu_radio_review submit --state-dir ...` | 显式 `task_id`、Reviewer document、任务内当前 IR和两个快照 | 写任务内 Review；`plausible` 时同时写 Clearance |
| `gnu-radio-dsp-review_get` | 同文件的 `get` | `python -m gnu_radio_review get --state-dir ...` | 主会话任务目录、快照、Review/Clearance | 返回当前证据状态的权威 Review |
| `gnu-radio-dsp-review_resolve` | 同文件的 `resolve` | `python -m gnu_radio_review resolve --state-dir ...` | 任务内薄 Clearance、两个不可变历史目录和两个快照 | 复核身份后返回获批的精确 IR，不写文件 |
| `gnu-radio-grc_generate` | `.opencode/tools/gnu-radio-grc.ts` 的 `generate` | `python -m gnu_radio_grc --state-dir ... --task-id ...` | 任务内薄 Clearance、两个不可变历史目录、Block/环境快照和本机 GRC | Resolver 通过后写 `generated/<IR ID>/<task-id>.grc`，返回任务 ID、路径和 SHA-256 |
| `gnu-radio-simulation_run` | `.opencode/tools/gnu-radio-simulation.ts` 的 `run` | `python -m gnu_radio_simulation run --state-dir ... --task-id ...` | Planner 传给子会话的任务 ID、薄 Clearance、历史 IR/Review、快照、`.grc`、声明的输入文件 | 在任务内写 `simulations/<IR ID>/<run-id>/report.json`、日志和私有输出 |
| `gnu-radio-simulation_get` | 同文件的 `get` | `python -m gnu_radio_simulation get --state-dir ... --task-id ...` | 主会话当前任务和持久化仿真证据 | 复核身份及哈希并返回报告，不重新运行 |

`pyproject.toml` 还提供 `gra-blocks`、`gra-environment`、`gra-flowgraph-ir`、
`gra-review`、`gra-grc` 和 `gra-simulation` 六个安装后命令别名。OpenCode 工具
不依赖这些别名是否安装，而是固定使用
`/usr/bin/python3 -m ...` 并把项目 `src/` 加到 `PYTHONPATH`，因此项目内直接运行与打包后
CLI 可以分别测试。

OpenCode 内置 `task` 接口负责启动 `dsp-reviewer` 子智能体。它不产生权威 Review；子智能体
必须调用 `gnu-radio-dsp-review_submit`，Planner 随后必须调用
`gnu-radio-dsp-review_get`。Task 返回的自然语言文本不能代替 JSON 产物。
同理，Planner 将父任务 ID 交给 `simulation-analyst` 子智能体，后者调用
`gnu-radio-simulation_run` 并作 `release`、`revise` 或 `blocked` 分流。运行已保存报告时，
Planner 调用 `gnu-radio-simulation_get` 核对权威证据；`release` 结束设计循环，只有
可归因于流图的 `revise` 才把诊断送回 Planner 重设计。前置拒绝且无报告时不调用 `get`。

## 4. 正常调用时序

```mermaid
sequenceDiagram
    participant P as Planner
    participant ENV as environment_scan
    participant BS as blocks_search/describe
    participant IR as flowgraph-ir_emit
    participant FS as Flowgraph Recorder
    participant R as Reviewer Subagent
    participant RV as dsp-review tools
    participant CR as Clearance Resolver
    participant GRC as GRC Emitter
    participant SA as Simulation Analyst
    participant SIM as Simulation Runner

    P->>ENV: 扫描当前环境
    ENV-->>P: Environment Snapshot ID
    P->>BS: 检索并逐个 describe Block
    BS-->>P: Block Snapshot ID + Block 契约
    P->>IR: 完整 flowgraph-ir/v1 document
    IR->>FS: Python CLI + 同一 document
    FS->>FS: Schema、快照、引用、类型、血缘检查
    FS-->>IR: flowgraph_ir_id + 任务内路径
    IR-->>P: task_id + Recorder receipt
    P->>RV: status
    alt 当前状态未审查
        P->>R: task(dsp-reviewer, task_id)
        R->>RV: context(task_id)
        RV-->>R: 精确 IR + 选中 Block + 环境
        R->>BS: 重新 describe / 必要时 search
        R->>RV: submit(task_id, dsp-review/v1)
        RV->>RV: 绑定 flowgraph_ir_id 和 review_state_id
        opt verdict = plausible
            RV->>RV: 生成 reviewer-clearance/v1 薄许可
        end
    end
    P->>RV: get
    RV-->>P: 权威 Review + 可选 Clearance 路径
    P->>RV: resolve
    RV->>CR: Clearance + 内容寻址历史 + 快照
    CR-->>P: 获批的精确 flowgraph-ir/v1
    P->>GRC: generate(当前任务)
    GRC->>CR: 重新解析同一薄许可和历史
    CR-->>GRC: 获批的精确 IR
    GRC-->>P: 经本机 GRC 重载的 .grc + SHA-256
    P->>SA: task(simulation-analyst, parent task_id)
    SA->>SIM: run(parent task_id)
    SIM->>SIM: 复核许可/GRC，grcc，隔离运行，测量
    SIM-->>SA: 持久化 simulation-run/v1
    SA-->>P: release / revise / blocked + 证据引用
    opt 已持久化 report
        P->>SIM: get(当前主会话任务)
        SIM-->>P: 复核后的证据报告
    end
    alt release 且 outcome=executed
        P-->>P: 放行离线仿真结果，结束设计循环
    else revise 且流图缺陷可修复
        P-->>P: 生成完整新 IR，再次审查和仿真
    else blocked 或证据冲突
        P-->>P: 停止并报告诊断
    end
```

若 verdict 为 `revise`，Reviewer 只提交问题和反例。Planner 读取当前 Review 后重新生成
一份完整 IR，并在 `lineage` 中填写：

```text
parent_flowgraph_ir_id
source_review_id
addressed_findings
```

`gnu-radio-flowgraph-ir_emit` 会读取当前 `flowgraph-ir.json` 与 `dsp-review.json`，验证血缘
后记录新 IR。没有程序把 Reviewer 文本自动应用成 Patch。

## 5. JSON 产物的数据依赖

```mermaid
flowchart LR
    BI[gnu-radio-blocks/index.json] --> FI[runs/task-ID/flowgraph-ir.json]
    ES[gnu-radio-environment/snapshot.json] --> FI
    PD[Planner flowgraph-ir/v1 draft] --> FI

    FI --> RS[review_state_id]
    BI --> RS
    ES --> RS
    RS --> DR[runs/task-ID/dsp-review.json]
    RD[Reviewer dsp-review/v1 draft] --> DR

    FI --> CL[reviewer-clearance.json]
    DR --> CL

    FI --> FH[flowgraphs/flowgraph-ir-ID.json]
    DR --> RH[reviews/dsp-review-ID.json]
    CL --> CH[clearances/review-clearance-ID.json]
    CL -. flowgraph_ir_id .-> FH
    CL -. review_id .-> RH
    FH --> RR[ReviewerClearanceResolver]
    RH --> RR
    CL --> RR
    RR --> RI[resolved flowgraph-ir/v1]
    RR --> GE[GRC Emitter]
    GE --> GF[generated/IR-ID/task-ID.grc]
    GF --> SR[simulations/IR-ID/run-ID/report.json]
```

内容 ID 不包含系统后来附加的 `artifact` 字段。这样可以校验记录后的文件是否被修改，
同时不会让时间戳改变内容身份。

## 6. 每个任务目录下的现行 JSON

下列相对路径均位于 `.cache/gnu-radio-agent/runs/task-<hash>/`。

### `flowgraph-ir.json`

当前正式 Flowgraph IR 的指针，由 `gnu-radio-flowgraph-ir_emit` 写入。内容包括 Planner 的
完整 `flowgraph-ir/v1` 和系统增加的：

- `artifact.ir_id`：内容寻址 ID；
- `artifact.status = flowgraph_unvalidated`；
- `artifact.checked`：确定性检查已经覆盖的项目；
- `artifact.not_checked`：DSP、GRC、编译、仿真等尚未验证项目；
- `artifact.recorded_at`。

Reviewer context、status、get 默认都读取此文件。

### `flowgraphs/flowgraph-ir-<id>.json`

Flowgraph IR 的内容寻址版本历史。每次成功 emit 都写一份；切换当前 IR 不会覆盖旧版本。
修订 lineage 中的 `parent_flowgraph_ir_id` 应指向这里可重放的父版本。

### `dsp-review.json`

当前最近一次持久化 Review。Reviewer 提交的 `dsp-review/v1` 经过 Schema 和身份检查后，
系统增加：

- `review_state_id`：Flowgraph IR ID 与两个 Snapshot ID 的组合身份；
- `artifact.review_id`；
- `artifact.status = advisory_unvalidated`；
- 检查范围和未检查范围。

只有与当前 `flowgraph-ir.json` 和当前快照匹配的 Review 才会被 status/get 复用。

### `reviews/dsp-review-<id>.json`

Review 的内容寻址历史。`dsp-review.json` 是“最新指针”，该目录保存可重放版本。旧版本
可能属于旧 Flowgraph 或旧快照，不能仅因为文件存在就作为当前结论。

### `reviewer-clearance.json`

当前 Reviewer 许可交接文件，只在 Review 满足以下条件时由确定性程序生成：

- verdict 是 `plausible`；
- `contradictions` 为空；
- `questions` 为空；
- Review ID、Review State、Flowgraph IR 和快照身份一致。

它是 `reviewer-clearance/v1` 薄许可，不嵌入 `flowgraph_ir`，只保存
`flowgraph_ir_id`、`review_id`、`review_state_id`、两个 Snapshot ID 以及许可状态。
`ReviewerClearanceResolver` 以这些 ID 精确读取 `flowgraphs/` 与 `reviews/` 中的历史文件，
重新检查 Schema、内容 ID、Review verdict、Review State、Snapshot 和引用，然后返回 IR。
任何后续受门禁的 GRC 入口都应先调用 Resolver；转换器自身只接收 Resolver 返回的正式
IR。若迁移或缓存清理后存在匹配的 `plausible` Review、但当前薄许可缺失，`get` 会调用
同一 `ReviewerClearanceRecorder` 补发许可；这不会重新调用 Agent、改变 Review 或修改
IR。该文件不是编译或仿真通过证明。

### `clearances/review-clearance-<id>.json`

Clearance 的内容寻址历史，与当前 Clearance 内容相同但文件名固定为 `clearance_id`，用于
审计和后续仿真引用。

### `simulations/<IR ID>/<run-id>/report.json`

系统生成的 `simulation-run/v1` 证据，而非 Agent 草稿。它引用同任务的 IR、Review、
Clearance、快照和实际 `.grc` 哈希，记录输入哈希、编译与运行状态、输出测量、日志路径和
私有输出路径。其结构由 `src/gnu_radio_artifact_schema/schemas/simulation-run-v1.schema.json`
约束。`run-id` 包含执行器版本、输入内容与运行配置；同一条件重复调用会读取
并校验已有报告，不覆盖它。`executed` 不是 DSP 正确性许可。

## 7. 顶层目录中可见的非标准或遗留 JSON

旧版 OpenCode 测试曾直接写 `.cache/gnu-radio-agent/` 顶层。它们不属于新的会话隔离接口；
Python CLI 省略 `--state-dir` 时仍可将顶层作为兼容状态目录：

| 文件/模式 | 来源 | 当前代码是否读取 |
|---|---|---|
| `flowgraph-ir.json`、`dsp-review.json`、`reviewer-clearance.json` | 会话隔离前的现行格式顶层指针 | 仅 Python CLI 未指定 `--state-dir` 时 |
| `candidate-ir.json` | 迁移前 `gnu-radio-candidate-ir/v0` 的当前指针 | 否 |
| `candidates/candidate-ir-*.json` | 迁移前 Candidate 历史 | 否 |
| `reviewer-cleared-candidate-ir.json` | 迁移前 Candidate Clearance | 否 |
| `reviewer-cleared-flowgraph-ir.json` | 曾经嵌入完整 IR 的旧 Clearance | 否 |
| 带 `candidate_ir_id` 的旧 `reviews/dsp-review-*.json` | 迁移前 Reviewer 历史 | 不会匹配现行 Review State |
| 旧 Schema 的 `clearances/review-clearance-*.json` | 迁移前 Clearance 历史 | 不会成为现行当前 Clearance |
| `flowgraph-ir.local-validation.json` | 本次真实 Agent 测试前保留的人工本地验证备份 | 否 |
| `flowgraphs/flowgraph-ir-61f4aadf30fb6b50.json` | 人工构造并通过确定性检查的本地样例 | 只作为历史文件存在 |

会话隔离前的真实 DeepSeek 测试对应顶层历史：

```text
flowgraphs/flowgraph-ir-5ebaed2cea703276.json
reviews/dsp-review-55d5ba1f1805ab9e.json
clearances/review-clearance-80c0d44562ac64de.json
```

`.cache/` 已被 Git 忽略。这些遗留文件不会进入提交，但在调试时应根据 Schema 和 ID 判断，
不要根据文件修改时间或“看起来最新”手工选取。

## 8. Schema、草稿和记录产物的区别

`flowgraph-ir-v1.schema.json` 和 `dsp-review-v1.schema.json` 约束的是 Agent 提交草稿，禁止
Agent 自己提供系统拥有的 `artifact`、`ir_id`、`review_id` 或 `review_state_id`。Recorder
验证草稿后再增加这些字段。

`reviewer-clearance-v1.schema.json` 约束系统生成的薄 Clearance；它不允许嵌入 IR。

对应关系：

| 提交者 | 草稿 Schema | Recorder | 记录产物 |
|---|---|---|---|
| Planner | `flowgraph-ir-v1.schema.json` | `FlowgraphIrRecorder` | `flowgraph-ir.json` |
| Reviewer | `dsp-review-v1.schema.json` | `DspReviewRecorder` | `dsp-review.json` |
| 系统 | `reviewer-clearance-v1.schema.json` | `ReviewerClearanceRecorder` | `reviewer-clearance.json` |

`ReviewerClearanceResolver` 没有 Agent 草稿 Schema，也不会生成新的语义产物。它把薄许可
视为授权索引，从不可变历史解析已有 IR；解析失败即拒绝进入后续阶段。

## 9. `.grc` 交接文件

`gnu-radio-grc_generate` 与命令行 `PYTHONPATH=src /usr/bin/python3 -m gnu_radio_grc
--state-dir <TASK_DIR> --task-id <TASK_ID>` 共用同一 Python 入口。入口要求任务目录名等于
`task_id`，读取 Clearance、两个内容寻址历史和
共享快照，再调用 `ReviewerClearanceResolver`；不会把当前 `flowgraph-ir.json` 当作许可。
只有解析成功后，`GrcEmitter` 才使用本机 GNU Radio GRC Core 的对象模型创建流图，
验证、保存并重新加载 `.grc`，要求导出的 Block、参数和连接完全一致。默认文件名绑定
对话任务 ID，GRC 内部 ID 用其下划线形式；IR ID 作为 `generated/` 下的版本子目录。
不同内容的已有文件不会被覆盖。
输出回执状态为 `grc_generated_uncompiled`。目前此入口不运行 `grcc`、仿真或硬件。

## 10. `simulation-run/v1` 证据

`gnu-radio-simulation_run` 只接受 `task_id`，不接受 Agent 自选 `.grc` 或输出路径。Python
入口重新解析 Clearance 和历史 IR/Review，重建预期 GRC；仅编辑器坐标、旋转可不同，
Block、参数、连接等可执行内容不同即拒绝。报告绑定任务 ID、IR ID、Review ID、
Clearance ID、两个快照 ID、实际 `.grc` SHA-256、输入 SHA-256 与本次运行 ID。

当前执行后端要求无硬件绑定、输入为有限的真实文件、输出位于 `/tmp`。Bubblewrap 在运行时
把 `/tmp` 重映射到任务专属私有目录；GRC 和 IR 本身不被改写，宿主机同名输出也不被覆盖。
`grcc` 编译、程序运行均限时限文件大小，网络和非基本设备不可见。报告及其日志、编译
Python、输出文件位于：

```text
.cache/gnu-radio-agent/runs/<task-id>/simulations/<IR ID>/<run-id>/
  report.json
  compile.log
  runtime.log
  compiled/<task_id_with_underscores>.py
  private-tmp/<declared-output-name>
```

`get` 重新验证当前 Clearance/GRC/输入及报告、日志、输出哈希。`outcome=executed`
只表示编译、有限运行和输出产生，不表示 DSP 正确。当前 WAV 测量包含采样率、声道、位宽、
时长、峰值、RMS、削波与主频；由独立用户事实或测试信号设定预期，子智能体只分析证据。
