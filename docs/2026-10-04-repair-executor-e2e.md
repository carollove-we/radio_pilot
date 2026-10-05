# 设计修复与完整流图验收（2026-10-04）

本次停止了有错误的旧 AM 实验和 Qt 原始裸 IQ 指标方案，保留历史证据，修订后
重新经过所需独立审批。使用项目 uv `.venv`（Python 3.12.3）、本机 GNU Radio
3.10.9.2、OpenCode 1.18.31 和真实 DeepSeek Agent 完成两组设计；先验证交付流图，
再接入最终执行器，通过正式 Web API 重复两组实验。没有用测试 host 代替真实 Agent。

## 修复依据

| 问题 | 原因与修复 |
|---|---|
| AM 预测约 0.7，输出却约 −0.15 | 本机 `am_demod.py` 实际是取模 → 减 1 → 增益 0.5 的低通。Registry 加入已安装 Python 层级块的源码、路径、行号和 SHA，Analyst / Reviewer 必须据此推导；重新设计预测并复审。 |
| Analyst 多次无输出，Planner 持续重试 | 旧子会话达到 32000 reasoning token 上限，没有持久化终结报告。task 返回补充结构化中断原因，Planner 不再无变化重复交接或读取不存在的报告。 |
| 恢复子会话被拒绝 | 插件把 OpenCode `task_id`（子会话 ID）误当 artifact task ID。现在单独核对 resumed session 所属根任务，保留跨任务拒绝。 |
| IR 可提交但 complex-to-float 无法生成 | Registry 误把 `re/im` 标签当端口 ID；按本机 GRC 使用 `0/1`，保留显示标签。 |
| QtGUI 空布局被编译为引号或 None | 按 Registry `gui_hint` 类型生成原生布局值；空值输出空布局，约束有效布局语法。 |
| 裸 `.cf32` 被预测为带采样率和时长 | 原始文件没有相应元数据，runner 不测这两个指标。上下文明确 fixture 与测量契约，提交和执行审批均拒绝不可测指标。 |
| File Source 参数看起来全为 0 | UI 将符号默认值或未填写数字强转为 0。现在保留引用、显示已解析变量与资产路径，缺值保持为空。实际 IR 为 complex、vlen=1、真实文件；offset=0 从头读，length=0 读到 EOF，二者合法。 |
| 输出路径含 `~` / 原 IQ 缺失 | 生成可复现 IQ 并声明绝对路径与哈希；asset lowering 展开 `~`。 |
| 子会话临时连接错误留在已成功任务上 | 根 Agent 成功结束后清理已恢复的临时错误状态。 |
| 完整流图与仿真状态混用 | 分离 final execution 标记，运行中禁止并发 Continue / 编辑；准备阶段也在任务锁内核对证据。 |

旧会话中的错误工具记录仍保留，不把历史改写为成功。旧预测和审批没有被复用为
新的实验授权。已移除的顶栏保持移除，最终执行位于独立 `Execution` 内容页。

## 输入与实验

IQ 和机器证据位于 `.cache/gnu-radio-agent/validation/20261004-repair/`，
完整参数在 `inputs.json`。均为小端 complex float32、交织 I/Q、48 kS/s。

| 用途 | 输入与原流图 |
|---|---|
| IQ → WAV | `am-1khz-48k.cf32`，96000 个样本：`(1+0.4*cos(2*pi*1000*n/48000))*exp(j*pi/5)`。File Source → AM Demod（decim=1，pass=5000，stop=5500）→ 单声道 48 kHz PCM16 WAV。repeat=False。 |
| IQ → QtGUI | `two-tone-48k.cf32`，144000 个样本：`0.6*exp(j*2*pi*6000*n/48000)+0.25*exp(-j*2*pi*3000*n/48000)`。File Source → Throttle 48 kS/s → Multiply Const 1 → QtGUI Frequency Sink（complex、FFT 1024、带宽 48 kHz、中心 0）。repeat=True。 |

