# 可信任务目标与当前 IR 门禁回归（2026-09-27）

## 改动与验证范围

OpenCode 插件从主会话实际用户消息记录内容寻址 `TaskSpec`，第一次 Reviewer 的
`request` 不再来自 Planner 编写的 IR `intent`。第一次 Review 与 Clearance 绑定
`task_spec_id`、当前 IR ID 和递增 epoch；原 IR 或用户消息改变时，当前审批/实验指针
失效，历史仍保留。Analyst 的 `generate`、`compile`、`run`、`finalize` 调用必须带入
当前 IR、实验、第二次审批的预期 ID。原图编译、旧原图 Runner 也核对当前许可。

`make check` 在本机可创建 Bubblewrap 网络命名空间的环境运行：**78 项全部通过，0
跳过、0 失败**。普通外层沙箱运行同一命令为 76 通过、2 跳过；因此本报告的完整
回归结论来自前者。新增/更新的负例覆盖用户目标变更、IR 变更、A→B→A 回到相同
IR、旧 Clearance 与实验重用、错误交接 ID、当前 IR 指针篡改及旧诊断入口。`git
diff --check` 通过。

## DeepSeek 真实全链路

用户许可向 DeepSeek 发送任务数据。使用 OpenCode `1.18.31`、
`deepseek-stage0/deepseek-flash` 的新会话 `ses_f1d5d07d4ffeyskdIEarg5cki4`
（任务 `task-4a9a04965b77e140`）。请求提供了正式 IQ 的路径、格式和 SHA-256，
没有把 IQ 二进制附在模型请求中。正式输入是
`/tmp/gra-e2e-N1H0O2I6/am-1khz-48k.cf32`，SHA-256 为
`d36447733a6e39cad689e194b6c36e71b51d15acc38e583e4f868af4d5a02dda`。
目标原图输出是 `/tmp/gra-trust-e2e-20260927/demod.wav`。

| 阶段 | 持久化证据 | 结果 |
|---|---|---|
| 用户目标 | `task-spec-fa586b059ca86424` | 在 IR 审查前由宿主插件记录 |
| 首版 IR / 审查 | `flowgraph-ir-92572a98c64dc25d`、`dsp-review-74d2fb51052fe57d`、`review-clearance-3fe54b3dd06a45a6` | epoch 1；初审 `plausible` |
| 首次 DSP 实验 | `dsp-experiment-3bcc411b65f4cbc8`、`dsp-experiment-review-f8933fef63d2954b`、`dsp-simulation-report-e76f63f4e19b5a53` | 编译/运行成功，但均值和 RMS 预测不符；`prediction_mismatch`，Analyst 报 `revise_analyst` |
| 纠正预测再审 | `dsp-experiment-9db0167c323d74c8`、`dsp-experiment-review-d0af0319ad7cb02a` | Reviewer 指出原 IR 虚称内置直流阻断，`revise_planner`，未执行此实验 |
| 修订原 IR / 复审 | `flowgraph-ir-f0e10ba4a38464d8`、`dsp-review-1582a1cf5f290fe3`、`review-clearance-0af719367184ab53` | epoch 2；增加显式 `dc_blocker_xx`，旧当前指针被清除，新初审 `plausible` |
| 修订后首次实验 | `dsp-experiment-feeb2a9212a05229`、`dsp-simulation-report-b05b95cf142bb5d5` | 6/7 预测通过；峰值启动瞬态超出上界，未放行 |
| 最终实验 | `dsp-experiment-c8ceef54e6d174b8`、`dsp-experiment-review-6b4fc82d18070caa` | 第二次独立审查 `approved` |
| 最终编译与仿真 | `dsp-compile-report-dbe5ac42ec08e3e3`、`dsp-simulation-report-21198f30d8cfe460` | DSP 编译成功、隔离运行 `passed`，7/7 预测通过 |
| 原图交付 | `compile-report-179cd342361e97b7`、`dsp-analysis-7c93419476a0dae3` | 原 GRC/Python 编译成功，结构化路由 `release` |

最终实验的输入由 Analyst 声明、工具生成，位于任务目录
`dsp-experiments/dsp-experiment-c8ceef54e6d174b8/fixtures/`，SHA-256 为
`a07487134e779478a752814a9570ee4b472d6d5d2e225cba7fefba60f7735cc9`，
不同于正式 IQ。仿真输出是私有目录中的单声道 48 kHz、16-bit PCM WAV，
48,000 帧、96,044 字节，主频 1,000 Hz，SHA-256 为
`345ad7b5c9f6f91370916261c39bf465459601579fed18ffcf81a232ebd178c9`。
最终原图 GRC 和 Python 分别位于任务目录的
`generated/flowgraph-ir-f0e10ba4a38464d8/` 与
`compilations/flowgraph-ir-f0e10ba4a38464d8/`，哈希分别为
`5822568e1f129d61fbcf5ca54aaf3f78286c1c14808a7da26eaa57ce6170ab98`、
`fcde4f1f200579e149a326b71f3a38a8d8aa0342f5c297c6bad9a24dcda24e8b`。

独立复核了当前 TaskSpec、active epoch、初审、Clearance、实验、二审、两次编译、
仿真和 Analyst 报告的 ID 连贯性；复算上述输入与输出文件哈希。最终原 GRC/Python
仍引用正式 IQ 和目标 WAV 路径；仿真 GRC 只引用生成的 fixture。正式目标 WAV
文件不存在，说明原图未被误作正式任务运行。

## 结论边界和后续事项

`release` 在这里仅表示：选定 DSP 核心于该已知输入下与冻结预测一致，且完整原图
可编译；**不表示正式 IQ 已转换为 WAV**，也不涉及真实 SDR 或 GUI 验证。
预测在前次失败后被修订并复用相同测试信号，因此最终通过不是独立的盲测/留出向量；
可将“失败后修订预测必须增加新测试向量”列为下一轮实验可信性改进。另一次峰值
失配由新实验替代，失败仿真报告保留在历史，但没有单独的 Analyst 归因报告；如需
每一次失败都有结构化闭环，应在后续完善该协议。真实会话中还出现过 Analyst 子任务
返回空文本、Planner 依据持久化状态重试的情况；未将空文本作为成功证据。

旧缓存中的 Review/Clearance 没有 `TaskSpec` 和 epoch 绑定，不应升级为新许可；
需要以新会话重新走完整门禁。

本轮的“可信用户目标”依赖 OpenCode 宿主插件读取主会话用户消息，以及 Agent
没有任意 shell/文件写权限这一权限边界；独立运行底层 Python CLI 或直接改写任务
状态目录的本机操作者不在该保证之内。硬件设备若在初审后被拔除，当前环境快照不会
自动失效；真实硬件执行前仍需重新扫描并绑定实时设备状态。本次是纯文件离线实验，
未据旧快照运行硬件。
