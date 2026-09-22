# 环境扫描、Block 搜索与 OpenCode 候选 IR 实验

本实验不使用阶段 0 的 Scenario 白名单。它完成到候选中间 IR，但不做完整 Flowgraph
IR 验证。它回答：

1. 当前 GNU Radio 安装提供了哪些 GRC Block；
2. 当前只读探测实际发现了哪些 SDR 和音频设备；
3. 哪些 Block 与一段自然语言 DSP 需求相关；
4. 如何把真实快照、Block 选择和未决项记录成候选 IR。

## 独立组件

| 组件 | 输入 | 输出 | 独立验证方式 |
|---|---|---|---|
| `BlockScanner` | 一个或多个 GRC Block 目录 | 规范化记录和解析诊断 | fixture 目录扫描测试 |
| `BlockNormalizer` | 单个 `*.block.yml` 文档 | 稳定 Block 契约 | 固定 YAML 单元测试 |
| `SemanticEnricher` | Block 契约、可审阅语义词表 | concepts、别名和副作用提示 | 中英文查询测试 |
| `BlockIndex` | 扫描记录 | 内容寻址 JSON 快照 | 排序、过滤和快照测试 |
| `EnvironmentScanner` | 有界只读探测命令 | 隐私处理后的环境快照 | 注入假命令结果的单元测试 |
| `CandidateIrRecorder` | Agent JSON、两个真实快照 | 标记为未验证的候选 IR | 快照和 Block 引用测试 |
| `ReviewContextBuilder` | 当前候选、Block 和环境快照 | 冻结的最小审查上下文 | 内容身份、快照陈旧测试 |
| `DspReviewRecorder` | Reviewer JSON、冻结证据 | `advisory_unvalidated` 审查 | 结论枚举和禁止批准声明测试 |
| `ReviewArtifactStore` | Candidate 与快照状态 | 当前状态已有 Review 或需送审 | 状态复用测试 |
| `ReviewerClearanceRecorder` | `plausible` Review 与精确 Candidate | 仿真交接产物 | Review/状态身份测试 |
| OpenCode 工具 | JSON 参数 | CLI JSON 结果 | 本地工具注册与真实 Agent smoke test |

Fragment 和 Scenario 以后可以作为另一个检索源接入。当前分支已删除旧阶段 0 资产，
`config/block_semantics.yaml` 不是白名单，它只提供搜索概念、同义词和中英文别名。
搜索结果中的 `score` 是确定性检索分数，不是概率或模型置信度。

## Block 索引和搜索

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search build-index

PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search search \
  'FM 解调到音频' --input-type complex --output-type float

PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search describe \
  analog_quadrature_demod_cf
```

索引默认写入 `.cache/gnu-radio-blocks/index.json`，不提交到 Git。索引中的
`snapshot_id` 由 Block 内容和语义词表版本计算。`--refresh` 会重新扫描软件目录。
扫描路径按“系统目录、`GRC_BLOCKS_PATH`、显式 `--block-dir`”依次覆盖；出现同名
Block 时会保留诊断，并以靠后的目录为准。`parameters_without_default` 只陈述 YAML
中没有显式默认值，不等于这些参数都必须向用户提问。

## 环境扫描

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_environment scan
```

输出默认保存在 `.cache/gnu-radio-environment/snapshot.json`。扫描器只调用有界、只读的
`gnuradio-config-info`、`uhd_find_devices`、`SoapySDRUtil --find`、`arecord -l` 和
`aplay -l`；命令不存在、失败和超时都会写入 `probes`，不能被解释为“没有问题”。原始
硬件序列号不会进入快照，只保留 SHA-256 截断指纹。

## 候选 IR

Agent 产生 `gnu-radio-candidate-ir/v0`，包含意图、Block/环境快照 ID、硬件绑定、变量、
节点、连接、未决项、假设和验证状态。静态结构由
`src/gnu_radio_artifact_schema/schemas/gnu-radio-candidate-ir-v0.schema.json` 校验；Agent
不能提交系统拥有的 `artifact` 元数据。`CandidateIrRecorder` 再检查运行时关系：

- 两个快照 ID 是当前实际快照；
- 所有 `block_id` 存在于当前 Block 索引；
- 节点 ID 不重复；
- 修订 lineage 精确指向当前父 Candidate 和来源 Review，且候选内容确实改变。

