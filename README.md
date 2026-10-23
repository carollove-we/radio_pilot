# GNU Radio Open Agent Experiment

本项目使用 **项目级工作流 skill + OpenCode 插件／工具 + 后端可信门禁**。
顶层 Planner 结合用户意图决定解释、汇报、委派、需求更新或恢复；后端提供版本、
独立审核、执行依赖、并发控制和不可变产物记录。

```text
Planner 完整原图 → Reviewer 原图审核
 → Analyst 原样选核心并设计完整实验 → Reviewer 完整实验审核
 → Analyst 执行、分析与放行 → Planner 交付完整 GRC / Python
```

默认两次独立审核；单独核心审核可按复杂度或成本选用。完整实验审核同时覆盖核心
功能、原图关联、边界、代表性输入、测量程序及冻结预测。未经有效审核的实验无法执行；
旧报告不能放行新设计，子代理总结不能代替持久化结果。

所有聊天与问答按真实来源、顺序保存在 `conversation.json`；保存消息不修改需求。
空对话不创建 TaskSpec；首条真实消息建立来源基线，不代表必须设计流图。
后续只有 Planner 的显式需求更新工具能创建新版本，设计要求应引用实际提供要求的消息。
“为什么失败”读取解释；“继续”检查恢复；“继续但改为 96 kHz”先更新需求。
恢复核验当前阻塞、审批和真实执行依赖，不改变预测、不代替放行。

项目 skill 位于 [gnu-radio-workflow](.opencode/skills/gnu-radio-workflow/SKILL.md)，
Planner 通过原生 skill 工具加载。职责、工具、迁移和可复验宿主测试见
[工作流重构](docs/2026-10-23-workflow-refactor.md)。

本轮已完成真实 DeepSeek／OpenCode 两次独立审核的软件实验：六项预测通过，正式
原图输出 2,048 个 float32 样本，与 y=2x 逐字节一致。测试、宿主验证和实验产物见
[验证记录](docs/2026-10-23-workflow-validation.md)。

WebUI 支持直接新建空对话和普通问答，使用 OpenCode 自动标题；设计进度显示原图与
完整实验两次审核，单独核心审核保留为补充记录。见 [对话 UI 更新与检查](docs/2026-10-24-conversation-ui.md)。

严格硬件门禁保持：原图使用硬件须绑定本机扫描确认的兼容设备；离线 DSP 实验只
验证所选计算和测试条件，不能证明 SDR、射频、GUI 或音频输出已工作。
实际硬件执行仍需独立 preflight 与用户显式批准。DSP 在主机运行，有超时和资源
限制，没有文件系统或网络隔离；捕获映射到任务私有目录。原图只在 DSP 通过后编译。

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

测试包括原 IR 与 Review 身份、DSP 核心原样投影及边界、完整实验审批门禁及可选核心审批兼容、
运行前预测匹配、原流图后置编译与产物防篡改。当前 DSP 主路径的真实编译及运行
集成测试无需 Bubblewrap；旧兼容 Runner 的 Bubblewrap 集成测试在不允许创建
network namespace 的环境中仍会跳过，不能将其误报为旧路径已通过。

## 任务产物

OpenCode 主会话映射到 `.cache/gnu-radio-agent/runs/task-<hash>/`。关键产物是：

```text
conversation.json                    宿主完整聊天与问答，保存本身不改需求
task-spec.json                       当前有效需求及可信来源、父版本 ID
task-specs/<task-spec-id>.json        不可变需求版本
workflow-recovery.json               当前显式恢复结果（历史在 recoveries/）
active-ir.json                       当前原 IR ID 与任务内版本
flowgraph-ir.json                     Planner 当前 IR
dsp-review.json                       原设计 Review
reviewer-clearance.json               原设计薄许可
dsp-core.json                        Analyst 的核心选择及原样投影
dsp-core-review.json                 Reviewer 可选核心和边界审批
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

正常执行使用 `gnu-radio-dsp-experiment_execute`，一次完成生成、DSP 编译、仿真和原图编译；任一步失败即停止，Analyst 仍需另行提交归因或放行报告。默认原图与完整实验两次独立审核；硬件显式审批保持不变。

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
Agent 权限不允许跳过实验审批和预测门禁。

Planner 和 Reviewer 可按需使用 OpenCode 的 `websearch` 定位外部资料，并用
项目的 `webfetch` 读取并保存已知精确版本 URL 的完整响应。后续阶段复用不可变源码，
各 Reviewer 仍须在自己的会话中完整阅读；显式 `refresh` 才重新获取网络版本。本地安装的
块、参数和硬件仍以环境扫描及块目录为准。`make opencode` 已设置
`OPENCODE_ENABLE_EXA=1`，使当前配置的模型能够使用此搜索工具。

OpenCode 当前仅允许一层子 Agent。Planner 的 skill 是调度规则的入口；宿主状态只给建议。
正式委派由宿主补充 task/context/refs，校验持久化结果。Analyst 可连续选核心并设计实验；
Reviewer 独立审核完整实验。diagnostic 委派只读，不推进产物状态。需求更新只引用可信
用户消息／回答；恢复入口检查实际条件，具体接口见工作流文档。

修改 skill、agents 或插件后需要重启 `make opencode`。可运行
`.venv/bin/python scripts/verify_workflow_host.py` 验证真实宿主发现及原生加载；该脚本
使用本地确定性假模型服务，不是付费模型端到端验收。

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
