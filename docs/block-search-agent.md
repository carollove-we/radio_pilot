# 组件边界与工作流入口

当前调度规则统一维护在 [项目工作流 skill](../.opencode/skills/gnu-radio-workflow/SKILL.md)，完整迁移说明见 [工作流重构](2026-10-23-workflow-refactor.md)。

Planner 负责理解意图、提出必要澄清、显式更新需求和编写完整原图；Analyst 负责精确核心投影、完整实验、执行与分析；Reviewer 负责原图和完整实验两次独立审核。核心单独审核可选。

后端负责可信用户来源、版本 CAS、不可变产物、审批与文件身份、执行前置依赖及占用；阶段查询给出建议，不限制合理诊断委派。诊断只读，正式提交必须经过对应校验。真实硬件继续需要显式操作授权。

## 组件

| 组件 | 责任 |
| --- | --- |
| `.opencode/skills/gnu-radio-workflow` | 项目宿主的意图判断与调度规则。 |
| `.opencode/plugins/trusted-task-spec.ts` | 捕获可信主会话、生成交接、隔离诊断、核对持久化返回。 |
| `.opencode/tools` / artifact schemas | 公开工具及单一 JSON 合同，连接取消与 Python CLI。 |
| `gnu_radio_review/task_spec.py` | 分离聊天和有效需求，保留来源、顺序、修订历史与幂等 CAS。 |
| `gnu_radio_review/planner_stage.py` | 只读状态、推荐动作、正式工具必要前置条件及提交结果核验。 |
| `gnu_radio_review/workflow_control.py` | 状态／需求／恢复工具后端；恢复不授予执行许可。 |
| `gnu_radio_review/evidence.py` / `reader.py` | 不可变证据组装、按实际内容覆盖的独立会话阅读凭据。 |
| `gnu_radio_dsp_experiment/design.py` | 原样核心、边界、input_basis 与实验图的确定性校验。 |
| `gnu_radio_dsp_experiment/workflow.py` | 版本关联、完整实验审批、执行与分析放行；不推断用户意图。 |
| `gnu_radio_artifacts/attempts.py` / `reports.py` | 尝试身份、异常记录、发布与共享报告校验。 |
| `gnu_radio_web/runtime.py` | 原子占用、后台生命周期、取消完成后的释放。 |
| `gnu_radio_web/activity.py` / `recorded.py` | 展示和活动基本完整性检查，不替代执行授权。 |

## 不变量

核心节点、参数、变量、内部边与跨界边来自当前获批原图，不能编辑成另一套 DSP。实验引用当前核心，核心变化使旧实验及其审核失效。安装块、参数与端口来自本地目录，动态实例端口由 GRC 解析。

输入事实来自有效需求或显式声明的假设；fixtures、measurement_program 和 predictions 在执行前冻结。测量程序必须读取实际捕获，不能把理论常数当成观测。仿真一致只证明指定 DSP 在测试条件下符合推导，不能证明真实 RF、GUI 或声音输出。

发布检查结构和身份；页面显示已有结果与损坏诊断；Analyst 放行检查完整关联；最终执行重查当前审批及文件。分层检查共享格式规则，但不会将展示快照用作授权。

需求、原图或核心变化只撤下相关当前指针，历史不删除。旧文件继续可读，授权时还须满足其版本合同及当前证据凭据。恢复保留旧阻塞，条件不满足则停止，不能靠改需求／重做设计绕过阻塞。

安装、运行、参数数组、动态端口和硬件合同分别见 [README](../README.md)、[接口与产物](interfaces-and-artifacts.md)、[数组参数](array-parameters.md)、[动态端口](dynamic-ports.md)、[硬件执行](hardware-execution.md)。
