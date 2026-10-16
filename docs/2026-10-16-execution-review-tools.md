# 执行生命周期、审查耗时与工具权限

## 1. 最终执行不设默认期限

离线和硬件最终执行均删除 duration、timeout API／CLI 参数；旧客户端继续传入时返回 422。文件流图运行到 EOF，连续流图运行到用户 Stop，Qt 窗口运行到用户关闭或 Stop。任务明确设计的样本数、Head 块等结束条件仍属于原图语义。

硬件预检和显式一次性审批保留，审批绑定 `termination=completion_or_user_stop`。五分钟有效期只限制启动；运行开始后不会因审批过期停止。代码及绑定改变使旧预检失效，需要重新预检、批准。

Stop 发给整个进程组，先等待 stop/wait 清理，3 秒仍无响应再强制终止。这个清理等待不限制流图运行时长。环境探针、编译和有限的 DSP 验证实验仍有超时，它们不属于用户启动的最终运行。

## 2. 共用执行实现，删除截图

仅保留离线执行与硬件执行两条门禁路径，共用 `gnu_radio_execution.worker`。硬件启动前增加有效设备配置回读；GUI 仅增加 Qt 事件循环。删除专用 qt_worker、硬件中重复的生命周期代码、自动截图、截图 API 和前端图片展示。

EOF 不自动关闭 Qt 窗口，用户可以继续查看图像。关闭窗口和 Stop 都清理调度器。历史报告中的已有截图哈希仍可核验，不再创建新截图。

## 3. 上轮 Reviewer 耗时与精简措施

数据来自修正后真实 DeepSeek 测试 `task-b2857cd046409cca`，统计独立会话起止与工具记录：

| 审查阶段 | 会话耗时 | 工具耗时合计 | 输出 token |
|---|---:|---:|---:|
| 原图审查 | 77.995 s | 13.395 s | 3,035 |
| core 审查 | 21.334 s | 3.398 s | 1,056 |
| experiment 审查 | 66.938 s | 3.052 s | 1,180 |
| 合计 | 166.267 s | 19.845 s | 5,271 |

审查约占当轮 497 秒的三分之一。工具没有占据主要时间；模型生成、推理、网络等待仍需优化。工具可能并行，不能简单相减得到精确推理耗时。

已更新 Reviewer 指引：记录简短结论和必要证据，不复制源码／预测／IR，不为填满字段编造备选方案；优先读包内安装源码，只有会改变结论的缺失事实才搜索，解决后停止搜索；不重复审查已批准上游阶段或重算宿主已验证的哈希与身份。完整证据读取和独立会话 receipt 保持不变。

若生成耗时仍高，下一步优先为 Reviewer 单独选择更快且具备足够审查能力的模型；供应商支持时再比较较低推理预算。先记录审查缺陷检出率、修订率与耗时，再决定是否采用。没有通过删除审查、复用其他 Reviewer 阅读凭据或超时自动批准提速。本轮未再次调用模型，指引调整的收益尚未量化。

## 4. 各角色可用工具和错误恢复

实际 OpenCode 注册了 31 个 GNU 工具，下面列出的允许项全部存在于运行时清单和 JSON Schema。三角色均默认 deny；未列出的工具不可直接调用。

共同工具：`gnu-radio-context_read`、`gnu-radio-blocks_search`、`gnu-radio-blocks_describe`。三者还允许 OpenCode 内建 `invalid`，用于返回未知工具或调用格式错误；它不是业务执行工具。

| 身份 | 额外允许调用的工具 |
|---|---|
| Planner | `question`、`websearch`、`gnu-radio-environment_scan`、`gnu-radio-flowgraph-ir_emit`、`gnu-radio-dsp-experiment_compile_get`、`gnu-radio-dsp-experiment_run_get`、`gnu-radio-dsp-experiment_analysis_get`、`gnu-radio-compile_get`；`task` 仅可委派给 Analyst／Reviewer |
| Analyst | `gnu-radio-dsp-experiment_core_submit`、`gnu-radio-dsp-experiment_submit`、`gnu-radio-dsp-experiment_generate`、`gnu-radio-dsp-experiment_compile`、`gnu-radio-dsp-experiment_run`、`gnu-radio-dsp-experiment_finalize`、`gnu-radio-dsp-experiment_report` |
| Reviewer | `websearch`、`gnu-radio-environment_scan`、`gnu-radio-dsp-review_submit`、`gnu-radio-dsp-experiment_core_review`、`gnu-radio-dsp-experiment_review` |

