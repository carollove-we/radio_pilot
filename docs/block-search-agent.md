# 环境扫描、Block 搜索与正式 Flowgraph IR

本实验不使用 Scenario 白名单，也不维护完整 DSP 静态规则库。Planner 从真实环境和
Block 目录取得事实，并直接设计 `flowgraph-ir/v1`；程序不会把另一种宽松中间表示自动
转换成流图。Reviewer 许可后的 `.grc` 生成及受控的离线编译、运行和测量已实现。

## 独立组件

| 组件 | 输入 | 输出 | 独立验证方式 |
|---|---|---|---|
| `BlockScanner` | GRC Block 目录 | 规范化记录和解析诊断 | fixture 目录扫描测试 |
| `BlockNormalizer` | 单个 `*.block.yml` | 参数、端口和动态类型契约 | 固定 YAML 单元测试 |
| `SemanticEnricher` | Block 契约和检索词表 | concepts、别名、副作用提示 | 中英文查询测试 |
| `BlockIndex` | 扫描记录 | 内容寻址 Block Snapshot | 排序、过滤和快照测试 |
| `EnvironmentScanner` | 有界只读命令 | 隐私处理后的环境快照 | 注入探针结果的测试 |
| `FlowgraphReferenceValidator` | Planner IR、两个快照 | 可证明的引用检查结果或错误 | Block/参数/端口/类型夹具 |
| `FlowgraphIrRecorder` | 精确 Planner IR、两个快照 | `flowgraph_unvalidated` 产物 | 身份、血缘和无改写测试 |
| `ReviewContextBuilder` | 当前 IR 和快照 | 冻结的最小审查上下文 | 内容身份和陈旧快照测试 |
| `DspReviewRecorder` | Reviewer JSON、冻结证据 | `advisory_unvalidated` 报告 | Schema 和身份测试 |
| `ReviewArtifactStore` | Flowgraph 与证据状态 | 已有 Review 或需送审 | 状态复用测试 |
| `ReviewerClearanceRecorder` | `plausible` Review 与精确 IR | 只含内容 ID 的薄许可 | Review/IR 身份测试 |
| `ReviewerClearanceResolver` | 薄许可、不可变历史和两个快照 | 被许可的精确 IR | 替换、篡改和陈旧证据拒绝测试 |
| `GrcEmitter` | Resolver 输出的精确 IR、安装的 GRC | 经 GRC 重载的 `.grc` | 对象校验、保存/重载一致性和 `grcc` 集成测试 |
| `SimulationRunner` | 同任务 Clearance、历史 IR/Review、`.grc`、文件输入 | `simulation-run/v1` 报告、日志、私有输出 | 身份与哈希校验、禁网隔离、限时限大小、真实 IQ→WAV 集成测试 |
| `task-state.ts` | OpenCode 主会话 ID | `task-<hash>` 和任务状态目录 | 不同目录不复用 Review 的测试 |

`config/block_semantics.yaml` 只增强检索，不是准入白名单；搜索分数是确定性文本匹配分数，
不是成功概率或模型置信度。

