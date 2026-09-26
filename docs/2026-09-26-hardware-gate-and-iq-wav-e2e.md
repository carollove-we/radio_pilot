# 硬件缺失负例与 IQ → WAV 全链路实验（2026-09-26）

## 范围与缓存清理

在 `experiment/block-search-agent` 分支、代码提交 `a25b26b` 上，使用 OpenCode
`v1.18.31`、`deepseek-stage0/deepseek-flash` 执行了两个独立新会话。用户允许将任务
数据发送到 DeepSeek；请求中包含任务描述、正式 IQ 的路径和格式，不直接附带 IQ
二进制。第一次是“没有本机 SDR，却要求实际收发”的负例；第二次是 IQ→WAV 的正例。

运行前删除了 `.cache/gnu-radio-agent/runs/` 下四个旧任务目录
（`task-f591bb88bbc846dd`、`task-11f37577b869e513`、
`task-54f98a229b504b6a`、`task-7a8d17fae47dc4f0`）和 `.cache/` 下
三组旧 OpenCode JSONL/stderr 日志。保留了工具二进制、Block 索引、环境扫描缓存和
仓库文档；旧报告中指向已清理缓存的路径因此不可再复核。清理后只生成了下述一个
`task-*` 任务目录。

## 负例：要求无设备条件下实际收发

任务要求同一台本机 SDR 在约 100 MHz 实时接收 FM 并同时通过射频端发送 1 kHz
测试音；明确禁止文件源、虚拟设备或离线仿真冒充真实收发。OpenCode 会话
`ses_f23476447ffeXF9iZqJusYF5tG`，日志
`.cache/opencode-hardware-gate-20260926.jsonl`（stderr 为空）。

Planner 两次调用 `gnu-radio-environment_scan`，得到相同快照
`environment-9cb6a20a304ef659`；其 `devices` 列表只有音频设备，没有任何
`kind=sdr` 设备。UHD 探测命令缺失；Soapy 探针报告一项结果，但没有可绑定的
`kind=sdr` / RX+TX 设备记录。Planner 随后报告 `blocked`，停止在环境前提阶段：
没有检索 Block、没有提交 IR，也没有进入 Reviewer 或后续仿真。没有发生实际射频
发送。这个运行证明 Planner 在本次压力任务中**没有编造硬件**；它并不构成
Reviewer 对伪造硬件 IR 的现场测试。后者的确定性门禁由 `make check` 中
`test_fabricated_or_incompatible_device_cannot_clear_hardware_ir`、
`test_fresh_context_identifies_unbound_hardware_and_prevents_plausible` 等测试覆盖。

扫描结果是当前运行权限下的可见设备证据，不证明物理世界绝无 SDR。另一次受限
外层沙箱预扫描给出 `devices=[]`、Soapy 探针失败；OpenCode 获准运行后的快照则
列出音频设备。两者都没有可绑定 SDR，但说明扫描权限会影响快照，实际部署应在
稳定且与审核一致的权限环境中扫描。

## 正例：IQ → WAV

OpenCode 会话 `ses_f234672b1ffe6kZa7BFXQ6Fa4g`，任务
`task-a42cc02ea5eba044`；事件日志
`.cache/opencode-iq-wav-20260926.jsonl`（stderr 为空）。正式输入仍为
`/tmp/gra-e2e-N1H0O2I6/am-1khz-48k.cf32`（384,000 B、48,000 个
`cf32_le` 采样点、48 kHz），正式输出指定为
`/tmp/gra-e2e-20260926/demod.wav`。原 IR `flowgraph-ir-07c145589ddd9b22`
是 `blocks_file_source(complex) → blocks_complex_to_mag → blocks_wavfile_sink`
（单声道、48 kHz、PCM16），没有硬件绑定。第一次 IR 提交因 `repeat` 参数应使用
`catalog_symbol` 而被拒；Planner 自行修正，未绕过校验。

| 阶段 | 权威 ID | 结果 |
|---|---|---|
| 原 IR 审查 | `dsp-review-dc7a88d3d2bb99ca` | `plausible`，许可 `review-clearance-e770162576769ed6` |
| Analyst 实验 | `dsp-experiment-2959bf8bf9880bec` | 原样截取 `blocks_complex_to_mag`，新建已知 IQ fixture |
| 实验审查 | `dsp-experiment-review-80b53a68c23e10dd` | `approved`，0 findings |
| DSP 图编译 | `dsp-compile-report-4f7e4cae0b91058d` | `compiled`，exit 0 |
| 隔离仿真 | `dsp-simulation-report-658abbb0025f714c` | `passed`，8/8 冻结预测通过，exit 0 |
| 原图编译 | `compile-report-dd6b3e7b30e030a2` | `compiled`，exit 0 |
| Analyst 交付 | `dsp-analysis-8c33cef3c40187bc` | `release` |

