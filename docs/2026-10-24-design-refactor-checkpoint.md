# 多设计重构暂停记录（已由 epoch 方案继续实施）

这是第一阶段的历史暂停记录；用户随后确认每任务 epoch 与模型总结交接方案，已继续实施。当前结果见 [设计与 epoch 验收](2026-10-24-design-epoch.md)。

当时按用户要求，遇到校验缺口先停止实施并报告。当时分支为 `codex/design-scoped-experiments`，尚未提交、部署或重启实际服务。

## 已实现的原型

- 会话仅捕获可信 conversation；Planner 通过 design_create 创建独立设计，design_requirements 完整替换有效需求集，design_list/select 管理归属。每项需求保存稳定键和经后端核对的原文片段；无关问题不进入 TaskSpec。
- 新设计使用独立任务目录与 task-spec/v4，最新需求覆盖保存；切换设计不改需求。运行中的设计不能替换需求。旧缓存按兼容路径读取，不批量改写。
- dsp-experiment/v3 保存一份完整 simulation_flowgraph、夹具、测量程序与冻结预测。新的 Agent 不再导出或调用 core 工具，也不生成 core 文件。完整实验仍需独立审核及阅读凭据。
- runner 可通过 conversation-dir/design-id 选择设计；Web 选择器与执行路径使用确定的设计 ID。子会话保存设计绑定，避免切换后串写。
- Experiment 页面改为只读完整图，移除独立 Simulation／DSP Core 导航，右侧显示仿真观察值和预测比较。代码不提供编辑或保存回调。

## 已完成的验证

- 前端 **79 项通过**；TypeScript 与隔离 Vite 构建通过；skill 校验通过。
- 真实 OpenCode 1.18.31 + 本地确定性模型服务：hello 不建 TaskSpec、提问不改需求、Planner 创建两份独立设计、最新需求替换和设计切换通过。未调用外部模型。
- 实际有限 GNU Radio 软件实验通过：无 core 文件，完整实验独立审核后编译、仿真、原图编译与 Analyst 放行；切到另一设计后仍能明确执行原指定设计。另验证跨设计 runner 请求被拒绝、CLI 只解析明确选中的设计。3 项集成测试通过，7.624 秒。
- 首次全量后端运行 340 项，其中 339 项通过、1 项因 Reviewer 指令的 YAML 格式错误失败；该错误已修复并单独复测通过。最新代码尚未重新完成全量测试，也未完成浏览器视觉验收。

## 暂停原因：A → B → A 的当前身份复用

当前实现按内容生成 TaskSpec ID。隔离复现得到：

```text
A: task-spec-a549bf2a12afb139
B: task-spec-f5cc89cc5a6c0874
A: task-spec-a549bf2a12afb139
```

旧调用持有第一次 A 的 expected_task_spec_id，在需求经过 B 并恢复 A 后，仍成功写入了另一份需求。这使“过期工具请求应拒绝”的约束出现缺口。完整复现为本地 `outputs/design-scoped-refactor-20261024/aba-reproduction.json`；仅操作临时数据，未修改生产任务。实验当前身份也需要一并审计这种回退情形。

建议每次有效修改生成新的当前 change_id／generation token，并将其纳入需求、图、实验、审批和 runner 的绑定；内容未变的重复提交保持幂等。只保存最新 token 和最新文件，不保留多份设计版本。该建议随后调整为用户确认的“会话内独立任务、持久任务 epoch、审批绑定 session/task/epoch”，并实施。

当时尚缺当前文档同步、身份回退回归、完整后端复测和浏览器只读／布局验收；后续结果统一记录在上述验收文档。
