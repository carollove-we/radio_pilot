# GNU Radio Open Agent Experiment

这个实验分支不再携带阶段 0 的 Capability / Fragment / Scenario 白名单。它直接以
本机事实作为 Agent 的检索上下文：

```text
已安装 *.block.yml ──> 语义 Block 索引 ─┐
                                        ├─> OpenCode + DeepSeek ─> 候选中间 IR
只读 SDR / 音频探测 ─> 环境快照 ────────┘
```

当前边界止于 `gnu-radio-candidate-ir/v0` 候选 IR。记录器只确认快照身份、Block 引用
存在且节点 ID 不重复；端口、类型、采样率、参数、连通性、编译和运行安全验证尚未实现。

## 独立接口

```bash
# 单元测试
make check

# 实际扫描本机 GNU Radio Block
make block-index

# 实际只读扫描 GNU Radio、SDR 与音频硬件
make environment-scan

# 搜索和检查 Block
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search search \
  'WBFM 解调到音频' --input-type complex --output-type float
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search describe analog_wfm_rcv
```

更完整的组件边界、OpenCode 配置和候选 IR 历程见
[`docs/block-search-agent.md`](docs/block-search-agent.md)。

## OpenCode + DeepSeek

OpenCode `v1.18.31` 的校验后本地二进制位于被忽略的
`.cache/tools/opencode-v1.18.31/opencode`。密钥仅从环境变量读取：

```bash
export DEEPSEEK_API_KEY='...'
.cache/tools/opencode-v1.18.31/opencode
```

默认 Agent 只能调用三个项目接口族：环境扫描、Block 搜索/描述、候选 IR 记录。它不能
执行 shell、修改源码、访问任意网络或操作射频硬件。
