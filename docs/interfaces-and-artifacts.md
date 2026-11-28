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

提问结果和 `context_read(scope=task)` 返回 `available_requirement_sources`，Planner 直接复制其中的 `source_kind/source_ref`。澄清引用末尾为从 0 开始的问题序号，第一问也必须带 `:0`；只传消息 ID、调用 ID 或两者拼接均不合法。上下文只展示最近来源，较早来源通过 `full_conversation_ref` 读取。未知来源错误返回 `UNKNOWN_REQUIREMENT_SOURCE`、出错的 requirement/source 和恢复读取入口，校验失败不会修改现有交接或审批。

| 工具 | Python 入口 | 参数和用途 |
| --- | --- | --- |
| workflow_design_list | gnu_radio_review.designs list | 当前会话的设计目录。 |
| workflow_design_create | ... create | title、summary、requirements、expected_active_design_id；新设计不继承旧需求。 |
| workflow_design_select | ... select | design_id、expected_active_design_id；校验会话归属并选择任务。 |
| workflow_design_requirements | ... requirements | expected_task_spec_id、expected_epoch、summary、完整 requirements；全量替换当前交接。 |
| workflow_status / resume | gnu_radio_review.workflow_control | 读取状态或按当前阻塞报告恢复流程。独立设计的 resume 携带 `expected_epoch`。 |
| context_read | gnu_radio_review.reader | task/original/experiment 或指定不可变证据；返回 task_binding 与当前交接。 |
| 原生 task | OpenCode + 插件 | 简短目标或 stage/goal；阶段为 original_review、experiment_design、experiment_review、experiment_execution。诊断委派只读。 |

表内自定义工具均带 `gnu-radio-` 前缀，workflow 工具实际使用 `gnu-radio-workflow_`。需求交接统一使用 design_requirements，阶段取证统一使用 context_read。原图生成和编译由完整实验执行与 finalize 调用。

## DSP 与执行接口

任务上下文返回 `revision_basis` 和 `write_basis`。需求更新清空原图后，修订基准为 initial；不能继续引用旧父图或旧评审。修改当前原图时，宿主自动记录父图；评审引用可选，但显式声明时必须匹配当前原图与 epoch。实现修正无需先改写需求。IR 的 `validation.status=not_run` 由宿主补齐；仅 True/False 的原生枚举也可使用类型明确的布尔 literal，由确定性编译器输出目录符号。

上下文分片发布前写入统一证据对象库，既可按 context_id 分页，也可按 artifact_id 单独读取；独立阅读凭据和审批仍绑定当前上下文。分片清单带完整 `read_with`。缺失对象返回 EVIDENCE_UNAVAILABLE 与重新读取入口。实验执行返回当前上下文读取入口、精确测量异常或失败指标的实际值/阈值，以及可读取的完整报告引用；measurement_contract.captures 列出测量可访问的输出资产，输入 fixture 不属于 captures。

运行确认请求有效期为 24 小时，并返回 confirmation_expires_at；硬件预检保留原有独立期限。用户答复后若硬件预检过期，先验证交付和输入仍与确认时一致，再刷新硬件预检；探测失败或 TX 属性变化则拒绝启动。所有 session、task、epoch、原生 question 明确批准与单次使用校验继续生效。

| 工具 | 作用 |
| --- | --- |
| environment_scan、blocks_search / describe | 安装事实、块定义与实际端口。 |
| flowgraph-ir_emit | document、expected_epoch；记录完整原 IR，检查结构及引用，不代替 DSP 审查。 |
| dsp-review_submit | 独立核对当前需求、原图和环境配置；用 experiment_action 判定已有实验证据适用性。plausible 且完整阅读有效后记录当前薄许可。 |
| dsp-experiment_submit | dsp-experiment/v3、expected_epoch、expected_experiment_id（首次 null）；提交一份完整模拟图和实验计划。 |
| dsp-experiment_review | expected_epoch；二审完整方法、功能覆盖、替换、输入依据、测量、预测与 verification_scope。 |
| dsp-experiment_execute | expected_epoch 及 expected_ir_id / expected_experiment_id / expected_review_id；执行当前方法或复用已核验捕获，通过后编译当前原图。 |
| dsp-experiment_report | expected_epoch；Analyst 持久化归因或放行，省略 prediction_results 时后端附加经校验实测值。 |
| gra-execute | 明确 conversation-dir/design-id 或 state-dir/task-id，并提供 expected-epoch 与三个产物 ID；运行指定交付。 |

