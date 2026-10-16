# “收听中国之声”失败的根因

本记录根据 `task-bd5dfcc33a8dacde` 的会话、已保存产物、当前项目代码和本机 OpenCode 1.18.31 的运行时源码追踪。没有重启任务，也没有修改实现。发生时的扫描器只返回 serial 指纹；当前工作区已另有修改，改为返回原始 serial，历史行为与当前代码需要区分。

本轮的中断链条是：重复读取并保留大量上下文 → Analyst 用完输出预算，尚未提交方案 → 恢复后生成无效 JSON → 参数错误被运行时的错误处理工具遮蔽 → Analyst 误判接口并持续试探格式 → 没有阶段级失败终止 → Planner 等待子 Agent，前端主要显示根会话。

## 1. 模型连接配置没有提供运行所需的容量信息

[API settings 保存逻辑](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_web/credentials.py:127)新建模型时只写入名称，没有设置上下文容量、输出容量或推理控制。本机 `/provider` 解析出的 `deepseek1/deepseek-flash` 为 `limit.context=0`、`limit.output=0`。

本机 OpenCode 的实际逻辑是：上下文容量为 0 时关闭自动压缩；输出容量未知时回退到默认 32,000 token。本服务没有设置输出预算环境变量覆盖。与本轮日志中的 `reasoning=32000, output=0, finish=length` 相符。因此，“最后回复控制在 120 个词”没有约束模型的推理预算，也不能修复未知容量配置。

容量未知是已确认的配置缺口；不能据此把 32,000 当成该模型服务本身的最大能力。

## 2. 工具契约在传播过程中丢失约束，错误处理又丢失真正原因

[JSON Schema 转换器](/home/kurumi/codex/GNU_Agent-block-search/.opencode/lib/json-schema.ts:75)处理数值时仅创建 `number()` 或 `number().int()`，没有传递 `minimum`、`maximum`。对运行中的工具注册表检查，Python 的 `sample_count <= 1000000` 和 `timeout_seconds <= 120` 被转换成了通用安全整数范围。

首次提交的原始文本约 24 KB，在适配节点数组附近有一个多余的 `}`。仅为离线诊断移除该字符后，文档可解析，Schema 校验仍发现 `sample_count=1200000`、`timeout_seconds=180` 两处越界。它们没有在原始提交中触发后端校验，因为提交更早就失败了。

OpenCode 的 `experimental_repairToolCall` 会将无法处理的调用转交给内部 `invalid` 工具，本意是返回原始参数错误。项目的 Agent 和全局权限采用 `"*": deny`，没有允许 `invalid`；OpenCode 又按权限从工具集合里移除它。结果原始错误被二次覆盖为 `Model tried to call unavailable tool 'invalid'`。

运行时还会把非对象输入保存为 `{value: 原始输入}`。日志中的 `value` 包装不能单独证明模型真的选错了参数名；初始原始文本已包含 `task_id` 与 `document`，其中明确的错误是 JSON 语法。误导性的反馈让 Analyst 转向试探 `value`、`arguments`、`params`、文档字符串及 CLI 参数格式。

这体现了两个独立漏洞：模型所见契约与 Python 所验契约不一致；错误处理所需工具与权限配置不一致。

## 3. 完整读取被实现为整个大对象的反复翻页

[分页设置](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_review/evidence.py:14)每页最多 3,000 字节或 80 行，正文使用缩进 JSON；审批收据要求读到整个对象末尾。[每一页读取](/home/kurumi/codex/GNU_Agent-block-search/.opencode/lib/context-reader.ts:18)还启动一个 Python 子进程。

[experiment 上下文](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_dsp_experiment/workflow.py:766)直接继承整个 core 上下文。在尚无实验时，两者几乎相同。它们都包含原图与完整块描述，而核心上下文选取的是原图的全部块，也包含被核心排除的硬件块。

本轮核心 Reviewer 读取 task 3 次、original 28 次、core 30 次；实验设计 Analyst 读取 task 3 次、core 30 次、experiment 30 次。合计 244 次 `context_read`。分页解决了截断和引用缺失，却没有让证据按阶段收敛。

委派协议还由 Planner 自行重述。本轮核心审查提示写成原图审查工具，诱导读取 original 与 core 两份证据；Reviewer 最终依靠自身角色指令纠正了提交工具。阶段提示目前主要区分 planning、original_review、downstream，没有提供每个下游阶段的完整且统一的委派协议。

