# task-908e533466ca4214 日志与 Markdown 渲染

## 工具调用归因

只读检查 OpenCode 根会话 `ses_e9294fd7dffeWXnc8YnE8vJaH2` 和三个子会话，共 60 次工具调用、5 次失败。原生 task 的四次委派全部成功，没有重现此前 task 工具契约被覆盖的问题。下面时间均为北京时间 2026-10-24，采用工具运行时校验完成时间，而非流式参数开始生成时间。

| 时间 | 工具 | 实际原因与后续 |
| --- | --- | --- |
| 18:25:09 | flowgraph-ir_emit | File Source 的 type 是目录 enum，模型用了 literal/string/complex。必须使用 `{kind: "catalog_symbol", value: "complex"}`。外层 `{document: ...}` 和 JSON 格式正确。 |
| 18:25:17 | flowgraph-ir_emit | 修正 type 后，下一个失败是 repeat。安装目录将它定义为 enum，options 为字符串 `True`／`False`，不能使用 literal/boolean/false；应使用 catalog_symbol/`False`。WAV sink 的 append 也属于同类参数。 |
| 18:25:25 | flowgraph-ir_emit | format 使用了 `blocks.FORMAT_WAV`，这是 option_attributes.val 中的 Python 生成值，目录 options 的实际键是 `FORMAT_WAV`。位深同理，应传 `FORMAT_PCM_16`。18:25:34 的第四次提交成功，IR 为 `flowgraph-ir-f6a93dd3faa1fcb2`。 |
| 18:26:38 | context_read | Reviewer 读取安装版对应的上游 wavfile_sink/file_source 实现后，external_evidence 增加，context_id 因证据内容变化而更新。`reread=true` 不会让旧 ID 代表新证据；错误返回 current_context_id/retry_with，随后使用新 ID 成功。这是版本门禁生效。 |
| 18:30:08 | dsp-experiment_submit | 实验引用了转换请求和三条澄清，却没有引用仍在有效 TaskSpec 中的开场 `hello`。后端要求首条和末条有效需求消息及全部已回答澄清都有来源引用；模型补上 hello 的来源后，18:30:32 提交成功。 |

前两类 IR 失败并非合法布尔参数被错误拒绝：本机描述回包明确声明 type／repeat／append 为 enum。第三类是目录键与生成代码常量混淆。校验遇到首个错误即返回，因此只修一个参数会继续暴露下一个问题；提交前应对所有 enum 一起核对 kind 与 options，而不是照抄生成模板中的 Python 表达式。

`hello` 的保留原因是 Planner 两次 workflow_update_requirements 都没有填写 superseded_sources。source_message_ids 表示本次加入的可信来源，不会替换当前需求列表；因此当前 messages 仍为 `[hello, 转换请求]`。普通聊天转入设计时，Planner 应按实际意图显式退役完全无关的旧来源；不能用固定关键词自动删历史或放松可信来源校验。本次在临时 TaskSpec 副本中使用现有 superseded_sources 移出 hello，并更新实验引用的 task_spec_id，原失败文档即可通过 input_basis 校验，完整 conversation 仍保留 hello。更新真实需求会撤销相关审批，本次没有修改原任务。

工具拒绝随后都已恢复：两次独立评审成功，合成 fixture 的 15 条预测全部通过，原流图编译成功。Planner 在 18:36 的回复中说明当时尚未执行真实输入；后续 18:42:32 的 final-execution 记录表明实际转换已执行，退出码 0，输出 WAV 为双声道、16000 Hz、16-bit PCM、48000 帧（3 秒），没有削波。这两条记录处于不同时间，不能把旧回复当成最终执行状态。

## Markdown 适配

此前 Chat 把 assistant 文本作为一个 `<p>` 的普通字符串，AgentActivity 也把子 Agent 文本直接放入 `<p>`；没有 Markdown 解析器。CSS 的 pre-wrap 只能保留换行，无法生成标题、表格或代码结构。

新增共享 MessageMarkdown，接入 [react-markdown](https://github.com/remarkjs/react-markdown) 与 [remark-gfm](https://github.com/remarkjs/remark-gfm)，用于主对话及展开后的子 Agent 文本。支持 CommonMark 和 GFM 的标题、强调、嵌套列表、引用、代码、表格、任务列表、删除线、链接及脚注。用户输入与工具错误保留原始文本；隐藏的 synthetic 桥接提示仍不显示。未闭合的流式代码块可以随消息更新继续解析。

代码块和宽表格在容器内横向滚动，长路径可换行。收窄子 Agent 时间线的 CSS 选择器，避免时间线的无序号／滚动／flex 样式误作用到 Markdown 内部列表和段落。禁用原始 HTML，保留解析器默认 URL 过滤；被过滤的链接显示为文本，代码示例中的 HTML 仍正常显示。

## 验证

- 使用原始三份失败 IR 和最终成功 IR，通过生产 FlowgraphIrRecorder 只读重放，分别得到原错误和相同成功 IR ID。
- 使用原实验提交、有效 TaskSpec 和原 IR 重放 input_basis，原失败／补引用后的成功均可复现；另在临时副本中验证显式 superseded_sources 的替代方案。
- 前端完整回归 **76 项通过**（18 个文件），包含主对话／子 Agent 渲染集成，以及结构、GFM、流式内容、HTML 和 URL 处理；TypeScript／Vite 构建和差异检查通过。
- 实际浏览器打开原任务，确认历史回复的标题、表格、列表和代码块已渲染，长命令在代码框内部横向滚动；展开 Reviewer 后，Markdown 列表与时间线样式分离。截图为 `markdown-rendering.png`、`child-markdown-rendering.png`。本地服务已提供最新静态资源，已有页面刷新即可使用，无需重启 OpenCode。
- 原任务 115 个文件的哈希均未改变；API 状态仍为 completed，agent／runtime 均未运行，integrity_error 为空。
- 证据保存在本地 `outputs/task-908-tool-audit-20261024/`，原任务不重跑，不调用外部模型。