输入 SHA-256：

- AM：`501b589b9f30512f1c7af1a02d6c4dddd69368ca7ad95dd087e42c9bb3b0d4e6`
- 双音：`a20db714e647835147dad0740b7d1774d2136b2a9d2ab393acec20b318273135`

| 证据 | IQ → WAV | IQ → QtGUI |
|---|---|---|
| 真实任务 | `task-b4040ea4e42e77c2` | `task-009e9bff3bd58ff0` |
| 当前原 IR | `flowgraph-ir-8de4555e9cd72b17` | `flowgraph-ir-d9d703956fa635de` |
| 获批实验 | `dsp-experiment-ab127e76f344a546` | `dsp-experiment-554faa92fac92ce5` |
| 实验审批 | `dsp-experiment-review-b6d505d7b21bf4d2` | `dsp-experiment-review-4031ee32a827f9b5` |
| DSP 仿真 | `dsp-simulation-report-70d5e8be4750de42`，9/9 | `dsp-simulation-report-cf4f7534d9e700f2`，5/5 |
| 最后分析 | Analyst `release` | Analyst `release` |

QtGUI 的无 GUI 核心实验使用 Analyst 另行生成的确定复数 fixture，共 4800 样本。
实测 frames=4800、bytes=38400、mean≈0.6、rms≈0.608276、peak≈0.7，全部满足冻结
边界。QtGUI 显示由后面的完整原图执行验证，不能由这个核心实验替代。

AM 的独立 fixture 使用相同包络和零相位，完整原图读取的 IQ 则具有固定 π/5 相位。
实验与原图分别运行，相同 WAV 哈希证明这组已声明输入的相位不影响包络输出。

## 两轮完整流图执行

第一轮由 `tools/validate_deliveries.py` 读取通过的交付证据、运行编译后的原图。
报告为 `baseline/report.json`，Qt 截图为 `baseline/spectrum.png`。

第二轮由 `tools/validate_final_executor.py` 使用正式 `/api/tasks/{id}/execution`
启动最终执行器；报告为 `executor-report.json`，截图为 `executor-spectrum.png`。
每次都绑定当前 IR、实验和审批 ID，核对原 Python 哈希；过期 IR 请求返回 409。

| 检查 | 基线完整图 | 最终执行器 |
|---|---|---|
| WAV 输出 | 通过 | 通过，与基线 SHA-256 完全相同 |
| 采样 / 时长 | 96000 / 48 kHz / 2 s | 96000 / 48 kHz / 2 s |
| 音频主频 / 削波 | 1000 Hz / 0 | 1000 Hz / 0 |
| RMS / peak | 0.14211438 / 0.20111084 | 相同 |
| 独立参考卷积误差 | 最大 2.0192e−5，小于 PCM16 量化步长 | 相同输出 |
| QtGUI 原窗口 | 可见，截图显示 −3 kHz 和 +6 kHz 双峰 | 可见，经 API 取回 PNG 并核对 SHA |
| Qt 结束 | 观察后 stop/wait/close | 观察后 stop/wait/close，支持用户停止和再次运行 |

WAV 文件为 `agent-am.wav`，SHA-256：
`d30582eee0d7385d3ba2a3e6b54ddc8fda4c2d2c688ee9f32565eb4d524e26bf`。
Qt 截图来自真实 QtGUI Frequency Sink，不是重新绘制的示意图；+6 kHz 峰强于 −3 kHz。

![最终流图的 QtGUI 双音频谱](images/repair-qt-spectrum.png)

额外启动 20 秒观察任务，待实际 Qt worker 运行并打开窗口后调用停止接口：
`outcome=stopped`，最新回归中实际进程运行 3.58 秒，成功保存窗口截图。随后再次运行
4 秒观察任务得到 `executed`，当前最新报告保留为成功结果。

