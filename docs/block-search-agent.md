# 当前框架：原 IR 审查、DSP 核心审批、测试方案审批、完整图编译

## 职责与阶段

| 阶段 | 责任方 | 输入 | 权威产物 / 门禁 |
|---|---|---|---|
| 任务目标与追问 | OpenCode 宿主插件 | 主会话的原始用户消息、Planner 追问及用户答复 | 内容寻址 `task-spec/v2`；原始消息与独立 `clarifications` 均不能由 Planner `intent` 代替 |
| 事实收集 | Planner | 本机 Block 目录、只读环境探针 | Block / Environment Snapshot |
| 原设计 | Planner | 用户目标、快照 | 完整 `flowgraph-ir/v1`，不生成 GRC |
| 原设计审查 | Reviewer | TaskSpec、精确 IR、快照和 Block 描述 | `dsp-review/v1`；`plausible` 才产生薄 Clearance |
| 核心抽取 | Analyst | 获批原 IR | `dsp-core-selection/v1`：只选择原 IR 节点并物化核心及边界 |
| 核心审批 | Reviewer | 原 IR、原样投影核心、跨核心边界 | `dsp-core-review/v1`；`approved` 后才能提交测试方案 |
| 任务信息交接 | Planner → Analyst | 原始 prompt、追问问答、Planner 已知设计信息 | Planner 标明信息来源；Analyst 直接从工具上下文核对可信 TaskSpec、原 IR 和获批核心 |
| 测试方案 | Analyst | 已批准核心、原 IR、可信任务信息与 Planner 交接 | `dsp-experiment/v1`：主动声明生成的已知输入、独立适配器和解析预测 |
| 测试方案审批 | Reviewer | 获批核心、仿真图、输入源、预测、任务信息 | `dsp-experiment-review/v1`；`approved` 才能生成仿真图 |
| DSP 仿真与归因 | Analyst + 确定性工具 | 核心及测试方案均已获批 | 仿真 GRC、编译/运行证据、`dsp-analysis/v1` 自检与交付路由 |
| 完整图交付 | Analyst + 确定性工具 | `outcome=passed` | 原 IR 的完整 GRC、Python、编译报告、`delivery.json` |

Planner 对原 IR 每次修订都重写完整文档，不提交 GRC Patch。Reviewer 在三个阶段生成
**不同的产物**：原设计 `plausible` 只许可核心选择；核心 `approved` 只许可 Analyst
制定测试方案；测试方案 `approved` 才许可生成、编译和运行仿真图。任何一次审批都不
宣称 DSP 或硬件已经通过。OpenCode 只允许一层子 Agent，因而 Analyst 在核心选择和
测试方案两处分别将持久化 ID 交回顶层 Planner；Planner 分别发起独立 Reviewer，
核对结论后再调用 Analyst 继续。Reviewer 要求修订时，Planner 将具体 findings 交给
对应责任方并重走该阶段审批。等待独立审查是非终态，不写 `dsp-analysis/v1` 失败报告。

当前原 IR 与任务目标都独立于 Planner 的自然语言交接。TaskSpec 的原始 `messages`
保存真正用户发言；`clarifications` 独立保存 Planner 追问和用户回答，不伪装成用户
直接发言。Planner 的补充解释应标明来源，Analyst 用工具读取可信 TaskSpec，并结合
获批核心与原 IR 选取输入信号；若关键测试条件没有来自用户或 IR 的依据，应继续追问
或在报告中说明假设，不把 Planner 推断冒充用户约束。TaskSpec 或 IR 更换时，旧当前
审批及实验指针失效；核心变化时，旧测试方案和审批失效。执行阶段核对原 IR、获批
核心、实验及测试方案审批的精确身份，若交接期间状态改变则拒绝继续。新的用户答复
即使发生在核心获批后，也须先更新 TaskSpec 并按新信息重审，不能沿用旧许可。

第一次 Reviewer 的工具入口会重新扫描本机环境，再审查完整 IR。审查上下文列出硬件
绑定与最新设备快照的差异：安装了 UHD/Soapy 等 Block 不代表存在对应 SDR；凡
声明需要硬件的 IR 必须绑定扫描确认的设备，每个已识别的硬件节点还须有兼容绑定。
若设备未出现、绑定 ID 虚构或描述与
快照不符，`plausible` 和仿真 Clearance 的确定性门禁均拒绝放行。虚构绑定退回
Planner 修订；任务确实依赖但本机缺少设备时报告 `blocked`。这是当前严格策略：
不再允许未绑定硬件图仅为了离线 DSP 实验而进入仿真。环境在 Planner 和 Reviewer
之间变化时，旧 IR 快照与旧审查失效，Planner 必须以新快照重提完整 IR；快照重基
不要求引用已失效的旧审查，但旧产物仍保存在历史目录。

