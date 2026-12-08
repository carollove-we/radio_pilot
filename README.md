# Radio Pilot

本项目使用 **项目级工作流 skill + OpenCode 插件／工具 + 后端可信门禁**。
顶层 Planner 结合用户意图决定解释、汇报、委派、需求更新或恢复；后端提供版本、
独立审核、执行依赖、并发控制和当前产物校验。

首次从 GitHub 获取项目，请按下面的[获取源码与构建指南](#从-github-获取并构建)准备环境、构建并启动。

```text
Planner 完整原图 → Reviewer 原图审核
 → Analyst 设计完整实验 → Reviewer 完整实验审核
 → Analyst 执行、分析与放行 → Planner 交付完整 GRC / Python
```

新设计固定两次独立审核，不再生成或核验独立 core 文件。完整实验审核覆盖完整模拟图、
原图功能关联、替换边界、代表性输入、测量程序及冻结预测。未经有效审核的实验无法执行；
旧报告不能放行新设计，子代理总结不能代替持久化结果。

所有聊天与问答保存在会话的 `conversation.json`，普通聊天不会创建或修改 TaskSpec。
Planner 根据上下文总结当前设计，通过工具提交结构化交接：摘要、有效需求和来源引用。
每个会话绑定一份设计及其 task_id，只保留最新需求与图。独立设计使用新会话。
修改已有设计时完整替换交接，移除被替代参数和无关问题；后端校验来源归属，Reviewer
独立核对总结与引用原文。任务的持久 epoch 随有效需求或原 IR 修改递增，恢复旧内容也
不回退。旧请求及绑定旧 session/task/epoch 的审批被拒绝。
“为什么失败”读取解释；“继续”检查恢复；“继续但改为 96 kHz”先更新需求。
恢复核验当前阻塞、审批和真实执行依赖，不改变预测、不代替放行。

项目 skill 位于 [gnu-radio-workflow](.opencode/skills/gnu-radio-workflow/SKILL.md)，
Planner 通过原生 skill 工具加载。职责、工具、迁移和可复验宿主测试见
[工作流重构](docs/2026-10-23-workflow-refactor.md)。

本轮真实 DeepSeek／OpenCode 完成模型总结交接、两次独立审核和单份完整实验，
18 项预测通过；正式原图输出 2,048 个 float32 样本，与 y=2x 逐字节一致。
任务 epoch、ABA 回归、前端与完整实验见 [设计与 epoch 验收](docs/2026-10-24-design-epoch.md)。

Analyst 输出中断的排查、隔离恢复方法及 65,536 预算仍耗尽的真实验证见
[输出上限调查](docs/2026-10-25-analyst-output-limit.md)。未声明容量的模型仍使用宿主默认；
已声明容量的模型按配置发送输出预算，并遵守显式
Agent／进程上限。委派能明确回传模型输出超限，避免把中断误判为普通的未提交产物。

Web 的 **Usage** 页按角色显示当前对话的输入、推理和其他输出 token。调用明细写入
`.cache/gnu-radio-usage/<conversation_task_id>.jsonl`。待执行的方案见
[Analyst 推理耗尽的控制变量实验](docs/analyst-limit-controlled-experiment.md)。

Radio Pilot 的 WebUI 采用黑白界面，首页以欢迎语和自适应输入框开始对话。侧边栏展开
Recent，可在对话和设计页面切换最近会话；通过每条会话的 ⋯ 菜单重命名、归档或删除，
Archived 中可恢复已归档会话。首页和 New conversation 均打开本地草稿，首次发送才创建会话。
Recent 每页加载 25 项，对话先加载最近
20 条，向上翻阅时继续加载。设计页提供 Graph、Agent、Usage、Experiment 四个标签。
`design_create` 成功关联会话和设计后，页面收到绑定就显示六个流程阶段。尚未绑定设计
时默认打开 Agent 对话。生成原图后可编辑 Graph。
消息从本地 OpenCode 数据库只读分页读取；OpenCode 离线时仍可查看已保存的对话和设计，
发送保持禁用并明确显示离线状态。设计展示缓存按证据文件变化失效，不用于批准编辑或执行。

每个对话维护一份设计，标题由 OpenCode 生成。Experiment 展示只读完整模拟图和
仿真结果。见 [WebUI 使用说明](docs/webui.md)。

严格硬件门禁保持：原图使用硬件须绑定本机扫描确认的兼容设备；离线 DSP 实验只
验证所选计算和测试条件，不能证明 SDR、射频、GUI 或音频输出已工作。
实际硬件执行仍需独立 preflight 与用户显式批准。DSP 在主机运行，有超时和资源
限制，没有文件系统或网络隔离；捕获映射到任务私有目录。原图只在 DSP 通过后编译。

## 从 GitHub 获取并构建

下面以 **Ubuntu 24.04 / Linux Mint 22.x** 为例；已验证的 GNU Radio 基线是 3.10.9.2，
系统 Python 为 3.12。命令使用 Bash，除安装系统工具外，均在同一个项目根目录执行。
项目由 Python 后端、React 前端和 OpenCode 项目插件组成，三者都需要准备。

### 1. 安装系统工具

GNU Radio、`grcc` 及其 Python 绑定由发行版提供，项目的 `uv sync` 不会安装它们。
Ubuntu 软件包信息见 [GNU Radio 包说明](https://packages.ubuntu.com/noble/gnuradio)。

```bash
sudo apt update
sudo apt install git make curl ca-certificates python3 python3-venv gnuradio python3-numpy python3-scipy python3-matplotlib

/usr/bin/python3 --version
/usr/bin/python3 -c 'from gnuradio import gr; print(gr.version())'
grcc --help
```

安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)；已安装可跳过：

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$PATH"
uv --version
```

从 [Node.js 官网](https://nodejs.org/en/download)安装 **Node.js 24.x（至少 24.15.0）及 npm**，
满足前端和 `.opencode` 锁定依赖的要求。然后安装前端指定的 **pnpm 11.25.0**：

```bash
node --version
npm --version
npm install --global pnpm@11.25.0
pnpm --version
```

### 2. 获取源码

首次下载使用 `clone`：

```bash
git clone https://github.com/carollove-we/radio_pilot.git
cd radio_pilot
```

已有本地仓库时，在该仓库根目录使用 `git pull --ff-only` 更新，之后按第 6 步重新同步和构建。
Git 提供源码、配置和锁文件；`.venv/`、`node_modules/`、`frontend/dist/`、`.cache/`
均在本机生成，不会随仓库下载。

### 3. 安装项目依赖并构建前端

```bash
# Python 后端与命令行工具
make sync

# OpenCode 项目插件的 JavaScript 依赖，使用 .opencode/package-lock.json
npm ci --prefix .opencode

# React 前端，使用 frontend/pnpm-lock.yaml
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build

# 为本机 GNU Radio 创建块索引，并生成软件／硬件环境快照
make block-index
make environment-scan
```

`make sync` 使用 `/usr/bin/python3` 创建带 `--system-site-packages` 的 `.venv`。
GNU Radio、NumPy、SciPy、Matplotlib 和 Qt 使用发行版软件包，
`uv.lock` 管理应用依赖。`numpy<2` 约束对应当前 GNU Radio 的 NumPy ABI。
项目以可编辑模式安装，`.pth` 源码路径记录和 `gra-*` 命令自动生成，无需手动配置。
运行 Makefile 中的命令无需先 `source .venv/bin/activate`。
原图和实验的编译、流图运行与测量显式使用项目的 `.venv/bin/python`。
系统提供的 `grcc` 脚本也通过这个解释器启动。检查实际环境时可查看
`sys.executable` 和 `sys.prefix`，虚拟环境的 Python 链接仍指向系统提供的基础二进制。

检查 GNU Radio 和科学计算包来自同一发行版目录，并实际运行一个最小流图。

```bash
make check-dsp-runtime
```

完成后应有 `frontend/dist/index.html`、`.cache/gnu-radio-blocks/index.json` 和
`.cache/gnu-radio-environment/snapshot.json`。没有 SDR 设备也可以构建项目、使用页面及进行离线 DSP 实验；
硬件驱动、Soapy 插件和设备权限按[硬件执行说明](docs/hardware-execution.md)另行准备。
扫描内容按 ID 存在同目录的 `snapshots/`，恢复和审查按 IR 引用复用冻结快照。
实机验收通过 **Execution** 页的独立预检、操作者批准和运行完成。

### 4. 安装固定版本 OpenCode

项目当前固定使用 **OpenCode 1.18.31 CLI**，与 `.opencode` 中的插件版本对应。
默认位置是 `.cache/tools/opencode-v1.18.31/opencode`，该二进制不在 Git 中，
`make opencode` 只负责启动，不负责下载安装。

以下下载示例适用于 **Linux x86_64**，校验值来自
[官方 v1.18.31 发布资产](https://github.com/anomalyco/opencode/releases/expanded_assets/v1.18.31)：

```bash
mkdir -p .cache/downloads .cache/tools/opencode-v1.18.31
curl -fL --retry 3 \
  https://github.com/anomalyco/opencode/releases/download/v1.18.31/opencode-linux-x64.tar.gz \
  -o .cache/downloads/opencode-linux-x64-v1.18.31.tar.gz
printf '%s  %s\n' \
  e9312be75ed803b7415fc2aeabda1f4fe938912a39673762dc0c38c0e11ebde4 \
  .cache/downloads/opencode-linux-x64-v1.18.31.tar.gz | sha256sum --check
tar -xzf .cache/downloads/opencode-linux-x64-v1.18.31.tar.gz \
  -C .cache/tools/opencode-v1.18.31
.cache/tools/opencode-v1.18.31/opencode --version
```

最后一条命令应输出 `1.18.31`。其他架构请从
[同版本发布页](https://github.com/anomalyco/opencode/releases/tag/v1.18.31)选择对应的 CLI 包，
并按该资产的 SHA-256 校验。若已在其他位置安装同版本 CLI，可在启动时指定：

```bash
OPENCODE=/实际安装位置/opencode make opencode
```

### 5. 启动并配置模型

Linux 桌面可运行 `make desktop`，在 Radio Pilot 窗口中直接使用 WebUI。
`make desktop-install` 可添加应用菜单入口。系统依赖和服务生命周期见 [桌面版使用说明](docs/desktop.md)。

浏览器模式需要在两个终端中进入同一个项目根目录，分别启动并保持两个进程运行。

终端一启动 OpenCode，默认监听 `127.0.0.1:4096`：

```bash
make opencode
```

终端二启动 Web 后端并提供已构建的前端页面，默认监听 `127.0.0.1:8010`：

```bash
make web
```

打开 <http://127.0.0.1:8010>，在 `API settings` 填写提供商、Base URL、Model ID 和 API key，
保存后即可开始对话。首次获取的项目不含个人模型连接和凭据。
后端健康检查可使用 `curl --fail http://127.0.0.1:8010/api/health`；返回 `status: ok`
只表示后端可用，模型对话还需要 OpenCode 服务和有效的模型连接。

Planner 发起流图运行时会连接本地 Web Runner。如果 Web 使用自定义端口，启动 OpenCode 时将 `GRA_WEB_URL` 设为对应的本机 HTTP 地址。

前端开发时可额外运行 `pnpm --dir frontend dev`，打开 Vite 输出的地址；
它会将 `/api` 和 WebSocket 转发到 8010，仍需保留上述两个服务。

### 6. 后续 pull 更新与本地检查

先在运行服务的终端按 `Ctrl+C` 停止 Web 和 OpenCode，再在项目根目录执行：

```bash
git pull --ff-only
make sync
npm ci --prefix .opencode
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
make block-index
make environment-scan
```

随后重新启动 `make opencode` 和 `make web`。插件、Agent 或 skill 修改需要完整重启
OpenCode；页面由 `frontend/dist` 提供，前端源码更新后也需要重新构建。

需要验证代码时运行：

```bash
make check
make frontend-check

# 可选：真实 OpenCode 宿主与本地确定性假模型的集成检查
.venv/bin/python scripts/verify_workflow_host.py
```

最后一项不调用付费模型，也不等同于真实模型端到端验收。
当前执行基础设施在 Linux 主机运行；QtGUI 流图还需要可用的桌面显示会话。

### 常见问题

| 现象 | 处理方式 |
| --- | --- |
| `No module named gnuradio` 或找不到 `grcc` | 先验证第 1 步的系统 GNU Radio 安装，再确认 `.venv/pyvenv.cfg` 中 `include-system-site-packages = true`。 |
| `No module named gnu_radio_web`、`gra-web` 不存在或仍引用旧目录 | 在当前项目执行 `make sync`。若移动目录或复制过别处的 `.venv`，先将旧 `.venv` 重命名备份，再执行 `make sync`，重新生成当前路径的安装记录。 |
| `make opencode` 提示二进制不存在 | 按第 4 步安装 CLI，或通过 `OPENCODE=/实际路径/opencode` 指定同版本程序。 |
| OpenCode 插件提示找不到 `ajv` 或 `@opencode-ai/plugin` | 在项目根目录执行 `npm ci --prefix .opencode`，然后重启 OpenCode。 |
| 首页返回 `FRONTEND_NOT_BUILT` 或页面仍是旧版 | 执行 `pnpm --dir frontend install --frozen-lockfile` 和 `pnpm --dir frontend build`，重启 Web 并刷新页面。 |
| Node.js 版本不满足依赖要求 | 确认 `node --version` 为 24.x 且至少 24.15.0，再重新安装插件及前端依赖。 |

部署目录、GNU Radio 安装位置与资产路径的说明见[最小部署方案](docs/quick-deploy.md)。

## WebUI 与验证范围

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

测试包括任务 epoch 与 ABA 拒绝、会话设计隔离、原 IR 与 Review 身份、完整实验审批门禁、
运行前预测匹配、原流图后置编译、产物防篡改、后代进程清理及异常诊断持久化。
普通实验在主机运行，含 EPB 的实验在 Bubblewrap 中运行。两者均使用项目
`.venv/bin/python` 和同一份完整实验交接。

## 任务产物

OpenCode 主会话映射到 `.cache/gnu-radio-agent/runs/task-<session-hash>/`，
其中 `conversation.json` 保存原始交互，`design-binding.json` 绑定该会话唯一的设计任务。旧会话沿用其最后选中的设计，其他记录保留为历史文件。独立设计请新开对话。
设计产物位于 `task-<random-id>/`，主要文件如下：

```text
design.json                          会话归属和设计名称
task-epoch.json                      持久 session_id / task_id / epoch，不因重建 IR 清零
task-spec.json                       Planner 总结的最新结构化交接与来源引用
active-ir.json / flowgraph-ir.json   最新原 IR 及绑定的任务 epoch
dsp-review.json / reviewer-clearance.json  原图审核与薄许可
dsp-experiment.json                  一份完整模拟图、夹具、测量代码、预测；无 core 文件
experiment-epoch.json                持续递增的实验代次，避免旧二审恢复有效
dsp-experiment-review.json           完整实验独立审批
dsp-analysis.json                    Analyst 故障归因或放行
workflow-recovery.json               显式恢复结果
dsp-experiments/<current-id>/
  fixtures/                          工具生成的已知输入
  generated/<task-id>.grc             仿真图
  compilation/ / simulation/          报告、捕获及各次执行 attempt
  delivery.json                      通过后的原图交付索引
generated/ / compilations/           当前原图的 GRC、Python 及编译证据
execution.json / executions/         最终原图运行记录
```

CLI 根据会话解析所绑定的设计，并校验交付身份。

```bash
.venv/bin/gra-execute --conversation-dir <conversation-dir> \
  --expected-epoch <epoch> --expected-ir-id <ir-id> \
  --expected-experiment-id <experiment-id> --expected-review-id <review-id>
```

工作流使用含 `simulation_plan.cases` 的 `dsp-experiment/v3` 完整实验。旧格式记录
及其报告留在磁盘上，工作流读取状态时忽略这些记录。继续已有设计时可沿用仍有效的原图许可，由 Analyst
提交新实验，再进行二审和仿真。方案替换按正常规则清理实验目录，保留复用所需的
源证据。
修改原图后必须重新首审。首审核对当前需求、设计和既有证据的适用性；依赖未变且处于
二审批准范围内时，可复用实验并重新编译当前交付。同原图的实验方法修改需重新二审并重新执行各场景。见 [两次审查与证据复用](docs/review-and-validation.md)。

夹具统一使用声明式 fixture engine：Analyst 提交有类型的数学原语组合，二审审查声明、测量与冻结预测；获批后才生成数据。正式输入不会挂载给夹具、实验或测量进程。引擎支持公开训练序列、随机载荷、帧封装/CRC、星座映射、RRC/FIR、保护段、频移、分数时延和高斯噪声。生成信号与参考数据分开授权，文件哈希记录在运行 manifest。旧单音/多音 waveform spec 不再兼容；新的 tone 也使用同一引擎。

每份 Experiment 通过 `simulation_plan.cases` 声明一到八个场景，单场景也用一个 case。各场景共用模拟图和测量程序，由 Analyst 分别声明夹具和预测，二审审查整份方案。每个场景在新进程运行并单独保存结果，所有场景的预测均通过才允许交付。修订实验方法后会重新审查并运行各场景。

夹具长度沿用代表性窗口原则：通常无需匹配硬件运行时长，只有不足以触发必要行为时才要求修改。大小和内存预算属于资源限制。声明、原语语义及 E06 合成示例见 [夹具引擎](.opencode/skills/gnu-radio-workflow/references/fixtures.md)。

正常执行使用 `gnu-radio-dsp-experiment_execute`，一次完成生成、DSP 编译、仿真和原图编译；任一步失败即停止，Analyst 仍需另行提交归因或放行报告。默认原图与完整实验两次独立审核；硬件显式审批保持不变。

确认瞬时故障已恢复后，可显式传 `retry: true`（CLI 为 `--retry`，Web 执行 API 为 `retry`）。默认复用已记录结果；显式重试只重跑失败阶段，成功阶段继续复用。同一方案的每次重试保存独立 attempt，报告和日志保留至方案被替换。原图编译同样使用
`compilations/<ir-id>/<compile-id>/attempts/<attempt-id>/`。不读取缺少 attempt 身份的旧报告，
不生成兼容归档。

执行使用独立 Linux subreaper 管理后代：父进程正常退出、Stop、超时或回调异常后，
均等待后代清理；脱离原进程组的后代也在范围内。无法清理时不得报告正常完成。
执行中抛出异常时，先将临时工作区持久化到 attempt 目录，保存日志、traceback 和失败
marker，再返回错误。Agent 会收到诊断摘要、`failure_artifact_id` 和 `read_with`，可通过
`gnu-radio-context_read` 读取详细诊断；失败 marker 不替代成功报告。

当前状态失效与实验契约见 [接口与产物](docs/interfaces-and-artifacts.md)。早期结构调整见
[工作流重构记录](docs/2026-10-23-workflow-refactor.md)。


`.cache/` 不进入 Git。Agent 提交的文档由 `src/gnu_radio_artifact_schema/schemas/`
约束；当前原图、任务绑定、实验身份、独立审批与产物哈希共同控制执行。
需求或原 IR 更新撤销当前授权。符合当前契约的上一份实验可由首审判定是否适用。
实验更新撤销二审与运行放行，仍有效的原图审批可继续使用。每次实验写入携带当前
`expected_epoch`。
内容哈希用于核对内容，epoch 用于拒绝过期请求，两者不能互相替代。
完整工具、调用关系和格式见
[`docs/interfaces-and-artifacts.md`](docs/interfaces-and-artifacts.md)，组件边界和失败路由见
[`docs/block-search-agent.md`](docs/block-search-agent.md)，路线见
[`gnu-radio-agent-technical-roadmap.md`](gnu-radio-agent-technical-roadmap.md)。

## OpenCode 与模型连接

项目使用 OpenCode `v1.18.31`，默认二进制路径为被忽略的
`.cache/tools/opencode-v1.18.31/opencode`。首次安装和双终端启动步骤见
[构建指南](#从-github-获取并构建)，启动服务后在 WebUI 配置模型连接。

Planner、Reviewer 和 Analyst 的权限定义分别位于 `.opencode/agents/`。三者仅通过
项目内工具交接正式产物；任务返回的自然语言文本不能替代持久化报告。
原图生成和编译通过完整实验的 execute／finalize 入口推进，阶段证据通过
`gnu-radio-context_read` 读取。需求修改使用 `gnu-radio-workflow_design_requirements`。

Planner 和 Reviewer 可按需使用 OpenCode 的 `websearch` 定位外部资料，并用
项目的 `webfetch` 读取并保存已知精确版本 URL 的完整响应。后续阶段复用不可变源码，
各 Reviewer 仍须在自己的会话中完整阅读；显式 `refresh` 才重新获取网络版本。本地安装的
块、参数和硬件仍以环境扫描及块目录为准。`make opencode` 已设置
`OPENCODE_ENABLE_EXA=1`，使当前配置的模型能够使用此搜索工具。

OpenCode 当前仅允许一层子 Agent。Planner 的 skill 是调度规则的入口；宿主状态只给建议。
正式委派由宿主补充 task/context/refs，校验持久化结果。Analyst 提交单份完整实验；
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
执行硬件；IR 或任务信息变更使预检和批准失效，批准一次性使用。当前支持 UHD USRP、
Soapy SDR、IIO AD9361/AD9363（FMComms/Pluto）及 ALSA audio_sink；未实现能力查询的后端阻止执行。IIO 自动发现USB/网络上下文，也可用 `gnu-radio-environment_scan` 的 `iio_uris` 指定地址，例如 `ip:192.168.2.1`。CLI 为 `uv run --locked gra-environment scan --iio-uri ip:192.168.2.1`；扫描只连接控制上下文，不调谐或启动数据流。配置、接口、批准边界和限制见
[`docs/hardware-execution.md`](docs/hardware-execution.md)。CLI 为 `uv run --locked gra-hardware`。
