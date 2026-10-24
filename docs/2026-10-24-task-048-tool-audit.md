# task-048768774fd83242 工具调用调查

调查依据为保留的原生 OpenCode 会话、公开工具事件、启动时的代码快照，以及真实 OpenCode 1.18.31 的隔离对照。没有重试或修改原任务，也没有调用外部模型或运行硬件。

## 已确认的原因

### 1. 原生 task 的模型契约被公共定义覆盖

`.opencode/lib/json-schema.ts` 原先按 `$defs[name]` 是否存在决定是否发布工具 schema。`agent-tools-v1.schema.json` 中的 `$defs.task` 是项目复用的 `{task_id}` 参数结构，却恰好与 OpenCode 原生 `task` 同名。插件的 `tool.definition` 钩子因而覆盖了原生工具的 JSON Schema。

真实宿主的模型请求对照结果：

| 代码 | 模型实际收到的原生 task.required |
| --- | --- |
| 修复前提交 `9100eb2` 的 schema 发布实现 | `["task_id"]` |
| 修复后 | `["description", "prompt", "subagent_type"]` |

原生运行时仍校验 description、prompt、subagent_type。模型看到的接口与运行时不一致，因此 23:05:07 的调用漏了 description，随后被原生 Effect 校验拒绝。这是已确认的宿主契约缺陷，不能仅以“模型不遵守 schema”解释。公共结构中的 task_id 还指 GNU Radio 产物任务，原生 task.task_id 则用于恢复子会话，两者不能混用。

修复仅允许 `gnu-radio-*` 工具及明确接管的 `webfetch` 发布项目契约；公共定义保留为内部引用。原生工具的 schema 和运行时参数均不修改。新增回归先在旧实现下失败，再在修复后通过；真实宿主请求也验证了发布结果。

此前契约回归只遍历 `gnu-radio-*`，宿主夹具只调用 skill／状态／需求工具，没有断言原生 task 的模型可见定义，因此漏掉了这个冲突。本次同时增加原生工具“保持原 schema”的回归和实际模型请求字段检查，仍检查自定义 webfetch 能正确发布自己的契约。

### 2. 当时启动上下文没有提供已验证的产物任务 ID

启动快照 `ac062434de491c76106cef20f6f0d0b15e3dbce5` 中，系统提示只有 skill 名称与阶段建议。没有 IR 的阶段建议也未携带 task_id，但 workflow_status/context_read 要求该字段。

模型第一次调用 skill 已成功，故该任务的启动问题不是 skill 未加载。23:03:11 它猜测 `task-0000000000000000`，随后尝试 file:// webfetch 和缺参数的状态查询。23:03:50 的 blocks_describe 回包包含正确 task_id；23:03:57 才成功读取 task context 和 workflow status。

该缺口已在 `2c53523` 中修复：初始系统上下文注入 `Verified artifact_task_id=...`，无需先提交 IR 或查询下游结果。现有宿主回归要求模型服务从系统消息读取它，不能通过读取磁盘替代。

## 逐类归因

根会话首次实验共有 37 次工具调用，其中 10 次失败：

| 时间（北京时间，2026-10-23） | 次数 | 调用及原因 |
| --- | --- | --- |
| 23:03:11、23:03:23 | 2 | workflow_status 使用猜测 ID 或省略必填 ID；启动信息缺失诱发错误恢复。 |
| 23:03:16–17 | 2 | webfetch 读取 file:// 本地路径。该工具只支持 HTTP(S)，本地任务资料应通过 context_read 读取；拒绝有效。 |
| 23:03:34 | 4 | compile_get、实验 compile_get/run_get/analysis_get 被用于探测尚不存在的结果。它们的 `{}` 参数本身合法，但没有 IR／审批／报告，阶段错误。 |
| 23:04:43 | 1 | IR 中 type="float" 用 literal，Repeat="False" 也用了 literal string。目录 enum/options 需要 catalog_symbol；原始文档重放得到相同语义错误。外层 `{document: ...}` 是正确的工具形式。 |
| 23:05:07 | 1 | 原生 task 漏 description；模型可见 schema 被错误覆盖是关键宿主缺陷。prompt 字段内的阶段 JSON 是既有委派协议，不是这里的错误。 |

