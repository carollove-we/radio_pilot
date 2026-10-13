# GNU Radio Open Agent WebUI

## 启动与 uv 环境

Python 依赖以 `pyproject.toml` 和 `uv.lock` 为准；项目使用 uv 管理的 `.venv`。
GNU Radio 是发行版安装的 Python 扩展，因此虚拟环境通过 `--system-site-packages`
读取本机 GNU Radio / NumPy / Qt，而项目和 Web API 的 Python 依赖由 uv 锁定。
不向系统 Python 安装项目依赖。

```bash
make sync
make block-index
make environment-scan
cd frontend
pnpm install --frozen-lockfile
pnpm build
cd ..
# 在终端一运行：
make opencode
# 在终端二运行：
make web
```

打开 <http://127.0.0.1:8010>。OpenCode 服务默认使用本机 4096 端口。
`OPENCODE=/path/to/opencode make opencode` 可以选择已安装的二进制；默认使用
仓库原有被忽略的 `.cache/tools/opencode-v1.18.31/opencode`，本任务未安装或升级它。
服务的运行数据放在项目 `.cache/opencode-*`，便于保留和恢复 WebUI 创建的主会话。
`make opencode` 设置 `OPENCODE_ENABLE_EXA=1`，向当前模型注册
`websearch`；Planner 和 Reviewer 已允许按需调用。手动启动 OpenCode 时也需设置
该环境变量。外部搜索用于补充参考资料，本地块和硬件是否可用仍以扫描结果为准。

启动后先在首页或工作区点 `API settings`，填写自定义 Provider ID、名称、Base URL、
Model ID 和 API key，连接 OpenAI-compatible Chat Completions 接口。Base URL 填服务
接口前缀（例如 `https://service.example/v1`），Model ID 填该服务接受的模型标识，支持
`vendor/model` 形式。可从 Saved provider 选择已有连接并修改，也可选择 New custom
provider 添加连接；本地无鉴权服务可留空密钥，修改已有连接时留空会保留原密钥。

URL、提供商和模型写入项目 `opencode.json`，密钥写入 OpenCode 本机 auth 存储；接口
仅返回配置状态，不读取密钥到浏览器。保存后刷新 provider 缓存，每次发送和继续任务
都明确指定当前模型，旧会话也会使用新连接。Clear connection configuration 删除项目
定义的提供商、模型和对应本机密钥；保留任务历史与工具权限，并禁用自动提供商回退。
清除后需重新配置才能启动或继续 Agent。有 Agent（包括子会话）正在运行时返回 409，
先停止 Agent 或等待任务结束再保存或清除。

前端开发可运行 `cd frontend && pnpm dev`，Vite 将 `/api` 与 WebSocket 转发到
8010。`GRA_ROOT` 指定仓库根目录，`GRA_OPENCODE_URL` 指定现有 OpenCode HTTP
服务。OpenCode HTTP 服务必须加载本仓库的 Agent、工具和 trusted TaskSpec 插件。
如配置了 OpenCode Basic Auth，后端读取 `OPENCODE_SERVER_PASSWORD` /
`OPENCODE_SERVER_USERNAME`，不会把它们传给浏览器。

按照本次用户的后续指令，WebUI 正式执行链路采用 **host_direct**，复用现有编译和
运行器。保留时间、进程和输出大小限制，不使用 Bubblewrap，不提供任意 Python
上传或执行接口。独立的旧 `SimulationRunner` 兼容诊断路径保留；它不是 WebUI 或
当前 OpenCode 主链路。

## 模块边界

