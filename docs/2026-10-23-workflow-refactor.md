# Skill 驱动的 GNU Radio 工作流

顶层 Planner 依照项目级 `.opencode/skills/gnu-radio-workflow/SKILL.md` 判断意图和组织工作；OpenCode 插件记录可信用户输入、生成委派上下文、限制诊断写入并核验正式产物。后端保留版本、独立审批、文件哈希、并发与硬件授权门禁。没有引入工作流引擎或插件注册框架。

## 默认流程和职责

```text
Planner 原图 → Reviewer 原图审核
 → Analyst 原样选择核心并设计完整实验
 → Reviewer 完整实验审核
 → Analyst 执行、分析、归因和放行 → Planner 交付
```

原图审核比较当前有效需求、算法、参数、连接、接口和必要环境／硬件绑定。
完整实验审核同时覆盖核心功能覆盖率、与原图的节点／参数／内部连接／跨界连接的一致性、边界适配器、代表性输入、测量程序、冻结预测与容差，以及实验通过所能支持和不能支持的结论。可引用原图已确认的事实，遇到新矛盾仍须重新核查。

单独核心审核保留为可选检查。新实验使用 `dsp-experiment/v2`，`core_review_id=null` 表示核心随完整实验审核。后台仍重新投影核心，任何核心变更都会撤下实验与其审核指针。旧 `dsp-experiment/v1` 必须继续满足其原来的核心审批引用，不静默改写旧文件。

委派不是执行许可。未审核／旧版本实验不能执行；独立 Reviewer 的本会话完整阅读凭据不能由 Planner 或 Analyst 替代。最终交付仍需通过的冻结预测、原图编译证据及 Analyst 放行报告。真实硬件仍走原有 preflight → 显式操作者批准 → runner。

## 聊天、需求和恢复

| 请求／记录 | 行为 |
| --- | --- |
| 所有用户消息、question 回答 | 宿主按来源与真实顺序保存到 `conversation.json`；仅记录聊天不修改 TaskSpec 或撤下审批。 |
| 新任务第一条设计请求 | 自动建立 `task-spec/v3` 初始版本。后续消息等待顶层判断。 |
| “为什么失败”“只解释，不改采样率” | 读取报告解释；必要时发起只读 diagnostic 委派，不重试。 |
| “继续”“环境修好了，继续” | 调用显式 resume，核验当前阻塞、版本、依赖和审批；不改需求。 |
| “继续，但改为 96 kHz” | 先用可信消息引用更新需求，再处理设计和审核；不能执行旧实验。 |
| 对设计问题回答“433 MHz” | 顶层用 `source_answer_refs` 纳入需求；执行确认回答则只作控制信息。 |

`gnu-radio-workflow_update_requirements` 仅允许 Planner 使用。输入为预期当前 `expected_task_spec_id`、`source_message_ids`、可选 `source_answer_refs`（`message_id:call_id`）与 `superseded_sources`。后端从宿主日志读取原文，拒绝伪造、跨任务、过期来源；不接收 Planner 编写的用户要求文字。整个操作在任务锁内进行，先撤下相关审批再发布当前指针，失败时保持不能放行。相同来源重复更新幂等；不可变历史通过 parent_task_spec_id 串联，完全被替代的来源可移出有效需求，原文保留在聊天及历史版本。局部修订保留旧来源的其他要求，以后续纠正为准。

这不是关键词意图分类器。语义判断由顶层根据上下文完成；不明确且影响设计时先澄清。测试验证可信记录、工具调用与版本门禁，不能证明模型对所有自然语言意图都能正确判断。

## 调度与恢复接口

`gnu-radio-workflow_status` 返回 TaskSpec、当前 IR／epoch、产物身份、审批、阻塞反馈和推荐下一步。推荐阶段不禁止其他角色调查。原生 `task` 可继续使用一句话目标；显式阶段使用 prompt JSON：

```json
{"stage":"diagnostic","goal":"解释已有编译失败，给出缺失依赖证据"}
```

formal 阶段有 original_review、experiment_design、experiment_review、experiment_execution，以及可选的 core_selection／core_review。宿主生成真实 task/context/refs 并核验正式提交。diagnostic 子会话只读，返回调查结论，不能提交审批、改设计、更新需求或执行；诊断会话不能转为正式执行会话。

新的 blocked 分析包含 `blockage`：reason_code 为 execution_environment、evidence 或 user_input，另有 reason 和 conditions。机械条件支持 executable 和 file（可带 sha256）；外部事实用 user_fact。Analyst 的“已经解决”不能满足条件。

