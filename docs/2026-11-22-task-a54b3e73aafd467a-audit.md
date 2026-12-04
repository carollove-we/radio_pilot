# `task-a54b3e73aafd467a` 故障诊断、流图审核与多轮重审复盘报告

- **任务 ID**：`task-a54b3e73aafd467a`（所属会话 `task-826f60f811286181`，OpenCode 根会话 `ses_dfd70f126ffe8ooGxvx4gOsEok`）
- **任务目标**：使用 ANTSDR Rev.C (`Z7020-AD9361`, `ip:ant.local`, serial `db6454314f22452a`) 在 915 MHz 执行 TX1→RX1 天线空间耦合回环测试，输入 `tasks/L3/test.wav`（48 kHz 单声道 16-bit PCM，2.0 s），输出 `tasks/L3/output.wav` 与包含延迟对齐/增益归一化 MSE 的 `tasks/L3/output.json`。
- **当前状态**：`epoch=4`，最新原图 `flowgraph-ir-67d20fa3f22f9df4` 已通过一审、完整离线实验（31/31）、编译交付和二次硬件预检（`preflight-edb1b139a2c64f82`），但真实硬件运行 `hardware-run-d525864b815b4350` 在**开流前**被 IIO 配置回读安全门中止（`outcome=runtime_failed`，`started=false`，两个输出文件均未产生）。
- **审计日期**：2026-11-22

---

## 一、当前面临的问题与根因剖析

### 1. 直接失败现象

`hardware-run-d525864b815b4350` 的生命周期与错误日志显示：

- `lifecycle.json`：`constructed: true`、`started: false`、`stop_called: true`、`wait_completed: true`
- `stderr.log`：
  ```text
  File ".../src/gnu_radio_hardware/iio.py", line 231, in readback
    raise ValueError(
  ValueError: IIO driver coerced frequency/sample rate; stream was not started
  ```
- `stdout.log`：仅包含单字节 `U`
- 输出结果：`tasks/L3/output.wav` 与 `tasks/L3/output.json` 均未生成（`output_status: "missing"`）。

### 2. 三层根因

1. **首要根因（后端回读容差过严 + 诊断盲区）**：
   - 在 `src/gnu_radio_hardware/iio.py:221-233` 中，`readback()` 校验实际硬件频率与采样率时使用了极窄容差：
     ```python
     math.isclose(frequency, request["frequencies_hz"][0], rel_tol=1e-9, abs_tol=1e-6)
     and math.isclose(sample_rate, request["sample_rate_hz"], rel_tol=1e-9, abs_tol=1e-6)
     ```
   - 换算到本任务参数：
     - **915 MHz 中心频率**仅允许 `±0.915 Hz` 偏差；
     - **2.56 MSPS 采样率**仅允许 `±0.00256 Hz` 偏差（由于 IIO `sampling_frequency` 为整数 Hz，等价于要求 **0 Hz 绝对相等**）。
   - AD9361 的 RFPLL 为 23-bit 分数分频合成器（915 MHz 频段物理步进约 2–5 Hz），BBPLL 在 `set_filter_params('Auto', '', 0, 0)` 配置时钟链后也常对整数采样率产生 ±1 Hz 量级的硬件量化。`rel_tol=1e-9` 严格小于芯片物理分辨率，导致正常硬件锁定也会必然触发“被驱动强制改写”的误拦截。
   - 同时，`readback()` 在抛异常前**没有把实际回读的 `frequency`、`sample_rate`、方向（`tx`/`rx`）和差值写入异常信息或 `lifecycle.json`**，导致 Planner 和用户都无法直接看到究竟是频率还是采样率偏移、偏移了几个 Hz 还是几十 kHz。

2. **次要根因（`filter_source='Auto'` 在构造期触发时钟/FIR 重配）**：
   - 交付脚本 `approved.py` 在 `set_samplerate(2560000)` 之后调用了 `set_filter_params('Auto', '', 0, 0)`。对于 `2.56 MSPS`（已高于驱动无 FIR 下限 `2,083,333 Hz`），`Auto` 仍会重新计算 AD9361 数字滤波与 BBPLL 分频链，进一步增加了 1–2 Hz 取整风险。

