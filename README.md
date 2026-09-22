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

当前边界止于 Planner/Reviewer 候选循环。Planner 每次修订都提交完整 Candidate，记录器
保留父 IR 和来源 Review；相同 Candidate 与快照状态不会重复送审。只有 Reviewer 返回
`plausible` 且没有矛盾和阻塞问题时，才产生
`reviewer-cleared-candidate/v1`，明确表示可交给后续仿真而非已经验证。

Planner 与 Reviewer 的结构化输出由仓库内 JSON Schema 约束。OpenCode 工具把同一份
Schema 转为模型可见的对象参数，Python 入口再次验证；Recorder 只继续负责当前快照、
Block 引用、跨产物 lineage、状态转换、内容 ID 和版本持久化，不能把 Schema 合法等同于
DSP 合法。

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

# Planner 使用：检查是否需要送审、读取当前状态的权威 Review
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review status
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review get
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
Reviewer 许可后的最终循环产物写入
`.cache/gnu-radio-agent/reviewer-cleared-candidate-ir.json`，状态为
`reviewer_cleared_for_simulation`；它仍未经过 GRC 生成、编译或仿真。

Agent 输出契约位于 `src/gnu_radio_artifact_schema/schemas/`：

- `gnu-radio-candidate-ir-v0.schema.json`：Planner Candidate draft；
- `dsp-review-v1.schema.json`：Reviewer advisory draft；
- `reviewer-cleared-candidate-v1.schema.json`：确定性程序生成的仿真交接产物。