新实验只有一份 dsp-experiment/v3：document 内包含完整 simulation_flowgraph（节点、边、变量、资产等）及 simulation_plan（input_basis、fixtures、measurement_program、predictions）。无 dsp-core.json、core_node_ids 或独立核心核验。Reviewer 判断实验是否覆盖当前需求及获批原图功能；工具检查结构、禁止设备/GUI/网络、生成夹具、资产和预测合同。测量程序定义 measure(captures)，指标名与 JSON 类型由 Analyst 声明。

编译、仿真及最终运行继续校验来源许可、独立阅读凭据、当前身份、输入/输出、生成文件及报告哈希。任一步失败即停止，不能以子代理自然语言总结代替持久化产物。实际硬件仍需显式 preflight 与用户批准。

## 文件布局与替换策略

会话目录：conversation.json、designs.json、子会话设计绑定。独立设计目录：design.json、task-epoch.json、task-spec.json、active-ir.json、flowgraph-ir.json、dsp-review.json、reviewer-clearance.json、dsp-experiment.json、experiment-epoch.json、dsp-experiment-review.json、dsp-analysis.json。最新原图和原审查在 flowgraphs/、reviews/ 中提供核验引用。新版本替换旧设计文件。恢复记录绑定当前设计代次。DSP 审查继续使用 IR 引用的不可变环境快照，实际运行使用独立的 Runner 预检和批准记录。

当前实验的 dsp-experiments/<id>/ 保存 fixtures、generated、reviews、analyses、compilation、simulation 和 delivery.json。图在交接 document 中保存一份，运行时派生绝对资产路径，不再保存另一份相同实验 JSON。执行 attempt 保存真实报告、日志、捕获和生命周期；这些是运行证据，不是多份可选设计版本。

需求或原图修改保留最近的实验、二审和仿真作为待判定证据，撤销原图许可与运行批准。新首审可以显式应用仍适用的证据，否则 Analyst 替换实验。替换实验时，仅额外保留新实验引用的原始执行目录，其余旧方案目录清理；不保存可选历史方案集。复用保留源 ID、epoch 和冻结阅读凭据，当前交付另行绑定当前许可，详见 [两次审查与证据复用](review-and-validation.md)。旧 core／实验 v1–v2／独立 simulation 没有兼容入口；现存缓存不自动迁移或清除。进程中断且无最终报告显示 interrupted，不能当作成功。证据分页见 [context-handoffs.md](context-handoffs.md)。

异常在返回前持久化 attempt 工作区、日志及 traceback；CLI／工具返回 failure_artifact_id 与 read_with，Agent 可通过 context_read 直接取回诊断。失败 marker 不发布成功报告。编译、实验、测量与最终执行共用后代监督器，正常退出也会回收脱离进程组的后代。

## Embedded Python Block

流图节点使用 `description` 描述用途，旧产物可读取历史 `role` 字段。Planner 直接在
原图 IR 声明 `block_id: epy_block` 和 `embedded_python: {source, inputs, outputs}`。
安装块通过目录工具检索，EPB 按当前 IR 节点读取。EPB 端口声明 `id`、`domain`、
`dtype`、`vlen` 和可选 `label`。`vlen` 可通过 `{"parameter_ref": "fft_size"}`
引用正整数参数。Graph 和 Experiment 使用解析出的端口和有效参数，Python 源码可只读查看。

可配置 EPB 在 `class blk` 的 `__init__` 中使用具名位置参数，同名 IR `parameters`
接受类型化字面值、变量引用和文件 `asset_ref`。`assets` 声明文件方向、格式和
交付路径。构造函数保存路径，文件读写在运行时完成。有限流的汇总结果可在
`stop()` 导出。编译器用冻结值设置生成源码的构造默认值，核对 GRC
读出的参数和端口。固定配置可使用 `parameters: {}`。源码和绑定计入 IR 内容 ID。