| 目录 / 模块 | 职责 |
|---|---|
| `frontend/src/App.tsx` | Dashboard、项目筛选、工作区导航与内容页 |
| `Canvas.tsx`、`mapping.ts` | IR 节点 / 连接映射；使用真实 React Flow Handle |
| `Palette.tsx`、`Bindings.tsx`、`Properties.tsx`、`Variables.tsx` | Registry 驱动的 typed binding / 变量编辑 |
| `Chat.tsx`、`ArtifactViewer.tsx`、`Status.tsx` | OpenCode 交互、只读产物、门禁和仿真状态 |
| `ApiSettings.tsx`、`Execution.tsx` | 本机密钥配置、完整交付流图执行与 QtGUI 截图 |
| `api.ts`、`store.ts` | TanStack Query + WebSocket、Zustand 显示状态 |
| `src/gnu_radio_web/api.py`、`models.py` | FastAPI 路由、严格的 Pydantic 请求协议 |
| `tasks.py` | 任务发现、状态投影、现有证据链验证 |
| `graph.py` | 原子图操作、现有 Validator / Recorder、当前 IR 推进 |
| `opencode.py` | 唯一 Agent Runtime 的 HTTP / SSE bridge |
| `artifacts.py` | 统一 task-relative 路径规则、只读预览和 SHA-256 |
| `runtime.py` | 在既有 gate 内调用 generate / compile / run / finalize |
| `credentials.py`、`src/gnu_radio_execution/` | OpenCode auth 存储适配、完整流图执行器与 Qt worker |
| `events.py` | 有界 WebSocket 队列，线程安全事件派发 |
| `repository.py` | SQLite 元数据、布局、工作区状态、运行索引 |
| `app.py`、`main.py` | 生命周期、静态资源与本机启动入口 |

所有 OpenCode Python 工具和可信 TaskSpec 插件改为执行 `.venv/bin/python`；
主机仿真通过 `sys.executable` 沿用当前 uv 环境。`grcc` 仍是发行版 GNU Radio
工具，不由 pip 或 uv 替代。

浏览器不知道 `.cache` 目录布局，只使用 API 返回的逻辑 artifact path。
SQLite 不存放第二套权威 IR / 审批 / 仿真结论。它们仍由原有文件产物定义。

## API

交互式协议见本机 `/docs`，机器协议见 `/openapi.json`。

| Method | Path（均以 `/api` 为前缀） | 作用 |
|---|---|---|
| GET | `/health`、`/templates`、`/registry?q=&category=` | 后端健康、需求模板、完整安装 Registry |
| GET / POST | `/projects` | 发现 / 列出项目；创建 OpenCode 主会话和可信需求 |
| PATCH / DELETE | `/projects/{task_id}` | 标题 / 归档；删除 Web 元数据，保留所有正式产物 |
| GET | `/tasks/{task_id}` | IR、精确 ID / epoch、阶段、验证、仿真和交付证据 |
| POST | `/tasks/{task_id}/validate` | Schema 与 catalog semantic validation 分开报告 |
| POST | `/tasks/{task_id}/operations` | 对指定 base IR 原子应用有限图操作 |
| GET / PUT | `/tasks/{task_id}/layout` | 独立读取 / 保存位置、viewport、工作区状态 |
| GET | `/tasks/{task_id}/artifacts`、`/artifact?path=` | 只读文本产物清单和含哈希的预览 |
| GET / POST | `/tasks/{task_id}/messages` | 读取 OpenCode 主会话；记录真实用户消息并继续 Planner |
| POST | `/tasks/{task_id}/agent/stop` | 停止本任务的 Planner、活动子会话及其工具进程；保留历史与产物 |
| POST | `/tasks/{task_id}/continue` | 以 synthetic 控制消息继续既有流程，不伪造新用户目标 |
| POST | `/tasks/{task_id}/review` | 请求当前原图的独立审查 / clearance，到此停止；需要已记录 IR |
| GET | `/tasks/{task_id}/questions` | Planner 待回答问题 |
| POST | `/tasks/{task_id}/questions/{request_id}` | 向本任务的 OpenCode question 工具提交独立问答 |
| POST | `/tasks/{task_id}/execute` | 仅 `simulate` / `finalize`；必须带当前 IR / experiment / review ID |
| GET | `/tasks/{task_id}/runs` | Web 发起的执行索引；结论仍以正式产物为准 |
| GET / PUT / DELETE | `/settings/connection` | 查看、保存自定义提供商 / Base URL / 模型 / 密钥，或清除项目连接；响应不回传密钥 |
| GET / PUT | `/settings/api-key` | 兼容旧版密钥接口；仅对已配置服务商保存密钥 |
| GET / POST | `/tasks/{task_id}/execution` | 最近完整流图报告 / 启动当前精确交付；需 IR、experiment、review ID |
| POST | `/tasks/{task_id}/execution/stop` | 请求终止本任务的完整流图进程组 |
| GET | `/tasks/{task_id}/execution/{run_id}/screenshot` | 核对报告与截图哈希后的 QtGUI PNG |
| WS | `/tasks/{task_id}/events` | 有界事件推送、断线重连、heartbeat |