角色允许与阶段允许是两层检查。例如 Analyst 虽有 run，未获当前独立审批仍会被阶段门禁拒绝。三者均无 bash／read／edit／真实硬件执行工具，也不直接使用旧的 grc_generate、simulation_run 等别名。

工具内部的 Python 方法调用是实现依赖，不是 Agent 再调用一个工具。例如 finalize 内部生成、编译原图，不要求 Analyst 额外拥有 `gnu-radio-grc_generate`。它仍受 finalize 的审批与哈希门禁约束。

审计两轮 69／42 次日志，没有发现“实际执行了被禁止的工具”或由此形成的死循环。首轮有一次 native task 缺必需参数，被拒绝；第二轮没有越权调用或失败重试。公共错误恢复接口 `recover_with=gnu-radio-context_read` 对三个身份均允许；新增测试校验阶段提交工具、实际导出和恢复接口与 allowlist 一致。

修正一处误导：通用 Schema 错误曾要求“包括 document 对象”，即使当前工具没有 document 参数。现在只提示按本工具 Schema 修正列出的字段。原图审查 CLI 的外层错误也保留结构化恢复信息。三个角色均增加“未知／权限拒绝错误不可重复试探或猜别名；无法使用指定工具就报告 blocked”的指引。

这能减少错误恢复循环，但当前没有新增通用循环检测器，不能保证模型未来绝不会重复无效调用。新增机械重试框架尚无必要；本次实际日志未出现该类循环。

## 5. 向量输入与函数嵌入：建议先做最小扩展

需要区分两个概念：滤波器 taps 是参数数组；stream-to-vector 的向量是一个流 item 中有多个样本。两者分别处理。

1. **参数数组**：扩展现有 typed literal／variable，使其支持实数数组与复数数组；复数用明确实部、虚部表示。沿用 JSON Schema、GRC emitter 与现有独立审查，不把数组塞进字符串。
2. **向量流端口**：交给安装版 GRC 在参数绑定后解析 dtype、vlen、端口数量，校验每条连接的类型与 item 大小。现有 validator 只解析少量整数 vlen，不能充当完整动态端口解析器；不要再按块逐一添加分支。
3. **函数生成参数**：增加一种结构化 call binding，保存可调用函数的限定名、参数和引用，例如 `gnuradio.filter.firdes.low_pass(...)` 生成 taps。先复用安装模块与 GRC 编译环境，审查完整调用和来源；构造阶段执行一次，将结果及哈希记入产物。上下文读取不执行函数。

若之后需要任意用户函数体，再把源码作为带哈希的独立 Python 产物引用并纳入独立审查；不直接把任意代码混入 scalar literal。本轮仅提出方案，未实现新的向量／函数协议。

## 6. 验证

uv 后端全量 270 项通过；前端与宿主工具 57 项通过；TypeScript、生产构建、Ruff 和 diff 检查通过。新增测试覆盖 Qt EOF 保持窗口、用户关闭与 Stop、无截图、拒绝旧期限字段，以及工具权限和恢复契约。

上轮获审的正式 IQ→WAV 通过 Web Execute API 复跑，约 0.703 秒自然结束。WAV 哈希与原结果一致：`7872b192e01a89c22ba0b1b5d921cb9a974c75b52c7a862a0a93eb8c215c8e2d`。运行报告包含完整 start/stop/wait 生命周期，不含截图字段；实际 OpenAPI 已无截图接口。

持续执行检查使用真实 GNU Radio 非 GUI、QtGUI 频谱块和硬件离线替身：非 GUI 与硬件替身均运行约 31.7 秒后模拟用户停止，QtGUI 在离屏 Qt 中运行约 33.7 秒后模拟关窗。三者均越过旧的 10／30 秒期限，完成 stop/wait 且无 PNG。硬件替身不连接射频设备。原始材料保存在 `.cache/execution-unbounded-*.json`、对应测试日志及 `.cache/continuous-execution-check/`。本轮没有执行真实硬件，也没有为审查性能另开模型实验。