## 核心抽取的可证明部分

Analyst 先提交 `dsp-core-selection/v1`，只在 `core_node_ids` 中选择原 IR 节点，不附带
测试输入或预测。程序按获批历史精确复制这些节点的 `block_id`、参数、变量及彼此间连接，
并记录所有跨核心边界的原始连接。Analyst 无法在核心中修改 DSP 参数或连线，也无法把
硬件、QT GUI、文件副作用 Block 放入核心。Reviewer 检查核心是否覆盖需要验证的 DSP
运算，边界是否与原图和用户目标相符；`dsp-core-review/v1` 的 `approved` 是后续实验
提交的前提。实验计划单独提供测试源、输出采集、资产、变量和跨边界连接；结构检查要求
输入边界被适配器恰好驱动一次、输出边界被采集、资产实际经过核心而非旁路。Catalog
验证复核完整实验图的参数和端口类型。

例如原 IR 为 `SDR Source → Filter → Demod → SDR Sink`，核心可选 `Filter → Demod`；
实验图为 `确定性文件/测试信号 Source → Filter → Demod → 文件 Sink`。原图硬件绑定保留在
原 IR 中，实验图不继承它。边界采样率、标签、消息控制与真实设备行为仍需 Reviewer
审查和后续验证，单纯原样复制节点不能证明这些系统属性等价。

## 冻结预测与证据

核心获批后，Planner 将自己掌握的原始 prompt、追问问答和设计信息交给 Analyst。
Analyst 读取工具上下文中的可信 TaskSpec 与原 IR，结合获批核心的输入端口、信号类型、
采样率和用户明确的工作条件选择测试信号。Planner 交接可以解释意图与假设，但原始
用户文本、问答和 Planner 推断须保持来源区分。实验计划的 `input_basis` 记录可信
`task_spec_id`、带来源的输入设计依据及未证实假设；原始消息、追问答复与原 IR 的
引用由程序核对。依据至少涵盖第一条及最新一条用户消息和每个已回答追问，Reviewer 再判断
测试信号是否体现这些条件。Analyst 对每个输出声明
至少一个信号行为数值判据：`metric`、`minimum`、`maximum`、`derivation`。
目前支持文件大小、WAV 帧数/采样率/时长/主频/幅度/削波等指标；
`.f32` 和 `.cf32` 可测帧数及幅度。Analyst 必须在 `simulation_plan.fixtures` 中
主动声明每个输入的实余弦或复指数、采样率、频率、幅度、偏置、相位、样本数和格式；
系统在任务私有目录生成 `.f32`/`.cf32` 并在测试方案审批前冻结哈希。所有仿真输入
资产必须用 `fixture://<asset_id>` 引用，进入核心的适配器路径必须源于这些输入。
原 IR 所声明的已有 IQ 文件也不能代替已知仿真向量：路径和 SHA-256 只识别字节，
不能证明信号内容。当前生成器不接收自由 Python 表达式。测试计划与预测的内容 ID
在运行前写入历史。Reviewer 检查推导与容差；运行器不能事后改预期让失败变通过。
仅检查“输出文件存在/有多少字节”不足以放行 DSP 实验。

当前 WAV 测量中，`bytes` 是整个输出文件的磁盘字节数，不是 data chunk 长度；
`dominant_frequency_hz` 对 PCM16 样本先归一化、去均值、乘 Hann 窗，再在正频
FFT 结果中排除 DC 取最大幅度对应频率。预测推导应按这个测量定义写，尤其是保留
DC 的波形不能把原始含 DC 的 FFT 最大峰误当成音调频率。

从已知输入和核心系统函数解析推导输出是合理的测试 oracle。Reviewer 审批测试方案时
检查输入源是否代表原 prompt 与追问所限定的条件、是否覆盖核心边界，以及预测的推导
和容差。匹配说明指定条件下执行符合该函数；若原 IR 本身选错滤波器等，解析预测也
可能忠实预测一个错误设计。所以原设计是否满足用户目标仍由原设计、核心和测试方案
三个审查环节共同检查，不能将“预测匹配”简写为
“需求完全满足”。

