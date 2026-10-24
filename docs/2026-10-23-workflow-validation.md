# 工作流重构验证记录（2026-10-23）

代码位于 `codex/skill-workflow-refactor`。源代码、skill、测试和文档纳入本次 Git 提交；不推送。原有模型连接配置、开题报告、`.cache/` 和全部本地 outputs 原样保留，不纳入本次提交。以下实验产物路径指本地验收记录，新的检出目录需重新运行脚本生成。

## 回归结果

| 验证 | 结果 |
| --- | --- |
| 后端 `PYTHONPATH=src .venv/bin/python -m unittest discover -v` | **327 项通过**，132.506 秒；另追加实际取消生命周期的 5 项回归全部通过；包含真实 GNU Radio 软件编译／执行，硬件入口使用假服务。 |
| 前端／宿主／工具合同 `pnpm --dir frontend test` | **65 项通过**，17 个测试文件；包含初始上下文暴露可信任务 ID 的回归。 |
| `pnpm --dir frontend build` | TypeScript 与 Vite 生产构建通过。 |
| Ruff `--select E9,F`、skill validator、`git diff --check` | 通过。 |
| `scripts/verify_workflow_host.py` | 真实 OpenCode 1.18.31 + 本地确定性模型服务：发现 skill、原生 skill 加载正文、初始任务 ID 暴露、真实 workflow_status、普通聊天保留版本及显式需求更新全部通过。 |

宿主测试在临时 Git 目录复制项目配置，显式设置 `--dir`、PWD 和 GRA_ROOT，隔离模型、状态和凭据。仅设置 subprocess.cwd 不足以避免 OpenCode CLI 使用继承的目录。这一问题在真实宿主验证中发现并修正。该测试不证明真实模型的意图判断或审核质量。

真实模型实验还发现：没有 IR 时，初始调度提示没有携带 task_id，模型后来从 blocks_describe 的回包取得身份。现由插件在系统上下文注入 `Verified artifact_task_id=...`。回归测试与本地宿主测试都要求在创建 IR 前从系统消息读取任务 ID，避免测试通过读取文件系统绕过该缺口。后续对该任务的 [工具调用调查](2026-10-24-task-048-tool-audit.md) 另发现并修复了原生 task schema 被公共定义覆盖的问题。

## 完整本地软件实验

复验命令：

```bash
PYTHONPATH=src .venv/bin/python -m scripts.run_workflow_experiment
```

任务为 48 kHz 复数 IQ → magnitude → PCM16 WAV。实验输入为 4,800 样本的正实包络 `0.5 + 0.3*cos(2π*1000*n/48000)`；因为包络为正，magnitude 输出应等于该波形。实验图包含确定性工具生成的 fixture、冻结测量程序与预测；随后真实生成 GRC、grcc 编译、执行 DSP、测量输出、比较预测、编译完整原图并提交 Analyst release。

此次运行产物位于 `outputs/workflow-refactor-20261023-225613/`，包括完整历史、报告、GRC、Python 和 captured-envelope.wav。正式报告为 `experiment-report.json`。

| 冻结预测 | 实际结果 | 结果 |
| --- | --- | --- |
| 主频 995–1005 Hz | 1000 Hz | 通过 |
| 输出帧数 4800 | 4800 | 通过 |
| 峰值 0.8，容差 2/32768 | 0.79998779296875 | 通过 |
| RMS √0.295，容差 2/32768 | 0.5431244237883954 | 通过 |

独立于测量程序的逐样本比较最大误差为 **3.486638724337077×10⁻⁵**，小于 **6.103515625×10⁻⁵**。最终 phase 为 **release**；两个审核夹具使用不同的会话身份，没有单独核心审批。交付后的完整原图也真实执行为 executed，正式 WAV 输出 **9,600 样本**，逐样本最大误差 **3.486638727157043×10⁻⁵**，低于相同容差。活动记录按报告身份去重，普通查询后 TaskSpec 和审批字节保持不变。

