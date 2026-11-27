# Hardware Preflight 与硬件执行

交付后的硬件流图现在有独立的执行路径：

```text
原图审查 → 完整实验审查 → 离线 DSP 实验通过 → Analyst release
  → Hardware Preflight（确定性程序）
  → Explicit Hardware Execution Approval（用户）
  → Hardware Runner（运行到结束或用户停止）
  → Hardware Runtime Report
```

前端 Execution 页识别硬件 IR，显示 Hardware Preflight、七项证据、设备配置、批准复选框、运行与停止按钮，以及运行报告。通过预检不会自动批准或启动硬件。含 TX 的图需要额外勾选发射确认。Agent 负责设计、诊断与分析。Planner 的 `release` 交付通过 DSP 审查和离线实验的代码，实机验收以当前设计的运行报告为准。

也可在 Agent 中要求 Planner 运行选中的已交付流图。Planner 通过 `gnu-radio-runner_run` 发起预检，用 OpenCode 原生问题等待用户选择 **Approve run**。含 TX 的图还须选择 **Approve RF transmit**。后端核对同一对话轮中的答复、确认 ID 和当前设计，再交给同一个 Runner。失败预检、拒绝、过期或已用确认均不能启动。运行报告和停止按钮仍在 Execution 页。纯软件流图在询问前核对交付和运行条件。

在 Agent 中可以直接指定运行时长，例如“运行当前流图 30 秒”。Planner 在 `action=preflight` 时设置 `duration_seconds`，并在原生确认问题中展示时长。Execution 页的 **Run duration (seconds)** 接受相同设置，软件和硬件流图均支持小数秒。留空时根据流图自然结束、窗口关闭或 Stop 停止。

预检结果列出项目 Python、设计代次、读取的文件及交付路径。Agent 的 `action=run` 在有已批准时长时等待本次运行写完报告，再返回 `finished`、实际结束状态和日志。流图自然结束或从 Execution 提前停止时也会返回。没有时长时，Runner 接单后立即返回 `started` 和 `run_id`。Execution 页的启动按钮仍即时返回接单状态。

Planner 使用 `gnu-radio-runner_stop` 停止当前设计的运行。工具等待清理和报告写入后，返回该次运行的结果、`stdout`、`stderr` 和日志路径。每个输出流最多返回末尾 8 KiB，完整日志仍存于该次运行的 Artifacts。

新交付流图的文件输出由 GRC 字符串参数绑定。Runner 为每个 `run_id` 分配独立捕获目录，收齐非空文件并计算 SHA-256 后才发布到交付路径。报告分别记录 `process_outcome`、`output_status` 和缺失资产 ID。已交付的固定路径流图继续使用其获批路径，按运行前后的文件状态识别旧产物。

## 恢复设计与离线验证

- 环境扫描将内容按 ID 保存到 `.cache/gnu-radio-environment/snapshots/`，再更新 `snapshot.json`。流图、审查、生成、编译、仿真和交付按 IR 中的 ID 验证原快照。
- Original Reviewer 可调用 `gnu-radio-dsp-review_compare_environment`，按其分配的审查上下文读取冻结快照，并在内存中采集一次临时快照。工具返回规范化快照 ID、变化字段、绑定设备结论和探针失败原因。临时结果仅说明检查时的观测情况，IR 与审查凭据继续引用冻结快照。当前设备在线是任务明确要求时才作为审查条件。
- 切回已有设计会复用该设计当前代的 IR 和有效审批。恢复当前任务时核对 epoch 与原有依赖，从需要重新核验的阶段继续。原图审查和离线实验依据冻结快照验证硬件绑定、配置和完整审查证据。
- 原快照若尚未归档，可用 `python -m gnu_radio_environment archive <原快照或原图审查上下文路径>` 导入。该命令验证内容哈希；只存在全局最近一次快照时，只能据实恢复有来源的 ID。

## 确定性检查

- Driver installed：运行进程使用的驱动及控制查询绑定可以导入。
- Device accessible：用 IR 中明确的驱动、序列号打开设备，直接核对扫描绑定中的 serial。
- Frequency supported：对每个 RX/TX 通道查询频率范围，检查所请求值。
- Sample rate supported：查询通道的采样率范围，检查离散步长与范围间隙；不自动替换成附近值。
- Channel supported：检查所请求物理通道；UHD 会按实际 stream channel 映射打开并读取信息。
- Permissions valid：由当前进程用户成功打开设备证明访问权限。枚举到设备、历史扫描和 `os.access` USB 节点均不能替代驱动打开；无法打开时，权限错误记为 failed，其他原因记为 unknown。
- Runtime environment ready：同一 uv Python 环境中的 GNU Radio 版本、所用 GNU Radio 模块、生成 Python 语法、输入可读、输出可写；Qt 图还要能创建 QApplication 并访问主机显示会话。

