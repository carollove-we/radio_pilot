# Radio Pilot

Radio Pilot 是面向 GNU Radio 的本地设计与实验工作台。通过 Web 或 Qt WebEngine 桌面版与 Agent 对话，设计信号处理流图、审查原图、用离线夹具验证行为，并在确认后运行交付流图。

[整体结构](#整体结构) · [从 GitHub 获取并构建](#从-github-获取并构建)

## 整体结构

### 从对话到交付

Web 后端管理会话、展示产物并提供 Runner。OpenCode 承载 Planner、Reviewer 和 Analyst，工作流 skill 说明角色如何交接，工具与 Python 宿主负责验证交接、编译和执行。普通问答直接回复。创建结构化设计后，页面开始显示工作流进度。

```mermaid
flowchart TD
    user["用户 · Web / Qt WebEngine"] --> planner{"OpenCode · Planner"}
    planner -->|"普通问答"| answer["回复用户"]
    planner -->|"创建或修改设计"| spec["Planner · 结构化需求 TaskSpec"]
    spec --> originalIr["Planner · 依据块目录与冻结环境构建原图 IR"]
    originalIr --> first{"Reviewer · 原图审查"}
    first -->|"revise"| originalIr
    first -->|"blocked"| blocked["Planner 向用户说明阻断原因"]
    first -->|"plausible · 新实验"| design["Analyst · 设计完整实验"]
    first -->|"plausible · 证据复用"| reuse["宿主 · 沿用结果或重跑方法"]
    design --> second{"Reviewer · 实验审查"}
    second -->|"revise_analyst"| design
    second -->|"revise_planner"| originalIr
    second -->|"blocked"| blocked
    second -->|"approved"| simulate["宿主 · 生成夹具并运行所有场景"]
    simulate -->|"全部预测通过"| compile["宿主 · 生成并编译原图"]
    reuse -->|"证据有效且预测通过"| compile
    reuse -->|"方法重跑失败 · 记录诊断"| design
    simulate -->|"夹具、仿真、测量或预测失败"| diagnose["持久化诊断 · Analyst 归因"]
    compile -->|"编译失败"| diagnose
    diagnose -->|"revise_analyst"| design
    diagnose -->|"revise_planner"| originalIr
    diagnose -->|"blocked"| blocked
    blocked -->|"恢复条件满足后请求继续"| resume["校验故障及当前身份，从适用阶段恢复"]
    compile -->|"编译通过"| delivery["记录交付 · 放行结论"]
    delivery --> result["Planner 向用户交付流图与实验结论"]

    classDef failure fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    class blocked,diagnose failure
```

每个会话可创建一份设计。Planner 用结构化工具总结有效需求，每项约束引用真实用户消息或澄清答案。原图 IR 描述块、端口、连线与文件资产，也可声明自定义 Embedded Python Block 的端口类型、参数和源码。需求或原图发生有效变化会推进设计 epoch，审查许可和运行批准都绑定当前任务及代次。实验修订有独立代次，可继续使用仍有效的原图许可。[工作流 skill](.opencode/skills/gnu-radio-workflow/SKILL.md) · [接口与产物](docs/interfaces-and-artifacts.md)

### 硬件接入与最终运行

```mermaid
flowchart TD
    scan["环境扫描"] --> uhd["USRP · UHD<br/>find / probe → 序列号"]
    scan --> soapy["RTL-SDR 等 · SoapySDR<br/>find / probe → 驱动与序列号"]
    scan --> iio["FMComms / Pluto · GNU Radio IIO / libiio<br/>USB 或网络 → IIO URI"]
    scan --> alsa["ALSA 播放 · audio_sink<br/>aplay → PCM"]
    uhd --> frozen["冻结环境快照 · 原图显式绑定"]
    soapy --> frozen
    iio --> frozen
    alsa --> frozen
    frozen --> compare["原图审查 · 临时扫描与冻结快照比对"]
    compare -->|"设计及离线验证通过"| delivery["获准且已编译的交付"]
    compare -->|"任务要求设备可用但核验失败"| blocked["返回失败原因"]
    delivery -->|"用户要求运行"| preflight{"Runner · 当前设备与配置预检"}
    preflight -->|"通过"| approve{"用户确认 · TX 另需批准"}
    preflight -->|"失败"| blocked
    approve -->|"明确批准"| live["设备互斥 · 启动前复检"]
    approve -->|"拒绝或未批准"| blocked
    live -->|"通过"| run["按适配器能力核对配置回读 · 启动流图"]
    live -->|"失败"| blocked
    run --> report["报告、运行日志与目标文件核验"]

    classDef failure fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
    class blocked failure
```

UHD 通过 `uhd_find_devices` 和 `uhd_usrp_probe` 探测，SoapySDR 依赖已安装驱动及 `SoapySDRUtil`。扫描结果决定可用设备、方向和能力。网络 IIO 设备可以用 `uv run --locked gra-environment scan --iio-uri ip:192.168.2.1` 显式探测，请替换成设备地址。首审的临时比对保留原有冻结快照，实际运行以 Runner 的预检与批准为准。[硬件驱动、环境扫描及运行](docs/hardware-execution.md)

软件交付同样经 Runner 预检和确认。有限流可等待结束，监听或频谱显示可以后台运行，随后通过 Agent 查询或停止。任一模式都可按需求指定运行时长。[Runner](docs/runner.md)

### 声明式多场景实验

Analyst 通过 `context_read` 获取原图和实验契约，包括各输入支持的编码、夹具原语及预算、允许捕获的输出。随后提交一张完整模拟图、一份共享测量程序，以及 `simulation_plan.cases`。每个实验声明 1–8 个场景，单场景也用 `cases`。

```mermaid
flowchart TD
    input["获准原图 · 输入与捕获契约"] --> analyst["Analyst · 模拟图、测量程序、场景声明"]
    analyst --> a["示例 · 有信号<br/>合成信号与噪声 · 预测中心频率"]
    analyst --> b["示例 · 纯噪声<br/>合成噪声 · 预测无有效信号"]
    a --> review{"Reviewer · 方法与需求覆盖"}
    b --> review
    review -->|"需要调整实验"| analyst
    review -->|"方法获批"| synth["夹具引擎 · 按声明生成各场景输入"]
    synth --> sim["模拟图编译一次 · 每个场景独立运行和捕获"]
    sim --> predict{"测量结果符合每个场景的全部预测？"}
    predict -->|"是"| compile["编译原图 · 交付"]
    predict -->|"否"| report["保存诊断和实际值 · 交 Analyst 归因"]
```

夹具引擎按类型化运算图和可复现种子生成 `cf32_le`、`f32_le` 或 `wav_pcm16` 数据。模拟图使用生成的夹具，正式输入文件留给最终运行。共享的 `measure(captures)` 按声明读取本次隔离捕获，宿主将结果和二审冻结的预测逐项比较。[夹具声明参考](.opencode/skills/gnu-radio-workflow/references/fixtures.md) · [审查职责](docs/review-and-validation.md)

### 两条实验复用路径

修改原图或需求后，原图首审重新评估当前设计，并检查同一会话和任务内声明了 `verification_scope` 的候选证据。候选必须具有有效的实验二审、通过的全场景报告和放行记录，且证据完整、适用范围覆盖当前需求。

```mermaid
flowchart TD
    next["当前需求和原图 · 新一代原图审查"] --> check{"本次修改对已批准实验的影响"}
    check -->|"依赖匹配 · reuse"| result["沿用原实验的二审和仿真结果"]
    check -->|"仅符合既有方法重跑条件 · rerun_method"| rerun["继承获批方法<br/>用当前 EPB 重跑全部场景"]
    check -->|"证据不足或方法已失效 · revalidate"| design["Analyst 设计新实验 · 重新二审"]
    rerun -->|"全部预测通过"| compile["按当前原图重新编译交付"]
    rerun -->|"失败 · 记录诊断"| design
    result --> compile
    compile -->|"失败 · 记录诊断"| recover["Analyst 归因 · 按故障恢复"]
    compile -->|"成功"| delivery["记录源证据引用及当前交付"]
```

`reuse` 适用于所验证的依赖一致的情况。例如，变化只影响原生硬件调谐，且实验范围已明确排除该控制项。若同一个参数也用于数字移频，该变化仍会计入实验依赖。`rerun_method` 适用于满足继承条件的原图 EPB 源码或非资产参数变化，旧方法和冻结预测仍须适用。两条路径均获当前首审批准，并为最终运行重新走预检与用户确认。[证据依赖、范围与恢复条件](docs/review-and-validation.md)

### 任务产物

默认状态根目录为 `.cache/gnu-radio-agent/runs/`。以下是会话、设计和最终运行各自持久化的产物，文件随阶段完成或报错产生。

```text
.cache/gnu-radio-agent/runs/
├── task-<session-hash>/                        # 会话
│   ├── conversation.json
│   ├── design-binding.json                    # 主会话与设计绑定
│   └── design-bindings/                       # 子会话绑定
├── task-<design-id>/                           # 设计及证据
│   ├── design.json
│   ├── task-epoch.json
│   ├── task-spec.json                          # 当前需求
│   ├── active-ir.json / flowgraph-ir.json
│   ├── flowgraphs/                             # 原图 IR
│   ├── dsp-review.json / reviews/               # 首审
│   ├── reviewer-clearance.json / clearances/  # 原图许可
│   ├── experiment-epoch.json
│   ├── dsp-experiment.json                     # 当前实验
│   ├── dsp-experiment-review.json / dsp-analysis.json
│   ├── review-evidence/                        # 证据对象、阅读上下文与批准
│   ├── dsp-experiments/<experiment-id>/
│   │   ├── experiment.json / reviews/ / analyses/
│   │   ├── fixtures/cases/<case-id>/            # 输入与生成清单
│   │   ├── generated/ / generation/ / compilation/  # 模拟图生成与编译
│   │   ├── simulation/attempts/<attempt>/
│   │   │   ├── report.json                     # 实测值与各场景判定
│   │   │   └── cases/<case-id>/                 # 捕获与运行日志
│   │   └── delivery.json
│   ├── execution-failure.json / workflow-recovery.json
│   ├── hardware-preflight.json / hardware-preflights/
│   ├── hardware-approval.json / hardware-approvals/
│   ├── generated/<ir-id>/                      # 原图 GRC 与 EPB 源码
│   └── compilations/<ir-id>/<compile-id>/        # 交付 Python 与编译日志
└── <task_hash>/                                # 最近一次最终运行
    ├── stdout.log
    ├── stderr.log
    └── report.json
```

- Runner 直接写入原图 IR 声明的输出路径。`task_hash` 由 `session_id` 和 `task_id` 生成，报告另记 IR ID、epoch 和 run ID，并分别报告进程结果与输出完整性。只保留最近一次运行的日志与报告。[运行记录与文件核验](docs/runner.md)
- 冻结环境保存在 `.cache/gnu-radio-environment/snapshots/`，块目录在 `.cache/gnu-radio-blocks/index.json`。逐次模型用量保存在 `.cache/gnu-radio-usage/`，Web 会话索引保存在 `.cache/gnu-radio-web/metadata.sqlite3`。
- 页面可查看原图 **Graph**、对话 **Agent**、用量 **Usage** 和只读实验图及结果 **Experiment**。Agent 通过 `context_read` 读取结构化交接、审核证据及诊断。[WebUI](docs/webui.md) · [上下文交接](docs/context-handoffs.md)

## 从 GitHub 获取并构建

### 1. 安装系统依赖

以下以 Ubuntu 24.04 或 Linux Mint 22.x 的 Linux x86-64 环境为例。已验证基线为 GNU Radio 3.10.9.2 和系统 Python 3.12。GNU Radio、`grcc` 和原生 Python 绑定由发行版提供。项目 `.venv` 使用 `/usr/bin/python3` 并启用系统 site-packages，以复用同一套 GNU Radio 和 NumPy。带 EPB 的离线阶段需要可用的 Bubblewrap 和用户命名空间。[运行环境](docs/quick-deploy.md)

```bash
sudo apt update
sudo apt install git make curl ca-certificates python3 python3-venv gnuradio \
  python3-numpy python3-scipy python3-matplotlib bubblewrap
```

安装 `uv` 和 Node.js 24.x（24.15.0 或更新的 24.x 版本），再安装项目锁定的 pnpm。[uv 安装](https://docs.astral.sh/uv/getting-started/installation/) · [Node.js 下载](https://nodejs.org/en/download)

```bash
npm install --global pnpm@11.25.0
uv --version
node --version
pnpm --version
```

### 2. 获取源码并构建

```bash
git clone https://github.com/carollove-we/radio_pilot.git
cd radio_pilot

make sync
make check-dsp-runtime
npm ci --prefix .opencode
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend build
make block-index
make environment-scan
```

`make check-dsp-runtime` 检查项目解释器、GNU Radio 模块和科学计算依赖。前端构建输出为 `frontend/dist/`。使用 SDR 时，按目标设备安装驱动、工具和访问规则，再重新扫描。[按设备安装硬件依赖](docs/hardware-execution.md)

### 3. 安装 OpenCode

项目使用 OpenCode **1.18.31**。下面从发行页下载 Linux x86-64 版本并校验 SHA-256。[OpenCode 1.18.31 发行页](https://github.com/anomalyco/opencode/releases/tag/v1.18.31)

```bash
mkdir -p .cache/downloads .cache/tools/opencode-v1.18.31
curl -fL https://github.com/anomalyco/opencode/releases/download/v1.18.31/opencode-linux-x64.tar.gz \
  -o .cache/downloads/opencode-linux-x64.tar.gz &&
printf '%s  %s\n' \
  e9312be75ed803b7415fc2aeabda1f4fe938912a39673762dc0c38c0e11ebde4 \
  .cache/downloads/opencode-linux-x64.tar.gz | sha256sum --check &&
tar -xzf .cache/downloads/opencode-linux-x64.tar.gz -C .cache/tools/opencode-v1.18.31 &&
.cache/tools/opencode-v1.18.31/opencode --version
```

已有同版本程序时，可通过 `OPENCODE=/absolute/path/opencode` 指定路径。

### 4. 启动并配置模型

**浏览器版**在项目目录的两个终端分别执行 `make opencode` 和 `make web`，然后打开 [本地 WebUI](http://127.0.0.1:8010)。

**桌面版**使用 PyQt6 和 Qt WebEngine。X11 环境先安装 `libxcb-cursor0`，再安装桌面依赖并启动。启动器管理本地 Web 服务；OpenCode 可由启动器启动，也可连接现有服务。可用 `make desktop-install` 添加系统应用菜单入口。[桌面启动说明](docs/desktop.md)

```bash
uv sync --locked --extra desktop --inexact
make desktop
```

在页面的 **API settings** 配置供应商、Base URL、Model ID 和 API Key。普通提问可直接发送，需要流图时在对话中描述设计目标和输入输出。

### 5. 更新与检查

执行 `git pull --ff-only` 更新源码，重新同步依赖和构建，再重启 OpenCode 与 Web，或重启桌面版。项目的 Python 和前端检查可从根目录运行。

```bash
make check
make frontend-check
```
