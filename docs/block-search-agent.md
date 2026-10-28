# 组件边界与工作流入口

当前调度规则统一维护在 [项目工作流 skill](../.opencode/skills/gnu-radio-workflow/SKILL.md)，完整迁移说明见 [工作流重构](2026-10-23-workflow-refactor.md)。

Planner 负责理解意图、提出必要澄清、显式更新需求和编写完整原图；Analyst 负责完整实验、执行与分析；Reviewer 负责原图和完整实验两次独立审核。无独立 core 路线。

后端负责可信用户来源、版本 CAS、不可变产物、审批与文件身份、执行前置依赖及占用；阶段查询给出建议，不限制合理诊断委派。诊断只读，正式提交必须经过对应校验。真实硬件继续需要显式操作授权。

## 组件

| 组件 | 责任 |
| --- | --- |
| `.opencode/skills/gnu-radio-workflow` | 项目宿主的意图判断与调度规则。 |
| `.opencode/plugins/trusted-task-spec.ts` | 捕获可信主会话、生成交接、隔离诊断、核对持久化返回。 |
| `.opencode/tools` / artifact schemas | 公开工具及单一 JSON 合同，连接取消与 Python CLI。 |
| `gnu_radio_review/task_spec.py` | 记录可信对话来源；designs.py 管理每个设计的最新结构化交接与 epoch CAS。 |
| `gnu_radio_review/planner_stage.py` | 只读状态、推荐动作、正式工具必要前置条件及提交结果核验。 |
| `gnu_radio_review/workflow_control.py` | 状态／需求／恢复工具后端；恢复不授予执行许可。 |
| `gnu_radio_review/evidence.py` / `reader.py` | 不可变证据组装、按实际内容覆盖的独立会话阅读凭据。 |
| `gnu_radio_dsp_experiment/design.py` | 需求 input_basis 与冻结测量合同的确定性校验；complete.py 校验完整实验图。 |
| `gnu_radio_dsp_experiment/workflow.py` | 版本关联、完整实验审批、执行与分析放行；不推断用户意图。 |
| `gnu_radio_artifacts/attempts.py` / `reports.py` | 尝试身份、异常前持久化、Agent 诊断引用、发布与报告校验。 |
| `gnu_radio_artifacts/process.py` | 编译、实验、测量与最终执行共享的 Linux 后代监督与回收。 |
| `gnu_radio_web/runtime.py` | 原子占用、后台生命周期、取消完成后的释放。 |
| `gnu_radio_web/activity.py` / `recorded.py` | 展示和活动基本完整性检查，不替代执行授权。 |

## 不变量

实验以完整模拟图交接，独立 Reviewer 检查它与当前获批原图的功能关联及模拟替换。原图变化撤销实验及审批，实验变化撤销二审及运行放行。安装块、参数与端口来自本地目录，动态实例端口由 GRC 解析。

输入事实来自有效需求或显式声明的假设；fixtures、measurement_program 和 predictions 在执行前冻结。测量程序必须读取实际捕获，不能把理论常数当成观测。仿真一致只证明指定 DSP 在测试条件下符合推导，不能证明真实 RF、GUI 或声音输出。

发布检查结构和身份；页面显示已有结果与损坏诊断；Analyst 放行检查完整关联；最终执行重查当前审批及文件。分层检查共享格式规则，但不会将展示快照用作授权。

需求、原图和实验替换会清理被替代方案、审查与相关运行目录，不额外保留方案历史。同一当前方案的重试 attempt 保留至方案替换。旧 core、v1/v2 实验和独立 simulation 无兼容路线。恢复保留旧阻塞，条件不满足则停止，不能靠改需求／重做设计绕过阻塞。

安装、运行、参数数组、动态端口和硬件合同分别见 [README](../README.md)、[接口与产物](interfaces-and-artifacts.md)、[数组参数](array-parameters.md)、[动态端口](dynamic-ports.md)、[硬件执行](hardware-execution.md)。