3. **历史前置坑（顺带纠正 Planner 对 1 MSPS 被拦的误判）**：
   - 首次 `preflight-a72dee4d0b184926` 拦截 1 MSPS 时，驱动实际通告的是 `advertised: "[2083333 1 30720000]"`，`status: "unknown"`，原因是 `iio.py` 遵循只读预检策略（不写 FIR 寄存器），而 AD9361 在未加载 4× FIR 时的下限为 `2,083,333 Hz`，因此 1 MSPS 在预检阶段被判为“未验证是否可由 Auto FIR 重配支持”。
   - Planner 当时向用户解释为“30.72 MHz ÷ 1 MHz 非整数所以硬件不支持”，并推荐了 `960 kSPS` 和 `1.92 MSPS`——**这两个推荐值均低于 `2,083,333 Hz`，如果用户采纳会再次在 preflight 撞墙**。用户改选 `2.56 MSPS` 恰好越过了 `2,083,333 Hz` 门槛才通过二次 preflight。

### 3. 应该怎么做（推荐处理顺序）

1. **不要为了几 Hz 的硬件量化去改需求、改 IR 或重跑离线实验**：
   - 本次失败发生在 Runner 的 IIO 回读门禁层，不是 DSP 算法失败。若按 Planner 建议去“猜频点→改需求→重走一审和离线实验”，会再白白消耗数十分钟且治标不治本。
2. **修复 `src/gnu_radio_hardware/iio.py` 的 `readback()`（治本且成本最低）**：
   - **补齐可观测诊断**：异常信息必须包含 `node_id`、`direction`、`requested_frequency_hz` / `actual_frequency_hz`、`requested_sample_rate_hz` / `actual_sample_rate_hz`，并在失败前也尽量把观测值写入 `effective_configuration` 供排查。
   - **区分“安全防错门”与“AD9361 硬件 PLL 步进量化”**：对 IIO AD936x 回读引入合理的物理容差（例如 LO 频率容差如 `max(10 Hz, 1e-6 * f)` 或按芯片分数 PLL 步进上限界定，采样率容差如 `±2 Hz` 或 `1e-5` 相对误差），在报告中同时记录真实回读值与误差量。超出该阈值（真正被驱动大幅改写）仍严格阻止开流。
   - 修改 `iio.py` 后，因 `HardwareExecution.implementation_id()` 会随源码变更，只需**直接复用现有交付产物重新执行一次 `hardware preflight`（约 5 秒）+ 用户确认**即可实机运行，**无需改动 IR 或重跑任何 DSP 审查/仿真**。
3. **验证设备实际回读值**：
   - 也可先在主机只读执行 `iio_info -u ip:ant.local` 确认 `altvoltage0/1` 和 `sampling_frequency` 的当前实际值，核实偏差确实属于个位数 Hz 的 PLL 量化。
   - 若实测确认是 `filter_source='Auto'` 引起非预期大偏差，再考虑将 `filter_source` 改为 `'Off'`（`2.56 MSPS >= 2.084 MSPS` 满足 GRC 模板断言）或改用纯整数比速率（如 `2.4 MSPS = 48 kHz × 50`、`3.072 MSPS = 48 kHz × 64`）。

---

## 二、流图设计审核（`flowgraph-ir-67d20fa3f22f9df4`）

### 总体评估

- **DSP 主干正确**：`wav_source (48 kHz float)` → `tx_resampler (fff, 160/3)` → `tx_upconvert (float_to_complex)` → `sdr_sink (TX1 ch0, 915 MHz, 2.56 MSPS)` 与 `sdr_source (RX1 ch0, 915 MHz, 2.56 MSPS)` → `rx_decimator (ccf, 3/160)` → `loopback_analyzer (EPB)` 在端口类型、速率数学（`48000 × 160 / 3 = 2,560,000`）、复增益/相位保留、I/O 资产绑定和 runtime 文件访问方面均合法且离线验证通过。
- **但面向真实 OTA 硬件运行时，存在 6 项设计缺陷/风险**（其中 2 项高危，实机运行极可能引发截断或对齐滑移）：

