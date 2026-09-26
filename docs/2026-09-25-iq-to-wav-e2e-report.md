# IQ → WAV 全链路离线测试报告（2026-09-25）

> 归档说明（2026-09-26）：应用户要求，旧任务缓存与 OpenCode 事件日志已删除。
> 本文的历史结论保留，但下列 `.cache/` 产物路径现在已不可访问；新一轮可复核运行见
> [`2026-09-26-hardware-gate-and-iq-wav-e2e.md`](2026-09-26-hardware-gate-and-iq-wav-e2e.md)。

> 后续设计修订：本报告记录的是**旧版外部 IQ 文件回放用例**，其输入不是 Analyst
> 主动声明并生成的已知 fixture。当前 `dsp-experiment/v1` 提交门禁已改为强制生成
> 输入，因此本报告不能作为新版“Analyst 生成信号 → 仿真”的通过证据；下文仅保留
> 当时实际运行的历史记录与可查证产物。

## 结论与范围

本次测试按新工作流完成，最终路由为 `release`：Planner 生成完整 IR，第一次 Reviewer
审查；Analyst 从获批 IR 原样截取 DSP 核心、冻结输入和解析预测，第二次 Reviewer 审查；
仿真图生成、编译、隔离运行，全部九项预测通过；最后生成并编译原 IR 的完整 GRC/Python。
实际生成了 IQ→WAV 的**仿真输出**。原图 Python 在当前协议中只编译、不执行；本结论不
覆盖 SDR 硬件、GUI、实时调度或实际射频收发。

测试分支 `experiment/block-search-agent`，开始时的代码提交 `ccd29af`，GNU Radio
`3.10.9.2`，OpenCode `v1.18.31`，模型经 `deepseek-stage0/deepseek-flash` 使用 DeepSeek。
用户已允许向 DeepSeek 发送本任务数据。Agent 收到 IQ 文件的路径、SHA-256、样本参数和
工具返回的文本元数据；IQ 二进制由本地测试运行器读取，本次命令未直接上传该文件。
会话 `ses_f27fbc78cffeCVAUMKJ6kml2s5`，任务 `task-11f37577b869e513`。

## 输入、设计与门禁

输入是 `/tmp/gra-e2e-N1H0O2I6/am-1khz-48k.cf32`，384,000 字节，48,000 个小端
complex float32 样本，48 kHz，`I[n]=0.5+0.3 cos(2π1000n/48000)`、`Q[n]=0`。
运行器复核的 SHA-256 为
`d36447733a6e39cad689e194b6c36e71b51d15acc38e583e4f868af4d5a02dda`。

| 阶段 | 持久化 ID | 结果 |
|---|---|---|
| 原图 IR | `flowgraph-ir-c7f2b59fe362f246` | `blocks_file_source → blocks_complex_to_mag → blocks_wavfile_sink` |
| 原图审查 | `dsp-review-ba8fe9bde6ab6a30` | `plausible`；许可 `review-clearance-e84524390686228c` |
| 核心实验 | `dsp-experiment-f47f8d38c7979f47` | 核心仅 `blocks_complex_to_mag`；文件源、WAV 汇为独立适配器 |
| 第二次审查 | `dsp-experiment-review-3c2ca3a49864790b` | `approved` |
| 仿真图编译 | `dsp-compile-report-e5310cb9559d67b7` | `compiled`，退出码 0 |
| 仿真运行 | `dsp-simulation-report-fca97c7c0c4fd4ae` | `passed`，退出码 0，未超时 |
| 原图编译 | `compile-report-077c34c8dad98266` | `compiled`，退出码 0 |
| Analyst 交付 | `dsp-analysis-77fe67d38f6e12b8` | `release` |

第一次冻结实验 `dsp-experiment-1b31d217bd6717fb` 未被跳过：Reviewer 以
`dsp-experiment-review-2aaab053331a3195` 要求 Analyst 明确主频的 DC 排除方式、
`bytes` 的含义，并披露 `Q=0` 向量不能区分复数幅度与实部直通。Analyst 修订为上述
第二个实验并重新审查后才运行。过程中还发现 OpenCode 的一层子 Agent 深度限制：
Analyst 不能嵌套启动 Reviewer。初次尝试据实记录了 `blocked`，顶层 Planner 随后
启动独立 Reviewer 并恢复 Analyst；Agent 指令已改为固定采用这种顶层编排，避免把
等待审查误报为终态失败。原有第一次审查与第二次审查是不同的持久化产物。

