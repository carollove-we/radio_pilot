# Skill 驱动的 GNU Radio 工作流

本文按 2026-10-26 的实现更新；旧 core、实验 v1/v2 和独立 SimulationRunner 路线已删除。早期验收记录中的旧路线仅说明当时的行为。

## 当前流程

Planner 结合上下文判断意图；普通问答直接回答，设计、审查或恢复先加载项目工作流 skill。插件记录可信用户输入、补充委派上下文、限制角色权限并核验正式结果。后端控制任务身份、epoch、独立审批、文件哈希、并发与硬件授权。

```text
Planner 完整原图 → Reviewer 原图审核
 → Analyst 完整实验 v3 → Reviewer 完整实验审核
 → Analyst 执行、分析与放行 → Planner 交付
```

实验只有一份交接：`simulation_flowgraph` 包含全部源、计算、输出、资产、变量和连接，`simulation_plan` 包含需求依据、确定性输入、测量程序及冻结预测。Reviewer 对照需求和获审原图检查功能覆盖、模拟替换、输入、测量和通过标准；不再提交、投影或审批独立 core。仅完整实验 v3 可提交和执行。旧 schema、core CLI／工具／阅读 scope、独立 simulation CLI／工具／包均已移除，不迁移旧缓存；需要新建当前设计。

委派不是执行许可。独立 Reviewer 必须在自己的会话完整阅读当前证据。实验通过冻结预测后才编译正式原图，Analyst 放行后才可交付执行。硬件另需 preflight、操作者明确批准和硬件 runner；离线通过不证明硬件行为。

## 对话、设计与 epoch

所有原始消息和 question 回答记录在会话的 `conversation.json`。普通问答和控制消息不进入设计需求。Planner 根据上下文总结当前任务，通过 `workflow_design_create` 生成结构化交接，随后以 `workflow_design_requirements` 完整替换当前交接；每项需求有稳定 ID、总结文字和可信来源引用。后端检查结构和来源归属，Reviewer 检查总结是否忠实。

同一会话可以有多个独立 task_id，通过 list/select 明确切换，需求和审批互不继承。每个设计独立维护持久 epoch；有效需求或原 IR 变化都会递增，恢复旧内容也不回退。变更工具需要当前 expected_epoch，审批绑定 session_id、task_id 和 epoch。过期调用必须重新读取上下文，不能盲目换成新 epoch。实验另有递增 generation，恢复旧实验内容不能恢复旧二审。

“为什么失败”读取解释；“继续”调用显式恢复；“继续但修改采样率”先更新结构化需求。不明确是新设计还是修补时先澄清。

## 只保留当前方案

同一设计只保留最新需求、原图和实验。需求或原图替换会清理被替代的图、审核、生成与运行目录；实验替换会清理旧实验目录及其审查、运行证据。系统不承诺保留被否决方案的完整历史，也不为回溯未通过原因新增归档。不同 task_id 的独立设计不会因此删除。

同一当前方案的执行重试保留独立 attempt，审批变化撤销当前执行指针。重试证据只保留至所属方案被替换。聊天、旧上下文对象或活动索引可能残留摘要，它们不是可恢复完整方案的历史存储，更不是当前执行许可。当前故障应在改方案前读取并解释；若用户需要长期保留，应自行导出。

## 执行、清理与异常反馈

编译、完整实验运行、测量和最终软件执行共用 `gnu_radio_artifacts.process`。每次启动有独立 Linux subreaper，跟踪并回收后代，包含另建 session／进程组的后代。正常父进程退出也会执行清理；Stop、超时和回调异常走同一清理逻辑。先 TERM，再 KILL，等待回收，清理失败返回非成功。Agent 外层监督同时负责取消所属工具和标记中断 attempt。

编译和实验使用 `attempt_workspace`。捕获到异常时，先将临时目录移到正式 attempt 目录，写入 traceback、失败／取消 marker，并将诊断摘要和日志摘录保存为内容校验的证据对象，再将异常交给调用者。CLI 错误包括 `diagnostic_excerpt`、`failure_artifact_id`、`read_with` 和日志路径；工具将其传回 Agent。Agent 可用 `gnu-radio-context_read` 读取诊断，不必猜测临时路径。异常不发布成功报告，也不授权后续执行。SIGKILL／宿主崩溃不能保证执行异常处理，未发布报告的 marker 仅表示中断。

正常失败（如编译非零、超时、预测不匹配）发布对应失败报告和日志；默认复用已记录结果。只有确认瞬时条件修复后显式 `retry=true` 才重跑失败阶段；通过的阶段继续复用。不读取无 attempt 身份的旧报告，不再创建 legacy-reports 兼容归档。

Web 在校验前占用任务，取消等待后台线程退出后才宣告空闲；跨进程 execution lease 防止重复执行。活动索引按 report_id 去重，报告损坏通过 artifact_diagnostics 显示。前端只有原图与完整实验两次审核；Experiment 以只读完整图及右侧仿真结果展示。

## 调度与恢复

正式委派阶段为 original_review、experiment_design、experiment_review、experiment_execution。diagnostic 子会话只读，不能改设计、审批或执行。子会话使用宿主给出的 task_id/context_id，返回持久产物引用；自然语言总结不替代正式结果。

`workflow_resume` 核验当前 blocker、需求／图／实验身份、真实条件及独立阅读审批，返回 blocked、resumable 或 needs_review；恢复本身不执行、不改预测、不代替审批。条件包括 executable、file（可带 sha256）及需人工事实支持的 user_fact。实际依赖变化返回最早受影响的审核阶段。

## 验证

后端测试涵盖 epoch、ABA、多设计隔离、两次审核、真实 GNU Radio 有限软件实验、预测与哈希门禁、失败重试、脱离后代清理和异常证据反馈。前端测试覆盖阶段显示与工具契约。真实软件执行与确定性审核夹具不能证明真实模型对所有任务的语义判断；硬件测试另需明确授权。

工作流 skill 位于 `.opencode/skills/gnu-radio-workflow/SKILL.md`，角色及工具位于 `.opencode/`。修改后重启 OpenCode。`scripts/verify_workflow_host.py` 使用本地确定性模型验证宿主发现和原生 skill 加载，不是付费模型验收。历史测试结果保留在 [2026-10-23 验证记录](2026-10-23-workflow-validation.md)，最新行为以本文和当前代码为准。
