# GNU Radio Open Agent Experiment

这个实验分支不再携带阶段 0 的 Capability / Fragment / Scenario 白名单。它直接以
本机事实作为 Agent 的检索上下文：

```text
已安装 *.block.yml ──> 语义 Block 索引 ─┐
                                        ├─> Planner ─> 候选中间 IR
只读 SDR / 音频探测 ─> 环境快照 ────────┘                  │
                                             Reviewer <────┘
                                                 │
                                         咨询性对抗审查报告
```

当前边界止于 `gnu-radio-candidate-ir/v0` 候选 IR 和 `dsp-review/v1` 咨询性审查。候选
记录器只确认快照身份、Block 引用存在且节点 ID 不重复；Reviewer 会独立寻找 DSP
反例和提出实验，但它也不能宣布验证通过。端口、类型、采样率、参数、连通性、编译和
运行安全验证尚未实现。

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

# 查看当前候选的冻结审查上下文
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review context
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

主 Agent 只能调用项目接口并且只能启动 `dsp-reviewer` 子智能体。Reviewer 只能读取
冻结审查上下文、搜索/描述 Block 并提交审查报告；不能重扫环境、修改候选、执行 shell、
写源码、任意联网或操作射频硬件。报告默认写入
`.cache/gnu-radio-agent/dsp-review.json`，状态固定为 `advisory_unvalidated`。
