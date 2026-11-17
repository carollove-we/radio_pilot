# OpenCode 工具、Python 接口与产物

工作流语义维护在项目 [skill](../.opencode/skills/gnu-radio-workflow/SKILL.md)。新设计使用独立任务、最新结构化交接和完整 experiment；旧 core、实验 v1/v2 和独立 simulation 路线已删除。

## 会话、设计与 epoch

OpenCode 1.18.31 工具名由 `.opencode/tools/<文件名>.ts` 与导出名组成。工具用项目 `.venv/bin/python` 启动 CLI，接入宿主取消信号与进程监督器。工具 JSON Schema 和 Python 产物 schema 共同位于 `src/gnu_radio_artifact_schema/schemas/`；宿主发布原始合同并用 Ajv 校验，Python 再核对正式产物。

主会话的 `task-<session-hash>` 目录保存 conversation.json 和 designs.json。Planner 的 design_create 为每份独立设计分配随机 task_id 和独立目录。GNU 工具 task_id 是产物任务；原生 task.task_id 是 OpenCode 子会话，二者不能混用。插件从真实父会话与持久绑定校验归属，子会话不会随页面选择串写其他设计。

每个新设计的 task-epoch.json 持久保存 `{session_id, task_id, epoch}`。有效需求或原 IR 改动推进 epoch，包括恢复先前内容；同内容重复写入幂等。切换设计、聊天、记录审批不推进设计 epoch。IR 重建、需求替换不删除该计数器。需求更新、IR emit、Web 图编辑及最终 runner 在锁内检查读取时的 expected_epoch。Clearance 显式绑定 task_binding，并核验当前 IR、需求、证据和原始审查；旧代次不可授权当前运行。

实验有独立的 experiment-epoch.json，替换实验推进实验代次。它与 task_binding、内容哈希共同生成 experiment_id；恢复相同实验不会恢复旧 ID。修改实验仅撤销二审与下游放行，仍有效的原图审批可继续使用。

## 结构化需求交接

conversation.json 保存宿主捕获的全部可信用户消息和 question 回答；捕获本身不创建 TaskSpec。Planner 根据上下文判断普通交流、新设计或现有设计修改，通过工具产出总结：

```json
{
  "summary": "有限 IQ 文件经幅度检测输出 WAV，使用最新确定的采样率。",
  "requirements": [
    {
      "id": "goal",
      "text": "对有限复数 IQ 输入逐样本计算幅度并输出 WAV。",
      "sources": [{"source_kind": "user_message", "source_ref": "实际消息 ID"}]
    }
  ]
}
```

总结无需逐字摘录，允许归纳多条上下文；必须保留有效约束、消除被替代值，不把无关问题变成需求。每项 requirements 引用真实来源；澄清答案 source_ref 为 `message_id:call_id:question_index`。后端检查结构、来源存在性与任务归属，不声称能自动验证总结的语义忠实。原图 Reviewer 同时读取被引用原文、总结和 IR，独立检查遗漏、曲解与矛盾。新设计只保存最新 task-spec/v4，不保存多份 TaskSpec 版本。

| 工具 | Python 入口 | 参数和用途 |
| --- | --- | --- |
| workflow_design_list | gnu_radio_review.designs list | 当前会话的设计目录。 |
| workflow_design_create | ... create | title、summary、requirements、expected_active_design_id；新设计不继承旧需求。 |
| workflow_design_select | ... select | design_id、expected_active_design_id；校验会话归属并选择任务。 |
| workflow_design_requirements | ... requirements | expected_task_spec_id、expected_epoch、summary、完整 requirements；全量替换当前交接。 |
| workflow_status / resume | gnu_radio_review.workflow_control | 读取状态或按当前阻塞报告恢复流程。独立设计的 resume 携带 `expected_epoch`。 |
| context_read | gnu_radio_review.reader | task/original/experiment 或指定不可变证据；返回 task_binding 与当前交接。 |
| 原生 task | OpenCode + 插件 | 简短目标或 stage/goal；阶段为 original_review、experiment_design、experiment_review、experiment_execution。诊断委派只读。 |

表内自定义工具均带 `gnu-radio-` 前缀，workflow 工具实际使用 `gnu-radio-workflow_`。需求交接使用 design_requirements；新设计禁止使用旧 update_requirements 入口，core scope 已删除。

## DSP 与执行接口