没有任意 IR PUT、任意审批写入、强制放行、硬件忽略、任意 Python 执行或浏览器提供的
产物路径执行接口。错误包含 `code`、`message`、`artifact_id`、`block_id`、`details`；
旧 base IR 返回 409，不执行 last-write-wins。

## Graph Operation 协议与版本

请求由 Pydantic discriminated union 定义，也会出现在 OpenAPI 中：

```json
{
  "base_ir_id": "flowgraph-ir-<16 hex>",
  "operations": [
    {
      "op": "set_parameter",
      "block_id": "gain",
      "parameter": "const",
      "value": {"kind": "literal", "value_type": "number", "value": 2}
    }
  ]
}
```

支持 `add_block`（Registry `block_id`、`instance_id`、`parameters`）、`remove_block`、
`set_parameter`、`connect` / `disconnect`（`src` / `dst` 的 `block`、`port`）、
`set_variable`（`variable_id`、`value_type`、`value`）和 `remove_variable`。
参数值仍是 IR 原有的 `literal | variable_ref | asset_ref | catalog_symbol`。
没有自由 Python 表达式或新的 DSL。

操作批次最多 100 项。在与现有 CLI 相同的 `task_state_lock` 内执行：读取并验证
当前 IR → 比较 base ID → 深拷贝并确定性应用 → 原有 Schema / Reference Validator
→ 原有 Recorder → 不可变历史 → 当前指针 → `advance_active_ir`。
校验失败整个批次不发布。新增块与接线可在同一批次完成，避免放行 orphan node。
新增和手工编辑均不会创建审批，须交给现有 Reviewer。

手工操作血缘保存在 `graph-operations/<epoch>-<ir-id>.json`；Planner 根据审查 findings
修订时仍使用原有 review lineage。手工操作不伪造一个 Reviewer finding。内容相同的
操作不推进 epoch；IR 内容改变会清除当前 original review、clearance、core、core review、
experiment、experiment review、analysis 指针。历史报告和交付保留，但不再作为当前
授权；Web 状态只通过当前精确身份链显示可用仿真和交付。拖动、缩放、选择或 Tab
变化不写 IR，也不作审批失效。

验证还保留 Registry 端口的 `vlen`，比较可从参数 / 变量解析的整数向量长度。
不执行 GRC 表达式；复杂无法静态解析的长度仍需 Review 和编译检查。

## SQLite

`.cache/gnu-radio-web/metadata.sqlite3` 的表定义在 `repository.py`：

- `projects(task_id PK, session_id, title, archived, updated_at)`：真实 OpenCode 主会话映射。
- `flowgraph_layout(task_id, ir_id, block_id, x, y)`：三个 ID 构成主键。
- `workspace_state(task_id PK, value JSON)`：视口 / 显示状态。
- `run_history(id PK, task_id, action, status, detail JSON, created_at)`：Web 执行索引。
- `deleted_projects(task_id PK)`：元数据删除标记，避免自动发现重新导入。

项目归档可以恢复。元数据删除不删除任务文件；历史正式 artifact 不受影响。
IR 版本推进时按节点 ID 复制旧位置到新 IR 的布局键。

## OpenCode 与事件

新需求：创建主 session → `/session/:id/message` 的 `noReply=true` → 原有
trusted-task-spec 插件持久化用户消息 → 校验 TaskSpec 存在 → `prompt_async` 启动
顶层 Planner。继续执行使用 `synthetic=true` 的控制消息，它不会混入真实用户消息。
追问通过原有 question reply 接口回答，插件保留消息、问答及 `event_order` 的来源。