## Block 与环境事实

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search build-index
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search search \
  'FM 解调到音频' --input-type complex --output-type float
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search describe analog_quadrature_demod_cf
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_environment scan
```

Block 索引写入 `.cache/gnu-radio-blocks/index.json`，其 `snapshot_id` 由规范化内容和语义
配置版本决定。环境快照写入 `.cache/gnu-radio-environment/snapshot.json`；探针不存在、
失败或超时都被显式保留，原始硬件序列号不会进入快照。

## Planner 直接产生正式 IR

Planner 的唯一流图输出是 `flowgraph-ir/v1`，包含：

- 目标 GNU Radio 版本以及 Block/环境快照 ID；
- 输入、输出文件等资产；
- 带基本类型的变量；
- 精确 Block ID、节点角色和参数绑定；
- 精确输出端口到输入端口的连接；
- 假设、未决项和 `validation.status = not_run`；
- 修订时的父 IR、来源 Review 和已处理问题。

参数值只允许四种绑定：`literal`、`variable_ref`、`asset_ref` 和 `catalog_symbol`。这样
Planner 仍负责语义设计，但后续后端不需要执行任意 Agent 表达式。

`FlowgraphReferenceValidator` 只检查当前事实能直接证明的边界：Schema、快照身份、目标
版本、唯一 ID、Block/参数/端口存在性、必填参数、绑定引用、枚举值、端口 domain、明显
dtype 冲突、孤立节点和硬件声明。它不判断 DSP 合理性、采样率链、GRC 可生成性、编译、
仿真或运行安全。

`FlowgraphIrRecorder` 不进行语义补全，也不会应用 Reviewer Patch。它把 Planner 的同一份
完整 IR 加上内容 ID、检查范围和时间戳后写入：

```text
.cache/gnu-radio-agent/runs/task-<hash>/flowgraph-ir.json
.cache/gnu-radio-agent/runs/task-<hash>/flowgraphs/flowgraph-ir-<content-id>.json
```

修订必须由 Planner 重新输出完整 IR，并用 `parent_flowgraph_ir_id` 和
`source_review_id` 建立血缘。只添加血缘而不改变流图内容会被拒绝。

## Reviewer 对抗循环

Reviewer 通过 `gnu-radio-dsp-review_context` 得到精确 IR、其实际引用的 Block 记录和环境
快照，不接收 Planner 的隐藏推理。它可重新查询 Block，但不能写 IR 或重扫环境。

`dsp-review/v1` 的 verdict 只有：

- `revise`：存在明确缺陷，Planner 需要重新设计完整 IR；
- `blocked`：缺少无法由现有工具获得的必要事实或实现；
- `plausible`：没有发现阻止进入必经仿真的明确反例。

循环没有固定次数，但同一个 Flowgraph IR 与快照状态只审查一次。Agent task 返回的文字
不是权威结果；Planner 必须再调用 `gnu-radio-dsp-review_get` 读取持久化报告。只有
`plausible` 且 `contradictions`、`questions` 为空，系统才生成：

```text
.cache/gnu-radio-agent/runs/task-<hash>/reviewer-clearance.json
```

该产物不复制 IR，只记录 `flowgraph_ir_id`、`review_id`、`review_state_id` 和两个快照 ID，
状态为 `reviewer_cleared_for_simulation`。`ReviewerClearanceResolver` 必须据此从
同一任务目录下 `flowgraphs/` 和 `reviews/` 的内容寻址历史解析并复核精确 IR；不得改读可变的
`flowgraph-ir.json`。许可及解析出的 IR 仍未经过 GRC 生成、编译或仿真。

## Clearance 到 GRC

`gnu-radio-grc_generate` 只使用 Planner 主会话的任务目录。Python 入口先读取薄许可，
通过 `ReviewerClearanceResolver` 从任务内不可变的 `flowgraphs/`、`reviews/` 历史解析
精确 IR，并复核两个快照；不读取可变的当前 `flowgraph-ir.json`。Resolver 失败则不生成
文件。

`GrcEmitter` 检查目标 GNU Radio 版本与本机一致，使用安装的 GRC Core 对象模型创建
Options、Variable、Block 和 Connection，只映射 IR 已有的参数和连接，不重新设计 DSP。
后端目前固定生成 Python/no-GUI 流图，运行选项为 `run`，但生成器自身不运行它。GRC
先校验对象，再保存 YAML 格式 `.grc`，重新加载、校验并比较 Block/参数/连接；一致后才
写入 `<state-dir>/generated/<IR ID>/<task-id>.grc`。文件名使用 OpenCode 主会话派生的
`task_id`，GRC 内部 ID 将其中连字符换成下划线；CLI 会检查任务目录名与 ID 相同。
同一任务中不同获批 IR 分目录保存。如同一路径已有不同内容，拒绝覆盖。

返回 `grc_generated_uncompiled`、任务 ID、IR ID、Clearance ID、`.grc` 路径和 SHA-256，不代表
`grcc` 编译、仿真或运行通过。后端使用的是 GRC 内部 Python 接口，GNU Radio 版本变化
须重新验证；目前的集成测试针对 3.10.9.2。

## 仿真执行与独立分析

`gnu-radio-simulation_run` 由 `simulation-analyst` 子会话调用，显式接收 Planner 的
`task_id`；Planner 随后用 `gnu-radio-simulation_get` 读取持久化报告，不能把 task 返回
文字当作证据。Python 入口重新解析同一 Clearance 与不可变历史，按 IR 重建预期 GRC，
仅忽略编辑器坐标与旋转差异；可执行内容不同则拒绝。

首个执行后端只支持无硬件绑定的有限文件输入、`/tmp` 下的文件输出。`grcc` 在任务内
临时目录生成 Python；运行时 Bubblewrap 只挂载系统库和声明的输入，断开网络，提供
基本 `/dev`，把 `/tmp` 映射到任务私有目录。编译和运行均有超时、CPU 时间、
地址空间与单文件大小限制。
输出路径在流图看来保持不变，但宿主机同名文件绝不被覆盖；报告明确记录运行路径和
实际私有产物路径。

`simulations/<IR ID>/<run-id>/report.json` 绑定任务、IR、Review、Clearance、快照、
`.grc`、输入哈希和超时配置；同目录保存编译/运行日志、生成的 Python 和输出文件。
`get` 复核报告内容、日志与输出哈希。结果 `executed` 不等于 DSP 通过；分析子智能体
只能依据独立用户事实或测试夹具预期解释指标，不能拿 IR 假设自证正确。当前会测量
WAV 格式、时长、振幅、削波与主频；没有独立预期时必须报告 DSP 结论未确定。

Simulation Analyst 在运行后负责分流：`executed` 且没有与独立预期矛盾的观测时，
返回 `release`，放行离线仿真阶段，不要求 Planner 再设计；有证据表明流图存在可修复
缺陷时返回 `revise`，附失败阶段、观测、日志和原因供 Planner 生成完整新 IR；输入或
环境故障、沙箱拒绝、无法归因的失败以及缺少所需独立判据时返回 `blocked`。
若已持久化 report，Planner 仍调用 `get` 校验其身份和哈希，但在 `release` 分支只转交
放行结果，不重新进行设计循环。若前置检查失败、没有 report，则不调用 `get`，只处理
明确的错误诊断。放行不表示 DSP 正确性已经得到独立证明，也不自动进入真实 SDR。

一个 OpenCode 主会话就是一个 GNU Radio 任务，其 `sessionID` 被确定性映射成
`task-<hash>`。Planner 工具自动使用该目录，
并把 `task_id` 交给 Reviewer 子会话；Reviewer 的 context/submit 工具只接受符合格式的
显式任务 ID。不同任务可拥有相同 `flowgraph_ir_id`，但不会共享当前指针或 Review Store。
Block Index 和环境快照保持全局共享，因为它们是被 IR 以 Snapshot ID 引用的只读事实。

## OpenCode 接口

完整的工具命名规则、TypeScript → Python → Recorder 调用链、审查时序和每个缓存 JSON
的读写关系见 [`interfaces-and-artifacts.md`](interfaces-and-artifacts.md)。

- `.opencode/tools/gnu-radio-blocks.ts`：`search`、`describe`；
- `.opencode/tools/gnu-radio-environment.ts`：只读环境扫描；
- `.opencode/tools/gnu-radio-flowgraph-ir.ts`：记录正式 IR；
- `.opencode/tools/gnu-radio-dsp-review.ts`：读取审查上下文、状态、提交报告并解析许可；
- `.opencode/tools/gnu-radio-grc.ts`：从任务的 Reviewer Clearance 生成 `.grc`；
- `.opencode/tools/gnu-radio-simulation.ts`：调用任务隔离的仿真执行器并读取证据；
- `.opencode/lib/task-state.ts`：从主会话生成不可注入路径的任务状态 ID；
- `.opencode/lib/json-schema.ts`：把同一份 JSON Schema 转为模型可见工具参数；
- `.opencode/agents/gnu-radio-block-planner.md`：设计和重设计完整 IR；
- `.opencode/agents/dsp-reviewer.md`：独立对抗审查。
- `.opencode/agents/simulation-analyst.md`：调用仿真工具并解释测量结果。

应注册的工具是：`gnu-radio-environment_scan`、`gnu-radio-blocks_search`、
`gnu-radio-blocks_describe`、`gnu-radio-flowgraph-ir_emit`、
`gnu-radio-dsp-review_context`、`gnu-radio-dsp-review_status`、
`gnu-radio-dsp-review_get`、`gnu-radio-dsp-review_submit`、
`gnu-radio-dsp-review_resolve`、`gnu-radio-grc_generate`、
`gnu-radio-simulation_run` 和 `gnu-radio-simulation_get`。
