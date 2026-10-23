# GNU Radio Open Agent Experiment

本分支的主工作流把 OpenCode 主会话中的原始用户消息和追问问答分别记录在任务级
`TaskSpec`。Planner 编写完整 `flowgraph-ir/v1`，Reviewer 先根据可信任务目标审查原设计。
Analyst 从获批原 IR 选择并**原样投影 DSP 核心**，Reviewer 单独审批核心及其边界。
核心获批后，Planner 将原始 prompt、追问问答及自己的已知设计信息交给 Analyst；
Analyst 同时读取可信 `TaskSpec`、原 IR 和获批核心，设计确定性仿真输入源、输出采集
与运行前解析预测，并在 `input_basis` 中记录输入条件的来源及未证实假设。Reviewer 再
单独审批测试方案；获批后才生成、编译和运行仿真图。
仿真通过后才生成和编译**原** IR，交付完整 `.grc` 与 `.py`。

```text
TaskSpec: 原始 prompt + 独立追问问答
             │
Planner: 原 IR ──> Reviewer: 原设计许可
             │
Analyst: DSP 核心投影 ──> Reviewer: 核心审批
             │ 已批准
Planner: 可信任务信息 + 已知设计信息 ──> Analyst: 仿真输入源 + SimulationPlan + 冻结预测
                                               │
                                     Reviewer: 测试方案审批
                                               │ 已批准
                                DSP 仿真 GRC / Python → 主机运行与预测比较
                                                           │ 通过
                                                           ▼
                                             原 IR → 完整 GRC → 完整 Python
```

可信 TaskSpec 分开保存真正的用户消息与 Planner 追问后的用户回答，并记录两者的
交互顺序；后续更正不会被较早的答案在审查文本中盖住。

当前严格硬件门禁要求：原 IR 若声明使用硬件，必须绑定本机最新扫描确认的兼容设备；
没有所需设备时直接停止，不以离线 DSP 实验放行未绑定的硬件图。设备已确认、原 IR
获批后，硬件源/汇仍可留在 DSP 核心边界外；核心审批检查这一边界。随后实验图使用
Analyst 根据任务信息声明、由工具生成并冻结哈希的确定性测试信号适配输入，再捕获输出。
**这只验证被截取的 DSP 运算及该测试条件，不验证 SDR 驱动、时序、射频链路或 QT 窗口。**
当前 DSP 编译和运行直接在主机执行，保留超时与进程资源限制，但**没有文件系统或
网络隔离**。Analyst 声明的 `/tmp` 输出逻辑路径会映射到任务私有工作目录，避免覆写
宿主同名文件。DSP 实验图仍只允许已批准的无硬件、无 GUI 核心及适配器；完整原图
仍只编译，不自动启动硬件或 QT 窗口。实际 QT 频谱窗口可用独立冒烟验证检查。

解析预测可以从 DSP-IR 的函数和已知输入推导。系统记录并在运行前冻结预测及容差；
仿真一致说明执行与这份设计的推导一致，不能单凭它证明原设计满足用户需求。Reviewer
还需检查目标与设计是否相符。失败时按原因分流：核心切取或边界问题由 Analyst 修订核心
并重新送核心审批；输入源、适配器或预测问题由 Analyst 修订实验并重新送测试方案审批；
证实的原 IR 设计问题由 Planner 重写完整 IR；环境、输入、显示会话
或无法归因的问题报告 `blocked`。成功结果不再回 Planner 重新设计。

## 本地检查

Python 环境由 uv 管理，依赖锁定在 `uv.lock`。首次运行先创建可读取发行版 GNU Radio
的 `.venv`；OpenCode 工具与仿真子进程使用该虚拟环境。

```bash
make sync
make check
make block-index
make environment-scan
```

React WebUI 已提供项目 Dashboard、IR 图编辑、独立审批状态、OpenCode 对话和产物预览。
安装并构建前端后，在两个终端分别运行 `make opencode` 和 `make web`，打开
<http://127.0.0.1:8010>。完整环境、架构、API、事件、数据库与图操作协议见
[`docs/webui.md`](docs/webui.md)，真实浏览器验收见
[`docs/webui-acceptance.md`](docs/webui-acceptance.md)。

