# Block 搜索与 OpenCode Agent 实验

本实验不使用阶段 0 的 Scenario 白名单，也不生成或验证 Flowgraph IR。它只回答：

1. 当前 GNU Radio 安装提供了哪些 GRC Block；
2. 哪些 Block 与一段自然语言 DSP 需求相关；
3. 候选 Block 的端口、参数、来源和语义提示是什么。

## 独立组件

| 组件 | 输入 | 输出 | 独立验证方式 |
|---|---|---|---|
| `BlockScanner` | 一个或多个 GRC Block 目录 | 规范化记录和解析诊断 | fixture 目录扫描测试 |
| `BlockNormalizer` | 单个 `*.block.yml` 文档 | 稳定 Block 契约 | 固定 YAML 单元测试 |
| `SemanticEnricher` | Block 契约、可审阅语义词表 | concepts、别名和副作用提示 | 中英文查询测试 |
| `BlockIndex` | 扫描记录 | 内容寻址 JSON 快照 | 排序、过滤和快照测试 |
| OpenCode 工具 | JSON 参数 | CLI JSON 结果 | 安装 OpenCode 后的 Agent smoke test |

Fragment 和 Scenario 以后可以作为另一个检索源接入，但不参与本实验的 Block
准入。`config/block_semantics.yaml` 同样不是白名单，它只提供搜索概念、同义词和
中英文别名。搜索结果中的 `score` 是确定性检索分数，不是概率或模型置信度。

## CLI

建立本机索引：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search build-index
```

用自然语言和端口契约搜索：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search search \
  'FM 解调到音频' --input-type complex --output-type float
```

查看一个候选 Block 的完整契约：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search describe analog_quadrature_demod_cf
```

索引默认写入 `.cache/gnu-radio-blocks/index.json`，不提交到 Git。索引中的
`snapshot_id` 由 Block 内容和语义词表版本计算；Agent 报告候选时必须同时报告该
ID。`--refresh` 会重新扫描软件目录。本阶段不探测 SDR 设备。

扫描路径按“系统目录、`GRC_BLOCKS_PATH`、显式 `--block-dir`”依次覆盖；出现同名
Block 时会保留诊断，并以靠后的目录为准。`parameters_without_default` 只陈述 YAML
中没有显式默认值，不等于这些参数都必须向用户提问。

## OpenCode

选择 OpenCode 是因为项目级自定义工具可以直接调用上述 Python JSON 接口，同时可
禁用 shell、写文件和网络等无关工具。仓库包含：

- `.opencode/tools/gnu-radio-blocks.ts`：`search` 和 `describe` 两个工具；
- `.opencode/agents/gnu-radio-block-planner.md`：只负责 Block 发现的主 Agent；
- `opencode.json`：默认启用该 Agent，并拒绝无关工具。

本实验已下载并校验 OpenCode `v1.18.31`，二进制仅放在被 Git 忽略的
`.cache/tools/opencode-v1.18.31/opencode`，不修改系统安装。项目配置通过
`DEEPSEEK_API_KEY` 读取密钥，并固定使用 `deepseek-stage0/deepseek-flash`；密钥不写入
仓库或 Agent 输出。启动方式：

```bash
export DEEPSEEK_API_KEY='...'
.cache/tools/opencode-v1.18.31/opencode
```

首次搜索会自动建立索引。OpenCode 的本地服务烟雾测试已确认项目配置、主 Agent 和
TypeScript 适配器能够加载，并注册工具 `gnu-radio-blocks_search` 与
`gnu-radio-blocks_describe`。该检查不调用模型；只有实际发出 Agent 请求时才会访问
DeepSeek API 并产生相应费用。
