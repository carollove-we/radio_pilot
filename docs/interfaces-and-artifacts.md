# OpenCode 工具、Python 接口与产物

工作流语义维护在项目 [skill](../.opencode/skills/gnu-radio-workflow/SKILL.md)；职责、恢复与迁移说明见 [工作流重构](2026-10-23-workflow-refactor.md)。本文记录接口与产物，不重复维护调度状态机。

## 宿主和任务

OpenCode 1.18.31 自定义工具名由 `.opencode/tools/<文件名>.ts` 与导出名组成。
工具用 `.venv/bin/python` 和项目 `src/` 启动 Python CLI，接入宿主取消信号及进程监督器。
主会话 ID 映射到 `task-<sha256前16位>`，状态位于 `.cache/gnu-radio-agent/runs/<task-id>/`。
GNU 工具 task_id 是产物任务；原生 task.task_id 是可恢复的 OpenCode 子会话，二者不能混用。

`trusted-task-spec.ts` 核验真实父会话、目录和工具的任务归属，再从 SDK 读取真正的用户消息及 question 回答。
完整聊天保存在 conversation.json；TaskSpec 只包含有效需求来源。Planner 转述和 IR.intent 不构成用户原文。

JSON Schema 是工具参数和 Python 产物格式的共同定义，位于 `src/gnu_radio_artifact_schema/schemas/`。
宿主 `tool.definition` 发布未转换的合同，Ajv 在工具执行前验证参数；Python 再验证正式产物。

## 工作流工具

| 工具 | Python 入口 | 合同 |
| --- | --- | --- |
| `gnu-radio-workflow_status` | `gnu_radio_review.workflow_control status` | Planner 只读当前版本、产物、审批、阻塞及推荐下一步。 |
| `gnu-radio-workflow_update_requirements` | `... update-requirements` | Planner 提交 expected_task_spec_id、source_message_ids、可选 source_answer_refs 和 superseded_sources；不接受用户要求正文。 |
| `gnu-radio-workflow_resume` | `... resume` | Planner 提交 expected_block_id 与可选 source_message_ids；只检查恢复，返回 blocked / resumable / needs_review。 |
| `gnu-radio-context_read` | `gnu_radio_review.reader` | 读取 task/original/core/experiment 的当前或已分配上下文，或 artifact_id 的不可变证据。 |
| 原生 `task` | OpenCode + 宿主插件 | 一句话目标使用推荐阶段；prompt JSON 的 stage/goal 可显式选择 formal 或 diagnostic。 |

需求工具只接受当前任务的可信源。source_answer_refs 使用 `message_id:call_id`，测量 input_basis 的 answered_clarification_refs 则沿用 `message_id:call_id:question_index`。版本修改由任务锁序列化，CAS 拒绝过期版本；完全重复的事务幂等。

诊断子代理只读，正式子代理必须提交对应产物。不同审核阶段／证据版本使用独立 Reviewer 会话；诊断会话不能升级成正式执行会话。

## DSP 工具

| 工具 | Python action | 用途 |
| --- | --- | --- |
| `gnu-radio-environment_scan` | `gnu_radio_environment scan` | 扫描安装环境与可见硬件事实。 |
| `gnu-radio-blocks_search` / `describe` | `gnu_radio_block_search` | 查询安装的块、参数、端口与版本源码。 |
| `gnu-radio-flowgraph-ir_emit` | `gnu_radio_flowgraph_ir` | Planner 记录完整原 IR；校验结构与引用，不声称 DSP 正确。 |
| `gnu-radio-dsp-review_submit` | `gnu_radio_review submit` | Reviewer 原图审核，plausible 后生成薄许可。 |
| `gnu-radio-dsp-experiment_core_submit` | `core-submit` | Analyst 原样选择原图节点，工具计算核心与跨界边。 |
| `gnu-radio-dsp-experiment_core_review` | `core-review` | 可选独立核心检查；旧 v1 合同仍要求它。 |
| `gnu-radio-dsp-experiment_submit` | `submit` | Analyst 冻结完整实验及代表性输入、测量方法和预测。 |
| `gnu-radio-dsp-experiment_review` | `review` | Reviewer 同时审核核心选择与完整实验，approved 才能执行。 |
| `gnu-radio-dsp-experiment_execute` | `execute` | generate → compile → run → finalize；首次失败即停，不代替 Analyst 报告。 |
| `gnu-radio-dsp-experiment_generate` / `compile` / `run` / `finalize` | 同名 action | 定向诊断或执行步骤，各自保留门禁。 |
| `gnu-radio-dsp-experiment_report` | `report` | Analyst 放行／归因；后端自动附加可确定的身份和真实预测比较。 |
| `gnu-radio-dsp-experiment_compile_get` / `run_get` / `analysis_get` | `compile-get` / `run-get` / `analysis-get` | 读取并验证当前对应报告。 |
| `gnu-radio-compile_get` | `gnu_radio_compile get` | 验证当前原图编译证据。 |

