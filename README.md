# GNU Radio Open Agent Experiment

本分支让 Planner 直接产生正式 `flowgraph-ir/v1`，不再保留“宽松 Candidate IR → 程序
补全 → 正式 IR”的中间层。系统以本机事实作为 Agent 的检索上下文：

```text
已安装 *.block.yml ─> Block Snapshot ─┐
                                      ├─> Planner ─> 完整 Flowgraph IR
只读环境探测 ───────> Environment ────┘                    │
                                                 Reviewer <─┘
                                                     │
                                        reviewer-clearance/v1
                                                     │
                                             后续 GRC/仿真阶段
```

Planner 对每次设计和修订负责，并提交完整替代 IR，不提交 Patch。`FlowgraphIrRecorder`
不选择拓扑、不填默认值、不改参数，只做可由 Schema、Block Snapshot 和 Environment
Snapshot 直接证明的检查，然后原样持久化。Reviewer 独立审查这份精确 IR；只有返回
`plausible` 且不存在矛盾和待答问题时，确定性程序才生成 Reviewer 许可产物。该许可仅
表示可以进入必经仿真，并不表示已经编译或验证。

## 独立接口

```bash
# 完整单元测试
make check

# 扫描本机 GNU Radio Block 和只读环境
make block-index
make environment-scan

# 检索 Block
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search search \
  'WBFM 解调到音频' --input-type complex --output-type float
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_block_search describe analog_wfm_rcv

# 查看当前正式 IR 的冻结审查上下文和审查状态
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review context
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review status
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review get
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review resolve
```

默认权威产物为：

- `.cache/gnu-radio-agent/flowgraph-ir.json`
- `.cache/gnu-radio-agent/dsp-review.json`
- `.cache/gnu-radio-agent/reviewer-clearance.json`

详细组件边界见 [`docs/block-search-agent.md`](docs/block-search-agent.md)，工具到 Python
入口以及各 JSON 产物的连接见
[`docs/interfaces-and-artifacts.md`](docs/interfaces-and-artifacts.md)，总体路线见
[`gnu-radio-agent-technical-roadmap.md`](gnu-radio-agent-technical-roadmap.md)。

## OpenCode + DeepSeek

OpenCode `v1.18.31` 的本地二进制位于被忽略的
`.cache/tools/opencode-v1.18.31/opencode`。密钥只从环境变量读取：

```bash
export DEEPSEEK_API_KEY='...'
.cache/tools/opencode-v1.18.31/opencode
```

主 Agent 只能调用项目工具并启动 `dsp-reviewer`。Reviewer 只能读取冻结上下文、检索
Block 并提交审查报告；不能修改 IR、重扫环境、执行 shell、任意联网或操作射频硬件。

Agent 和系统产物的契约位于 `src/gnu_radio_artifact_schema/schemas/`：

- `flowgraph-ir-v1.schema.json`：Planner 直接生成的正式流图；
- `dsp-review-v1.schema.json`：Reviewer 咨询性审查；
- `reviewer-clearance-v1.schema.json`：系统生成的薄许可清单，只引用精确 IR 和 Review。