Analyst 另有证据能力缺口：块实现提取器只读取 Python 源码。FM 调制块返回 `metadata_only`、空文档、无 Python 源码；Analyst 没有通用源码读取或 websearch 工具，但要求它从实现证明传递关系。其 110,015 字符的最后一段推理开头就在反复考虑如何处理这个缺口。它对长推理的具体贡献无法单独量化，但缺少必需证据和对应获取工具是明确事实。

## 4. 失败退出仅靠提示词，未覆盖子 Agent 的内部循环

[中断处理插件](/home/kurumi/codex/GNU_Agent-block-search/.opencode/plugins/trusted-task-spec.ts:328)只在 `task` 委派返回后检查最后一条消息是否 `finish=length`。它能够发现首次输出预算中断，但子 Agent 恢复后持续调用工具，委派始终未返回，因此无法终止内部循环。

OpenCode 的 doom-loop 检测比较当前 assistant 消息中的工具名与完整输入，要求重复完全一致。本轮 25 次失败分散在 20 条 assistant 消息里，每条最多两个提交调用，并且参数形式不断变化。该检测没有覆盖“跨消息、同类错误、无任何产物推进”的情况。

恢复指令改变了回复格式，却没有设置尝试上限或验证一次最小的有效对象调用。最终恢复会话又空转约 12.93 分钟。25 次提交错误中，6 次是缺失 `invalid` 回退工具，12 次是文档非对象，4 次缺 task ID，3 次缺文档。

## 5. 扫描事实、声明、GRC 语义与执行能力没有统一模型

[硬件声明校验](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_review/hardware.py:45)将绑定对象的所有字段与扫描对象逐项比较；扫描中没有说明字段时，`observed.get(key)` 为 `None`，`notes`、`role`、`selection` 就成为“设备不匹配”。发生时还隐藏了原始 serial，导致模型无法用已知 serial 与指纹做确定性核对。

Reviewer 只能依据这些错误标签提出修订，Planner 随后删除 serial 选择并固定音频设备。修订方向由模型解释错误标签来决定，代码没有给出“身份匹配成立、说明字段不参与核对”的事实，也未约束修订必须保留默认音频输出这一需求。

审查只检查扫描中存在兼容设备；[硬件执行配置解析](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_hardware/configuration.py:130)另有一套较窄的支持范围。通用 Soapy 模板通过正则抽取固定驱动名，无法处理本图的动态模板；音频端点没有能力适配器。执行能力限制没有纳入设计阶段证据，所以获审图仍不能进入硬件运行。这是设计审查与执行契约脱节，不表示审查本应直接批准硬件执行。

[IR 端口校验](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_flowgraph_ir/validator.py:284)只查静态目录中的端口 ID，未按节点参数展开 `multiplicity`；[GRC 生成器](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_grc/emitter.py:128)却会调用 `graph.rewrite()` 展开实际端口。两套端口模型不一致，使合法双声道图在进入 GRC 前被拒绝。

## 6. 进度展示只覆盖根会话，外部认证问题也未解决

[聊天消息接口](/home/kurumi/codex/GNU_Agent-block-search/src/gnu_radio_web/api.py:196)只读取根会话。桥接层能够收到子会话事件，但聊天栏没有子会话历史与来源；Logs 中的临时事件可能显示 `tool_error`，不能替代持久、可定位的子 Agent 进度。此前“用户看不到内部失败”应具体理解为 Agent 聊天栏和阶段状态没有提供这些信息，而非所有日志渠道都没有错误。

Exa 的 401 是独立的搜索服务认证失败。本次服务进程确实继承了 `EXA_API_KEY`，没有首尾空白或包裹引号，因此不能归因于未导出环境变量或未继承密钥。现有证据只能证明 Exa 拒绝该凭据，不能判定是错误、失效或其他账户状态，也不能把模型 API Key 与 Exa Key 视为同一配置。

## 修复方向

优先统一工具契约并保留原始错误，补充模型容量配置与阶段级失败退出；之后减少重复证据读取，统一硬件身份、动态端口和执行能力的检查结果。进一步增加提示词不能替代这些程序约束。

证据：[运行时源码片段](/home/kurumi/codex/GNU_Agent-block-search/.cache/gnu-radio-agent/audits/task-bd5dfcc33a8dacde/runtime-source.json)、[工具契约对比](/home/kurumi/codex/GNU_Agent-block-search/.cache/gnu-radio-agent/audits/task-bd5dfcc33a8dacde/tool-contract-diagnostic.json)、[离线文档诊断](/home/kurumi/codex/GNU_Agent-block-search/.cache/gnu-radio-agent/audits/task-bd5dfcc33a8dacde/payload-diagnostic.json)、[上一轮跟踪记录](/home/kurumi/codex/GNU_Agent-block-search/docs/2026-10-14-cnr-task-audit.md)。