core/context、experiment/context、status 等历史读取工具继续兼容，主代理优先使用统一 context_read。
旧 grc_generate、compile_run、simulation_run 不属于当前 Agent allowlist 主链路，CLI 兼容入口保留自己的原图审批及输入规则。

执行工具要求 expected_ir_id、expected_experiment_id、expected_review_id；真实值在任务锁内再次核对。
retry 默认 false，显式 true 只重试失败步骤，保留旧 attempt；不重写成功证据、不改冻结预测。

## 数据版本和验证

| 格式 | 当前写入／兼容边界 |
| --- | --- |
| `task-conversation/v1` | 宿主完整原文、附件描述哈希、question 回答和 event_order；只追加，不进入需求哈希。 |
| `task-spec/v3` | 有效来源、顺序、parent_task_spec_id、此次变更来源与被替代来源。旧 v1/v2 原样作为基线读取。 |
| `flowgraph-ir/v1` | 保持既有 typed 参数、连接、资产、硬件绑定、溯源和修订血缘。 |
| `dsp-core-selection/v1` / `dsp-core-ir/v1` | 只选择 core_node_ids；节点、参数、变量、内部边和跨界边重新从当前获批原图投影。 |
| `dsp-experiment/v2` | 原 core_id 与精确 core_node_ids；core_review_id 可为 null；核心随完整实验审核。 |
| `dsp-experiment/v1` | 继续读取；其 core_review_id 必须匹配当前独立核心审批，不静默转换。 |
| Review、compile、simulation、analysis 的 v1 | 旧格式保持读取；新增可选 attempt_id、failure_kind、blockage 等字段。新 blocked 分析要求恢复条件。 |

实验 input_basis 引用有效 TaskSpec、可信消息和澄清，不将 Planner 的调制器选择当作信号事实。
输入必须使用 fixture://asset_id，工具生成确定性测试数据并冻结哈希；输出使用相对捕获名或兼容的 /tmp 逻辑名，由宿主映射到私有执行目录。

measurement_program 定义 measure(captures)，输出任意 metric 名与 JSON 类型；predictions 保存预期值或范围和容差。Reviewer 核验算法、测量源与推导，运行器保存实际观察和程序／结果哈希。Analyst 可省略 prediction_results，后端附加可信结果。

报告基本格式、任务及内容身份由 `gnu_radio_artifacts/reports.py` 维护。页面和活动执行基本校验并展示诊断；发布、Analyst 放行及最终执行继续检查不可变历史、当前关联和实际文件哈希。历史可读不代表可授权新版本。

## 文件布局

```text
conversation.json
task-spec.json                        # 当前有效需求
task-specs/<task-spec-id>.json
active-ir.json / flowgraph-ir.json / flowgraphs/<ir-id>.json
dsp-review.json / reviews/<review-id>.json
reviewer-clearance.json / clearances/<clearance-id>.json
dsp-core.json / dsp-cores/<core-id>/core.json
dsp-core-review.json                  # 可选当前核心审核
dsp-experiment.json / dsp-experiments/<experiment-id>/experiment.json
dsp-experiment-review.json / dsp-experiments/<id>/reviews/<review-id>.json
dsp-analysis.json / dsp-experiments/<id>/analyses/<analysis-id>.json
workflow-recovery.json / recoveries/<recovery-id>.json
dsp-experiments/<id>/fixtures/
dsp-experiments/<id>/generated/<task-id>.grc
dsp-experiments/<id>/compilation/report.json
dsp-experiments/<id>/compilation/attempts/<attempt-id>/{report.json,compile.log,compiled/}
dsp-experiments/<id>/simulation/report.json
dsp-experiments/<id>/simulation/attempts/<attempt-id>/{report.json,runtime.log,outputs/}
dsp-experiments/<id>/delivery.json
generated/<original-ir-id>/<task-id>.grc
compilations/<ir-id>/<compile-id>/report.json
compilations/<ir-id>/<compile-id>/attempts/<attempt-id>/
simulations/<ir-id>/<simulation-id>/attempts/<attempt-id>/  # 旧兼容 runner 也使用 attempt
executions/<execution-id>/ / execution.json
```

每个 attempt 在 attempts/<attempt-id>.lifecycle.json 保留启动／结束记录。进程中断且无最终报告显示 interrupted，不得当作成功。旧无 attempt_id 的报告仍按旧路径校验；被替换时归档 legacy-reports。活动扫描识别指针与历史 attempt，以 report_id 去重，路径和任务隔离检查不放宽。