## 结果与独立复核

| 指标 | 冻结预测 | 实测 |
|---|---:|---:|
| WAV 帧数 | 48,000 | 48,000 |
| 采样率 | 48,000 Hz | 48,000 Hz |
| 时长 | 0.999–1.001 s | 1.000 s |
| 主 AC 频率 | 995–1005 Hz | 1,000 Hz |
| 均值 | 0.498–0.502 | 0.49998538 |
| 峰值 | 0.795–0.805 | 0.79998779 |
| RMS | 0.540–0.547 | 0.54312442 |
| 削波样本 | 0 | 0 |
| 整个 WAV 文件大小 | 96,044 B | 96,044 B |

WAV 为 RIFF PCM16、单声道、48 kHz，SHA-256
`e6aeeec3e993bbd9d69027357eec507f01f41d0dfbbdd07ad19217625824ca68`。
独立读取 IQ 和 WAV 并逐样本比较 `WAV_PCM/32768` 与 `abs(I+jQ)`：最大绝对误差
`3.4869e-05`，平均绝对误差 `1.5255e-05`，符合 PCM16 量化/转换量级。
均值约 0.5 表明本测试没有去除预期 DC。仿真使用 Bubblewrap 私有 `/tmp`、禁网隔离；
输出未写到宿主的原图目标 `/tmp/gra-e2e-20260925/demod.wav`。

## 可查证产物

以下路径相对于仓库根目录，均在 `.cache/` 中、被 Git 忽略，保留在当前机器供复核：

- OpenCode 事件和错误流：`.cache/opencode-e2e-20260925.jsonl`、`.cache/opencode-e2e-20260925.stderr`。
- 权威仿真报告：`.cache/gnu-radio-agent/runs/task-11f37577b869e513/dsp-experiments/dsp-experiment-f47f8d38c7979f47/simulation/report.json`。
- 输出 WAV：`.cache/gnu-radio-agent/runs/task-11f37577b869e513/dsp-experiments/dsp-experiment-f47f8d38c7979f47/simulation/private-tmp/dsp-analyst-task-11f37577b869e513/demod.wav`。
- 原图 GRC：`.cache/gnu-radio-agent/runs/task-11f37577b869e513/generated/flowgraph-ir-c7f2b59fe362f246/task-11f37577b869e513.grc`，SHA-256 `00181cd0ec8d547fd3b96021b28a845474b88ecfbc0cd2d8d1e4549f83f10e6c`。
- 原图 Python：`.cache/gnu-radio-agent/runs/task-11f37577b869e513/compilations/flowgraph-ir-c7f2b59fe362f246/compile-c504b534841d4ba8/compiled/task_11f37577b869e513.py`，SHA-256 `f99d9029d970e0a2a3dfe8f5b067be39c8fdeb2de2c58a0dbb4f6bfc22b36726`。
- 交付索引：`.cache/gnu-radio-agent/runs/task-11f37577b869e513/dsp-experiments/dsp-experiment-f47f8d38c7979f47/delivery.json`。

`make check`：62 项测试通过；其中 1 项真实 Bubblewrap 集成测试在默认外层沙箱中
因不能创建 network namespace 而跳过。本次端到端运行在授权环境中成功创建该
namespace，且实际执行了仿真，并非把跳过项当成通过。

## 限制与后续建议

1. 这份 IQ 的 `Q=0` 且 `I>0`，故 `abs(I+jQ)=I`。它验证了当前链路与 WAV 边界，
   不能单凭输出区分“真正取复数幅度”与“误接实部直通”。下一组应增加非零 Q 的确定性
   IQ 向量，并保持原 IR 不变，做更有辨识力的核心测试。
2. 修订实验的文字将频谱判据描述为去均值后的矩形窗 DFT，而实际运行器使用去均值后
   的 Hann 窗与 `rfft`。对本次整周期单频向量，两者主峰都在 1 kHz，故数值通过
   不受影响；但审查文本与测量实现不完全一致。已更新 Analyst、Reviewer 指令和
   框架文档中的测量定义。该指令改动尚未用一场全新会话从头复测。
3. 原图编译有“无流控/可加 Throttle”的 GNU Radio 警告；有限文件源会自行结束，
   本次隔离运行正常。原图 `.py` 未执行，宿主目标 WAV 未生成；如下一环节需要验证
   原图运行，应单独定义原图执行门禁，不能把编译成功视为硬件或完整运行通过。