首页和工作区的 `API settings` 可配置自定义提供商、Base URL、模型和 API key，
支持 OpenAI-compatible Chat Completions 接口，并可清除已有连接。密钥进入 OpenCode
本机凭据存储，不写入 IR 或任务报告；保存后的模型用于后续 Agent 消息与继续任务。
交付通过后，`Execution` 页可运行完整流图、
停止执行。GUI 与非 GUI 共用生命周期，执行到 EOF、用户关闭窗口或点击停止；不设置默认执行期限，也不自动截图。执行器核对当前审批、仿真、Analyst 放行及编译哈希，
通过 uv 环境在主机直接执行。两组真实 IQ → WAV / QtGUI 验收和结构优化建议见
[`docs/2026-10-04-repair-executor-e2e.md`](docs/2026-10-04-repair-executor-e2e.md)。

IR 参数和变量支持一维整数、实数及复数数组，例如 FIR taps；格式与校验规则见
[数值参数数组](docs/array-parameters.md)。
参数驱动的端口数量、类型、向量长度与可见性由安装版 GRC 统一解析，详见
[动态端口](docs/dynamic-ports.md)。
参数的条件 dtype 同样取自该实例解析结果；带选项的 bool 允许布尔字面量，真正的
enum 使用目录符号。业务资产相对项目根目录解析；部署与 GNU Radio 位置见
[最小部署方案](docs/quick-deploy.md)。

测试包括原 IR 与 Review 身份、DSP 核心原样投影及边界、核心与测试方案两道审批门禁、
运行前预测匹配、原流图后置编译与产物防篡改。当前 DSP 主路径的真实编译及运行
集成测试无需 Bubblewrap；旧兼容 Runner 的 Bubblewrap 集成测试在不允许创建
network namespace 的环境中仍会跳过，不能将其误报为旧路径已通过。

## 任务产物

OpenCode 主会话映射到 `.cache/gnu-radio-agent/runs/task-<hash>/`。关键产物是：

```text
task-spec.json                       宿主记录的原始用户消息、独立追问问答与内容 ID
active-ir.json                       当前原 IR ID 与任务内版本
flowgraph-ir.json                     Planner 当前 IR
dsp-review.json                       原设计 Review
reviewer-clearance.json               原设计薄许可
dsp-core.json                        Analyst 的核心选择及原样投影
dsp-core-review.json                 Reviewer 对核心和边界的独立审批
dsp-cores/<core-id>/core.json         不可变核心版本
dsp-cores/<core-id>/reviews/<review-id>.json  不可变核心审批
dsp-experiment.json                   Analyst 测试源、适配器、实验计划与预测
dsp-experiment-review.json            Reviewer 对测试方案的独立审批
dsp-analysis.json                     Analyst 结构化故障归因/放行报告
dsp-experiments/<experiment-id>/
  experiment.json                     不可变实验版本
  fixtures/                           Analyst 声明、工具生成的已知输入与哈希
  reviews/<review-id>.json            不可变测试方案审批
  analyses/<analysis-id>.json         不可变 Analyst 交付判断
  generated/<task-id>.grc             仅仿真用图
  compilation/report.json            当前 DSP 编译报告指针
  compilation/attempts/<attempt-id>/  不可变报告、日志及编译 Python
  simulation/report.json             当前仿真报告指针
  simulation/attempts/<attempt-id>/   不可变报告、输入输出引用、测量及运行日志
  delivery.json                       全部通过后的完整图交付索引
generated/<original-ir-id>/<task-id>.grc  原 IR 的完整 GRC
compilations/<original-ir-id>/<compile-id>/  原 IR 的 Python 与编译证据
execution.json                        最近一次完整流图执行报告
executions/<execution-id>/             独立执行报告、stdout/stderr 和生命周期
```

正常执行使用 `gnu-radio-dsp-experiment_execute`，一次完成生成、DSP 编译、仿真和原图编译；任一步失败即停止，Analyst 仍需另行提交归因或放行报告。三个独立审核环节和硬件显式审批保持不变。

确认瞬时故障已恢复后，可显式传 `retry: true`（CLI 为 `--retry`，Web 执行 API 为 `retry`）。默认复用已记录结果；显式重试只重跑失败阶段，成功阶段继续复用。每次重试保存独立 attempt，旧报告和日志保留。原图编译同样使用 `compilations/<ir-id>/<compile-id>/attempts/<attempt-id>/`。旧目录仍可读取，首次替换旧报告时会归档到 `legacy-reports/`。

结构调整、状态失效规则和兼容性说明见 [工作流结构重构](docs/2026-10-23-workflow-refactor.md)。


