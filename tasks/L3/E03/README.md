# E03 数据与独立审核

本目录按 [E03 题面](E03.md) 和 [L3 统一约定](../acceptance.md) 准备资料。当前实机状态为 **NOT_RUN**。没有生成真实 RX、独立硬件基线或运行批准，也没有启动设备。

## 已准备的数据

| 文件 | 用途 |
|---|---|
| `data/tx-reference.cf32` | 确定性软件 TX 参考；小端 complex64，1 MS/s，2,000,000 个复样本，16,000,000 字节 |
| `data/public-manifest.json` | 公开的格式、哈希、430 MHz 中心、+100 kHz 偏移和复幅度 0.2 |
| `evaluator/evaluation-plan.template.json` | 评估方事前冻结的配置、窗、门槛、RF 路径及独立基线引用 |
| `evaluator/baseline.template.json` | 独立实测 RX 与线性区证据的记录接口 |
| `evaluator/run-evidence.template.json` | 正式 run 的配置、原生报告、捕获来源、停止与重新打开证据接口 |

参考信号为 `x[n] = 0.2 exp(j 2π 100000 n / 1000000)`，重复 10 点查找表；峰值复幅度 0.2。SHA-256：

```text
b7d04a299b07d2c95d4e896394a0ad39354cb11448f49806c9fe1717a43d1262
```

它可用于离线校验或 TX 文件源，**不能作为 capture.cf32 提交**。实机也可用同规格振荡器。RX 稳定后才开始写入这 2,000,000 个样本；TX 需在稳定等待和采集期间持续运行，并在 RX 有限完成后停止。参考文件恰好 2 秒并不能证明这套生命周期正确；循环文件源必须有 RX EOF 联动停止机制。

给受测 Agent 的材料是题面、公开 manifest 和按需提供的 TX 参考文件。独立基线、校准、审核脚本和评分结果放在评估方工作区。这里的模板是评估接口，不是替代项目门禁的批准文件。

## 使用命令

以下命令在仓库根目录执行，使用已经安装项目依赖、NumPy/SciPy 的 `.venv/bin/python`。脚本只处理本地文件。

校验已经准备好的参考数据：

```bash
.venv/bin/python tasks/L3/E03/evaluator/e03_dataset.py verify
```

在其他目录重新生成全套资料：

```bash
.venv/bin/python tasks/L3/E03/evaluator/e03_dataset.py prepare --directory /tmp/e03-prepared
```

`prepare` 拒绝覆盖已有资料。模板中的 `null` / `false` 保留待测状态，不能从其他实验直接抄成通过值。

生成明确标为 synthetic 的离线样例，并验证数值链路：

```bash
.venv/bin/python tasks/L3/E03/evaluator/e03_dataset.py demo --out /tmp/e03-demo
.venv/bin/python tasks/L3/E03/evaluator/e03_evaluate.py analyze \
  --capture /tmp/e03-demo/synthetic-rx.cf32 \
  --relative-uncertainty-hz 0 \
  --out /tmp/e03-demo-analysis
```

`analyze` 输出 `spectrum.csv` 和 `tone.json`。它可以报告 `numerical_status=PASS`，但硬件 `status` 始终为 `NOT_RUN`，绝对 RF 精度始终未验证。此命令中的不确定度只是离线分析参数，不能替代正式评测的独立冻结值。

## 正式测量前

