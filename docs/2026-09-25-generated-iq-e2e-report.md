# Analyst 生成 IQ → WAV 全流程测试报告（2026-09-25）

> 归档说明（2026-09-26）：应用户要求，旧任务缓存与 OpenCode 事件日志已删除。
> 本文的历史结论保留，但下列 `.cache/` 产物路径现在已不可访问；新一轮可复核运行见
> [`2026-09-26-hardware-gate-and-iq-wav-e2e.md`](2026-09-26-hardware-gate-and-iq-wav-e2e.md)。

## 结论与边界

在 `experiment/block-search-agent` 分支、提交 `fd053fd` 上，使用 OpenCode
`v1.18.31` 和 DeepSeek 完成了一次新的多 Agent 全流程。最终交付路由为
`release`：原 IR 经第一次 Reviewer 许可；Analyst 截取 DSP 核心、主动声明并生成
确定性 IQ、冻结预测；第二次 Reviewer 批准实验；仿真图编译、隔离运行，9 项预测全部
通过；最后原 IR 生成 GRC 并编译出 Python。用户已允许向 DeepSeek 发送本任务数据。

这是**仿真核心的真实执行**，但原始完整流图在当前协议下**只编译、不执行**。
仿真 WAV 来自 Analyst 新生成的 IQ，不是原始 IR 所引用的 IQ；原始目标
`/tmp/gra-e2e-generated-20260925/demod.wav` 未生成。结论不涵盖原始 IQ 的解调
结果、SDR 硬件、GUI 或实时链路。

OpenCode 会话 `ses_f27aaec6effeTDAoPWgCqYptxR`，任务
`task-54f98a229b504b6a`；GNU Radio Companion `3.10.9.2`。

## 设计、审查和执行

原 IR `flowgraph-ir-e1401311581375cb` 是
`blocks_file_source(complex) → blocks_complex_to_mag → blocks_wavfile_sink`
，采样率 48 kHz，目标为单声道 PCM16 WAV。正式输入保持为
`/tmp/gra-e2e-N1H0O2I6/am-1khz-48k.cf32`，正式输出保持为上述目标路径。
这场 Agent 测试没有从正式 IQ 的路径、文件名或哈希推测波形及预期输出。

| 阶段 | 产物 ID | 结果 |
|---|---|---|
| 原 IR 审查 | `dsp-review-ff83fc942d406253` | `plausible`；许可 `review-clearance-eab03faa2b1af5f3` |
| Analyst 实验 | `dsp-experiment-4371ff6bafc56989` | 只截取 `blocks_complex_to_mag`，文件源和 WAV 汇改为仿真适配器 |
| 独立第二次审查 | `dsp-experiment-review-6698a77ed8d3b3b4` | `approved`，无发现项 |
| 仿真图编译 | `dsp-compile-report-4ed4d18c473f9a66` | `compiled`，退出码 0 |
| 仿真运行 | `dsp-simulation-report-f1356f73b6d88faa` | `passed`，退出码 0，未超时 |
| 原图编译 | `compile-report-dc1ea2c595e5c681` | `compiled`，退出码 0 |
| Analyst 交付 | `dsp-analysis-46e6280a70ec3aa6` | `release` |

Analyst 在实验提交前定义测试向量
`s[n] = 0.6 + 0.3 exp(j·2π·1000n/48000)`，48 kHz、48,000 个
`cf32_le` 样本。它的 Q 分量非零，能够区分复数幅度 `|s|` 与只取实部。
冻结的仿真输入位于本任务 `fixtures/b1ed2f72f6d00b95.cf32`，384,000 字节，
SHA-256 为 `3bd67b162205b4a4ecbd3c842f8024841dc2fcef81767f8f0e7e272e81d1f00d`。
运行报告 `inputs[0].path` 与该 fixture 路径一致，不是正式 IQ 路径。

| 冻结判据 | 预测区间 | 实测 |
|---|---:|---:|
| WAV 帧数 | 48,000 | 48,000 |
| 采样率 | 48,000 Hz | 48,000 Hz |
| 时长 | 0.999–1.001 s | 1.000 s |
| 文件大小 | 96,044 B | 96,044 B |
| 去均值后的主频 | 999–1001 Hz | 1,000 Hz |
| 峰值 | 0.895–0.905 | 0.89996338 |
| RMS | 0.665–0.677 | 0.67079911 |
| 均值（保留 DC） | 0.634–0.642 | 0.63810730 |
| 削波样本数 | 0 | 0 |

仿真 WAV 的 SHA-256 为
`c77802e88a8e2ab15c545e805cb9b7c785be8c9830f88d88e2e6c80cc2ee9c6b`。
独立读取 fixture 与 WAV，逐样本比较 `WAV_PCM/32768` 和 `abs(I+jQ)`：最大
绝对误差 `3.9935e-05`，平均绝对误差 `1.9879e-05`；WAV 确为 48 kHz、单声道、
16-bit PCM、48,000 帧。独立复核 fixture 的 Q 峰值约 0.3。

原图 GRC 与 Python 的 SHA-256 分别为
`480aba4d921e7b1f59bc9f3ce1e98d3f51b134a02cf0916f59fb5804de3592f3`
和 `487fbe8eadee43c51d55b82fb5c831dc27b4979066519e7f295f272c1e3ce89c`。
检查文件内容，二者均仍引用正式 IQ/正式 WAV 路径；仿真 GRC 则只引用 task-private
fixture/仿真 WAV 路径。原始 IQ 的 SHA-256 在测试前后均为
`d36447733a6e39cad689e194b6c36e71b51d15acc38e583e4f868af4d5a02dda`。

## 可复核产物

以下路径相对于仓库根目录，均在被 Git 忽略的 `.cache/` 下，保留在当前机器：

- OpenCode 事件与 stderr：`.cache/opencode-e2e-generated-iq-20260925.jsonl`、`.cache/opencode-e2e-generated-iq-20260925.stderr`（stderr 为 0 字节）。
- 任务记录：`.cache/gnu-radio-agent/runs/task-54f98a229b504b6a/`。
- 冻结实验与 fixture：`dsp-experiments/dsp-experiment-4371ff6bafc56989/experiment.json`、`fixtures/b1ed2f72f6d00b95.cf32`（相对于上述任务记录）。
- 仿真权威报告及 WAV：`dsp-experiments/dsp-experiment-4371ff6bafc56989/simulation/report.json`、`simulation/private-tmp/gra-dsp-sim-task-54f98a229b504b6a/demod.wav`。
- 原图 GRC：`generated/flowgraph-ir-e1401311581375cb/task-54f98a229b504b6a.grc`。
- 原图 Python：`compilations/flowgraph-ir-e1401311581375cb/compile-055546192c54bbbb/compiled/task_54f98a229b504b6a.py`。
- 交付索引：`dsp-experiments/dsp-experiment-4371ff6bafc56989/delivery.json`。

编译日志出现 GNU Radio 的“无流控，可加 Throttle”提示；它没有阻止有限文件输入
的仿真运行。本场只证明已审查 DSP 核心在这组确定性输入上的实现与冻结预测一致，
不能将其外推为任意输入都满足需求，也不能把原图编译通过说成原图运行或硬件验证。