实验图以 `original_epb` 引用原图节点，提交同一块类型和空参数，由后端继承冻结的
有效参数和资产 ID。实验为同一资产 ID 声明夹具或相对捕获路径，所有输出均需
`asset_ref` 绑定写入块。测量代码通过 `captures[asset_id]["path"]` 读取本次采集。
结构校验和审查
可直接读取声明和源码。已审批 EPB 的 GRC 生成、编译和离线仿真使用 Linux
Bubblewrap（`bwrap` 和可用的用户命名空间）。这些阶段显式使用项目的
`.venv/bin/python`，沙箱只读挂载该环境和已安装的系统配置文件，包括
发行版 Matplotlib 使用的 `/etc/matplotlibrc`。生成时核对端口，编译时校验
随主程序生成的 Python 模块。原图 GRC 在实验预测通过后生成。

生成阶段在 `generation/attempts/` 保留检查日志与失败现场。执行错误通过
`failure_id` 引用已有 evidence 对象，内容绑定当前任务 epoch、原图、实验和审查，
包含实际操作、错误码及可用归因路由。`execution-failure.json` 指向当前故障。
Analyst 读取证据并提交报告后交回 Planner。执行工具会核对该故障，恢复记录绑定
故障 ID，通过检查后允许继续。修改原图或实验按其审批流程推进。
原图修订可在 `lineage.source_failure` 使用 `kind=execution_failure` 和对应
`failure_id`，宿主核对已保存的 `revise_planner` 分析与任务绑定。

GRC 检查 EPB 时会实例化构造函数。检查进程检测声明输出的写入，返回
`EPB_CONSTRUCTOR_IO`、节点及资产 ID，归因到 `revise_planner`。元数据和汇总结果
在 `start()`、`work()` 或 `stop()` 中写出，宿主在实际运行前创建捕获目录。
阻断恢复条件描述实际缺失的前置依赖，输出捕获由执行生成。

### 最终流图运行生命周期

`duration_seconds` 只控制最长运行时间；Planner 在预检时另选 `wait_policy=auto|wait|background`。
Auto 对可判断为有限的文件／向量／Head 流图等待 EOF 和清理，不需要估计处理时间；有时间上限也默认等待。
持续流和无法静态确定的 EPB／消息流默认后台运行，可显式覆盖等待方式。
判断遍历全部支路和重复读取参数，不能用一个 Head 或一个有限源代表整张图。
这是流调度生命周期提示，不承诺任意 Python 代码必定终止。
`completion_policy=auto|eof|window_close` 独立控制 Qt EOF 后退出还是保留窗口；Auto 对有限图选择 EOF。
预检原生确认包含等待、窗口策略和时限；确认后更改它们须重新预检。硬件批准也绑定窗口策略。

`gnu-radio-runner_get(task_id, run_id?)` 读取后台运行；省略 ID 发现当前或最近一次运行。
开始返回 `starting`，worker 成功启动后才为 `running`，EOF 后仍保留窗口时为 `awaiting_window_close`，退出、清理和产物持久化后返回 `finished`。
查询结果包含日志尾部、报告路径、进程结果与独立的输出状态；没有文件产物时 `output_status=none` 正常。
无需为了取回报告重新执行。失败启动也保存诊断；失去进程所有权且无最终报告时返回 `interrupted`，不推断成功。

`gnu-radio-runner_stop(task_id, run_id)` 和 Execution 停止 API 都绑定具体运行 ID。
最近一次已结束的 ID 返回原报告；新运行开始后旧 ID 的查询与停止返回 `RUN_EXPIRED`（HTTP 410）。
跨任务／会话查询拒绝。每个 session/task 只保留一份当前运行日志和报告，目录与输出契约见 [Runner](runner.md)。报告记录的 IR、epoch 和 run_id 不代替审批。
后台最终流图运行期间可发普通消息和提出停止要求；Agent 正忙和 DSP 仿真仍阻止发送，设计修改和重启流图继续受运行锁保护。