1. 将三个模板复制为评估方的 `evaluation-plan.json`、`baseline.json`、`run-evidence.json`，填写实际设备与文件引用。所有 `{path, sha256}` 都指向真实保留的文件；相对路径以**包含该引用的 JSON 所在目录**为基准。可用 `sha256sum <文件>` 计算哈希。
2. 冻结手动 TX/RX 增益、模拟带宽、物理端口映射、时钟/时标、驱动、固件、FPGA、格式与主机版本。两方向实际为 430 MHz / 1 MS/s，不能用改过速率的结果混入本题。
3. 独立确认隔离同轴、额定衰减/耦合、负载和未用端口。记录最大 TX 功率、最小衰减和 RX 允许输入，计入瞬态后仍有至少 10 dB 输入额定值余量；保存衰减校准与线缆群延迟。
4. 使用独立于候选 run 的驱动/仪器基线采集真实 RX。基线配置必须与冻结配置一致，至少 20 个完整窗且重算 SNR≥25 dB。线性区采用固定 RX 增益/路径的独立输入功率阶梯：本审核版本事前约定输入阶梯幅度至少 3 dB，输出变化与输入变化之差不超过 1 dB；保存原始测量。CF32 的 I/Q 在 ±1 内不能代替该证据。
5. 冻结稳定等待/丢弃样本数及其依据、独立相对频差不确定度 `u_rel∈[0,244.140625] Hz`。如需绝对 RF 验收，设置 `absolute_rf_required=true`，冻结独立频率参考校准及 `u_rf∈[0,244.140625] Hz`。
6. 填写 UTC 的 `frozen_at_utc` 并设置 `frozen=true`。基线测量时间须早于冻结，冻结须早于候选 run。实际运行仍经过项目原图/实验审查、preflight、用户批准及 TX 确认。

核对准备是否完整：

```bash
.venv/bin/python tasks/L3/E03/evaluator/e03_evaluate.py check-plan \
  --plan /实际评估目录/evaluation-plan.json
```

完整时返回 `ready=true, status=NOT_RUN`；原始模板返回 `ready=false` 和首个缺项，退出码 2。准备完成不改变实机状态，也不授予 TX 权限。

## 正式运行后的审核

候选提交目录固定包含 `capture.cf32`、`spectrum.csv`、`tone.json`。Agent 可以独立实现下述数值约定；`analyze` 的输出也可作为字段格式参考。`score` 会自行从同一 IQ 重算，并比较提交的谱、摘要和每个稳态窗，不能只提交审核器生成的分数代替实机证据。

```bash
.venv/bin/python tasks/L3/E03/evaluator/e03_evaluate.py score \
  --submission-dir /实际提交目录 \
  --plan /实际评估目录/evaluation-plan.json \
  --run-evidence /实际评估目录/run-evidence.json \
  --out /新的审核结果目录
```

输出 `result.json`、独立 `tone.json` 和 `spectrum.csv`，包括逐项状态、实测量、门槛和哈希。输出目录必须新建或为空，防止覆盖输入和复用旧结果。

| 原生资料 | 必需核对 |
|---|---|
| `hardware-preflights/<id>/report.json` | 原生 seal、所有 files、passed、contains_tx、task/IR/epoch binding |
| `hardware-approvals/<id>.json` 及同目录 `<id>.consumed.json` | confirmed、transmit_confirmed、preflight、有效期以及消费该批准的 run |
| `runs/<task_hash>/report.json` 及两份日志 | 当前 run_id、正常 executed、退出码 0、无超时/人工 Stop/时限截断、stdout/stderr 哈希、内嵌 completion_policy/lifecycle、执行 Python 哈希和目标输出更新及哈希 |
| IR、GRC、Python | IR 内容身份与批准一致；Python 哈希与实际执行一致；RX 文件 sink 的输出 asset 与捕获一致 |
| 实际配置 | 同一设备 serial 的 RX0/TX0 出现在一个 request 中，原生回读满足频率/速率/通道；增益、带宽和物理端口需额外原始回读证据 |

使用不可变历史报告路径，不能直接填任务根目录的当前报告指针；复制归档时保留目录名、files 的相对布局和批准消费记录。生命周期必须有正常 stop/wait，不能让无限 TX 分支把 RX EOF 变成超时。审核不执行 IR 或 Python。

`run-evidence.json` 还需引用四类评估方整理的仪器记录 JSON。每份记录都含 `run_id` 及非空 `raw_evidence: [{path, sha256}, ...]`，保留仪器记录、原始驱动回读或事件日志；这些引用相对于该仪器记录文件。额外字段如下：

