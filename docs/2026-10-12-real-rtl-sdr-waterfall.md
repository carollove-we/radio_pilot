# 2026-10-12 真实 RTL-SDR 瀑布图任务

按用户要求完成 USB RTL2832U + R820T2 接收：中心频率 433 MHz，采样率 2.048 MS/s，QtGUI 输出 IQ 瀑布图。任务页面：[task-8c35a62fd4387ea4](http://localhost:8010/#task-8c35a62fd4387ea4)。

用户在 WebUI 保存模型连接后，Planner 使用已配置的 `deepseek1/deepseek-flash`。初次扫描只有音频设备；重新插入后，USB/Soapy 发现 `rtlsdr` 设备，序列号指纹 `89e2f31b8fee`，绑定 `device-bdd129e76566`。

实施中处理了三项阻塞：

1. 首版 hardware binding 增添扫描没有的字段；经独立审查，Planner 修订为扫描所支持的声明。
2. 直接硬件到 QtGUI 的两节点图没有现行流程允许提取的离线核心。实施方案增加 `blocks_copy`，保持复数 IQ 原值、顺序与采样率。更新需求使旧审批失效，Planner 重新审查并生成带 lineage 的第三版 IR。
3. Analyst 最终报告多次未精确复制冻结的 `prediction_checks`，被拒绝；最终修正后，正式 `release` 报告成功保存。未放宽证据校验。

最终流图为 `soapy_rtlsdr_source → blocks_copy → qtgui_waterfall_sink_x`；IR `flowgraph-ir-91b1493ab1f0ebb4`，epoch 3。原图、核心与实验方案审查全部 approved。4096 样本复数测试输入包含非零实虚部、相位与偏置，14 项预测全部通过，最大复数差值 `4.111507819176492e-08`。离线测试验证 Copy 数据通路，不能替代实际 RF 或 QtGUI 内部 FFT 验证。

完整 GRC/Python 编译后，七项确定性硬件预检全部 passed，记录一次性明确批准，再启动 Hardware Runner：

- Preflight：`preflight-a38dc79618204ce3`；approval：`approval-ab44c2b322084bf5`（已消费）。
- Run：`hardware-run-3fdbd69238804a5e`；report：`hardware-runtime-2135e16b841f4ea9`。
- 驱动回读 RX 通道 0、433,000,000 Hz、2,048,000 samples/s。
- Qt 观测 60 秒，进程耗时 62.53 秒；退出码 0，未超时，窗口已显示，截图已保存，stop/wait 完成。
- 使用 uv 管理的项目 `.venv/bin/python`，主机直接执行，仅 RX。
- 截图 SHA-256：`95134df446380d6f430aaad92db9ae3970f0e2d4c4c91b44b949b77ea046c904`。

产物副本位于 `outputs/rtl-sdr-433mhz-2048ksps-20261012/`，包含瀑布图、GRC/Python、IR、Analyst 报告、硬件预检/批准/运行报告和驱动日志。正式不可变证据位于对应任务 `.cache` 目录，导出时已通过 HardwareExecution.read 验证报告及文件哈希。

运行日志有一次 `[R82XX] PLL not locked!`。请求参数回读及数据流生命周期正常，但未做独立 PLL 锁定传感器、频率校准或丢样计数实测；保留该告警，不将其描述成已验证锁定或零丢样。