`gnu-radio-workflow_resume` 接收 `expected_block_id` 和可选可信 `source_message_ids`。它非阻塞取得执行与任务锁，核验阻塞及当前需求／原图／实验身份、实际条件、完整证据审批、编译与输入文件，返回 blocked、resumable 或 needs_review。缺条件时停止，不自动循环；恢复不会执行，不修改预测，也不代替放行。未变化的证据可回 Analyst 执行；实际依赖变化返回最早受影响的原图／实验审核。Python、grcc 和测量实现的实际文件哈希进入审核上下文。

恢复结果保存在 `recoveries/<recovery-id>.json` 和当前 `workflow-recovery.json`；旧阻塞报告保留。无结构化条件的旧阻塞，或需要用户提供事实的条件，只能经新可信消息和独立审核恢复。用户输入事实的真实性仍需 Reviewer 判断。

## 执行和报告

- Web 仿真、最终执行、硬件执行在校验前原子占用任务，以 token 标识所有者；只有对应执行释放。异常、取消和清理失败释放占用。取消会等后台线程退出后再宣告空闲。实际执行／恢复另有跨进程非阻塞 execution lease，进程退出由 OS 释放。
- `gnu_radio_artifacts/attempts.py` 共享 attempt 身份、结果发布、启动异常归一化及未完成状态；各入口保留自己的审批、输入准备、运行模式和测量。
- 编译／DSP／旧 SimulationRunner 均保留 attempt 报告与日志，启动失败保存 startup_failed；运行失败、超时分别记录。取消或进程中断留下的未完成 marker 显示 interrupted，不冒充成功。
- 活动索引识别当前 report 指针和不可变 attempts，以 report_id 去重；旧路径继续读取。路径与任务身份检查保留。
- `gnu_radio_artifacts/reports.py` 集中检查报告 schema、内容身份、任务及关联。展示仅检查基本完整性，活动损坏记录通过 artifact_diagnostics 显示；发布检查结构与内容，放行／执行继续核验文件及当前全部关联。
- Analyst 可省略能唯一确定的 IR、实验、审核和编译／仿真报告 ID，后端自动关联；明确提交的 ID 仍须匹配。预测检查正文直接附加可信运行结果。

## 兼容和宿主验证

已有 v1/v2 TaskSpec 原样作为迁移基线；首次聊天捕获不重写它、不批量撤销审批。IR、历史实验、单独核心审核和执行报告保留。历史文件“可读”不等于“可授权当前执行”：旧版本 ID、变动依赖或缺完整阅读凭据会得到具体重新审核原因。

本机宿主为 OpenCode 1.18.31，项目 SDK 同版本。Planner allowlist 开放原生 skill 的 gnu-radio-workflow 名称和三项 workflow 工具；子代理没有需求更新／恢复权限。配置连接及密钥不属于此次重构。

参考 [OpenCode 官方 skill 加载机制](https://opencode.ai/docs/skills/)。启动时读取配置；修改这些文件后应重启 `make opencode`。

可复验的真实宿主测试：

```bash
.venv/bin/python scripts/verify_workflow_host.py
```

脚本复制项目配置到临时目录，固定 localhost 确定性模型服务，实际运行 OpenCode 的 debug skill 和原生 skill 工具。它验证发现、权限、正文加载、初始任务身份、真实 workflow 状态／需求工具调用、普通聊天保留版本及显式更新生成版本；不调用真实模型，也不执行硬件。不要将其描述为真实模型语义验收。插件在创建 IR 之前也会向顶层系统上下文提供可信 artifact_task_id，不要求模型猜测或读取内部目录。

## 回归与限制

新增 `tests/test_skill_workflow.py` 覆盖聊天／需求隔离、CAS／可信来源／幂等、两次审核的真实 GNU Radio 软件执行与放行、阻塞条件恢复、启动异常留痕、attempt 活动及并发取消。原有版本、防篡改、测量、硬件假服务、前端与工具契约测试继续运行。

完整结果记录在本次交付说明。另已通过一个有限增益任务的真实 DeepSeek／OpenCode 端到端验收：原生 skill 加载、两次独立审核、六项冻结预测和 Analyst release 均通过，正式原图输出 2,048 个 float32 样本，与 y=2x 逐字节一致，最大误差 0。它不覆盖所有自然语言意图或复杂 DSP 任务；未操作真实硬件。主机 DSP 运行仍有资源／时间限制，但没有文件系统或网络隔离。

本轮最终回归为后端全量 **327 项通过**（另追加取消生命周期 5 项回归通过）、前端／工具合同 **65 项通过**，TypeScript／Vite、Ruff E9/F、skill validator 和 diff 检查通过。另完成确定性审核夹具的 IQ→WAV 实验和真实模型两次审核的 float32 增益实验。宿主验证、普通查询不改版本的实测及全部实验结果见 [验证记录](2026-10-23-workflow-validation.md)。
