# 通用测量与流图支持范围（2026-10-05）

## 预测与实际值

此前 `dsp-experiment/v1` 只接受九个固定数字指标，确实不够通用。现在指标名称
由 Analyst 选择，方案同时声明值类型、理论预期 / 区间、容差、单位、推导与测量代码。
Reviewer 审批整份方案后才执行测量，Analyst 最终 `prediction_results` 必须复制
已验证的比较结果，包含预测类型 / 值和实际值，缺失或更改会被拒绝。

`simulation_plan.measurement_program` 包含：

```json
{
  "language": "python",
  "source": "def measure(captures):\n    # Read actual capture files; return typed observations\n    ...\n",
  "outputs": [
    {"asset_id": "capture", "metrics": [
      {"name": "phase_step", "value_type": "number"},
      {"name": "selected_bins", "value_type": "array"},
      {"name": "lock_detected", "value_type": "boolean"}
    ]}
  ]
}
```

量名没有白名单。JSON 编码支持 number、integer、boolean、string、array、object、
null；数组和对象中的数值可以递归比较容差。`expected` 保存完整理论值，或使用
标量 `minimum/maximum`。测量 Python 在 uv 环境的独立限时进程运行，传入的是
实际输出 path / format / metadata，不传入预测值；源码、输入合同、结果 JSON、
日志和运行证据都做 SHA 核对。程序需要读取实际数据，不能把理论预期返回为测量。
方法的科学合理性由独立 Reviewer 判断，执行器验证类型、比较和证据完整性。

新实验提交入口强制要求 `measurement_program`，省略时拒绝；Schema 对历史
文件保留兼容。旧固定指标读取器仅用于没有该字段的历史实验，保留旧审批和
报告可验证性；新 Analyst 自行提交测量方案，不以旧列表选择预测量。
更改测量代码或类型会得到新 experiment ID，必须重新审查。原始 IQ 的采样率
来自声明事实，程序使用该事实推导频率时必须说明，不能称为从裸文件读出的元数据。

实现为 `src/gnu_radio_dsp_experiment/measurements.py`、workflow 集成与三个 Schema。
测量过程的 Python 函数是实验分析代码，不代表原流图 IR 已支持 Embedded Python。

验证包括：真实 cf32 自定义相位测量，任意名字与七种 JSON 类型；实际 GNU Radio
WAV 捕获的六项自定义数字、数组、对象、布尔、字符串、null；实际值交付、源码
变更后审批失效、坏输出 / NaN / 篡改拒绝、新提交遗漏程序拒绝和超时终止。
OpenCode 实际发布的工具 Schema 已核对测量程序必需。完整检查为后端 155 项、
前端 18 项全部通过，生产构建通过。原先两组真实 Agent 和完整流图验收仍见
[`2026-10-04-repair-executor-e2e.md`](2026-10-04-repair-executor-e2e.md)。

## 是否逐块枚举接口

安装 Registry 扫描当前 564 个 `.block.yml` 记录，图生成遍历 IR 并使用
`graph.new_block(block_id)`，参数和动态端口交给本机 GRC。没有分别编写 AM、
file_source、freq_sink 的 Python 构造 API。`qt_worker.py` 是 QtGUI 类流图的
QApplication 生命周期适配：导入交付的 graph 类，start/show、截图、stop/wait/close；
不计算 FFT，也不构造某个频谱 block。

仍存在运行后端类别判断和支持范围：DSP 测试不启用 GUI，且不支持硬件 / 网络；
最终执行器支持离线文件和 QtGUI，拒绝硬件图。目录驱动不等于全部 GNU Radio
功能已支持；旧测试输入生成器目前只有两种解析信号，最终执行器的摘要观测也
仍只有少量格式，二者不应被称为完整通用运行 / 验证系统。

## 停止、编辑和运行

- **最终流图**：Execution → Stop execution；后端停止独立进程组，先 TERM，
  3 秒未退出再 KILL，并有超时。真实 QtGUI 窗口启动后停止、再次运行已通过。
- **Agent 对话**：当前没有明显 UI Stop；底层 OpenCode 有
  `POST /session/{sessionID}/abort`，故障实验使用过此接口。本项目尚未贯通它。
- **编译 / DSP 实验**：有超时进程组终止，尚未建立统一用户取消入口。建议后续
  统一 task cancellation，分别停止 Agent、编译、测试和最终执行，并保留取消证据。
- **前端语义编辑**：通过带 base IR 的 `/operations` 更新任务的权威 JSON IR，
  推进 epoch 并失效旧审批 / 实验；SQLite 存元数据与布局，不保存第二份权威 IR。
  仅拖动或缩放只改布局。新 IR 能通过 `/continue` 走完整审批、实验和交付链，
  编辑本身不会自动启动该链。当前可以给 Planner 发继续消息，但缺少专用继续入口。
- **独立执行按键**：Execution → Run final flowgraph，执行当前完整交付图，
  需要审批、DSP 实验和 Analyst 放行；它与核心仿真分别记录。

## Python 环境

Web 最终执行报告实际记录 `.venv/bin/python`，由 `sys.executable` 选用 uv 环境。
`.venv/bin/python` 链接系统 Python 是虚拟环境正常构造，GNU Radio / PyQt 则通过
system-site-packages 读取发行版依赖。项目 Python 包依赖由 uv 锁定。

产物中的 `#!/usr/bin/env python3` 与 GRC `run_command={python} -u {filename}`
仍是 GRC 默认值；从外部系统 GRC 直接 Run 未固定到 uv。当前应使用 Web
Execution 或 `uv run --locked gra-execute`；不能声称外部 GRC Run 已保证 `.venv`。
建议后续为新交付生成明确的 uv launcher，并按生成契约版本迁移，避免直接更改
已有 GRC 后使既有编译哈希和交付失效。该部分本次没有暗中修改历史产物。

## 向量与函数

通用化尚未完成。基础向量流的 vlen 整数 / 简单变量有预校验，Registry 包含
stream_to_vector 等块；复杂 `${vlen*num_items}` 依赖真实 GRC 校验，未完成
向量链的完整实测。IR literal / variable 仍是标量，不能通用表示数组、复数、
FIR taps 列表或函数表达式；数组字符串会被生成成字符串，并非数组。

原图 IR 尚无函数声明 / 调用、Embedded Python 模块或自定义块源码交付协议，
不能声称支持用户函数和 lambda。建议先扩展 typed array / complex / shape，
再增加结构化表达式与经过审批的自定义块源码产物，把代码 hash、接口签名和测试
加入审查 / 编译契约。测量模块的 Python 能解析向量输出，但没有补齐这些 IR 能力。

性能重构和 Analyst / Reviewer 子对话展示仍仅提出建议，没有实施。