执行器只接受当前 verified delivery，要求三道独立审批、通过的 DSP 仿真和 Analyst
放行。实际运行由 uv Python 在主机直接启动，使用独立进程组、停止与超时控制；
报告核对输入、编译文件、日志和截图。当前范围为离线文件与 QtGUI，硬件图会拒绝。
没有自动跳过仿真或把 DSP 核心实验当作完整图执行。

![Web 最终执行页面](images/webui-final-execution.png)

## API key 与检查

页面 `API settings` 选择现有服务商，密码输入框保存后立即清空；服务端不回传
API key，不将密钥写入项目配置、IR、实验或执行报告。当前同一运行密钥已通过
真实接口保存到 OpenCode auth 存储并刷新 SDK，文件权限 `0600`；本机状态仍为
`deepseek-stage0/deepseek-flash`、Configured。验证摘要在 `credentials-report.json`。
新增服务商或模型仍通过 `opencode.json` 定义；页面目前只管理密钥。

![API key 配置页面](images/webui-api-settings.png)

- 后端 `uv run --locked python -m unittest discover -v`：155 项全部通过（含 10 月 5 日的通用测量增补）。
- 前端 `pnpm test`：18 项通过；`pnpm build`：TypeScript 与 Vite 生产构建通过。
- 含安装 GNU Radio 的真实编译、WAV 测量、审批缺失 / 身份过期 / 产物修改拒绝、
  停止 / 超时、端口、GUI 参数、指标契约、API 请求来源与密钥脱敏检查。
- 两组真实 Agent 设计与两轮完整图执行另有上述机器报告，和单元测试分别记录。

## 结构、速度与子会话展示建议（本次不实施）

1. **把阶段调度交给确定性工作流。** 保留 OpenCode 唯一 Agent runtime 和现有
   证据门禁，由宿主根据当前 artifact 推进下一阶段；Planner 负责设计与修订，
   Reviewer / Analyst 负责专业判断。这样可以减少 Planner 对已完成阶段的重复
   status/get、自然语言转交与完整上下文重述。按用户指令，本次没有重写调度结构。
2. **缓存状态投影，执行边界继续校验。** `Tasks.snapshot()` 会多次读取完整
   workflow context、仿真与编译证据，`GrcCompiler.get()` 又会重建预期 GRC。
   SSE、页面请求和后台观察会重复这条链。建议用当前 ID、指针 mtime、输入 / 源码
   版本作为缓存键，页面消费已验证投影；修改、审批、编译、最终执行仍作完整校验。
   先记录各步骤耗时和调用次数，再定位热点。当前流图本身执行很快，长等待主要
   还包含模型审查与宿主重复验证，不能只优化 DSP 运行时。
3. **为每阶段发送有限证据包。** 分离原图、core、fixture / metric、delivery
   上下文，只提供所选 block 的实现和该阶段需要的报告，减少完整 Registry 与
   历史对话重复输入。简单字段转换 / 检索可考虑较低推理预算，DSP 推导保留更强
   推理。旧 32k token 耗尽说明缺证据后反复推测代价高；本次补充源码是正确性修复，
   没有调整模型、预算或审查次数。
4. **以子会话树展示真实进度。** 现有 bridge 已将 child SSE 关联根任务，但
   `/messages` / Chat 主要读取根会话，因此 Analyst 与 Reviewer 的具体对话不可见。
   建议通过 OpenCode children / parentID 建立只读树，按 session 聚合消息和工具，
   展示当前 Agent、阶段、运行时间、最后工具和产物状态，并允许展开子会话正文。
   中断应显示 `length / transport / aborted` 与“报告是否落盘”，不能把子会话
   task tool 返回当作审批。使用单条根任务 SSE 聚合推送，避免前端逐个子会话轮询。

这些性能与子 Agent 对话展示建议只写入本文；未改动其前端交互或实施结构重构。

10 月 5 日新增指标类型、实际值交付和通用性核对，见
[`2026-10-05-generalization-audit.md`](2026-10-05-generalization-audit.md)。