启动提示根据正式 active IR 分支：尚未记录 IR 时启动规划，即使用户点击 Continue
也不会提示恢复审查、实验或编译。有 IR 时引用精确 ID / epoch，继续当前设计。
可信插件在每轮模型请求前通过 `gnu_radio_review.planner_stage` 读取任务阶段并注入
系统提示；这是主机内部状态读取，不是 Agent 工具调用，不会制造聊天工具记录。
提示要求只调用下一步需要的工具，不能枚举下游 status / get 来探测进度。

同一个模块还用于 `tool.execute.before`：记录可信 TaskSpec 后检查当前 IR 和阶段
前置条件，在工具本体执行前拒绝提前审查、实验、编译、仿真和 Reviewer / Analyst
交接。IR emit 失败仍处于规划；成功记录 IR 后才允许原图审查，Analyst 需要原图
clearance。核心 / 实验审批和读取运行报告也检查相应前置产物。这些检查只是调度
约束，不能替代原有工具对审批身份、不可变历史及哈希的验证。模型若仍请求未到达
阶段的工具，真实拒绝记录仍会显示；UI 不隐藏工具错误或删除旧会话历史。

Planner / Reviewer / Analyst 继续使用既有 Agent 权限与工具交接正式产物；后端没有
实现第二套 Agent，也没有 Agent 自然语言转审批的逻辑。
OpenCode SSE 事件映射回主任务，包括其 Reviewer / Analyst 子会话。
后端低频观察当前指针的 mtime 补充 CLI 外部更新，不扫描整棵缓存；前端无周期轮询。
服务重连时从 OpenCode `/session/status` 恢复忙碌状态；每次消息、继续或执行请求还会
查询唯一 Runtime，避免 Web 重启后重复启动同一主会话。

事件包括 `connected`、`heartbeat`、`agent_started`、`agent_message`、`agent_question`、
`task_spec_updated`、`ir_updated`、`state_updated`、`review_started`、`review_completed`、
`core_generated`、`experiment_generated`、`simulation_started`、`simulation_stdout`、
`simulation_stderr`、`simulation_log`、`simulation_result`、`compile_started`、
`compile_result`、`delivery_ready`、`tool_error`、`blocked`。
完整流图执行还发布 `execution_started`、`execution_stdout`、`execution_stderr`、
`execution_result`，前端更新执行报告和 Artifacts。
事件是通知，不是审批或执行凭据。Web 直接执行的 stdout / stderr 使用有界增量读取；
最终日志及报告仍由既有运行器持久化并校验哈希。

## 页面

Dashboard 提供空白、实信号增益、IQ 幅度、硬件设计需求模板，以及 Recent / Completed /
Blocked / Archived 分类。需求模板交给 Planner 生成合法 IR，走全部审批，不内置审批。

Workspace 显示九个流程阶段，三栏为 Registry / React Flow /
Properties 或 Agent。内容 Tab 有 Graph、Agent、TaskSpec、IR、DSP Core、Experiment、
Simulation、Execution、Generated GRC、Generated Python、Logs、Artifacts。端口显示 domain /
dtype，连接使用 IR 的实际 source / target handle ID；后端负责语义验证。

工作区已移除整个执行顶栏及其说明 / 操作反馈。流程由既定 Planner → Reviewer →
Analyst 链路推进，用户通过 Agent 对话提出修改、继续任务或回答追问。校验结果随
任务状态显示在 Properties；Simulation / Artifacts 等内容页继续查看正式报告。
内容导航中的 Projects 返回项目列表，底栏显示任务名称、当前 IR ID / epoch 和运行
状态。Agent / Web runtime 忙碌状态仍独立于 completed / blocked 结论，运行中
Agent 消息发送继续禁用。后端既有诊断 / 控制接口保留，但内容导航不触发这些操作。

Agent 对话区提供 `Stop Agent`；取消期间显示 `Stopping Agent…`，确认主会话和
活动 Reviewer / Analyst 子会话停止、工具进程退出后才允许再次发送。自定义 Python
工具监听 OpenCode 的取消信号，Linux 子进程监管器会清理各自独立进程组中的后代；
API 还按精确任务状态目录及项目工作目录清理旧版编译、仿真等带任务目录的工具进程。
该入口控制 Agent；Execution 页发起的独立最终流图或硬件运行仍通过各自停止按钮控制。

