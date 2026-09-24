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
                                          GRC 对象模型 → .grc
                                                     │
                                     Simulation Analyst → grcc + 隔离运行/测量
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
GRA_TASK_ID=task-0123456789abcdef  # 换成实际 OpenCode 回执中的 task_id
GRA_STATE_DIR=".cache/gnu-radio-agent/runs/$GRA_TASK_ID"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review context --state-dir "$GRA_STATE_DIR"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review status --state-dir "$GRA_STATE_DIR"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review get --state-dir "$GRA_STATE_DIR"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_review resolve --state-dir "$GRA_STATE_DIR"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_grc \
  --state-dir "$GRA_STATE_DIR" --task-id "$GRA_TASK_ID"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_simulation run \
  --state-dir "$GRA_STATE_DIR" --task-id "$GRA_TASK_ID"
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_simulation get \
  --state-dir "$GRA_STATE_DIR" --task-id "$GRA_TASK_ID"
```

OpenCode 将一个主会话视为一个 GNU Radio 任务，并生成 `task-<hash>`；权威产物位于：

- `.cache/gnu-radio-agent/runs/task-<hash>/flowgraph-ir.json`
- `.cache/gnu-radio-agent/runs/task-<hash>/dsp-review.json`
- `.cache/gnu-radio-agent/runs/task-<hash>/reviewer-clearance.json`

Planner 把该 `task_id` 传给 Reviewer，因此子会话读取同一任务目录；不同主会话即使产生
相同 IR 哈希，也不会复用彼此的 Review。Block Index 和环境快照仍是共享的只读事实层。
Review 和 IR 的 Python CLI 省略 `--state-dir` 时仍兼容旧顶层缓存；GRC 入口则要求显式
`--state-dir` 和匹配的 `--task-id`。
继续同一个 OpenCode 会话会继续同一任务状态；启动新的 OpenCode 会话会得到新的任务目录。
生成器只接受能通过 Clearance Resolver 的任务状态，默认写入
`<state-dir>/generated/<IR ID>/<task-id>.grc`。文件名与 GRC 内部 ID 均绑定对话任务 ID；
不同获批 IR 分目录保存。它使用安装的 GRC 对象模型构造、保存并重载流图；此步不运行
`grcc`，也不仿真。

仿真执行器会重新解析 Clearance 和精确 IR，核对 `.grc` 的可执行内容，编译后在
Bubblewrap 禁网沙箱中运行。当前安全边界只接收无硬件绑定、文件输入且输出路径位于
`/tmp` 的离线流图；运行时 `/tmp` 映射到任务私有目录，不覆盖宿主机同名文件。
证据保存于 `<state-dir>/simulations/<IR ID>/<run-id>/report.json`，并绑定输入、GRC、
输出哈希及日志。`executed` 只表示编译和有限运行完成、输出存在；DSP 正确性仍需
依据独立测试信号或用户事实判断。
Simulation Analyst 根据运行证据返回 `release`、`revise` 或 `blocked`：成功分支
放行离线仿真结果，只有可归因于流图的失败才回到 Planner 重新设计。Planner 对已保存
报告执行 `simulation_get` 身份校验，不把成功流图再次送入设计循环。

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
任务状态 ID 由 `.opencode/lib/task-state.ts` 对主会话 ID 做 SHA-256 截断后生成，不由
Agent 自由命名。

Agent 和系统产物的契约位于 `src/gnu_radio_artifact_schema/schemas/`：

- `flowgraph-ir-v1.schema.json`：Planner 直接生成的正式流图；
- `dsp-review-v1.schema.json`：Reviewer 咨询性审查；
- `reviewer-clearance-v1.schema.json`：系统生成的薄许可清单，只引用精确 IR 和 Review。
