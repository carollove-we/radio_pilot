# Runner 记录和文件输出

软件和硬件运行共用执行、进程清理和文件核验。审批绑定交付、IR 和 session/task/epoch。硬件仍需预检、明确批准及 TX 单独批准。Web 中通过 Agent 对话提出运行、停止或获取报告，由 Planner 调用 Runner 工具并反馈结果。

Worker 的启动上限默认为软件 10 秒、硬件 30 秒，覆盖流图构建、设备读回和 `graph.start()`。Worker 对已批准输入的复核采用分块哈希，预算为 `min(300, 10 + 输入总字节数 / 32 MiB)` 秒；复核完成后开始计算启动上限。预检及批准校验各自先行。指定的运行时长从调用 `graph.start()` 前计时，限制设备可能已激活但启动调用尚未返回的时间。后台启动只在该调用成功后返回运行中，提前结束则返回最终结果。

启动超时后的工具结果包含 `startup_timeout`，记录超时阶段、触发的时限及输入校验、流图构建和设备读回的状态。正常结果省略该字段。启动前收到停止信号也会清理并返回该次运行的日志和报告。

运行根目录默认为 `.cache/gnu-radio-agent/runs`，每个任务的运行记录为：

```text
runs/<task_hash>/
  stdout.log
  stderr.log
  report.json
```

`task_hash = sha256(json.dumps([session_id, task_id], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))`。它只命名目录；报告另外保存 session_id、task_id、IR ID、epoch、run_id。epoch 或设计内容改变不切换记录目录。Web Artifacts 使用任务内的逻辑名称 `runner/stdout.log`、`runner/stderr.log`、`runner/report.json` 访问当前记录，`record_directory` 给出实际位置。

开始运行前先检查既有门禁和批准，取得任务锁、全部目标路径锁；硬件另外取得设备锁。锁覆盖进程及其后代清理、文件核验和报告落盘。同一任务只能有一个活动运行，不同任务也不能同时写同一输出路径。门禁或锁拒绝不覆盖上次记录。目标路径锁在同一系统用户的不同项目目录和 CLI 运行之间共享。

锁取得后记录目标文件的存在性、设备/inode、大小、mtime/ctime、SHA-256，将报告初始化为 `starting` 并覆盖两份日志。请求、批准代码快照和生命周期传输使用临时目录；结果和诊断写入三份持久文件后清理临时目录。硬件预检和批准的证据仍独立保存，不能用旧运行报告授权新运行。升级后该任务首次新运行开始时清除旧 `executions/`、`hardware-runs/` 和两份旧运行报告指针；数据库只保留最近一次 Runner 的轻量索引，不再备份整份报告。

所有输出使用已编译交付物中 IR 声明的目标路径，不传入替代输出路径，不复制或发布产物。File Sink 的 append 与 overwrite 以及 EPB 自身写入方式不变。现有运行确认显示目标和模式；自定义 EPB 无法静态确定的模式显示 `graph_defined`。异常留下的部分文件保留在目标路径，不回滚原文件。

收尾在进程树清理后检查目标文件，记录大小、哈希和格式测量。未出现和未更新的旧文件不能算作本次输出；同内容重新写入只要文件状态确实更新，仍可属于本次运行。报告是本次观测结果，之后目标文件被外部修改不会改写报告，也不会把文件内容重新认作旧运行的证据。

IR 输出 asset 的 `format` 与 `metadata` 定义文件约定。支持的可选 metadata 字段：

| 字段 | 核验 |
|---|---|
| `allow_empty` | 布尔值；默认不允许空输出。显式 `expected_bytes: 0` 或 `expected_frames: 0` 也声明允许为空 |
| `min_bytes` | 最小总字节数，非负整数 |
| `expected_bytes` | 期望总字节数，非负整数 |
| `expected_frames` | 期望文件总帧数，非负整数；追加写入时包含原有数据 |
| `channels` | 正整数；核验原始数据帧对齐或 WAV 通道数 |
| `sample_rate_hz` | WAV 采样率；裸 IQ 文件自身不包含采样率，不能据此声称已实测采样率 |

另外检查原始 CF32/F32 数据帧对齐、WAV 头与负载一致性、JSON 可解析性。CF32/F32 文件逐块检测非有限样本，发现后将产物标为 `invalid`，在 `outputs[].error` 中给出首个异常分量的字节偏移。JSON 中的非有限数字及未配对的 Unicode 代理项也标为 `invalid`。原始文件保留，报告记录错误。对本次新写入的 JSON/CSV/TXT 文本输出，8 KiB 以内直接随 `outputs[].content` 返回解析后的对象或文本（`content_truncated: false`）；超过 8 KiB 仅返回有界预览 `content_preview`（及中小 JSON 的顶层结构摘要 `content_summary`，`content_truncated: true`），不复制目标产物到内部目录。格式有效与实测指标不等同于 DSP 或 RF 验收；未声明长度时，不能仅凭非空文件证明全部样本被消费。异常退出后的文件完整性未确认时标记 `incomplete`。

报告字段分别表达执行和文件状态：

| 字段 | 常见值 |
|---|---|
| `status` | `starting`、`running`、`awaiting_window_close`、`finished` |
| `process_outcome` | `executed`、`duration_reached`、`stopped`、`timed_out`、`runtime_failed`、`blocked` |
| 每个输出的 `status` | `valid`、`missing`、`unchanged`、`incomplete`、`invalid` |
| `output_status` | `none`、`valid`、`missing`、`incomplete` |
| `outcome` | 原有整体结果；正常退出但文件缺失为 `output_missing`，不完整为 `output_incomplete` |

`missing_outputs` 包括缺失和未更新旧文件；`incomplete_outputs` 包括格式/长度不合约定或无法确认完整性的文件。异常堆栈和探针诊断保留在日志中，并在报告反馈错误。

Runner 查询只读取这一个当前记录。最近一次已结束的运行可重复查询或停止；新运行进入 `starting` 后，旧 run_id 的查询或停止统一返回 `RUN_EXPIRED`（HTTP 410），不能停止新进程或读取被覆盖的旧日志。不指定 run_id 时返回当前或最近一次运行。服务重启仍按持久记录判断代次；缺少最终报告且所有者进程已结束时返回 `interrupted`，不推断成功。