`.cache/` 不进入 Git。Agent 提交的文档由 `src/gnu_radio_artifact_schema/schemas/`
约束；物化核心与仿真图会被重新从获批原 IR 和实验计划计算并核对，不能以可变指针冒充
已许可内容。TaskSpec 或原 IR 更新时，相关审批与实验指针失效；核心变化时，下游实验
与测试方案审批失效。仿真阶段须核对获批核心、预期原 IR、实验及测试方案审批身份。
完整工具、调用关系和格式见
[`docs/interfaces-and-artifacts.md`](docs/interfaces-and-artifacts.md)，组件边界和失败路由见
[`docs/block-search-agent.md`](docs/block-search-agent.md)，路线见
[`gnu-radio-agent-technical-roadmap.md`](gnu-radio-agent-technical-roadmap.md)。

## OpenCode 与模型连接

本机 OpenCode `v1.18.31` 二进制位于被忽略的
`.cache/tools/opencode-v1.18.31/opencode`。启动服务后在 WebUI 配置连接：

```bash
make opencode
# 在另一终端：
make web
```

Planner、Reviewer 和 Analyst 的权限定义分别位于 `.opencode/agents/`。三者仅通过
项目内工具交接正式产物；任务返回的自然语言文本不能替代持久化报告。代码中旧的
`gnu-radio-grc_generate`、`gnu-radio-compile_run` 与
`gnu-radio-simulation_run` 入口仍保留作兼容和单独诊断，但不属于 Agent 当前主工作流；
Agent 权限不允许跳过核心、测试方案审批和预测门禁。

Planner 和 Reviewer 可按需使用 OpenCode 的 `websearch` 定位外部资料，并用
项目的 `webfetch` 读取并保存已知精确版本 URL 的完整响应。后续阶段复用不可变源码，
各 Reviewer 仍须在自己的会话中完整阅读；显式 `refresh` 才重新获取网络版本。本地安装的
块、参数和硬件仍以环境扫描及块目录为准。`make opencode` 已设置
`OPENCODE_ENABLE_EXA=1`，使当前配置的模型能够使用此搜索工具。

OpenCode 当前仅允许一层子 Agent：Analyst 提交核心后先将核心 ID 交还顶层 Planner，
由 Planner 发起 Reviewer 核心审批。Planner 只提供一句话目标，宿主按现有阶段定义生成
任务、阶段、context_id 和产物引用，并校验提交后的持久化结果。Analyst 从工具上下文直接读取
可信 `TaskSpec`，不能将 Planner 转述当作原始用户回答。Analyst 提交并冻结测试方案后
再将实验 ID 交回 Planner，由 Planner 发起 Reviewer 测试方案审批；获批后 Analyst
继续编译、仿真和完整图交付。若核心审批后又取得新的用户答复，TaskSpec 更新会使
相关许可失效，须按新任务信息重新审查。两次等待独立审批都是中间交接，不能代替
持久化审查产物。

上下文、块描述和报告的会话内覆盖去重、显式重读及对比结果见
[上下文读取重构](docs/2026-10-21-context-read-refactor.md)。

一次旧版外部 IQ 文件回放验证的输入、门禁、指标、产物与限制记录在
[`docs/2026-09-25-iq-to-wav-e2e-report.md`](docs/2026-09-25-iq-to-wav-e2e-report.md)。
它未验证本版强制的 Analyst 生成输入路径，不能用作当前仿真门禁的通过证据。
新版 Analyst 生成确定性 IQ 的全流程验证记录在
[`docs/2026-09-25-generated-iq-e2e-report.md`](docs/2026-09-25-generated-iq-e2e-report.md)。
清理旧任务缓存后，硬件缺失负例和新一轮 IQ→WAV 全流程验证记录在
[`docs/2026-09-26-hardware-gate-and-iq-wav-e2e.md`](docs/2026-09-26-hardware-gate-and-iq-wav-e2e.md)。
TaskSpec、当前 IR 版本门禁及 78 项无跳过回归和 DeepSeek 真实多 Agent 验证记录在
[`docs/2026-09-27-trust-gates-regression.md`](docs/2026-09-27-trust-gates-regression.md)。
主机直运行与 QT Frequency Sink 实际窗口验证记录在
[`docs/2026-10-04-host-direct-qt-spectrum.md`](docs/2026-10-04-host-direct-qt-spectrum.md)。

交付硬件图后，Execution 页提供确定性的七项 Hardware Preflight、用户显式批准、
限时 Hardware Runner、停止按钮和独立 Hardware Runtime Report。Agent 不自动
执行硬件；IR 或任务信息变更使预检和批准失效，批准一次性使用。当前支持 UHD USRP
与 Soapy SDR；未实现能力查询的后端阻止执行。配置、接口、批准边界和限制见
[`docs/hardware-execution.md`](docs/hardware-execution.md)。CLI 为 `uv run --locked gra-hardware`。