预检是单独的限时子进程，可以打开驱动控制句柄，但不会导入生成的流图、设置频率/采样率或启动数据流。设备能力不能查询、后端不支持、配置无法确定时记为 failed/unknown，七项全部 passed 才能批准。驱动的设备打开可能初始化硬件或加载固件；“预检不启动数据流”不等于完全不接触设备。

## 支持范围与配置

当前支持 UHD USRP source/sink、Soapy source/sink、IIO AD9361/AD9363 FMComms/Pluto source/sink，以及 Linux ALSA audio_sink 适配器。Soapy 的具体插件从安装的 GRC 模板或 custom 块的 `driver` 参数取得，不为每种型号写一份 runner。需要系统提供 `gnuradio.uhd` 或 `gnuradio.soapy`；Soapy 预检优先使用 `.venv` 可导入的 `SoapySDR` 控制绑定；没有这个 Python 包时，使用 `SoapySDRUtil` 精确枚举身份及 gr-soapy 查询能力，构造时使用空设置参数，并不调用 start。具体设备插件仍必须已安装。某些本机 gr-soapy Python 版本不暴露硬件身份 getter，此时身份依据是精确枚举、批准的选择参数和启动前复检，报告明确记录这个依据。系统驱动和主机工具需单独安装，项目依赖同步不会自动安装它们。

Ubuntu 24.04 的原生 UHD 发现需要 `uhd-host` 提供 `uhd_find_devices` 和 `uhd_usrp_probe`。主机环境可按以下步骤补齐，镜像下载器使用已安装 UHD 版本自带的清单，校验下载内容后将默认 FPGA/固件文件保存到主机：

```bash
sudo apt-get install --no-install-recommends uhd-host
sudo uhd_images_downloader --types '(fpga|fw)_default$'
sudo udevadm control --reload-rules
```

安装后用 `uhd_config_info --version`、`uhd_config_info --images-dir` 和 `make environment-scan` 验证，已连接的 USB 设备可重新插拔以应用权限规则。Agent 通过 `gnu-radio-environment_scan` 触发发现，确定性预检通过 `gnuradio.uhd` 查询能力。`uhd_find_devices` 的 `No UHD Devices Found`（退出码 1）表示本次没有发现设备，扫描记录为 `available=true`、`error=exit_1`，不同于工具缺失时的 `command_not_found`。

扫描结果直接返回原始 `serial`，不再提供序列号指纹。UHD `dev_addr`/`dev_args`、Soapy `dev_args` 必须明确包含 `serial=...`，其 serial、驱动必须唯一匹配 IR 绑定的扫描设备；Planner 使用扫描值，无需让用户重复填写。重复 serial 不会被扫描器合并，也不能默认选择“第一个设备”。预检、运行前核对与跨任务设备锁统一使用 driver + serial。历史报告不改写；旧指纹快照需要重新扫描并修订 IR、重新审查和预检批准后才能执行。频率、采样率和通道配置从获审查 IR 与安装块默认值解析，不执行任意参数表达式。合法目录枚举（包括空枚举）可解析；UHD `fc32` 与 `complex` 等端口按本机 GRC 的别名和 item width 比对。

UHD/Soapy设备发现对同一发现后端内唯一 driver + serial 的 SDR 做限时方向探测：Soapy 使用 `SoapySDRUtil --probe` 的 RX/TX 通道数，UHD 使用 `uhd_usrp_probe` 的 RX/TX 通道列表。`discovery_backend` 区分原生 UHD 与同名 Soapy 插件。快照的 `stream_channels` 记录数量，`capabilities` 只列出数量大于零的方向，`direction_status=verified` 表示已从探测确认；Soapy audio 的 RX/TX 分别映射为 input/output。序列号缺失或重复、探测命令缺失/失败、输出无法解析时标为 `direction_status=unknown` 且不声明任何流方向。ALSA 方向仍来自独立的录音/播放枚举。方向探测会打开设备控制句柄，可能初始化设备，但不设置收发参数或启动数据流。原图审查和硬件预检均拒绝方向未知或不支持的 SDR；旧快照没有方向确认状态，需重新扫描和审查。

