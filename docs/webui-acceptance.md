# WebUI 实现与真实验收（2026-10-04）

本次同时实现 WebUI 和 uv 虚拟环境。后续用户明确要求放弃沙箱，因此正式编译 / 仿真
使用 `host_direct`，三道独立审批、硬件、冻结预测及文件身份校验保持原有规则。
架构、API、WebSocket、SQLite、Graph Operations、IR 失效机制及页面结构见
[`webui.md`](webui.md)。这里记录实际测试结果，未用测试 host 代替真实 Agent 验收。

## 环境

- uv 0.12.23；`.venv` 的 Python 3.12.3，`include-system-site-packages = true`。
- 项目依赖锁定于 `uv.lock`；前端锁定于 `frontend/pnpm-lock.yaml`。
- GNU Radio / grcc 3.10.9.2；Registry 564 个块，`blocks-934789d232852794`。
- 最终本机扫描为 `environment-9cb6a20a304ef659`，有音频设备、没有兼容 SDR。
- 原有 OpenCode v1.18.31 HTTP 服务：127.0.0.1:4096；Web API：127.0.0.1:8010。
- 浏览器操作使用真实 in-app browser 与其 Playwright locator / 原生输入接口。

## 真实正例：创建 → IR 编辑 → 失效 → 重新审批 → 仿真 → 完整交付

通过 Dashboard 的 Tone amplitude 模板创建 `WebUI acceptance · tone gain`，
任务 `task-67d9696fc09486d3`。真实用户目标由原有 OpenCode 插件保存为
`task-spec-9cde22343eea22cb`，Planner 生成余弦源 → 增益 → Head → float32 文件采集。
输入条件为 48 kHz、1 kHz、幅度 0.5、增益 2、4096 样本，无硬件或 GUI。

初始 IR 为 `flowgraph-ir-1ecf5de08f729f69`、epoch 1。在真实 React Flow 中选择 `gain2`，
通过动态参数面板将 `const` 从变量引用 `gain` 改为数值 literal 2。信号增益仍为 2，
保持与可信需求一致，但参数绑定的语义内容变更产生 `flowgraph-ir-fc820b61d4f6ca2a`、
epoch 2。旧当前 Review / Clearance / Core / Experiment 指针失效，历史文件保留。
浏览器明确显示 Previous review is stale / Simulation clearance invalidated。

OpenCode 读取新的当前 IR，重新取得原设计许可、选择新核心并完成独立核心审批。
没有为恢复执行重生成一个原设计，也没有由 Web 后端写入审批。

首个实验的 raw f32 预测中包含 WAV 专用主频和削波指标。这两项观测为空，仿真报告为
`prediction_mismatch`，其余 5 项 raw 指标通过，完整图交付被阻止。Analyst 归因到实验
指标定义，并增加 WAV 观测分支、提交新实验；Reviewer 独立审批后再次执行。
第二次实验又发现 PCM16 rail count 的预测 0 与观测 171 不一致。Analyst 提交新的
运行前预测（86 个正满量程 + 85 个负满量程），再次独立送审。两个失败实验和报告均
保留在历史中；没有修改已运行实验的冻结预测或容差来放行旧报告。

最终当前身份链：

| 阶段 | 正式内容 ID | 结果 |
|---|---|---|
| Original IR | `flowgraph-ir-fc820b61d4f6ca2a` | epoch 2 |
| Original review | `dsp-review-d9720c0017d60659` | plausible |
| DSP core | `dsp-core-fcc18b27f3311a44` | 原样投影 |
| Core review | `dsp-core-review-d7d6e73ded6cb72d` | approved |
| Experiment | `dsp-experiment-36e4f1677c9f597f` | 冻结 |
| Experiment review | `dsp-experiment-review-85fb725ac3e577b9` | approved |
| DSP compile | `dsp-compile-report-e84b4a5a0e08278a` | compiled |
| Simulation | `dsp-simulation-report-d495e273abbd676c` | passed，11/11 |
| Original compile | `compile-report-f2d360d02c442757` | compiled |
| Analyst report | `dsp-analysis-38cbc1dd08c7365f` | release |

raw float32 输出为 4096 帧、16384 字节，peak 1.0、RMS 0.7068875773、mean 0.0017960222。
WAV 观测为 4096 帧、主频 996.09375 Hz、PCM16 rail count 171。
主频来自有限记录的 Hann-windowed FFT bin，不能将其报告为实际硬件频率测量。

Fixture SHA-256：`2f51ea4d32e569263384b2feb9e3214bbce19d0a10234df98ea6fc09dafa16b1`。
raw 输出 SHA-256：`6723da568488813dc324ae74913f909cc492094dc1194b522c1adebe0ef931b9`。
WAV 输出 SHA-256：`5d6d67c699c8f3e53436eda55ebeb349b5c4e2438928c6e77d68a0a638e54b20`。

完整原图产物（均在此 task 的缓存目录中）：