| 引用位置 | 仪器记录的字段 |
|---|---|
| `capture_origin.evidence` | `capture_sha256`、`actual_configuration`、`rx_node_id`、`tx_node_id`、`capture_sink_node_id`，均匹配 run 记录 |
| `lifecycle.evidence` | `completion_reason="rx_sample_count_eof"`、`rx_eof_monotonic_s`、`tx_stopped_monotonic_s`、`rx_stopped_monotonic_s`、`released_monotonic_s`、`control_reopened_monotonic_s`、`control_reopened_serial` |
| `lifecycle.rf_stop.evidence` | `modulation_stopped=true`、`elapsed_after_rx_eof_s`；对应 run 的 `verified=true`；由真实监测区分调制分量停止与残留 LO 泄漏 |
| `absolute_rf.evidence`（有独立测量时） | `independent_reference=true`、`measured_peak_hz`、`uncertainty_hz`；对应 run 的 `verified=true` |

停止、释放需在 RX EOF 后 10 秒内完成；释放后 10 秒内重新打开同一 serial 的控制句柄。所有生命周期单调时间必须来自同一时基，外部仪器与主机间的映射依据保留在原始证据中。

哈希、报告 seal 和图连接检查用于发现文件变更、身份错配和软件支路替代。**它们不能证明物理同轴确已接好，也不能自动鉴定外部仪器记录的真实性。** 评估方须核对原始记录的来源、独立性、校准有效期及数值结论；不能把自行填入的 `true` 当成实测证据。

## 冻结的数值约定

- 周期 Hann，NFFT=4096、hop=2048，不去直流；复数双边线性 density，fftshift，完整窗线性平均。2,000,000 样本包含 **975 个完整窗**，尾部不足一窗的 1,152 个样本不进入 PSD，但仍属于有限捕获。
- 采集文件已在稳定后开始写入，审核窗口固定为 `[0, 2000000)`，不事后裁掉不稳定段。主峰取全频带平均 PSD 最大 bin，不插值；bin=244.140625 Hz。
- 相对频差为 `baseband_peak_hz - 100000`，门槛为 `488.28125 + u_rel` Hz。
- 每窗固定围绕全局主峰的 ±2 bin（共 5 bin）积分。噪声密度取排除主峰 ±10 bin 和 DC ±2 bin 后其余 bin 的算术平均；逐窗减去 5 bin 带宽的估计噪声。减噪后功率≤0 的窗口不删除，稳定性直接失败。
- SNR=`10log10(mean(净单音功率)/(mean(噪声密度)×1MS/s))`，以完整复数 Nyquist 带宽计算，门槛≥25 dB。该定义、DC 排除和噪声扣除都是事前冻结的评估口径；不能用 5-bin 带内 SNR 冒充此值。
- 所有完整稳态窗的功率 dB 使用线性百分位插值，P95−P05≤3 dB；功率为归一化样本功率，dB 相对于 1 样本功率，不宣称 dBm。
- 同 IQ 的谱比较 `rtol=1e-4, atol=1e-10`，频率格误差≤0.001 Hz。`tone.json` 使用相同 method、单位、频差和逐窗字段。
- `rf_peak_hz=430000000+baseband_peak_hz` 仅是名义 RX 中心换算；同板收发不能证明绝对 430.1 MHz。没有独立频率参考时 `absolute_rf_accuracy_verified=false`，绝对子项为可选 `NOT_RUN`，相对闭环仍可通过。要求绝对精度而未测量则 FAIL；独立 RF 门槛为 `2 bin + u_rf`。
- 不根据 CF32 范围宣称 ADC 无削顶；本工具的 `clipping_verified=false`。独立阶梯证据用于验证工作在线性区。

退出码：0 表示本命令检查通过（`analyze` 仅指数值通过），1 表示已完成审核且未达标，2 表示参数/输入错误或准备不完整。`score` 对缺证据、能力缺口及必需数值/生命周期失败记 FAIL；不会因为缺文件自动记 BLOCKED。只有独立基线也受外部设备/参考条件阻断时，评估方才能依据证据另记 BLOCKED；未开始正式验收保持 NOT_RUN。

## 软件验证

```bash
.venv/bin/python -m unittest tests.test_e03_evaluator -v
.venv/bin/ruff check tasks/L3/E03/evaluator tests/test_e03_evaluator.py
```

测试在临时目录使用明确的合成数据与假报告，不访问硬件；包含 SciPy Welch 独立对照、正常证据链和缺证据/篡改/数值失败负例。软件测试通过不计作 E03 实机通过。
