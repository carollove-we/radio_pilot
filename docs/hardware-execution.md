# Hardware Preflight 与硬件执行

交付后的硬件流图现在有独立的执行路径：

```text
原图审查 → 核心审查 → 测试方案审查 → 离线 DSP 实验通过 → Analyst release
  → Hardware Preflight（确定性程序）
  → Explicit Hardware Execution Approval（用户）
  → Hardware Runner（限时、可停止）
  → Hardware Runtime Report
```

前端 Execution 页识别硬件 IR，显示 Hardware Preflight、七项证据、设备配置、批准复选框、运行与停止按钮，以及运行报告。通过预检不会自动批准或启动硬件。含 TX 的图需要额外勾选发射确认。Agent 仍负责设计与分析；它没有硬件批准或运行工具，也没有 bash/webfetch 权限。Planner 的 `release` 只交付代码，不代表硬件已执行。

## 确定性检查

- Driver installed：运行进程使用的驱动及控制查询绑定可以导入。
- Device accessible：用 IR 中明确的驱动、序列号打开设备，核对扫描绑定中的身份指纹。
- Frequency supported：对每个 RX/TX 通道查询频率范围，检查所请求值。
- Sample rate supported：查询通道的采样率范围，检查离散步长与范围间隙；不自动替换成附近值。
- Channel supported：检查所请求物理通道；UHD 会按实际 stream channel 映射打开并读取信息。
- Permissions valid：由当前进程用户成功打开设备证明访问权限。枚举到设备、历史扫描和 `os.access` USB 节点均不能替代驱动打开；无法打开时，权限错误记为 failed，其他原因记为 unknown。
- Runtime environment ready：同一 uv Python 环境中的 GNU Radio 版本、所用 GNU Radio 模块、生成 Python 语法、输入可读、输出可写；Qt 图还要能创建 QApplication 并访问主机显示会话。

预检是单独的限时子进程，可以打开驱动控制句柄，但不会导入生成的流图、设置频率/采样率或启动数据流。设备能力不能查询、后端不支持、配置无法确定时记为 failed/unknown，七项全部 passed 才能批准。驱动的设备打开可能初始化硬件或加载固件；“预检不启动数据流”不等于完全不接触设备。

## 支持范围与配置

当前有 UHD USRP source/sink，以及 Soapy source/sink 两类适配器。Soapy 的具体插件从安装的 GRC 模板或 custom 块的 `driver` 参数取得，不为每种型号写一份 runner。需要系统提供 `gnuradio.uhd` 或 `gnuradio.soapy`；Soapy 预检优先使用 `.venv` 可导入的 `SoapySDR` 控制绑定；没有这个 Python 包时，使用 `SoapySDRUtil` 精确枚举身份及 gr-soapy 查询能力，构造时使用空设置参数，并不调用 start。具体设备插件仍必须已安装。某些本机 gr-soapy Python 版本不暴露硬件身份 getter，此时身份依据是精确枚举、批准的选择参数和启动前复检，报告明确记录这个依据。本次没有安装系统驱动。

UHD `dev_addr`/`dev_args`、Soapy `dev_args` 必须明确包含 `serial=...`，其指纹、驱动必须匹配 IR 绑定的扫描设备；禁止默认选择“第一个设备”。频率、采样率和通道配置从获审查 IR 与安装块默认值解析，不执行任意参数表达式。合法目录枚举（包括空枚举）可解析；UHD `fc32` 与 `complex` 等端口按本机 GRC 的别名和 item width 比对。

UHD 当前支持单主板、默认时钟与默认 subdevice 映射。预检仅接受设备身份选择参数（UHD：serial/addr/type/name；Soapy：serial/driver/label/addr），会阻止可能在驱动打开时更改硬件状态的额外设备参数。修改 master clock/subdevice、多主板及没有适配器的 audio/IIO/Osmocom 硬件图会被阻止，需要增加可以验证对应配置的适配器后才能运行。预检证明驱动声称支持请求值，不能证明 USB/网络持续吞吐、实际信号质量或 DSP 预测。运行前、设备对象完成配置后，runner 再读取实际频率与采样率；若驱动自动调整请求值，数据流不会启动。

## 批准与运行一致性

每次批准绑定当前 IR/epoch、TaskSpec、审查产物、交付 Python/GRC 哈希、输入哈希、块定义、环境快照、设备及通道配置、Python/用户/显示环境、runner 版本和运行时限。预检和批准有效期为五分钟；修改 IR、任务信息、输入或运行时限后必须重新预检批准。新的预检会撤销旧批准，历史证据保留。

批准是一次性的：运行器取得设备锁后、复检之前就原子记录消费。复检失败、启动失败或停止后再次执行也需要新的明确批准。不同任务不能通过本应用同时操作同一设备。进程组支持 Stop、超时 SIGTERM，三秒后仍未退出则 SIGKILL。代码快照校验后才在 worker 中执行；结束时调用 stop/wait，报告清理是否完成。强制终止的驱动可能无法留下完整生命周期记录，报告保留 timed_out 和进程退出信息，不推断清理成功。

这是本机单用户 UI/CLI 的批准边界，不是多租户鉴权系统。批准记录中的有效 UID 标识本机进程，不构成远程身份认证。

## API 与 CLI

`GET /api/tasks/{id}/hardware` 返回最近的 preflight、approval、runtime 和 running 状态。

| 操作 | API |
| --- | --- |
| 预检 | `POST /api/tasks/{id}/hardware/preflight` |
| 明确批准 | `POST /api/tasks/{id}/hardware/approval` |
| 启动 | `POST /api/tasks/{id}/hardware/execution` |
| 停止 | `POST /api/tasks/{id}/hardware/execution/stop` |

共用请求字段为 `base_ir_id`、`experiment_id`、`review_id`、`duration_seconds`（1–300）、`timeout_seconds`（不小于 duration+3，最大600）。批准请求另含 `preflight_id`、`confirmed:true`，TX 另需 `transmit_confirmed:true`；启动请求另含 `preflight_id`、`approval_id`。后台重复验证全部门禁，不能绕过前端按钮检查。原来的 `/execution` 与 `gra-execute` 始终拒绝硬件。

CLI 安装在 uv 管理的 `.venv`，运行 `uv run --locked gra-hardware --help` 查看通用参数。先提供 `--state-dir`、`--task-id`、`--expected-ir-id`、`--expected-experiment-id`、`--expected-review-id` 等通用参数，再选择独立子命令：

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
hardware-runtime.json                       最近运行报告
hardware-runs/<ID>/                         代码快照、日志、生命周期、报告、可选 Qt 截图
```

报告包括各通道实际频率与采样率、退出码、停止/超时、设备驱动诊断行、输出文件字节数/哈希及 stop/wait 状态。全部探针和运行证据带哈希；读取时验证历史报告及证据一致性。`executed` 表示进程及生命周期正常完成，不代表射频指标通过。短字符式 UHD U/O 提示保留在原日志中；诊断行提取仅识别明确的 underflow/overflow 等文本，不是完整丢样计数器。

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