`dsp-compile-run/v1`、`dsp-simulation-run/v1` 分别记录 DSP 图编译和运行证据；
`compile-run/v1` 记录最终**原图**的编译证据。`get` 操作核对当前 Clearance、实验、
核心审批、测试方案审批、GRC/Python、日志、输入及输出哈希。输出位于任务私有目录，
宿主 `/tmp`
同名文件不被覆盖。报告与源/输出的哈希绑定；`passed` 是当前固定测试条件下的离线
结论，不是设备、安全或全部 DSP 工况的认证。

Analyst 最终以 `dsp-analysis/v1` 记录故障阶段、证据 ID、自检、尚存疑点和
`release | revise_analyst | revise_planner | blocked`。系统核对其引用的测试方案 Review、
DSP 编译/仿真和原图编译报告。`release` 必须同时具备预测通过与原图编译成功；
预测不一致却归因给 Planner 时，`self_check` 不能为空。归因本身仍是 Analyst 的
工程判断，结构化报告保证判断可审计，不等于程序能自动证明根因。

## 故障交付

| 证据表明的问题 | 下一处理方 |
|---|---|
| 核心切取或核心边界有误 | Analyst 修订核心，重新走核心审批；原有测试方案失效 |
| 输入源、边界适配、测试向量、单位/容差或预测推导有误 | Analyst 修订测试方案，重新走测试方案审批 |
| 原 IR 的 DSP 设计与目标明确矛盾 | Planner 重写完整原 IR，重走原设计、核心及测试方案审批 |
| DSP 结果与预测不一致但原因未明 | Analyst 先自检实验；不得立即要求 Planner 重设计 |
| 仿真运行成功、预测全部匹配 | 后置生成和编译原 IR，不回 Planner |
| 原图编译失败且诊断可归因于原设计 | Planner 重写完整原 IR，并重走三道审批 |
| 缺少文件、依赖或所需显示会话不可用、无可归因证据 | `blocked`，报告精确阻碍，不猜测修改 IR |

当前旧 `SimulationRunner` 的原图 file-to-file 入口保留作兼容与单独诊断；新 Agent
工作流调用 `DspExperimentWorkflow`。新实验执行器要求使用系统生成的有限测试信号
及文件输出采集；编译、运行在主机上直接执行，保留超时和资源限制，但不提供网络或
文件系统隔离。实验图仍拒绝硬件和 GUI block；完整原图只编译，不自动运行硬件或 GUI。
旧 `SimulationRunner` 兼容入口仍使用 Bubblewrap，且不属于 Agent 主工作流。

QT GUI Frequency Sink 的独立主机窗口验证可运行
`PYTHONPATH=src uv run --locked python tools/qt_spectrum_smoke.py --output-dir <新目录>`；
它验证 GRC→Python→窗口显示，不代替 Analyst 核心仿真、Reviewer 审批或真实设备验证。

## 测试与当前限制

```bash
make check
PYTHONPATH=src uv run --locked python -m gnu_radio_dsp_experiment context \
  --state-dir .cache/gnu-radio-agent/runs/<task-id> --task-id <task-id>
```

`core-submit` 与 `core-review` 分别接收核心选择和核心审查 JSON；`core-context`
供 Reviewer 读取待审核心。实验 `submit` 与 `review` 分别接收测试方案和测试方案
审查 JSON，其中实验提交必须引用获批 `core_id` 与 `core_review_id`，且所选
`core_node_ids` 与核心一致。`generate`、`compile`、
`run`、`finalize` 还须分别带 `--expect-ir-id`、`--expect-experiment-id`、
`--expect-review-id`，并由工具传入当前上下文给出的精确 ID。`compile-get`、
`run-get`、`report`、`analysis-get` 均要求同一任务 ID。OpenCode 工具负责把
主会话 ID 变成 `task-<hash>`，子 Agent 显式沿用该 ID。当前主路径的仿真编译与
执行在主机直接运行，有超时和文件大小限制，但不能阻止流图访问主机文件或网络；
Agent 的硬件/GUI/网络 block 门禁与 Reviewer 审批是工作流控制，不是 OS 隔离。

## WebUI 入口

React Flow 直接展示现有 `flowgraph-ir/v1`。手工修改经 FastAPI 的确定性 Graph Operations
进入同一个 Recorder / Validator，并推进当前 IR、使旧许可失效；坐标、视口和显示状态
单独存于 SQLite。OpenCode 是唯一 Agent Runtime，真实用户消息仍由宿主插件写入
TaskSpec，Reviewer 和 Analyst 仍使用原有工具。Web API 没有写审批或强制放行接口。
模块、API、事件和启动方式见 [`webui.md`](webui.md)。