Analyst 还发生过一次旧 context_id 被拒绝：执行产生新证据后，旧上下文不能继续代表当前状态；随后重新读取成功。这是版本门禁的正常工作，与原生 task schema 冲突不同。

环境扫描是读取安装版本／设备可用性，为原图 provenance 提供依据；它不等于启动硬件。该任务最终没有采用或运行硬件。

## 历史记录与当前部署

上述 10 次失败发生在首次实验阶段，记录没有在部署后删除。2026-10-24 13:04 用户在同一任务发送“测试一下网络搜索工具”，13:05:07 的 websearch 成功，13:05:17 给出测试结果。新页面展示旧红色记录，不等于部署又发起了同一批错误调用。

但原生 task schema 冲突在 `9100eb2` 中仍然存在，本次调查才发现并修复。不能因历史任务后来成功或最新网络搜索成功而推断原生 task 契约已经正确。

部署验证还发现，本机 OpenCode 1.18.31 在调用 `/instance/dispose` 后，`/experimental/tool` 仍返回旧的 `task.required=["task_id"]`，本地 TypeScript 插件代码没有随实例重载更新。确认没有运行会话后，保留原环境、数据目录和启动参数，完整重启 OpenCode 进程；同一工具端点随后返回 `["description", "prompt", "subagent_type"]`，项目 workflow_status 的必填 task_id 保持不变。实际端点证据见本地 `outputs/task-048-tool-audit-20261024/live-contract.json`。本地插件源码变更须完整重启服务，不能仅凭实例重载成功判断已部署。

## 隔离复现与验证

```bash
# 使用旧提交的 schema 发布代码，只替换临时目录中的文件
PYTHONPATH=src .venv/bin/python scripts/verify_workflow_host.py --audit-tool-errors --contract-ref 9100eb2
# 使用当前修复代码
PYTHONPATH=src .venv/bin/python scripts/verify_workflow_host.py --audit-tool-errors
```

两次均使用真实 OpenCode、本地确定性模型服务和临时 Git／XDG 目录。检查实际模型请求中的原生 schema；注入猜测 ID、缺 ID、file://、规划阶段报告读取，以及按错误契约仅传 task_id 的原生 task 调用。五类错误均被拒绝，之后能读取正确状态，普通聊天保持 TaskSpec，显式需求更新仍有效；未产生执行 attempt。

注入调用用于验证接口与门禁，不代表真实模型自行重复了相同决策。隔离目录排除宿主 data/cache/state，避免快照递归包含测试自身的运行数据；每次调用使用唯一 call ID。完整对照 JSON 保存于本地 `outputs/task-048-tool-audit-20261024/`。

前端／工具契约 **70 项通过**，TypeScript／Vite 构建、Ruff E9/F 和差异检查通过。本次未修改 Python 工作流业务逻辑，额外以原始 IR 文档重放了目录绑定校验。

完整重启后原任务仍为 completed，agent／runtime 均未运行，integrity_error 为空；9 份原任务正式产物哈希不变。预先记录的 417 份用户文件、配置及输出也全部保持不变。

## 另一个确认但未在本次修改的不足

当前块搜索查询 `file source float32` 可复现 UHD Source 951.2683、File Meta Source 252.3441、File Source 241.7394 的排序。UHD 参数词中 IQ 重复 128 次、source 重复 48 次，线性词频贡献约 909.17 分，压过准确的文件源概念匹配。

这是候选排序质量问题。模型当时仍选择了 File Source，没有因此调用硬件执行工具。它不能解释原生 task 的参数格式错误。后续可独立改进词频饱和／字段归一化及名称匹配，并验证硬件和软件查询的排名回归；本次没有重做检索算法。