结果默认保存到 `.cache/gnu-radio-agent/candidate-ir.json`，且明确列出尚未检查的端口、
类型、采样率、参数、连通性、运行安全等项目。因此它是后续 IR 设计和验证器的输入，
不是可运行流图。

## DSP Reviewer

Planner 记录候选后，只能通过 OpenCode 的 task 权限启动 `dsp-reviewer`。该子智能体运行在
独立会话，不接收 Planner 的隐藏推理；`gnu-radio-dsp-review_context` 从磁盘重新装配：

- 原始意图和完整候选 IR；
- 候选实际引用的 Block 记录；
- 当前环境快照；
- 候选、Block 和环境三者的内容/快照身份。

若候选在记录后被修改、引用了旧快照或 Block 已不存在，context 接口会失败关闭。
Reviewer 可以重新 `describe` 候选 Block，并用 `search` 寻找实质不同的替代方案，但无权
调用候选 IR 写入工具或环境重扫工具。

Reviewer 通过 `gnu-radio-dsp-review_submit` 输出 `dsp-review/v1`。结论只能是 `revise`、
`blocked` 或 `plausible`；其中 `plausible` 只表示尚未发现阻止进入必经仿真阶段的明确
反例。接口拒绝 `confidence`、`approved`、`validated` 和额外仿真实验要求，并将结果标记为
`advisory_unvalidated`。其静态契约由
`src/gnu_radio_artifact_schema/schemas/dsp-review-v1.schema.json` 校验；Recorder 仍负责
Candidate、Review state 和两个快照的动态绑定。报告默认保存到
`.cache/gnu-radio-agent/dsp-review.json`。

Planner 通过 `gnu-radio-dsp-review_status` 判断当前 Candidate/快照状态是否已审查，通过
`gnu-radio-dsp-review_get` 读取权威报告。`revise` 时 Planner 必须重新合成完整 Candidate，
并记录 `parent_ir_id`、`source_review_id` 和已处理 finding；只增加 lineage 而没有修改候选
内容会被拒绝。Candidate 与 Review 都按内容 ID 保存版本历史。

循环不限制次数，但状态不变时复用原 Review。只有 `plausible` 且 `contradictions`、
`questions` 均为空时，记录器才生成
`.cache/gnu-radio-agent/reviewer-cleared-candidate-ir.json`。该产物是 Planner 最终返回的
Reviewer 许可 IR，许可范围只到后续仿真入口。

## OpenCode

选择 OpenCode 是因为项目级自定义工具可以直接调用上述 Python JSON 接口，同时可
禁用 shell、写文件和任意网络等无关工具。仓库包含：

- `.opencode/tools/gnu-radio-blocks.ts`：`search` 和 `describe`；
- `.opencode/tools/gnu-radio-environment.ts`：只读环境扫描；
- `.opencode/tools/gnu-radio-candidate-ir.ts`：候选 IR 记录；
- `.opencode/tools/gnu-radio-dsp-review.ts`：冻结上下文读取和咨询性审查记录；
- `.opencode/lib/json-schema.ts`：把仓库 JSON Schema 的结构子集转换为模型可见 Zod 参数；
- `.opencode/agents/gnu-radio-block-planner.md`：环境发现和候选 IR 主 Agent；
- `.opencode/agents/dsp-reviewer.md`：独立对抗审查子 Agent；
- `opencode.json`：默认 DeepSeek 模型与最小工具权限。

OpenCode `v1.18.31` 的校验后二进制放在被 Git 忽略的
`.cache/tools/opencode-v1.18.31/opencode`。项目通过 `DEEPSEEK_API_KEY` 读取密钥，并
使用 `deepseek-stage0/deepseek-flash`；密钥不写入仓库或 Agent 输出。

```bash
export DEEPSEEK_API_KEY='...'
.cache/tools/opencode-v1.18.31/opencode
```

OpenCode 应注册 `gnu-radio-environment_scan`、`gnu-radio-blocks_search`、
`gnu-radio-blocks_describe`、`gnu-radio-candidate-ir_emit`、
`gnu-radio-dsp-review_context`、`gnu-radio-dsp-review_status`、
`gnu-radio-dsp-review_get` 和 `gnu-radio-dsp-review_submit`。只有实际发出 Agent
请求时才会访问 DeepSeek API 并产生相应费用。