UHD 当前支持单主板、默认时钟与默认 subdevice 映射。预检仅接受设备身份选择参数（UHD：serial/addr/type/name；Soapy：serial/driver/label/addr），会阻止可能在驱动打开时更改硬件状态的额外设备参数。修改 master clock/subdevice、多主板及没有适配器的其他 audio、通用IIO属性/设备块和Osmocom硬件图会被阻止，需要增加可以验证对应配置的适配器后才能运行。预检证明驱动声称支持请求值，不能证明 USB/网络持续吞吐、实际信号质量或 DSP 预测。运行前、设备对象完成配置后，runner 再读取实际频率与采样率；若驱动自动调整请求值，数据流不会启动。

## IIO发现、连接与执行

项目 `.venv` 安装官方 `pylibiio` 0.25绑定，系统另需libiio 0.x和GNU Radio的gr-iio；Ubuntu可安装 `libiio0 libiio-utils`。`uv sync --locked`安装Python绑定，不替代系统动态库。探测子进程与Runner均使用项目Python。

`gnu-radio-environment_scan` 自动枚举libiio可发现的USB/网络上下文；未广播的网络设备通过 `iio_uris` 显式连接，例如：

```json
{"iio_uris": ["ip:192.168.2.1"], "timeout_seconds": 10}
```

CLI等价调用为 `uv run --locked gra-environment scan --iio-uri ip:192.168.2.1`；可重复 `--iio-uri`，最多16个上下文。同一个输出快照中的已知IIO地址会在后续CLI扫描中重连；Original Reviewer的临时对比也重查冻结IIO URI，不依赖设备继续广播。连接失败/超时、绑定缺失或非AD936x上下文有明确探针诊断，不伪造设备。

当前确定性适配的块是 `iio_fmcomms2_source`、`iio_fmcomms2_sink`、`iio_pluto_source`、`iio_pluto_sink`，覆盖暴露 `ad9361-phy` 与匹配IQ流设备的E316 IIO固件、FMComms及Pluto。通道数按实际I/Q扫描通道配对得到，不能把4个实数I/Q通道当成4个复数RF通道。通用 `iio_device_*`、属性写入和DDS控制块没有相同的RF能力适配，继续阻止执行。能打开但不含AD936x的本机IIO上下文记录为已连接、非受支持SDR，不冒充可执行射频设备或全局探针失败。

IR中的 `uri` 必须精确绑定扫描返回的地址，接受显式 `ip:host`、`usb:device` 或 `local:`；拒绝空URI、`ip:`/`usb:`自动选择及XML文件作为真实设备。快照包含地址、型号、实际RX/TX通道；设备报告 `hw_serial`/serial时，在预检与运行前再次核对。没有硬件序列号时明确使用URI/型号绑定，不能证明同一地址永远对应同一物理板卡，不生成假serial。

发现和预检仅创建libiio控制上下文、读取属性，不创建IIO buffer、不启用通道、不构造GNU Radio IIO块、不写频率/采样率/FIR。频率依据驱动的 `frequency_available` 核验；采样率由只读采集的 `sampling_frequency_available` 与当前FIR倍率归一化还原出状态无关的 `sample_rate_ranges`（`off_driver`/`off_grc`/`auto`/`design`），按节点 `filter_source` 分模式核验：`Off` 校验原生无FIR下限（GRC编译下限2.084MS/s，驱动下限2.083333MS/s），`Auto` 依据 `libad9361` 确定性的2×/4×内置FIR规则覆盖 [520833Hz, 板卡接口上限] 并给出预期FIR群延迟提示，`Design` 校验 `0 < fpass < fstop < samplerate/2` 及 `libad9361` 纯内存时钟链可解性，无法静态解析外部 `.ftr` 文件的 `File` 模式在预检标为 `unknown`。`flowgraph-ir_emit` 对越界硬件参数直接拒绝落盘并返回修订提示，不会污染离线 `Simulation` 阶段状态。

通过原有审查/实验/交付、预检和用户批准后，Runner才构造实际GNU Radio IIO块并配置硬件。它在 `graph.start()` 前用libiio回读LO及有效I/Q采样率；序列号/型号变化、I/Q速率不一致或驱动调整请求值会阻止启动流。该回读仅验证启动配置，不声称已经实现逐段跳频、硬件时标或RF质量验收。

为防USB、IP等URI别名绕过设备互斥，当前IIO连接/运行共用一个项目IIO锁，因此同一项目内IIO任务串行；同一run中的多通道和RX/TX仍可一起运行。扫描遇运行器持锁时报告device_busy，不抢占设备。实际TX继续需要现有的明确发射确认。