这次软件实验使用确定性可信来源及独立会话审核夹具，GNU Radio 编译、运行、捕获、测量和交付是真实的；它不是实际模型的独立审核验收。脚本明确输出 real_model_e2e=false。第一轮验收脚本因夹具缺少原图当前指针而在收集阶段失败，已有执行证据保留于 `outputs/workflow-refactor-20261023-224605/`；修正收集方式后另建目录完成，不覆盖旧记录。

## 真实模型完整验收

任务为 48 kHz、2,048 个 float32 样本的文件源 → Multiply Const(2) → 文件汇，要求逐样本 y=2x。正式输入为 `x[n]=((n%17)-8)/16`；Analyst 独立选用另一个 2,048 点、1 kHz、幅度 0.5 的余弦 fixture，覆盖正负样本。任务说明、完整审核、分析、原图 GRC／Python、输入／输出及模型事件保存在 `outputs/workflow-real-model-20261023/`。

用户明确授权后，使用项目现有 `deepseek1/deepseek-flash` 和真实 OpenCode 1.18.31 完成模型工作流。原生 skill 已加载；Planner 完成原图设计，两个不同 Reviewer 子会话分别提交完整证据审批，Analyst 同一会话完成核心选择／实验设计及后续执行／分析，最终状态 **release**。没有单独核心审核。

| 冻结预测 | 实测 | 结果 |
| --- | --- | --- |
| 样本数 2048 | 2048 | 通过 |
| 最大值 1.0 ± 10⁻⁶ | 1.0 | 通过 |
| 最小值 −1.0 ± 10⁻⁶ | −1.0 | 通过 |
| 所有值有限 | true | 通过 |
| 相对解析夹具最大误差 ≤ 5×10⁻⁷ | 2.8307516553027767×10⁻⁸ | 通过 |
| 估计增益 2.0 ± 10⁻⁵ | 1.999999980970479 | 通过 |

原图审核会话为 `ses_e96b487b5ffe4o5r1yZOZFwW51`；实验审核会话为 `ses_e96b11fecffegEyGwsjvKHZP6U`，与根会话及 Analyst 分离。审核凭据与原生宿主事件相互核对。审核 ID 和分析 ID 见 `experiment-report.json`；它明确标注 `real_model_e2e=true`，与前一个确定性审核夹具实验分开。

在 Analyst 放行且原图编译完成后，运行：

```bash
PYTHONPATH=src .venv/bin/python -m scripts.verify_model_experiment task-048768774fd83242
```

该脚本不生成审批或放行，先核验当前完整审批和宿主事件，再真实执行有限正式原图，并独立比较全部 float32 字节。最终 outcome 为 **executed**，输出 **2048 样本／8192 字节**，与预期逐字节一致，最大绝对误差 **0.0**。输入 SHA-256 为 `6d7cf29cac13ce20dc94469771826e5a1ea4a4fb10152dcdd532b500d9f518ca`；输出为 `1daaf8dd1fdaa04dc31b28425475f30b107d360f40299eb18dfc192a5e4a65fa`。最终执行报告为 `final-execution.json`。

交付后在同一真实模型根会话追加“只汇报已有结果、解释离线限制，不修改采样率或其他需求、不重试”。TaskSpec、active IR、两份审批、clearance、核心、实验和分析共八个当前文件的字节全部保持不变，没有新增执行 attempt。结果在 `ordinary-query-check.json`，原生模型响应在 `status-query-events.jsonl`。这验证了普通查询的实际宿主行为；不会把它等同于对任意自然语言的保证。

再次运行验收脚本会创建新的正式执行尝试并重写该实验的输出；需先保留需要比较的结果。重新从模型开始时，先准备相同输入，使用目录中的 prompt.txt 启动新的 Planner 会话，再将新的 task_id 与事件日志传给验收脚本。验收脚本针对这个增益实验，不是通用工作流执行器。

本次证明这个有限软件任务能够走通 skill、原生委派、两次真实模型审核、真实编译／执行及交付，不代表已穷尽所有自然语言意图、阻塞恢复场景或复杂 DSP 算法。恢复、并发、取消及版本门禁由前述行为回归覆盖。

所有验证均未启动真实 SDR、声卡、GUI 或硬件任务。主机 DSP 运行的文件系统／网络隔离限制保持原状。
