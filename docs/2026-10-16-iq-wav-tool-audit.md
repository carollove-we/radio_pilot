# IQ → WAV 真实 Agent 测试与工具调用审计

2026-10-16，使用已配置的 `deepseek1/deepseek-flash`，从空任务开始运行两轮 Planner → 原图 Reviewer → Analyst 选核 → core Reviewer → Analyst 实验设计 → experiment Reviewer → Analyst 仿真与交付，最后调用 Execute 执行原始流图。用户已明确授权真实模型测试；发送合成测试要求、路径、哈希及设计审查上下文，没有上传 IQ 二进制或 API Key。

## 界面改动

Execute 的离线执行、硬件执行均移除时长输入。离线启动和硬件预检只发送当前 IR、experiment、review 三个标识。后端超时及 QtGUI 观察策略保留；硬件审批和执行沿用预检绑定的时长与超时，只读展示时长，保留显式硬件审批。

## 测试输入与实际输出

正式输入为 `outputs/iq-wav-e2e-20261016/input.cf32`，无头、小端复数 float32，48,000 Hz、48,000 点，共 384,000 字节：

```text
x[n] = (0.5 + 0.25*cos(2*pi*1000*n/48000))*exp(j*2*pi*6000*n/48000)
n = 0..47999
SHA-256 = f5e25ccec20d6bfca3b717540f837a54cda616450c45a4ca68660ead8c02192c
```

要求有限文件源读一次，输出 `abs(I+jQ)`，保留 DC，不作去均值、归一化、重采样或 FM 解调。Analyst 自行选择独立的确定性仿真夹具、测量源码和预测对象，未用正式输入代替仿真夹具。

| 项目 | 第一轮 | 修正后第二轮 |
|---|---|---|
| 任务 | `task-51f660f7864d6e10` | `task-b2857cd046409cca` |
| 最终文件 | `outputs/iq-wav-e2e-20261016/output.wav` | `outputs/iq-wav-e2e-20261016/output_after.wav` |
| 最终执行 | executed，0.402 s | executed，0.302 s |
| WAV | 单声道、48 kHz、PCM16、48,000 帧、1 秒 | 同左 |
| 最大绝对误差 | 0.00003512 | 同左 |
| RMSE | 0.00001877 | 同左 |
| 去 DC 后主频 | 1,000 Hz | 同左 |

两轮 WAV 都是 96,044 字节，SHA-256 为 `7872b192e01a89c22ba0b1b5d921cb9a974c75b52c7a862a0a93eb8c215c8e2d`。使用独立 NumPy/WAV 读取校验逐样本幅值；正式输入哈希保持不变。最终执行器使用项目 `.venv/bin/python`，第二轮退出码 0，无超时、无停止、stderr 为空；八项 Agent 预测全部通过。

## 调用量与耗时

工具次数统计根会话和全部子会话，包含 native `task` 调用；错误计入失败调用。字节数为 UTF-8 工具输出与错误文本，不含模型自己生成的参数。Agent 耗时从第一条 assistant 创建到最后一条完成，不含之后单独执行原图。

| 指标 | 第一轮 | 修正后第二轮 |
|---|---:|---:|
| 全部工具调用 | 69 | 42 |
| 失败调用 | 14 | 0 |
| context_read | 19 | 7 |
| context 返回字节 | 158,806 | 134,578 |
| blocks_describe | 12 | 6 |
| 全部工具返回字节，含错误 | 330,521 | 301,019 |
| 按返回字节 / 4 估算 token | 82,630 | 75,255 |
| OpenCode 记录的 fresh input token | 336,288 | 300,748 |
| OpenCode 记录的总 token，含缓存输入 | 2,143,429 | 1,118,184 |
| Agent 总耗时 | 701.435 s | 497.380 s |
| 非 task 工具耗时合计 | 101.305 s | 76.701 s |

总调用减少 39.1%，context 读取减少 63.2%，总耗时减少 29.1%。供应商 token 来自 assistant 元数据，不能与按工具字节估算的 token 混用；含缓存的总 token 不等于按统一单价计费的 token。工具耗时合计可能包含并行调用，不能直接当作模型以外的墙钟耗时。

两轮均自行完成，无死循环，也没有触发监控停止。第二轮 7 次上下文读取分别为 Planner 初始一次、三个独立 Reviewer 各一次、同一个 Analyst 在三个阶段各一次；无分页往返。各 Reviewer 审批证明均绑定自己的真实会话和对应 context_id；Analyst 连续三个阶段复用同任务同角色会话。

## 发现与修正

第一轮失败集中在契约和交接，而非 DSP 执行：错误 scope/context_id 的恢复链 4 次；审批附带非空 findings 3 次；仿真路径或参数层级错误 3 次；手抄 prediction_results 不一致 2 次；IR 枚举参数和 native task 参数各 1 次。

- 携带交接 context_id 时由 reader 确定 scope；错误 scope 给出精确重试参数，过期版本先持久化可读取的新快照。按阶段隔离 Analyst 与 Reviewer 的当前上下文缓存。
- native task 的简短 description 作为目标，宿主生成交接；Planner 不再重复构造交接 JSON、逐阶段读取 task context。角色指引说明枚举参数、原生委派参数和包内证据复用。
- core 审查补齐原图边界块定义。已有完整块证据无需再次查询。
- JSON Schema 声明仿真路径约束和 approved 时 findings 为空，与后端原有校验一致。
- Analyst 报告引用 simulation_report_id 即可，宿主关联经验证的完整 prediction_checks；显式提交伪造或不一致结果仍拒绝。

最终日志检查还发现，两个设计阶段把本阶段尚待生成的 core／experiment 标成缺失。已根据现有 STAGES 的结果定义修正，并新增回归；Reviewer 缺少审查对象仍不能得到 receipt。这一状态标记修正在第二轮后完成，没有再启动第三轮模型测试。离线回放本轮保存的七份阶段上下文均返回 complete，无分页，context_id 保持一致。

## 验证与剩余限制

现有 uv 环境后端全量 **265 项**通过；前端及宿主工具 **56 项**通过；TypeScript、生产构建、Ruff、`git diff --check` 通过。覆盖无时长覆盖的 Execute 请求、预检绑定值传递、scope 恢复、阶段缓存隔离、完整证据及会话绑定、报告自动关联与伪造结果拒绝。

第二轮仍有 3 次包内已有块定义的重复 describe，Reviewer 进行了 4 次不同的 websearch。因此不能称为完全没有冗余。剩余总耗时仍明显高于实际 GNU Radio 执行；模型生成、审查查证和网络延迟占据主要时间，消除失败重试没有消除这些耗时。

两轮使用相同正式 IQ 与需求，但模型会自行选择仿真夹具、预测及搜索；这是两次真实运行的观测对比，不能视为严格受控性能基准，也不证明任意任务均不会循环。本次不涉及真实硬件、QtGUI、动态端口或函数嵌入。

原始审计材料保存在 `.cache/e2e-iq-wav-20261016/` 和 `.cache/e2e-iq-wav-20261016-after/`，包含工具调用、会话元数据、统计、执行报告、独立 WAV 校验和测试日志；业务产物位于各任务的 `.cache/gnu-radio-agent/runs/<task_id>/`，未将这些上下文与运行缓存加入 Git。