| 工具 | 作用 |
| --- | --- |
| environment_scan、blocks_search / describe | 安装事实、块定义与实际端口。 |
| flowgraph-ir_emit | document、expected_epoch；记录完整原 IR，检查结构及引用，不代替 DSP 审查。 |
| dsp-review_submit | 原图独立审查；plausible 且完整证据阅读有效后记录薄许可。 |
| dsp-experiment_submit | dsp-experiment/v3、expected_epoch、expected_experiment_id（首次 null）；提交一份完整模拟图和实验计划。 |
| dsp-experiment_review | 二审完整模拟图与原图关联、功能覆盖、替换、输入依据、测量与冻结预测。 |
| dsp-experiment_execute | 指定 expected_ir_id / expected_experiment_id / expected_review_id；生成、编译、仿真，通过后编译原图。 |
| dsp-experiment_report | Analyst 持久化归因或放行；省略 prediction_results 时由后端附加经校验实测值。 |
| gra-execute | 明确 conversation-dir/design-id 或 state-dir/task-id，并提供 expected-epoch 与三个产物 ID；运行指定交付。 |

新实验只有一份 dsp-experiment/v3：document 内包含完整 simulation_flowgraph（节点、边、变量、资产等）及 simulation_plan（input_basis、fixtures、measurement_program、predictions）。无 dsp-core.json、core_node_ids 或独立核心核验。Reviewer 判断实验是否覆盖当前需求及获批原图功能；工具检查结构、禁止设备/GUI/网络、生成夹具、资产和预测合同。测量程序定义 measure(captures)，指标名与 JSON 类型由 Analyst 声明。

编译、仿真及最终运行继续校验来源许可、独立阅读凭据、当前身份、输入/输出、生成文件及报告哈希。任一步失败即停止，不能以子代理自然语言总结代替持久化产物。实际硬件仍需显式 preflight 与用户批准。

## 文件布局与替换策略

会话目录：conversation.json、designs.json、子会话设计绑定。独立设计目录：design.json、task-epoch.json、task-spec.json、active-ir.json、flowgraph-ir.json、dsp-review.json、reviewer-clearance.json、dsp-experiment.json、experiment-epoch.json、dsp-experiment-review.json、dsp-analysis.json。最新原图和原审查在 flowgraphs/、reviews/ 中提供核验引用。新版本替换旧设计文件。恢复记录绑定当前设计代次。DSP 审查继续使用 IR 引用的不可变环境快照，实际运行使用独立的 Runner 预检和批准记录。

当前实验的 dsp-experiments/<id>/ 保存 fixtures、generated、reviews、analyses、compilation、simulation 和 delivery.json。图在交接 document 中保存一份，运行时派生绝对资产路径，不再保存另一份相同实验 JSON。执行 attempt 保存真实报告、日志、捕获和生命周期；这些是运行证据，不是多份可选设计版本。

同一设计替换需求、原图或实验时删除被替代方案及相关审查／运行目录，不保证旧方案完整可追溯。同一当前方案重试保留 attempt，直至方案替换；聊天和偶存上下文不构成历史归档。旧 core／实验 v1–v2／独立 simulation 没有兼容入口；现存缓存不自动迁移或清除，需要新建当前设计。进程中断且无最终报告显示 interrupted，不能当作成功。更多证据分页和阅读凭据规则见 [context-handoffs.md](context-handoffs.md)。

异常在返回前持久化 attempt 工作区、日志及 traceback；CLI／工具返回 failure_artifact_id 与 read_with，Agent 可通过 context_read 直接取回诊断。失败 marker 不发布成功报告。编译、实验、测量与最终执行共用后代监督器，正常退出也会回收脱离进程组的后代。

## Embedded Python Block

流图节点使用 `description` 描述用途，旧产物可读取历史 `role` 字段。Planner 直接在
原图 IR 声明 `block_id: epy_block` 和 `embedded_python: {source, inputs, outputs}`。
安装块通过目录工具检索，EPB 按当前 IR 节点读取。EPB 端口声明 `id`、`domain`、
`dtype`、`vlen` 和可选 `label`。`vlen` 可通过 `{"parameter_ref": "fft_size"}`
引用正整数参数。Graph 和 Experiment 使用解析出的端口和有效参数，Python 源码可只读查看。

可配置 EPB 在 `class blk` 的 `__init__` 中使用具名位置参数，同名 IR `parameters`
接受类型化字面值或变量引用。编译器用冻结值设置生成源码的构造默认值，核对 GRC
读出的参数和端口。固定配置可使用 `parameters: {}`。源码和绑定计入 IR 内容 ID。

实验图以 `original_epb` 引用原图节点，提交同一块类型和空参数，由后端继承冻结的
有效参数。结构校验和审查
可直接读取声明和源码。已审批 EPB 的 GRC 生成、编译和离线仿真使用 Linux
Bubblewrap（`bwrap` 和可用的用户命名空间）。这些阶段显式使用项目的
`.venv/bin/python`，沙箱只读挂载该环境和已安装的系统配置文件，包括
发行版 Matplotlib 使用的 `/etc/matplotlibrc`。生成时核对端口，编译时校验
随主程序生成的 Python 模块。原图 GRC 在实验预测通过后生成。
