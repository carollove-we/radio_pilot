# 对话入口与两次审核 UI（2026-10-24）

2026-10-26 更新：已删除旧 core／独立 simulation 路线及兼容显示。当前页签是 Graph、TaskSpec、Experiment、Execution 等，Experiment 合并只读完整图和运行结果；下方日期化验收结果说明当时版本。

`New conversation` 直接打开空会话，不弹出名称或设计要求表单。首页也可输入任意 GNU Radio 问题发送；设计示例只预填可编辑消息，不立即启动设计。工作区提供相同的新建入口。

无原图时默认进入聊天，收起 Graph、TaskSpec、Experiment、Execution 等设计页签，不显示待完成的设计流水线，也不将“没有 IR”判为阻塞。有原图后原有编辑、校验、执行及产物页面继续可用。普通问题在后端桥接提示与插件系统上下文中均按意图处理，不依赖 skill 已加载来避免强制设计；用户请求设计、审核或恢复后再进入相应流程。执行与审核门禁保持不变。

## 接口、标题与来源

- `POST /api/projects {}` 创建空会话，仅写主会话及项目元数据，不生成用户消息、TaskSpec 或模型回合。OpenCode 服务需可连接；模型连接可以在发送消息前配置。
- `title`、`prompt` 均可省略，保留原有带名称／首条消息的 API 用法；不再接受空白聊天消息。
- 创建原生 session 时省略 title，让 OpenCode 保留默认标题并在首条真实消息后调用原生 title Agent。本机 1.18.31 的实际实现已核对，真实宿主集成测试验证了生成结果。
- 新会话用 `automatic_titles` 标记。监听原生 `session.updated`（使用 `info.id`），并在连接恢复时读取 session 标题，更新列表、会话标题和浏览器标签。手动改名后停止自动覆盖；旧任务默认不改名。标题同步不伪造任务活动时间。
- 首条真实消息由可信插件记录到 conversation；普通问题不生成设计 TaskSpec。设计由 Planner 总结并通过 design_create／design_requirements 显式提交，没有关键词式“问题／设计”分类器。

整体检查还修复了聊天活动时间的一个问题：不能再用 TaskSpec 的最后一条消息为所有后续聊天去重；现在从完整可信 conversation 取得当前消息来源，因此多次普通聊天会更新活动时间，同时保持需求版本不变。

## 两次审核的显示

默认进度为：Design → **1 · Original review** → Experiment design → **Experiment** → Simulation → Delivery。只有原图和完整实验两次独立审核。

不再显示 Additional core review，也不读取旧 core 文件。Experiment 页面展示完整图、实验审批和合并的仿真结果。原生委派事件会更新对应审核／设计阶段的 running 状态，结束后由持久化产物重新决定结果。

## 验证

| 检查 | 结果 |
| --- | --- |
| 后端全量 `unittest discover -v` | **334 项通过**，158.146 秒；包含普通消息／显式继续的区别、原生标题事件及审核运行状态回归。 |
| 前端、宿主契约、组件回归 | 69 项通过，17 个文件；覆盖直接空建、首条问题、无原图聊天、自动标题显示、两次审核和历史核心审核。 |
| TypeScript / Vite 生产构建 | 通过。 |
| 真实 OpenCode 1.18.31 + 本地确定性模型服务 | skill 发现／加载、初始任务身份、普通聊天版本保留、显式需求更新和原生自动标题均通过。 |
| Ruff E9/F、差异空白检查 | 通过。 |
| 隔离浏览器 UI | 空建、普通问题、无 IR 不阻塞、列表／会话标题更新及实际布局检查；使用临时目录和确定性聊天响应，不调用外部模型。 |
| 实际本地服务 | 确认 27 个项目和 OpenCode 均空闲后重启 Web、重载宿主实例。历史真实实验仍为 completed，两份审核 approved、交付 passed；浏览器确认新进度栏。再创建一个真实空对话，无 TaskSpec、无 IR、无模型回合，显示精简聊天布局。 |

以上 UI 检查不等同于新的真实外部模型意图验收；此前真实 DeepSeek 软件实验见 [工作流验证记录](2026-10-23-workflow-validation.md)。未运行硬件，原有缓存、模型配置和实验数据保留。

本地服务已加载本轮改动，已有页面刷新即可使用。以后部署时，前端需 `pnpm --dir frontend build`，Python Web 服务需重启；修改 OpenCode 本地 TypeScript 项目插件后须完整重启 OpenCode 服务。`/instance/dispose` 的配置实例重载不能保证插件源码更新，详见 [工具调用调查](2026-10-24-task-048-tool-audit.md)。