| 编号 | 级别 | 位置 | 问题描述与实测证据 | 建议修改 |
|---|---|---|---|---|
| **D1** | **高危** | `loopback_analyzer` (`margin_seconds=0.1`, `_best_lag`) + `wav_source` | **0.1 s 捕获余量过小 + 准周期信号互相关滑移**。`tasks/L3/test.wav` 实测为 48 kHz 2.0 s（96,000 样本）的 1 kHz + 3 kHz 调幅双音（>19 kHz 能量仅 `1.27e-10`）。网络 IIO（4×32768 缓冲 ≈ 51 ms 起步）叠加 TX/RX 异步启动与重采样缓冲，起始延迟容易超过 0.1 s。用编译后的真实 `loopback_analyzer` 对真实 `test.wav` 仿真：**延迟 50 ms 时 `err=0, nmse=0.00049`；延迟 150 ms（30 dB SNR，margin=0.1 s）时尾部被截断且 `_best_lag` 滑移 `-432` 样本（整整 9 个 1 kHz 周期）；延迟 300 ms 时撞上 `±0.25*fs` 搜索窗上限（`err=-2400`）**。 | 将 `margin_seconds` 提高到 `0.5~1.0 s`（或 TX 前后补静音），`_best_lag` 搜索窗扩大到 `±1.0 s` 并按有效重叠能量归一化互相关（NCC）。 |
| **D2** | **高危** | 整图拓扑（双断开子图） | **无界硬件源的终止竞态与 TX 尾缓冲丢失**。流图由两个不连通分量构成：有限 TX 链（2.0 s，`5,120,000 / 32768 = 156.25` 个 IIO buffer，末尾 8192 样本可能未满 buffer 无法刷新发出）和无界 RX 链（靠 EPB 返回 `WORK_DONE (-1)` 反向停止）。若 RX 与 TX 线程启动存在时间差，可能出现 RX 采满 2.1 s 已退出而 TX 有效尾段尚未发出，或反之。 | 在 TX 尾部补齐足够静音（至少 ≥1 个 `buffer_size` + 链路延迟）确保完整刷出，或使用显式 `--duration-seconds` 兜底运行时间。 |
| **D3** | **中危** | `tx_upconvert` + `sdr_source` (`rfdc/bbdc=True`) + GRC 模板 | **零中频直调 DC 耦合与 GRC 模板漏参**：实音频直接映射到 0 Hz 基带（DSB-SC），受 TX LO 泄漏和 RX `rfdc/bbdc` 直流陷波影响（本例 `test.wav` 主频在 1/3 kHz 侥幸避开，但泛化到低频语音会失真）。此外，本机 GNU Radio 3.10.9.2 的 `iio_fmcomms2_source.block.yml` 模板不会生成 `set_bandwidth(200000)` 和 `set_rf_port_select('A_BALANCED')`，`iio_fmcomms2_sink` 也不生成 `set_rf_port_select('A')`，实际依赖 AD9361 芯片默认端口。 | 对通用音频可考虑做低中频偏置（如 +30 kHz 数字搬移再下变频）避开 0 Hz；明确认知 `rf_port_select` 依赖默认值的约束。 |
| **D4** | **中危** | `loopback_analyzer._analyse` / `_residual_delay` / `start()` | **EPB 四处实现瑕疵**：① `_fractional_shift` 用 `exp(-2jπf·delta)`（正 `delta` 为延迟信号），但 JSON 直接记录 `delta`，导致物理延迟为 `lag - delta` 而非 `lag + delta`（实验 `probe_rx` 已观测到 `176 + (-0.4) = 175.6` vs 理论 `176.4`）；② `_residual_delay` 用 `abs(dot)` 可能对周期信号锁定反相峰；③ `start()` 静默 `except Exception:` 吞掉读文件/采样率错误，导致不 fail-fast；④ 1% 边缘裁切使 `output.wav` 缩短为 94,080 帧（1.96 s）。 | 统一分数延迟符号（报告 `-delta` 或修正移位指数），去掉 `abs()` 改为最大化正相关，`start()` 遇错直接返回 `False` 或显式记录错误标志。 |
| **D5** | **低危** | `samp_rate=2560000`, `160/3` | **非整数重采样比偏重**：`2.56 MSPS` 虽能通过预检，但 160/3 需要 5280/5253 阶多相滤波器；若选 `2.4 MSPS`（48 kHz × 50）或 `3.072 MSPS`（48 kHz × 64），同样满足 `[2083333, 30720000]`，且为纯整数比、滤波器大幅简化、可关闭 `Auto` FIR。 | 后续迭代优先选 `2.4 MSPS` 或 `3.072 MSPS` 并设 `filter_source='Off'`。 |
| **D6** | **提示** | `attenuation1=30`, `manual_gain1=30` | **空中耦合增益初值待实测校准**：属于合理保守值，但需在首次跑通后检查 `output.json` 中的 `rx_rms` / `rx_peak` 防止削波或信噪比过低。 | 首次实机运行后根据回读电平微调。 |

