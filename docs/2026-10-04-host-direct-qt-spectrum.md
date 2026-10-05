# 主机直运行与 QT 频谱窗口验证（2026-10-04）

## 范围与变更

当前 Agent 主路径 `DspExperimentWorkflow` 的仿真图编译和执行不再调用
Bubblewrap：GRC 由主机 `grcc` 编译，生成的 Python 由主机 `/usr/bin/python3`
执行。仍有超时、CPU/地址空间/文件大小限制，实验输出映射到任务私有相对路径，
运行前后核对确定输入的 SHA-256，报告记录 `execution_mode=host_direct`。
这**不是安全沙箱**：进程可以看到主机文件、网络和显示会话。旧的
`gnu-radio-simulation_run` 兼容入口尚保持原 Bubblewrap 契约，不在 Agent 主路径。
输出布局已纳入新实验 ID 的指纹；旧布局中途保存的实验不能沿用旧审批，须重新提交
实验方案并复审。

DSP 核心实验的既有门禁未改变：Reviewer 先审批原图和核心，再审批 Analyst 的
测试方案；实验图不接受硬件、QT GUI 或网络 block。完整原图仅在实验通过后生成、
编译，不被自动运行。因此下述 QT 窗口检查是单独的显示功能验证，不是 Analyst
实验 `passed`，也不证明原任务的 DSP 或 SDR 链路正确。

## 实际验证

运行命令：

```bash
PYTHONPATH=src /usr/bin/python3 tools/qt_spectrum_smoke.py \
  --output-dir .cache/gnu-radio-agent/validation/qt-spectrum-20261004-b
```

该工具生成一个 48 kS/s 的 +8 kHz 复数余弦源，经过限速块送入
`qtgui_freq_sink_x`。GRC 的 `generate_options=qt_gui`，`grcc 3.10.9.2`
编译返回 0；生成的 Python 在当前 `DISPLAY=:0` 主机显示会话运行返回 0。
窗口报告 `window_visible=true`，捕获尺寸为 459×456，截图在
`.cache/gnu-radio-agent/validation/qt-spectrum-20261004-b/spectrum.png`；
峰值目视位于约 +8 kHz。完整 GRC、Python、运行日志和机器可读报告保存在同目录。

同一命令若留在外层终端沙箱中，QT 会报 `could not connect to display :0`，
所以本次窗口验证是在获准访问显示会话的主机环境执行。这说明 GRC/Qt 设计可运行，
也说明只移除项目内部 Bubblewrap 不足以消除外层运行环境的显示权限限制。

`make check`：92 项，91 通过、1 跳过；跳过的是旧兼容 Runner 所需的
Bubblewrap namespace 集成测试。当前 DSP 主路径的真实生成输入、GRC 编译和
主机运行集成测试已通过。

## 仍待决策

是否将真实 GUI 窗口纳入 Agent 自动验证，需要单独设计许可与证据：窗口可能持续
运行、弹到用户桌面，还可能在完整原图中与硬件或网络块并存。不能因这次独立
频谱冒烟成功，就让 Analyst 自动执行任意获批原图。