```text
generated/flowgraph-ir-fc820b61d4f6ca2a/task-67d9696fc09486d3.grc
  sha256 a1a4c526d802a5e350fdbfb7c23f8af79302a2c9169b0d70c1b14df64ef27585
compilations/flowgraph-ir-fc820b61d4f6ca2a/compile-c5e67162f8a7ef9d/compiled/task_67d9696fc09486d3.py
  sha256 24279358be35edace91bcebb03883caaa92cfc0465fd088679bab0dbf6a4fb52
dsp-experiments/dsp-experiment-36e4f1677c9f597f/delivery.json
```

后端状态通过现有 `run_get`、Compiler `get`、`analysis_get` 以及当前 TaskSpec / IR
Review identity 重新校验这些证据，浏览器显示 completed / Simulation passed / Delivery passed。

在浏览器 Fit View 并拖动 `gain2` 后，SQLite 保存了新的 y 坐标 -85.75、viewport、
selected、tab 与 side；IR ID / epoch / 三道审批不变。重新加载恢复工作区状态。
点击 Simulate 会重新验证当前身份和审批，再复用既有不可变 passed 报告，记录一条
Web run history；它没有覆盖或重新制造仿真结论。GRC / Python 通过只读产物页展示哈希。

## 真实硬件负例

通过 SDR design 模板创建 `WebUI acceptance · missing SDR`，任务
`task-405c218af4047bb9`，可信 TaskSpec `task-spec-375d06f20e9c8e54`。
Planner 实际扫描本机，未发现兼容 SDR，报告 blocked 并停止。浏览器显示 blocked，
Simulate 禁用；没有原 IR、Core、Experiment、仿真报告或交付。没有将离线模板用来
替代硬件门禁。

## 实际运行过的检查

| 命令 / 验证 | 结果 |
|---|---|
| `make sync` 对应的 uv venv / sync 流程 | 已创建 system-site-packages 虚拟环境并锁定安装 |
| `make block-index` | 564 个块，0 条诊断 |
| `make environment-scan` | GNU Radio 3.10.9.2，无 SDR |
| `make check UV=/home/kurumi/.local/bin/uv` | 110 项 Python 测试通过，无跳过项 |
| `pnpm --dir frontend test` | 4 个文件、8 项前端测试通过 |
| `pnpm --dir frontend build` | TypeScript 严格检查 + Vite 生产构建成功，249 模块 |
| `uv run --locked ruff check src/gnu_radio_web tests/test_web.py` | 通过 |
| `git diff --check` | 通过 |
| 真实浏览器 + OpenCode + GNU Radio | 正例完整交付、硬件负例 blocked |

完整 Python 日志：`/tmp/gra-webui-final-tests.log`。其中新增 18 项 Web API / Bridge /
日志测试；原有 92 项工作流回归保留。API 测试中的 FakeOpenCode 仅用于独立测试，
上面的浏览器验收使用真实服务、Planner / Reviewer / Analyst 和正式 artifact。

## 当前限制

本机单用户 MVP；没有多用户权限、远程 runner、SDR streaming、QT forwarding。
只读代码预览采用 `<pre>`，未引入 Monaco。复杂动态端口、消息 multiplicity 和 Registry
表达式只支持现有 Validator / Compiler 的范围，不执行用户自由 Python 表达式。
Legacy Bubblewrap 诊断入口保留，但不参与 WebUI / 主流程。运行使用主机权限及
已有超时 / 资源限制。历史任务继续 Agent 对话要求原 OpenCode session 仍存在。
GNU Radio / NumPy / Qt 来自发行版，uv 锁不锁定这些系统包，Python ABI 必须与之匹配。
本次验证范围为离线 DSP 及完整图可编译，没有验证实际 SDR、射频或 QT 窗口。

## 浏览器截图

以下截图来自上述真实任务，使用正常浏览器视口，未改写页面状态：

![当前 IR 的仿真结果：11/11 预测通过，host_direct](images/webui-simulation.jpg)

![React Flow 中的原设计与 typed 参数面板](images/webui-graph.jpg)

![完整原设计的 Python 只读预览与 SHA-256](images/webui-generated-python.jpg)

![未发现兼容 SDR 时 blocked，Simulate 禁用](images/webui-hardware-blocked.jpg)

## Planner 阶段调度修正验收

针对“尚无 IR 却先调用 review / core / experiment / compile 查询”的问题，修正了
Web 启动提示与 OpenCode 可信插件的阶段提示、工具前置检查。没有过滤 UI 历史。

新增真实浏览器任务 `Planner stage regression · missing SDR`：
`task-6dc4a4577c7b47c0`，TaskSpec `task-spec-b7074bb70e9a6992`。
首次启动仅调用 `gnu-radio-environment_scan`，缺少 SDR 后 blocked，未记录 IR；
随后真实点击 Review / Continue，再次只扫描环境并停止。两轮均没有 review、core、
experiment、compile / run / analysis 调用或工具错误。

