> 当前方案替换会清理不再引用的旧方案目录，不承诺保留完整历史；仍被复用的源执行证据保留，见 [两次审查与证据复用](review-and-validation.md)。执行失败独立保留失败记录、可用报告和 stderr 摘要。将返回的 `read_with` 原样传给 `gnu-radio-context_read` 即可读取，替换方案后也可用，省略阶段 `context_id`。
> 当前工作流已改为项目 skill 调度与默认两次审核；诊断／显式阶段选择见 [工作流重构](2026-10-23-workflow-refactor.md)。本文保留上下文证据传输协议说明。

# 阶段交接与证据读取

2026-10-21 在此实现上扩展了跨工具覆盖去重、显式重读、外部完整源码复用和失败停止条件，见[本轮实现与验证](2026-10-21-context-read-refactor.md)。本文下方的性能数字属于 2026-10-15 历史对比，不是本轮结果。

2026-10-15 的历史实现仅调整交接与证据读取。当前阶段调度来自项目 skill，默认原图与完整实验两次审核；硬件执行审批保持。

`planner_stage.STAGES` 集中定义阶段角色、reader scope、提交工具和结果指针。宿主根据当前持久化状态生成交接，只包含 `artifact_task_id`、`stage`、`context_id`、`artifact_refs`、一句话 `goal`。Planner 的 prompt 可提供一句话目标，或 stage/goal JSON 显式选择正式／diagnostic 阶段。恢复 Analyst 时自动复用本任务中已知的同角色会话，只补变化的引用；显式恢复也会校验任务与角色。Reviewer 仅能续用同阶段、同证据版本的独立会话。GNU 工具的 `task_id` 仍指产物任务，OpenCode `task.task_id` 仍指恢复会话。

子 Agent 的长返回文本不会再复制给 Planner。宿主校验持久化原始审查／完整实验／分析产物及相应阅读凭据，返回 `stage/status/artifact_refs/route/error?`。子 Agent 没有提交、提交已过期、Reviewer 会话不符，或 Analyst 仅返回旧产物，均不能作为完成依据。

Analyst 阻断后，宿主将失败环节、原因摘要和分析产物 ID 交回 Planner。若阶段未能提交，可附上子会话的简短诊断。Planner 读取已记录的分析和相关故障证据，在普通聊天回复中说明错误、原因、影响和恢复办法，再结束当轮。页面顶部只显示阻断状态和 Agent 入口，完整证据保留在产物中。

所有 Agent context/status 别名复用 `gnu-radio-context_read`。原图审查读取 IR 所引用的冻结环境，并核对块目录的快照 ID 与当前 epoch。全局环境通过显式 `environment_scan` 更新。

## 证据包

每个阶段提供当前 TaskSpec、当前任务的 session/task/epoch 绑定、审查对象及相关块定义。
新设计的 TaskSpec 是 Planner 通过工具提交的结构化总结，不是聊天原文的自动合并。
每项有效需求带稳定 id、归纳文字和 sources；后端只解析被引用的可信原始消息或澄清答案，
供 Reviewer 核对总结是否忠实。普通聊天不创建需求，提问不自动成为约束。
Planner 的 task 上下文只附近期聊天及完整对话引用，避免长期对话无条件累积进交接。

原图审查比较交接、引用原文及完整 IR。实验审查比较获批原图与 ONE dsp-experiment/v3，
其中包含完整模拟流图、输入依据、测量程序和 `simulation_plan.cases`。每个场景独立声明
夹具和冻结预测。前置审批带身份、SHA-256 和结论引用，完整图在包内仅保留一份，
重复块定义使用 JSON Pointer 引用。只有旧格式实验时，阶段上下文省略旧实验与旧二审，
`write_basis.expected_experiment_id` 返回 `null`，供 Analyst 提交新的交接。

首审上下文提供 `verification_candidate`，包括源实验、批准范围、依赖匹配结果及不可
复用原因。首审只能在依赖一致时判定其对当前需求适用，不能扩张二审批准范围。批准
时冻结完整阅读记录，后续复用据此核验；同一 Reviewer 会话读取新上下文不会覆盖旧
批准的阅读证据。旧上下文与报告不改写为当前 epoch。