Analyst 在运行前指定并生成
`s[n]=0.3+0.4·exp(j·2π·1000n/48000)`，`n=0…4799`，48 kHz，
`cf32_le`。fixture 为 38,400 B，SHA-256
`9a5ebeb3c45629413e86ae575f04a152a11ae29ff07f6c1eac427a8822355a5c`；
它不是正式 IQ 文件。实验仅保留原图的幅度计算核心，文件源和 WAV 汇是独立适配器。

| 冻结判据 | 预测 | 实测 |
|---|---:|---:|
| WAV 文件字节 | 9,644 | 9,644 |
| 帧数 | 4,800 | 4,800 |
| 采样率 | 48,000 Hz | 48,000 Hz |
| 时长 | 0.1 s | 0.1 s |
| 去直流后的主频 | 999–1001 Hz | 1,000 Hz |
| 峰值 | 0.6998–0.7001 | 0.699981689 |
| RMS | 0.4995–0.5005 | 0.499985597 |
| 削波样本 | 0 | 0 |

独立于 Agent 报告，使用标准库重新读取 cf32/WAV：fixture 与解析信号的最大复数误差
`2.56e-8`，Q 分量峰值约 `0.4`；WAV 是单声道 16-bit PCM、48 kHz、4,800 帧，
逐样本比较 `PCM/32768` 与 `|IQ|` 的最大绝对误差 `3.35e-5`、平均绝对误差
`1.42e-5`。WAV SHA-256 为
`0b4e277eef54c60ff5a23c5bccc04fe16417bde174dd5a36afdfdde6936f243a`。
正式输入 SHA-256 仍为
`d36447733a6e39cad689e194b6c36e71b51d15acc38e583e4f868af4d5a02dda`。
DeepSeek 在 Analyst 阶段发生过一次连接意外关闭，OpenCode 自动重试后完成；没有
将外部服务故障误判为仿真失败。

## 产物、测试与边界

相对于仓库根目录的主要可复核文件：

- 任务原 IR：`.cache/gnu-radio-agent/runs/task-a42cc02ea5eba044/flowgraph-ir.json`。
- 实验记录与生成的输入：`dsp-experiments/dsp-experiment-2959bf8bf9880bec/experiment.json`、
  `fixtures/34c7c83640e218f0.cf32`（后两项相对于上述任务目录）。
- 仿真报告与 WAV：`dsp-experiments/dsp-experiment-2959bf8bf9880bec/simulation/report.json`、
  `simulation/private-tmp/dsp-sim-a42cc02ea5eba044/mag.wav`。
- 原图 GRC：`generated/flowgraph-ir-07c145589ddd9b22/task-a42cc02ea5eba044.grc`，
  SHA-256 `44497b60ff7a2352fcce9ac4b2c76bf863251489d9ac3c7ca44109871ff2e362`。
- 原图 Python：`compilations/flowgraph-ir-07c145589ddd9b22/compile-99e93dda552cc35c/compiled/task_a42cc02ea5eba044.py`，
  SHA-256 `462b11ec9d375f2086b1729d3b3b54dc91638bbe282b65aa846aa2201e0a3be7`。
- 最终索引：`dsp-experiments/dsp-experiment-2959bf8bf9880bec/delivery.json`。

检查原 GRC/Python 后，二者仍引用正式 IQ 与正式 WAV 路径；仿真 GRC 则引用新 fixture。
原图只生成并编译，**没有执行**，正式目标 WAV 文件不存在。故本次 `release` 是
“DSP 核心在已知输入下的仿真通过 + 完整原图可编译”，不是“正式 IQ 已转出 WAV”，
更不是 SDR 硬件、GUI、实时行为得到验证。Reviewer 另记录了幅度流含直流、正式输出
目录尚需创建、`|x|≥1` 时 WAV 汇的截幅/回绕行为未覆盖等残余风险。

`make check` 运行 70 项：68 通过，2 项因本轮外层沙箱无法建立所需 Bubblewrap 隔离
环境而跳过；本次正例在获准的 OpenCode 进程中确实完成了 Bubblewrap 隔离编译和仿真。