控制接口与构造边界依据官方[libiio 0.25绑定](https://github.com/analogdevicesinc/libiio/blob/v0.25/bindings/python/iio.py)和[GNU Radio IIO实现](https://github.com/gnuradio/gnuradio/blob/v3.10.9.2/gr-iio/lib/device_source_impl.cc)。2026-11-22已用项目Python只读连接 `ip:192.168.1.10`，识别ANTSDR Rev.C（Z7020-AD9361）、2RX/2TX和实际serial；430MHz/3MS/s的RX/TX七项检查通过。该次驱动当前速率范围为[2083333,30720000]S/s，1MS/s的FIR重配置支持未验证。前后LO与采样率属性一致，未创建buffer、未启动RF；这不是实机收发或吞吐验收。

## 批准与运行一致性

补充：现在支持 Linux ALSA `audio_sink`；空 `device_name` 按 GNU Radio 的默认输出配置解析，扫描包含 `default` 等逻辑 PCM。音频按 PCM 地址绑定，无需 SDR serial；预检只打开能力句柄并查询联合采样率/声道限制，频率项标为不适用，不播放声音。音频输出共用播放锁以避免默认路由与物理设备别名冲突；仍需显式批准。环境扫描与原始审查上下文向 Agent 提供当前预检能力和配置诊断，详情见 [改进说明](2026-10-15-contracts-handoffs-progress.md)。

每次批准绑定当前 IR/epoch、TaskSpec、审查产物、交付 Python/GRC 哈希、输入哈希、块定义、环境快照、设备及通道配置、Python/用户/显示环境、runner 版本、窗口完成策略和运行时限。预检和批准有效期为五分钟；修改 IR、任务信息、输入或运行时限后必须重新预检批准。新的预检会撤销旧批准，历史证据保留。

交付校验复用确定性夹具生成的预期哈希，以及按 IR 内容、GRC 可执行语义、安装模板和 emitter 实现绑定的成功校验结果。缓存仅存在于进程内且有大小上限；真实夹具文件、GRC、编译 Python、日志和模板字节仍重新核对，文件修改不能靠缓存继续执行。审批时既在校验前检查过期，也在校验结束后检查，避免耗时校验产生已经过期的批准。这些优化不延长五分钟有效期，也不省略启动前的设备复检。

批准是一次性的：运行器取得设备锁后、复检之前就原子记录消费。复检失败、启动失败或停止后再次执行也需要新的明确批准。不同任务不能通过本应用同时操作同一设备。指定时长时，计时从 worker 即将调用 `graph.start()` 开始，预检和流图构造不计入。到期会请求停止并等待同一进程清理流程，正常清理完成记为 `duration_reached`。流图自然结束在前时记为 `executed`，报告中的实际耗时包含启动和清理。代码快照校验后才在 worker 中执行。强制终止的驱动可能无法留下完整生命周期记录，报告保留停止原因和进程退出信息，不推断清理成功。

这是本机单用户 UI/CLI 的批准边界，不是多租户鉴权系统。批准记录中的有效 UID 标识本机进程，不构成远程身份认证。

## API 与 CLI

`GET /api/tasks/{id}/hardware` 返回最近的 preflight、approval、runtime 和 running 状态。

| 操作 | API |
| --- | --- |
| 预检 | `POST /api/tasks/{id}/hardware/preflight` |
| 明确批准 | `POST /api/tasks/{id}/hardware/approval` |
| 启动 | `POST /api/tasks/{id}/hardware/execution` |
| 停止 | `POST /api/tasks/{id}/hardware/execution/stop` |

软件与硬件运行的请求都支持可选 `duration_seconds`，单位为秒，须为有限正数。硬件预检、批准和启动使用相同的 `base_ir_id`、`experiment_id`、`review_id`、当前 epoch 与时长。时长变化后重新预检并批准。批准请求另含 `preflight_id`、`confirmed:true`，TX 另需 `transmit_confirmed:true`。启动请求另含 `preflight_id`、`approval_id`。后台重复验证全部门禁。软件使用 `/execution` 或 `gra-execute`。

CLI 安装在 uv 管理的 `.venv`，运行 `uv run --locked gra-hardware --help` 查看通用参数。`gra-execute` 和 `gra-hardware` 都接受 `--duration-seconds` 和 `--completion-policy auto|eof|window_close`。对指定时长的实机运行，在以下三个子命令前传入相同的时长和设计参数。

```text
preflight
approve --preflight-id <ID> --confirm-hardware-execution [--confirm-transmit]
run --preflight-id <ID> --approval-id <ID>
```

API 和 CLI 均使用同一硬件服务。运行报告与证据位于任务目录：

```text
hardware-preflight.json                     最近预检
hardware-preflights/<ID>/                   每通道请求、结果、日志及报告
hardware-approval.json                      最近批准
hardware-approvals/<ID>.json                不可变批准
hardware-approvals/<ID>.consumed.json        消费记录
```

软件与硬件 Runner 共用运行根目录下的 `runs/<task_hash>/`，只保存当前 `stdout.log`、`stderr.log`、`report.json`；Web Artifacts 中通过 `runner/` 查看这三个文件。`task_hash` 由 session_id 与 task_id 的 JSON 数组 SHA-256 稳定生成，epoch 只参与原有审批核验，不改变目录。详见 [Runner 记录和输出契约](runner.md)。

报告包括各通道实际频率与采样率、退出码、停止/超时、设备驱动诊断行、输出文件字节数/哈希及 stop/wait 状态。探针与批准仍保留独立证据；运行报告内嵌生命周期、已执行代码哈希和实时复检结果，读取已完成报告时核验报告与当前日志的哈希。`executed` 表示进程及生命周期正常完成，不代表射频指标通过。短字符式 UHD U/O 提示保留在原日志中；诊断行提取仅识别明确的 underflow/overflow 等文本，不是完整丢样计数器。

适配器参考本机 GNU Radio API 与官方 [UHD 接口](https://www.gnuradio.org/doc/doxygen/classgr_1_1uhd_1_1usrp__block.html)、[SoapySDR Python 接口](https://github.com/pothosware/SoapySDR/wiki/PythonSupport)。gr-soapy 构造与 start 的边界依据对应版本的[官方实现](https://github.com/gnuradio/gnuradio/blob/v3.10.9.2/gr-soapy/lib/block_impl.cc)。

## 本次验证结果

- 后端全量 `uv run --locked python -m unittest discover -s tests -t . -q`：178 项通过；新增硬件相关 23 项，覆盖实际硬件 IR 审查/编译及 DSP 实验门禁、七项检查、范围间隙和步长、精确设备身份、只读查询、TX 二次确认、失效/过期/一次性批准、复检变化、任务间设备锁、进程停止/超时和证据篡改。
- 前端：26 项测试通过，`pnpm build` 成功。硬件页面不会自动批准，失败/过期/旧 IR 预检不可启动，修改时限撤销确认，TX 另需确认，Stop 仅作用于当前硬件进程。
- 完整获审查 UHD IR：离线核心实验预测通过、完整原图编译成功；针对不存在的序列号，真实 UHD 驱动预检报告无法访问设备，批准被阻止。此负例的设备扫描与审查资料为测试夹具，不代表本机存在 USRP。
- 硬件 runner 生命周期：用真实 GNU Radio 的离线替身流图验证启动、stop/wait、停止、超时和报告；替身的硬件能力为模拟，未产生 RF 收发。
- 本机真实 RTL-SDR：通过 gr-soapy + SoapySDRUtil 路径完成七项只读能力检查。被检查请求为 RX 通道 0、100 MHz、2.4 MS/s；频率查询范围为 23.999 MHz–1.764001 GHz，采样率查询范围为 225001–300000 与 900001–3200000 S/s。查询进程使用 `.venv/bin/python`、当前 UID；没有调用设置频率、设置采样率或 start，没有开始采集。原始只读检查结果留在忽略的 `.cache/hardware-readonly-check/`。
- 在线 WebUI 已加载全部硬件 API；数字 `1` 不能冒充明确的布尔批准。没有为上述 RTL-SDR 创建执行批准，也没有运行实际硬件流图。实际采集/发射仍需操作者在前端批准具体获审查流图。

## 2026-10-12 实际接收验证

后续按用户明确要求，已在真实 RTL2832U + R820T2 上完成 433 MHz / 2.048 MS/s 的 60 秒 QtGUI 瀑布图接收。原图、核心、实验方案审查和 14 项离线预测通过后，七项预检全部 passed；一次性批准被消费，Hardware Runner 回读目标频率/采样率，保存真实截图并正常 stop/wait，退出码 0。详细证据、实施中发现的阻塞及驱动告警见 [真实硬件验收记录](2026-10-12-real-rtl-sdr-waterfall.md)。

Planner 的等待方式与时限分离，默认等待有限／定时图；持续／未知图返回运行 ID。
后台结果由 `gnu-radio-runner_get` 读取，停止工具必须指定同一 `run_id`。
Execution 的停止请求 JSON 为 `{ "run_id": "hardware-run-…" }`；等待设备清理并返回日志。
对最近一次已结束运行重复停止返回该次结果；新运行开始后，旧 ID 的查询和停止都返回 `RUN_EXPIRED`（HTTP 410）。