同一项目的后续消息使用原 OpenCode 主会话 ID，既有消息、可信 TaskSpec、IR 和持久化
产物保留。停止本身不修改需求或使审批失效；新增用户消息会更新 TaskSpec，并按既有
规则使旧审批失效。API 的最近 100 条消息是 UI 显示范围，不是模型的上下文截断规则。
模型上下文由 OpenCode 管理，长会话可自动压缩。Reviewer / Analyst 是独立子会话；
`task` 使用原 child session ID 才复用子会话历史，新 child session 只接收交接内容及工具
读取的正式证据，Planner 不会自动取得全部子会话对话。停止时尚未产出的内容不能恢复。

Simulation 展示实验 / 核心审批身份、输入依据、fixture / hashes、适配器、冻结预测 / 容差、
实际输出 / 指标比较以及日志。页面明确：仿真仅验证获批 DSP 核心的冻结测试条件。
GRC / Python 和所有 trust-critical JSON 默认只读。

`Execution` 执行最终交付的原流图，和 DSP 核心仿真分别记录。运行前要求当前
独立审批、冻结预测全部通过、Analyst `release`、delivery 与编译哈希相符；旧 ID
或输入缺失会拒绝。当前执行器支持本机离线文件和 QtGUI 场景，拒绝硬件流图。
WAV 运行到 EOF；QtGUI 运行指定观察时间后保存原窗口截图并停止。使用 uv 的
Python 直接在主机运行，支持停止、超时、输出测量、输入与产物哈希核对。
运行日志在 `executions/<run-id>/`，最近报告为 `execution.json`；已通过的
DSP Simulation 状态不会因为完整流图运行而改成 running。

CLI 同样走上述门禁：`uv run --locked gra-execute --help`，必填当前
`--expected-ir-id`、`--expected-experiment-id`、`--expected-review-id`，以及
`--state-dir`、`--task-id`。执行路径来自已验证 delivery，不接受外部 Python 路径。
本次真实 Agent、完整流图与 API 密钥验收见
[`2026-10-04-repair-executor-e2e.md`](2026-10-04-repair-executor-e2e.md)。

## 检查与限制

```bash
make check
make block-index
make environment-scan
cd frontend && pnpm test && pnpm build
uv run --locked ruff check src/gnu_radio_web tests/test_web.py
```

新增 API 测试用 TestClient 的测试专用 OpenCode host 注入，覆盖 create → generate →
load → edit → 新 ID / epoch → 旧 clearance 失效，并覆盖 CAS 并发、批次原子性、非法
参数 / block / port、向量长度、布局独立、只读路径和哈希、硬件门禁、WebSocket 等。
前端测试覆盖 IR → React Flow、Handle 映射、typed defaults、硬件 / 失效 / running
状态与 artifact identity，以及变量引用切换为数值、Registry 默认表达式只读。
服务端还覆盖重启后的忙碌拒绝、工作区合并和拆分 UTF-8 的增量日志。
Planner 阶段回归另覆盖无 IR 的启动 / Continue、下游工具和交接拦截、合法的初始
Analyst context、审批与报告前置条件、IR 变更失效以及损坏 IR 拒绝。
真实浏览器与 OpenCode 验收另见
[`webui-acceptance.md`](webui-acceptance.md)，与测试 host 严格区分。

本阶段为本机单用户 MVP。原有缓存可以只读打开；继续历史 Agent 对话要求配置的
OpenCode 服务仍持有对应原始 session。无对应 session 时 API 返回明确 upstream 错误，
不会伪造一个同 ID 会话。没有任意 artifact 写入、QT forwarding、实时 SDR streaming、
远程 runner、多用户协作或 DSL。复杂动态端口 multiplicity / GRC 表达式仍受现有
Validator 与 Compiler 支持范围约束；没有声称兼容全部 GNU Radio 版本。

主要依赖协议参考：[OpenCode Server](https://opencode.ai/docs/server/)、
[React Flow Handles](https://reactflow.dev/learn/customization/handles)、
[FastAPI WebSockets](https://fastapi.tiangolo.com/advanced/websockets/)。