默认一次返回完整的 `content`，`complete=true`。本项目 OpenCode 1.18.31 默认工具输出上限为 51,200 字节；也读取项目 `opencode.json` 中的 `tool_output.max_bytes`。输出使用一行紧凑 JSON，无额外行数分页。

仅当完整响应超过字节预算时，才把大型证据移为 `$artifact` 引用并列入 `required_artifacts`。继续用同一个工具，携带原 `task_id/scope/context_id` 和 `artifact_id` 读取。对象能放入预算时一次完整返回；对象本身也超限时才返回 `encoding=json-text`、字节位置和 `next_cursor`。分块按实际转义后的响应字节计算，不设固定页长。重组后可用返回的 SHA-256 校验完整对象。

携带宿主 context_id 时可以省略 scope，由程序按缓存快照确定阶段；显式错误 scope 返回原 ID 和精确 retry_with，过期版本先保存新快照再返回可读取的新 ID。任务上下文显示实际阶段，不再固定标记 planning。

context_id 只绑定完整证据内容，传输预算仅控制分页。已经完整读取的同一证据不会因预算变化而失效；未读完时改变预算需要先重新读取上下文，不能跳过缺失内容。上下文快照按内容哈希复用；缓存仅跟踪当前状态指针和组装证据时实际读取的文件，关联历史、环境或实现源码改变会重新校验，无关历史增长不会触发重建。目录中的阅读记录、缓存与审批证明是 reader 自己的账本，不修改环境快照、IR、实验或历史业务产物。目录扫描索引若只保存了截断源码，reader 仅从 SHA-256 与记录一致的安装文件恢复完整定义；无法恢复时保留缺失标记，拒绝批准。

Analyst 最后只需引用 simulation_report_id，省略 prediction_results；宿主从经校验的报告关联完整预测、类型和实测值。显式提供的内容若不一致仍会拒绝，持久化分析产物继续包含全部检查对象。工具 JSON Schema 同时声明了仿真路径约束和 approved 时 findings 为空，减少运行后才暴露规则的重试。

IR、实验和审查文档通过标准输入交给 Python。IR 和原图审查的工具回执只返回已登记的版本、状态和读取入口。实验审查退回 Planner 时，`revision_basis.lineage` 提供当前父 IR 和审查 ID，提交时从 `available_finding_codes` 选择本次修正的编号加入 `addressed_findings`。

输入资产使用 `assets.format` 声明 `f32_le`、`cf32_le` 或 `wav_pcm16`，支持多种编码的读取者可声明这些值的数组，采样率和声道约束放在 `metadata.sample_rate_hz/channels`。旧描述性标签在读取时归一化。宿主返回 `fixture_contract.inputs`，汇总资产声明、同一资产的全部文件读取者和生成器能力，给出允许编码、单一默认编码、适用波形及约束来源。原生读取块按文件接口检查，EPB 的声明由 Reviewer 与源码核对。

Analyst 在提交时选择允许编码并冻结信号、测量和预测。宿主在保存实验之前拒绝格式、采样率或声道冲突，错误含具体资产、读取者和候选。WAV 夹具写入真实 RIFF/PCM16 容器，检查头和完整帧数据，并对完整文件计算哈希。量化为 `round(x*32768)` 后限幅至 `[-32768,32767]`。输入均由夹具提供，编码能力缺失时从实验设计阶段处理。

实验夹具统一使用声明式 fixture engine，可组合 tone、pad/concat、frequency_shift 和 noise，固定正负基带中心、出现时间、带宽和噪声种子。只提交声明，二审通过后才生成数据；旧 waveform 夹具不再接受。预先冻结正例的数量、起止、中心与带宽和负例的零事件预测。GNU Radio 分别导入每个 EPB 节点。多个节点汇总到同一文件时，需要同一个跨模块锁保护整个读、合并和写回过程。

## 阅读凭据

