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
节点、连接、未决项、假设和验证状态。`CandidateIrRecorder` 只检查：

- 两个快照 ID 是当前实际快照；
- 所有 `block_id` 存在于当前 Block 索引；
- 节点 ID 非空且不重复。

结果默认保存到 `.cache/gnu-radio-agent/candidate-ir.json`，且明确列出尚未检查的端口、
类型、采样率、参数、连通性、运行安全等项目。因此它是后续 IR 设计和验证器的输入，
不是可运行流图。

## OpenCode

选择 OpenCode 是因为项目级自定义工具可以直接调用上述 Python JSON 接口，同时可
禁用 shell、写文件和任意网络等无关工具。仓库包含：

- `.opencode/tools/gnu-radio-blocks.ts`：`search` 和 `describe`；
- `.opencode/tools/gnu-radio-environment.ts`：只读环境扫描；
- `.opencode/tools/gnu-radio-candidate-ir.ts`：候选 IR 记录；
- `.opencode/agents/gnu-radio-block-planner.md`：环境发现和候选 IR 主 Agent；
- `opencode.json`：默认 DeepSeek 模型与最小工具权限。

OpenCode `v1.18.31` 的校验后二进制放在被 Git 忽略的
`.cache/tools/opencode-v1.18.31/opencode`。项目通过 `DEEPSEEK_API_KEY` 读取密钥，并
使用 `deepseek-stage0/deepseek-flash`；密钥不写入仓库或 Agent 输出。

```bash
export DEEPSEEK_API_KEY='...'
.cache/tools/opencode-v1.18.31/opencode
```

OpenCode 应注册 `gnu-radio-environment_scan`、`gnu-radio-blocks_search`、
`gnu-radio-blocks_describe` 和 `gnu-radio-candidate-ir_emit`。只有实际发出 Agent 请求
时才会访问 DeepSeek API 并产生相应费用。