![无 IR 时真实 Agent 只扫描环境，缺少硬件后停止](images/webui-planner-stage.jpg)

另建真实离线任务 `Planner stage regression · original review`，
`task-711dc4ad55780060`、TaskSpec `task-spec-ea1fd2a3525307d9`，明确要求只完成
原图独立审查。实际顺序为 scan → search / describe → IR emit。前两次 emit 因 enum
绑定错误被拒绝，Planner 继续修正，期间没有下游查询。第三次成功记录
`flowgraph-ir-c4795a8d86eccfdc` 后，才调用 review_status → Reviewer task → review_get
→ review_resolve。最终取得 `dsp-review-c0c4fba17806d981` 的 plausible 结论和
`review-clearance-8442a98c44f6c85a`，按测试需求停止，没有启动核心、实验或执行阶段。
真实 emit 错误仍显示在历史中，证明本修正没有隐藏工具失败。

![IR 成功记录后进入独立原图审查](images/webui-planner-stage-reviewed.jpg)

本次新增 9 项回归；`python -m unittest tests.test_planner_stage tests.test_web -v`
共 27 项通过。`make check UV=/home/kurumi/.local/bin/uv` 共 119 项通过、无跳过，
日志 `/tmp/gra-planner-stage-full-tests.log`；Ruff 与 `git diff --check` 通过。
当前服务已重载新代码。旧会话中已经发生的提前调用仍保留为真实历史。

## Toolbar 按钮修正验收（历史版本，顶栏现已移除）

原工具栏丢弃了 Validate 响应，Review / Continue 与 Run Pipeline 共用同一调用，
运行中按钮没有禁用原因。现已显示请求中 / 接受 / 校验失败或成功的反馈，原图审查
使用独立的 `/review` 请求；运行中保留只读验证、进度入口和 Artifacts。
Agent / Web execution 忙碌状态独立于任务结论并参与 WebSocket 状态更新。

真实浏览器点击验证：

- `task-711dc4ad55780060`：Validate 显示 Schema / catalog 均通过，明确绑定当前 IR
  `flowgraph-ir-c4795a8d86eccfdc` epoch 1。Review design 自动打开 Agent，实际只执行
  review_status → review_get → review_resolve，复用原审查后停止；未生成 core / experiment。
- `task-b4040ea4e42e77c2`：当前用户的运行任务显示 Workflow running…、禁用原因和
  View progress；Validate 可用，重复审查 / 仿真 / Pipeline 禁用。仅查看其进度，
  没有向这个任务追加 Agent 请求。
- `task-67d9696fc09486d3`：Simulate 被接受后打开 Simulation，显示现有获批实验的
  11/11 预测通过，报告仍为 `dsp-simulation-report-d495e273abbd676c`；Artifacts
  按钮打开产物清单。此次请求复用有效报告，没有声称重新执行 GNU Radio。
- `task-6dc4a4577c7b47c0`：无 IR 时 Run Pipeline 可用，点击后进入 Agent，扫描环境
  仍无 SDR 后停止；Validate / Review design / Simulate 显示缺失前置产物的原因。

`uv run --locked python -m unittest tests.test_web tests.test_planner_stage -v`
33 项通过，日志 `/tmp/gra-toolbar-backend-tests.log`。前端 15 项测试通过，包含
独立按钮回调、运行中的只读操作、无 IR / 缺审批、重复点击、校验结果与结果过期。
TypeScript / Vite build、Ruff、`git diff --check` 通过；原端口服务已加载最终修正。

![Validate 直接显示当前 IR 的校验反馈](images/webui-toolbar-validation.jpg)

![运行中显示禁用原因和 View progress](images/webui-toolbar-running.jpg)

![Simulate 请求被接受后打开结果页](images/webui-toolbar-simulation.jpg)

## 移除整个执行顶栏

按用户后续要求，工作区执行顶栏、按钮说明和操作反馈全部移除，对应前端 mutation、
组件、无用类型、CSS 和旧按钮测试同步清理。流程阶段、门禁、Graph / Agent /
Simulation / Artifacts 等内容页保留，Properties 的状态校验继续展示。
Projects 返回链接放入现有内容导航；任务名称、当前 IR ID / epoch 和运行状态在
底栏显示。运行中的 Agent 消息仍有忙碌保护，没有把阶段执行按钮搬到其他位置。

真实浏览器在 `task-b4040ea4e42e77c2` 验证顶栏消失，Graph 仍显示 3 个块和 2 条
连接，Simulation / Artifacts 页面可查看现有报告，Projects 返回列表并可重新打开
任务。仅改变工作区显示状态，没有向该 Agent 追加任务或触发仿真。
前端 9 项测试通过，TypeScript / Vite build 和 `git diff --check` 通过。
本次只更新静态资源，Web 服务与 OpenCode 无需重启。

![移除执行顶栏后的工作区](images/webui-no-toolbar.jpg)