账本绑定产物任务、实际宿主会话、角色、阶段、context_id 和每个必需对象的覆盖进度。只有上下文及全部必需对象都取得且不存在已知缺失证据时，才向独立 Reviewer 返回 receipt。审批再次验证当前业务证据并核对账本。原图审查基于当前已核验的凭据填入缺省的 TaskSpec、epoch 与审查状态 ID，显式提交的身份仍须与当前版本一致。漏块、跳块、旧版本、其他 Reviewer、Planner／Analyst 代读、已知截断或缺失审查对象均不能批准。

同一会话已经完整读取相同版本时，携带 context_id 再读可返回 `unchanged=true`，复用本会话已有内容与凭据。其他 Reviewer 的首次读取始终返回实际证据。审批产物自身不会改变自己的证据版本；Analyst 修订反馈与 Reviewer 审查上下文分别绑定阶段，避免结论写入后使本次审批自我失效。

## 离线对比：2026-10-15

从已保存的 `task-545d00d60650495d` 和 `task-8c35a62fd4387ea4` 重建 core、experiment 的冻结输入，旧实现使用改动前保存的 reader 源码。旧上下文包含原有夹具和测量契约；新 experiment 上下文另外包含适配器块证据。没有启动模型、环境扫描或硬件，也没有改写这两个实验。

| 保存任务 / scope | 读取次数 前→后 | 返回字节 前→后 | 估算 token 前→后 | 离线工具耗时 前→后 |
|---|---:|---:|---:|---:|
| 545d… / core | 8→1 | 43,124→28,494 | 10,781→7,124 | 2,028→206 ms |
| 545d… / experiment | 12→1 | 70,361→48,943 | 17,590→12,236 | 2,424→207 ms |
| 8c35… / core | 5→1 | 23,650→18,319 | 5,912→4,580 | 1,006→209 ms |
| 8c35… / experiment | 8→1 | 45,334→39,128 | 11,334→9,782 | 1,726→216 ms |
| 合计 | **33→4** | **182,469→134,884** | **45,617→33,722** | **7,183→839 ms** |

读取次数减少 87.9%，字节与估算 token 减少约 26.1%，离线工具耗时减少约 88.3%。相同会话完整读过后再次读取，各阶段返回 279–291 字节。

工具耗时是 5 次测量的中位数：每次读取启动独立 Python 子进程，计入启动、解析、传输和凭据落盘；冻结输入绕过业务验证，不含模型推理、网络、扫描、夹具校验或 GNU Radio 执行。纯进程内组装及读取合计约 39.8→28.2 ms。token 按 UTF-8 返回字节数 / 4 估算，不是模型供应商的实际计费值。这些数字不能外推为真实任务总耗时。

复现材料位于 `.cache/context-benchmark/`（包含用户任务证据，未加入 Git）：

```bash
UV_CACHE_DIR=.cache/uv uv run --locked python scripts/benchmark_stage_context.py \
  --inputs .cache/context-benchmark/inputs.json \
  --before .cache/context-benchmark/before.json \
  --baseline-implementation .cache/context-benchmark/evidence-before.py \
  --repeats 5
```

冻结输入 SHA-256：`5c172e3e4e43d1f7966f2ebb037db09fa37f84c06f8ba11481ba0bcd0b8576c9`。
旧 reader SHA-256：`878fa1fdff5dd1598dd81c2c60e270a780707244f426041548a14cfa54dd3f31`。
详细原始结果：`.cache/context-benchmark/comparison.json`。

验证：现有 uv 环境后端全量 261 项通过；前端及宿主工具测试 55 项通过，TypeScript 检查通过。覆盖消息／澄清引用、完整源码与预测、按字节分块、缺块／过期／改证据／错误会话／预算改变、只读副作用、阶段修订反馈、会话隔离与复用、短交接及持久化结果核验。Ruff 和 `git diff --check` 通过。

后续真实模型 IQ→WAV 复跑见 [2026-10-16 工具调用审计](2026-10-16-iq-wav-tool-audit.md)；没有进行真实硬件复跑。旧版上下文与旧审批凭据不能跨协议继承，阶段检查会要求重新独立阅读和审查；原业务产物保留。OpenCode 重启后可以显式恢复已有 Analyst 会话，宿主的自动选用最近 Analyst 会话目前只在本次宿主进程内保留。
