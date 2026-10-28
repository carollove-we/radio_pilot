# 运行清理、异常诊断与旧路线移除

按 2026-10-26 的四项要求完成实现，当前分支为 `codex/skill-workflow-refactor`。

## 实现

1. 编译、完整实验、测量与最终软件执行共用 `gnu_radio_artifacts.process`。每次启动独立 Linux subreaper，正常父进程退出也清理后代；另建 session／进程组及忽略 TERM 的后代进入 KILL 和回收流程。停止、超时和输出回调异常均执行清理，清理失败返回非成功。Agent 外层监督复用同一后代扫描和回收逻辑。
2. `attempt_workspace` 捕获异常后先持久化工作区、日志、traceback 和生命周期，再重抛。目录移动失败时保留原临时目录并反馈实际位置，不再在异常清理中删除它。编译与实验的原始 stdout／stderr 从启动时就写入工作区。诊断保存为可通过 `gnu-radio-context_read` 获取的证据对象；CLI／工具错误返回 `diagnostic_excerpt`、`failure_artifact_id` 和 `read_with`。异常不发布成功报告。
3. 删除独立 core 的提交、审查、上下文、血缘、调度和 UI 显示，删除 experiment v1/v2、独立 simulation 包／CLI／工具／schema，不提供兼容归档。当前实验只接受完整 v3；当前报告要求 attempt 身份。页面快照仅读取元数据，审查和执行仍校验真实资产。
4. 保持代码已有的最新方案策略：同一设计替换需求、原图或实验时清理旧方案及相关审查／运行目录。同方案重试保留独立 attempt，直至所属方案被替换；不同 task_id 的设计独立。没有增加方案历史保留功能。聊天和偶存上下文可能留有摘要，但不是完整证据归档。README、工作流、接口、架构、前端说明、skill 和 Analyst 提示已同步。

旧缓存不自动迁移或删除；旧路线需要新建当前设计。更新运行中的服务需重启 Web／OpenCode，使 Python 模块及工具定义重新加载。

## 验证

| 检查 | 结果 |
| --- | --- |
| 后端全量 unittest | **350 项通过**，163.120 秒，无跳过 |
| 前端与工具契约 | **86 项通过**，22 个文件 |
| TypeScript、Vite | 通过；Vite 保留现有大 chunk 提示 |
| Ruff E9/F、skill validator、diff 检查 | 通过 |

新增真实进程测试覆盖正常退出、超时、Stop、回调异常，以及脱离进程组且忽略 TERM 的后代。异常测试覆盖失败目录移动、部分日志保留、原图编译语义及拒绝测量程序篡改捕获文件。实际 CLI 失败返回的证据可经 Agent 使用的 reader 取回；TypeScript 实验工具测试验证错误与证据引用原样到达调用方。

完整软件实验通过两次确定性独立审核夹具，实际完成 GNU Radio 编译、有限 IQ → magnitude → WAV 仿真、四项冻结预测、原图编译、Analyst release 与正式原图执行。仿真输出 4,800 个样本，正式原图输出 9,600 个样本；独立逐样本比对最大误差分别为 `3.486638724337077e-05` 和 `3.486638727157043e-05`，小于 `2/32768` 的 PCM16 容差。未调用付费模型，未运行硬件；确定性审核夹具不验证模型的审核判断。

本机证据：

- `.cache/runtime-refactor-backend-complete.log`
- `.cache/runtime-refactor-frontend-complete.log`
- `.cache/runtime-refactor-experiment-final-20261026/experiment-report.json`
- 同实验目录内的正式 GRC、Python、输入、捕获、日志和审批记录。

复验命令：

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -t . -q
PYTHONPATH=src .venv/bin/python scripts/run_workflow_experiment.py --output .cache/runtime-check-new
cd frontend
pnpm test
pnpm build
```

实验输出目录必须尚不存在。SIGKILL／宿主崩溃不能保证运行 Python 异常处理；缺少已发布报告的 marker 仍只表示中断，不授予执行许可。
