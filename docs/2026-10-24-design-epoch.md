# 独立设计、模型交接与 epoch 验收

本轮在 `codex/design-scoped-experiments` 完成此前暂停的多设计、单 experiment 与前端重构。普通聊天只保存原始 conversation。Planner 根据上下文总结当前设计，通过工具提交 summary 与 requirements（id、归纳 text、可信 sources），不再要求逐字摘录或无条件累积消息。独立 Reviewer 对照引用原文检查交接与原图；后端校验结构和来源归属，不声称自动保证模型总结语义正确。

## 状态与过期请求

同一会话可创建多个随机 task_id，各自持久维护 task-epoch.json。有效需求或原图修改推进 epoch；恢复旧内容也推进。需求替换清除 IR、旧审批和当前实验，但保留任务计数器。切换设计及普通问答不修改 epoch。修改工具要求当前 expected_epoch，检查与写入在同一把任务锁内；需求更新、原图 CLI/Web 修改及实验替换共用运行 lease，实际执行期间不能替换它们；审批显式绑定 session_id/task_id/epoch，最终 runner 也核对指定任务的 epoch。

回归覆盖需求与 IR 的 A→B→A（A/B 为同一任务的不同状态）：IR 内容哈希恢复原值后，旧 epoch 的 Web 修改仍被拒绝，旧 clearance 不能复用。需求恢复后 TaskSpec 的 requirements_epoch 不同，即使提供最新 TaskSpec ID，旧 expected_epoch 仍被拒绝。重建 IR 不会从 1 重新计数。不同任务的 epoch 独立，切换活动设计后可明确运行先前指定设计。

实验有独立递增代次，参与 experiment_id 计算。实验内容 A→B→A 不恢复旧 experiment_id，旧二审与旧修改请求均不可复用。它不推进原图任务 epoch，因此修订实验方法不无端撤销已批准原图。

## 单份完整实验与 UI

新设计只提交一份 dsp-experiment/v3：完整 simulation_flowgraph、输入依据、生成夹具、测量程序及冻结预测。无 core 提交、文件、投影核验或单独核心审查；新任务的旧 core 写入入口明确拒绝。完整实验二审负责判断实验与获批原图的功能覆盖、替换、输入代表性和测量依据。图只在交接 document 中保存一份，运行资产路径按需派生。

Experiment 页面使用只读 Canvas 显示所有模拟节点、连线，右侧合并仿真预测和实测值。禁用拖动、连接、删除和切换编辑模式，保留缩放/平移。修复首次图因任务 epoch 已为 2 而误报审批失效；窄屏结果移到下方，保留可读性。设计选择器只切换明确 task_id。

浏览器验收使用隔离服务 8012：三个完整节点、两条边、零可拖动节点，无编辑切换按钮；设计 B 无 IR/实验时不展示设计 A 的结果。切回 A 后图与结果恢复。800px 视口无页面横向溢出，结果保持可见。桌面截图在本地 `outputs/design-epoch-20261024/experiment-desktop.jpg`，生产前端和原运行服务未覆盖。

## 软件实验与复现

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -v
cd frontend
pnpm test
pnpm exec tsc -b
pnpm exec vite build --outDir ../.cache/design-scoped-preview/dist
```

独立 GNU Radio 软件验收：

```bash
PYTHONPATH=src .venv/bin/python scripts/run_design_epoch_experiment.py \
  --output outputs/design-epoch-<new-run>
```

此脚本用确定性可信会话/审查夹具，GNU Radio 编译、输入生成、测量、仿真及最终原图执行均为真实过程；不替代模型语义验收。实验预测 frames=128、mean=0.25 均通过；选择另一设计后明确执行原设计，输出 9,600 个 WAV 样本，逐样本最大误差 3.48664e-5，小于 2/32768。需求 ABA 的过期写入被拒绝；另一任务 epoch 从 1 推进到 3，已完成任务仍为 2。报告保存在本地 `outputs/design-epoch-20261024/report.json`。

真实 OpenCode 1.18.31 + 本地确定性模型服务验证 hello/解释不建或修改 TaskSpec，创建两份设计、最新需求全量替换、切换设计保持交接、原生 task schema 未被覆盖。可复现命令：`PYTHONPATH=src .venv/bin/python scripts/verify_workflow_host.py`。

真实 DeepSeek 实验使用独立 Git/XDG/任务目录，只传实验说明、工作流上下文和工具结果，不使用硬件。首轮因隔离配置漏拷贝以及新需求引用错误提示仍取旧字段而失败；宿主重复失败守卫正常停止，无实验审批或执行。修复错误返回并补充未知/缺失引用回归后，使用完整隔离配置重新验收；保留首轮日志，不清除守卫、不代填模型实验或审核产物。

## 最终结果

- 后端全量 349 项通过，159.707 秒；前端 19 文件、79 项通过。TypeScript、隔离 Vite 构建、skill 校验、Ruff E9/F、git diff --check 通过。
- 真实模型设计 task-7ee563bcdf937ec4，根会话 ses_e91d80b8cffe2965jAgnrp0pyI，任务 epoch=2，最终阶段 release。Planner 通过工具产出归纳文字与来源引用，未生成 core 文件。
- 独立原审查 dsp-review-790d7ad8840184fd；另一 Reviewer 的实验审查 dsp-experiment-review-9e745d0d413839ee。实际阅读凭据来自不同子会话，均与当前证据匹配。
- 实验 dsp-experiment-c23b68d3ce7621d7 包含对称余弦和带偏置余弦两条完整链；18/18 预测通过，覆盖正负值、AC/DC 增益、长度和逐样本残差；之后才编译原图并获得 Analyst 放行。
- 验收脚本独立运行正式原图，2,048 个 float32 输出与 y=2x 逐字节一致，最大误差 0。正式输入 SHA-256 6d7cf29cac13ce20dc94469771826e5a1ea4a4fb10152dcdd532b500d9f518ca；输出 SHA-256 1daaf8dd1fdaa04dc31b28425475f30b107d360f40299eb18dfc192a5e4a65fa。
- 本地完整报告、输入输出、模型事件和审核凭据保存在 outputs/design-epoch-20261024/real-model/；均为软件实验，没有启动硬件。旧 task-908 的 115 份原始文件哈希保持不变，用户 opencode.json 未纳入本次修改或提交。

隔离宿主的 src 使用符号链接，验收须保留与 Agent 相同的 GRA_ROOT 和 PYTHONPATH=$GRA_ROOT/src；改用链接目标的模块路径会改变已审查 execution_dependencies 中的 worker 路径，门禁正确要求重新审查。保持原路径后核验通过，未改写任何阅读凭据或审批。

本轮没有重启或部署生产服务。OpenCode TypeScript 插件更新需完整重启现有 OpenCode 进程才生效；新启动的隔离 OpenCode 已实测。