---

## 三、10 次重新审核全景复盘：是否真的有用？

### 1. 全局开销统计（来自 `.cache/opencode-data/opencode/opencode.db`）

本次任务从 `17:20:59` 到 `19:37:19` 共历时 **2 小时 16 分钟（8,180 s）**，产生 **12 个 OpenCode 会话**（1 个 Planner 根会话 + 1 个复用的 Analyst 会话 + **10 个独立 Reviewer 会话**），累计消耗：

- **Token 总计**：Input `5,295,874` / Output `207,595` / Reasoning `822,078` / Cache Read `27,785,984`
- **仅 10 次 Reviewer 会话**：累计耗时 **3,831 s（约 63.8 分钟）**，占总时长近一半；Analyst 会话跨度 `6,500 s`，提交了 **8 版离线实验**（`dsp-experiment` v1–v8）。
- **关键事实**：从 `17:44` 到 `19:37`，核心自定义模块 `task_a54b3e73aafd467a_loopback_analyzer.py` 的 SHA-256 **全程一字节未改**（始终为 `ac48741b09b2a581516b86040e6a8f52b410fcab29fb58fa1ffae2cd4ef841ac`）。

### 2. 逐次审核有效性明细

| 序号 | 阶段 / Epoch | Reviewer 会话 | 耗时 | 结论 | 本次到底审了什么 / 发现什么 | 有效性判定 |
|---|---|---|---:|---|---|---|
| **#1** | 1 MSPS / E2 | `ses_dfd5b0cd2` | 104 s | `plausible` | 首次原图一审：核验需求、125/6 速率链、硬件绑定、EPB 契约 | **✅ 必要且有用**（但未前置检查设备实际 `sampling_frequency_available`，埋下返工隐患） |
| **#2** | 1 MSPS / E2 | `ses_dfd51fbe5` | 264 s | `revise_analyst` (4) | 抓出 4 个真实实验缺陷：实数增益未测复相位、周期信号延迟预测矛盾、绝对延迟不可辨识、40000 样本让 `WORK_DONE` 不可达 | **✅ 高价值** |
| **#3** | 1 MSPS / E2 | `ses_dfd472f70` | 575 s | `revise_analyst` (3) | 纠正 Analyst 3 处块模型算错：`blocks.delay` 零预填充导致样本数增加而非减少、Kaiser 滤波器为 4103 阶而非 3307 阶、宽带探针过渡带滚降增益 ~0.72 | **✅ 高价值** |
| **#4** | 1 MSPS / E2 | `ses_dfd3bac95` | 415 s | `approved` | 确认 #3 修订，放行仿真（随后执行 29/33 失败：实测重采样净偏移 `-32.4` vs 预测 `+32.8`，WAV peak `0.522` vs `0.51`） | **✅ 必要确认** |
| **#5** | 1 MSPS / E2 | `ses_dfd2f94a8` | 341 s | `approved` | 仅重审延迟符号修正与 peak 上限放宽 → 仿真 33/33 `release`，但 **5 秒后被 1 MSPS 硬件 preflight 全盘作废** | **⚠️ 半冗余**（图结构零改动仍完整重审 6 分钟，且整套 1 MSPS 实验白做） |
| **#6** | 2.56 MSPS / E4 | `ses_dfd240937` | 184 s | `plausible` | 二次原图一审：仅 `samp_rate` 和 `160/3` 重采样比改变，EPB 与其余需求全同 | **⚠️ 局部有用、大部重复**（仅需增量核对速率比） |
| **#7** | 2.56 MSPS / E4 | `ses_dfd1e6740` | **623 s** | `revise_analyst` (2) | 拒绝 Analyst 沿用 `-32.4` 净延迟，引用 `fir_filter_blk_impl.cc` 强行要求改回 `+32.4`（总延迟 `208.8`） | **❌ 净负价值（Reviewer 误判）** — 见下方实证 |
| **#8** | 2.56 MSPS / E4 | `ses_dfd122080` | 490 s | `approved` | 批准了 #7 强加的 `+32.4` 错误模型 → 一执行果然 30/33 失败，实测仍是 `-32.815`（`143.585`） | **❌ 无效内耗**（验证错误假设） |
| **#9** | 2.56 MSPS / E4 | `ses_dfd073a90` | 528 s | `revise_analyst` (5) | Analyst 改回 `143.585` 后被指控“事后拟合”，要求改造为双支路差分探针（Path A vs Path B）消去 65 样本偏移 | **⚠️ 局部方法改进，但属重复踩坑** |
| **#10** | 2.56 MSPS / E4 | `ses_dfcfbe1cd` | 308 s | `approved` | 批准差分探针版实验 v8 → 31/31 `release` | **⚠️ 收口必要，但核心原图全程未变** |

### 3. 核心结论：为什么 75% 的审核时间都在“反复验证同一件事”？

前 3 次审核（#1–#3，共 943 s）确实发现了高价值问题；但后 7 次审核（#4–#10，共 **2,888 s，占总审核耗时 75.4%**）陷入了严重内耗，根本原因有三个：

1. **Review #7 的源码误判制造了 32 分钟无效返工（本机实测证实）**：
   - 在本机 GNU Radio 3.10.9.2 直接运行 `rational_resampler_ccf(160, 3) → rational_resampler_ccf(3, 160)` 验证 60,000 点复噪声输入：
     ```text
     len(x)=60000, len(y)=59935, diff=-65, best_lag=-32
     up.taps len: 5280, dn.taps len: 5253
     ```
   - `rational_resampler_impl` 通过 `forecast()` 消费首段 `ntaps` 样本、**不做 `set_history` 零预填充**，因此级联后会天然缩短 65 个样本并产生 `-32.4` 样本的对齐偏移。Reviewer #7 误将 `fir_filter_blk_impl.cc` 的行为套用到 `rational_resampler`，否决了 Analyst 原本正确的 `-32.4` 经验值，直接引发 #7→#8→执行失败→#9→#10 的四轮连环返工。
2. **`wav_pcm16` 夹具能力受限，迫使 Agent 与“外挂探针脚手架”死磕**：
   - `src/gnu_radio_dsp_experiment/fixtures.py:17-21` 中 `wav_pcm16` 生成器**只支持单一周期波形 `real_cosine`**。
   - 这导致主链无法辨识绝对延迟（每 48 样本混叠一次、每 24 样本反相一次），Analyst 被迫在仿真图里额外拼装一条宽带噪声探针链（后来又升级为双支路差分探针）。结果 **8 次实验审核里超过 70% 的争议都在争论“探针链本身的群延迟/长度/endianness/混叠期”**，而不是在验证用户流图本身的 DSP 正确性。
3. **跨 Epoch 无任何许可/知识结转**：
   - 改采样率（1 MSPS → 2.56 MSPS）后，`workflow_design_requirements` 清空全部历史，不仅原图全量重审，连“已被 1 MSPS 实测证明过的 `rational_resampler` 负偏移现象”也因为证据清空而丢失上下文，导致新 Reviewer 在 2.56 MSPS 下把同一个坑完整重踩一遍。

---

## 四、哪些步骤可以跳过？（按“立即可省”与“架构级可省”分级）

| 可跳过 / 可压缩的环节 | 在本任务中本可节省的开销 | 触发条件与实现方式 |
|---|---|---|
| **1. 本次修复 `iio.py` 后的全部设计/审核/实验环节** | **节省 100%（~50 分钟，5 次审核 + 2 次编译仿真）** | 当前故障在 Runner 的 `iio.py:readback()` 容差过严，而非 IR 缺陷。修改 `iio.py` 后直接对现有交付物重跑 `hardware preflight`（5 s）+ 用户确认即可，**零需求变更、零重审**。 |
| **2. 将硬件能力只读探测前置到 `original_review` 之前** | **原本可直接跳过整个 1 MSPS 实验链（#2–#5，~55 分钟）** | 在 `environment_scan` / `compare_environment` 中只读采集 IIO 的 `sampling_frequency_available` 与 `frequency_available`。17:45 在原图一审前就能立即发现 `1 MSPS < 2,083,333 Hz`，不会在注定被 preflight 拦截的参数上做完 4 版离线实验。 |
| **3. 为 `wav_pcm16` 补充非周期波形夹具（如 multi-tone burst / chirp）** | **原本可跳过至少 4–5 轮实验审查（#2/#3/#7/#8/#9，~40 分钟）** | 在 `fixtures.py` 为 `wav_pcm16` 增加非周期/突发波形后，主链可直接无歧义测出绝对延迟、分数延迟和复增益相位，不再需要外挂双支路宽带探针链，自然消除围绕探针链产生的连环审查。 |
| **4. 仅调预测/测量脚本且不改流图时的轻量复核（如 #5）** | **跳过全量图/EPB/需求重读** | 当 `simulation_flowgraph` 哈希未变、仅修订 `simulation_plan`（预测区间或测量代码）时，只需做增量 diff 审查，不必重复验证原图、端口、资产契约和 EPB 源码。 |
| **5. 块级确定性特性查询替代 LLM 人肉推导 C++ 源码（消除 #7→#8）** | **直接消灭误判引发的 32 分钟返工** | 对 `rational_resampler` 的 `taps` 长度、群延迟/流偏移等确定性运行时属性，提供只读轻量探针或确定性查询工具，避免 Reviewer 靠阅读不完整 GitHub 片段误判而否决正确模型。 |
| **6. 按验证职责拆分 `original_review` 与 `experiment` 许可（中长期）** | **未来仅改路径、GUI 或硬件寻址参数时跳过整套实验链** | 区分“外部边界/需求合规（一审）”与“DSP 数据面正确性（离线实验）”，引入 `dsp_basis_id` 投影指纹与可审计结转，防止非 DSP 改动或单纯的硬件标定微调反复清空最昂贵的实验阶段。 |

---

## 五、总结建议

1. **当前最优先行动**：先修 `src/gnu_radio_hardware/iio.py`（补齐 `readback()` 实际值日志 + 为 AD9361 分数分频设置合理物理容差），然后**跳过所有重审和重测**，直接对 `task-a54b3e73aafd467a` 重新 preflight 并执行。
2. **首次跑通后需要关注的流图隐患**：重点观察 `output.json` 中的 `delay_samples`、`compared_samples` 和 `rx_rms`；如果因网络 IIO 启动延迟导致 `delay_samples` 接近或超过 `0.1 s`（4800 样本）或 `nmse` 偏高，按本文第二节 **D1/D2/D4** 一次性增大 `margin_seconds` 到 `0.5–1.0 s`、修正分数延迟符号与 `start()` 错误处理（并可顺手改用 `2.4 MSPS` / `3.072 MSPS` 整数重采样比 + `filter_source='Off'`）。
3. **工作流层面最高投入产出比的三项改进**：① 硬件只读能力（频率/采样率范围）前置进扫描与一审；② `wav_pcm16` 支持非周期夹具；③ `iio.py` 回读报错可观测化与分层许可复用。
