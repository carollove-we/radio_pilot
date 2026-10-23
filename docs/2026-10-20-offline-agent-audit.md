# 动态端口与向量输入：真实 Agent 实验监察

2026-10-20，使用项目已配置的 `deepseek1/deepseek-flash`，从两个空任务运行真实 Planner／Analyst／独立 Reviewer。没有修改工作流、替换模型、跳过审批或运行硬件。两轮均发现问题并主动停止，**不能记为端到端验收通过**。

本文记录修复前的实验及归因。后续实现、重新验收和剩余问题见[修复后验收](2026-10-20-offline-agent-results.md)。

## 实验设计和结果

正式输入均为 4,096 个 little-endian float32，48 kHz，`x[n]=((n%31)-15)/32`，SHA-256 为 `90b59c494fab29dad2c9549b7ef88ab8210c9729f3cfa3ed7d4847b0957e2fd8`。文件源只读一次。两个实验使用不同文件路径，原始输入哈希均未变化。

| 实验 | 处理链和独立核对目标 | 实际到达阶段 | 停止原因 |
|---|---|---|---|
| 动态端口 `task-2af4f82b13284cde` | 文件源 → 四输出 Stream to Streams → 四输入 Add → 文件汇；连接 `0→0…3→3`；`y[k]=sum(x[4k:4k+4])`，应有 1,024 个输出 | 原 IR 有效，实际端口 `0–3` 正确，原图审查及核心审查已批准；尚未生成实验计划、仿真或交付 | 核心 Reviewer 对同一分路源码连续换写搜索词，人工守卫停止根会话及子会话 |
| 向量输入 `task-52efa80642b6714a` | 文件源 → 每四点成向量 → Multiply Const，`vlen=4`、系数 `[1,-2,0.5,4]` → 还原标量流 → 文件汇；`y[n]=x[n]*coeff[n%4]`，应有 4,096 个输出 | 三次 emit 均失败，没有生成有效 IR，也未进入独立审查 | 项目校验器误拒绝合法数组；字面量改成变量引用仍失败，随后开始搜索替代块，人工停止 |

动态实验在发现重复搜索时决定停止；停止请求生效前，Reviewer 刚完成核心批准。因此保留这份批准，但不把未执行的后续步骤算作通过。两轮停止接口均返回 HTTP 200、`stopped=true`，随后 OpenCode 活动会话为空。没有生成正式输出文件，也没有调用最终 Execute。

## 调用量与空转归因

统计包含根及全部子会话、native `task`；字节包含工具输出和错误文本。Agent 耗时按首条 assistant 创建至最后一条完成计算，不包含监控末尾等待。

| 指标 | 动态端口 | 向量输入 |
|---|---:|---:|
| Agent 耗时 | 386.167 s | 85.343 s |
| 工具调用 | 39 | 20 |
| 错误调用 | 2：一次布尔参数绑定规则冲突、一次人为取消 | 3：一次枚举错误、两次数组误拒绝 |
| context_read | 6 | 1 |
| context 返回字节 | 71,102 | 2,689 |
| 全部工具返回字节 | 317,083 | 235,728 |
| 返回字节 / 4 估算 token | 79,271 | 58,932 |
| websearch | 14 | 0 |
| blocks_search / describe | 4 / 6 | 10 / 5 |

动态实验原图 Reviewer 搜索四次；核心 Reviewer 搜索十次，其中九次围绕 `stream_to_streams_impl.cc`，包括把 GitHub raw、GitHub 页面和 Debian 源码 URL 直接当搜索词。该阶段约 136 秒，十次搜索返回 119,969 字节，仍没有取得所需的完整实现证明；最终核心结论将运算语义列为待实验确认的假设。期间还重复 describe 两个证据包已有的块。

这是**合法工具上的重复检索**：未发现不存在的工具名、越权工具或权限拒绝重试。搜索没有收束到新证据或明确的缺失结论；提示词虽要求查清后停止，程序没有对同一事实反复搜索施加停止边界。根 Planner 等待子会话时没有新文字，并不等于整个系统无活动。这轮没有触发连续 180 秒无可观察输出的守卫；实际停止依据是人工识别的语义重复。

向量实验的直接原因在 `FlowgraphReferenceValidator._check_node_parameters`：`_resolved_dtype` 只解析简单 `${type}`／`${type.attr}`，未解析安装定义中的 `${ type.const_type if vlen == 1 else type.vconst_type }`；数组检查把这个未解析表达式当成“不接受数组”的确定结论，在 GRC 实例解析之前拒绝。错误返回反过来诱导 Planner 将字面量改为变量、继而搜索替代块，额外五次搜索返回 156,980 字节；这无法修复后端的误判。

使用第三次提交的**同一份 IR**进行只读对照：Schema 通过；项目引用校验失败；原生 GRC 完整建图校验通过，`const.dtype=real_vector`、值为 `[1,-2,0.5,4]`，输入和输出均为 `float/vlen=4`。未保存许可或运行此任务。由此可排除 GNU Radio 安装缺失及该原生块不支持向量的解释。

## 硬件能力传递与进度显示

两轮环境扫描输出都实际包含 `hardware_preflight`：UHD／Soapy／ALSA 适配范围、七项预检及“预检通过后仍需显式执行批准”的边界。该字段是后端支持范围，设备是否存在、驱动是否安装另由扫描结果表达，不是预检通过报告。

两轮 Planner 都在 IR 的 `hardware_binding.notes` 中明确引用这些能力，并声明与本离线实验无关；`required=false`、`devices=[]`，没有引入 SDR／audio 块，也没有硬件预检、批准或运行产物。**本次未观察到硬件能力说明诱导 Agent 转向硬件。**离线 Reviewer 的上下文中 `hardware_preflight=null`；能力概览主要经 scan 送达 Planner，不等于全部角色已经获得完整硬件运行契约，也不验证真实硬件 runner 能力。

另确认前端存在阅读进度误报：原图 Reviewer 的 context_read 返回 `complete=true` 且取得本会话 receipt；同一时刻 `/agents` 显示 `read_bytes=0, total_bytes=null, complete=false`。`gnu_radio_web/agents.py` 仍读取旧账本的顶层 `offset/total_bytes/complete`，现账本使用 `root/objects/receipt`。这是显示协议未同步；没有证据表明审批阅读覆盖失效。

## 继续复核：原因及最小修正方案

先校正“空转”的范围：动态任务的核心 Reviewer 在停止生效前已经提交批准，不能据此认定它必然陷入无限循环。可以确认的是同一事实反复检索，且多数检索没有填补所需证据；不是进程死锁、硬件阻塞或被拒绝工具调用的循环。

### 参数报错：项目在 GRC 之外另写了一套不完整的类型解释

向量误拒绝的完整路径是：Schema 允许数组 → `_check_node_parameters` 先调用简化 `_resolved_dtype` → 条件表达式未匹配时原样返回字符串 → 类型表查不到，得到 `expected_type=None` → 把“尚未解析”判为“不接受数组” → 后面的 GRC 实例解析没有机会执行。已有 GRC 解析器已经能得到正确类型，但目前只将实例端口信息回传给引用校验器。

还发现上轮将动态实验首次失败称为“枚举错误”并不准确。文件汇 `unbuffered` 的安装目录定义为 `dtype=bool`，同时提供 `False/True` 下拉选项。提交的 `literal/boolean/false` 通过 Schema 和原生 GRC 完整建图校验；项目却因 `if options:` 强制要求 `catalog_symbol`。Planner 指引只说明 enum 必须使用符号绑定，目录又声明 bool，消费者面对的是不一致的约定。文件源 `repeat` 的 dtype 确实为 enum，向量实验中的首次 repeat 绑定错误应与此区分。

因此不应靠补充几个表达式模式或提醒模型多试一种绑定来解决。最小方案是让现有 GRC 建图准备过程返回**同一份参数与端口实例信息**：先完成结构、引用及符号来源检查，再绑定并 rewrite，按实际 dtype 检查数据类型；真正的 enum 保留符号绑定，不能仅凭 options 推断 enum。保留既有数组元素、文件资产及可信符号限制。解析失败明确返回解析失败，不再断言该块不接受数组。

### 重复搜索：取证要求、证据供应与工具能力不匹配

两个核心块在实际上下文中的 `documentation` 都为空，`implementation.status=metadata_only`、`python_sources=[]`，并附带统一的“推导行为前先读实现”提示。`implementation_evidence` 仅搜索安装目录中的 Python 类／函数，不提取这两个 C++ 块的实现或 API 文档；这不是全量证据过长被截断。

Reviewer 全局指引要求完整源码，而 core_review 的具体职责是审核投影、参数、内部连线和边界。全局取证要求没有明确限定到所需阶段，促使核心审查再次验证已审原图的底层实现。它遇到的证据供应缺口是真的，但不应一律靠核心阶段重新查清全部传递关系。

进一步核实，当前 OpenCode 确有原生 `webfetch`，但 Planner 和 Reviewer 的权限都是 `websearch=allow`、`webfetch=deny`、`read=deny`。因此它们可以搜出 URL，却没有已授权的直接网页读取路径。日志中以源码 URL 为 query 的搜索返回仓库根目录、文件夹或摘要，未取得匹配版本的完整 work 定义。该源码并未消失：本次直接读取[同版本公开源码](https://raw.githubusercontent.com/gnuradio/gnuradio/v3.10.9.2/gr-blocks/lib/stream_to_streams_impl.cc)得到完整 53 行，其中包含分路循环。部分搜索还使用了实际实现中不存在的 `d_nstreams` 标识符，进一步缩窄了无效查询。

最小方案：限定各阶段真正需要证明的对象；core_review 聚焦原样投影及覆盖，experiment_review 保留对推导、测量源码和预测的完整独立审查。给需要外部查证的角色开放已有 `webfetch`，明确“search 定位、fetch 读取”，不增加自定义源码检索工具。仍取不到本阶段必需证据时沿用 blocked；不能把未证实的必要前提改写为已批准事实。对现成证据不重复 describe。重试次数只能作为兜底，不能代替补齐可完成取证的路径。

### 进度显示：reader 协议迁移后，消费者及测试没有同步

reader 新账本使用 `root/objects/receipt`；Web 快照仍读取旧的顶层 `offset/total_bytes/complete` 并以缺省值显示。将真实账本复制到临时目录后调用 snapshot，仍得到 0 字节、未完成；换成旧格式手写记录则显示完成。审批本身由新 reader 核验，没有使用这份 UI 状态。

最小方案：reader 提供只读的覆盖状态，Web 直接使用同一判定，不再自行解释账本；缺少字节总数时不编造百分比。该展示状态仍不能替代审批凭据。

### 为什么已有回归没有发现

数组集成测试覆盖的是 FIR 的简单 `${type.taps}`，动态端口测试覆盖 multiplicity／vlen，二者没有组合验证条件参数 dtype。进度测试直接手写了旧格式账本，相当于只验证消费者自己的假设，没有让当前 reader 作为数据生产者参与测试。

最小增补为：合法条件数组与错误类型／长度对照、bool 附带 options 与真正 enum 的绑定对照、当前 reader 真实输出经 Web 展示的贯通测试。原有身份、证据完整性和独立会话测试继续保留。

硬件能力这次没有观察到诱导问题；但其传递范围需要表述准确：`overview()` 只在 scan 返回时额外拼接，未写进环境快照；硬件任务的原图上下文另通过 plan 取得能力，而离线上下文为 null。这解释了为何能确认 Planner 收到能力，却不能据此声称所有子角色都拥有完整 runner 契约。若要求相关阶段一致获知，只需在现有上下文复用同一 overview，将“后端支持范围”与“本图预检结果”区分；不新增硬件工具或自动执行入口。

上述核查没有启动新的模型轮次或改动业务实现。新增复现材料为 `.cache/offline-agent-audit-20261020/root-cause-checks.json`、`boolean-options-reproduction.json`。

## 验证及部署条件

没有应用上述修复，本次只做实验、停止与归因。现有 uv 环境针对 `tests.test_dynamic_ports` 和 `tests.test_array_parameters` 的 **17 项测试通过（13.986 s）**；它们没有覆盖这次暴露的条件参数 dtype，不能据此宣称向量端到端通过。

尚未满足“两项真实实验及监察均通过”的条件，因此暂不交付可直接上线的快速部署方案。本机位置已核实：GNU Radio 3.10.9.2 来自 `/usr/lib/python3/dist-packages/gnuradio`，`grcc` 为 `/usr/bin/grcc`；项目解释器为 `.venv/bin/python`，uv 虚拟环境基于 `/usr/bin/python3` 且开启 `include-system-site-packages=true`。本次故障与这些安装路径无关。

原始材料在 `.cache/offline-agent-audit-20261020/`：两个实验各有 prompt、会话快照、calls、summary、guard、最终状态；向量子目录另有 `last-submitted-ir.json`、`array-rejection-reproduction.json`，动态子目录另有 `public-evidence-mismatch.json`。`verification.json` 记录角色工具白名单核对、输入哈希及停止后的空会话状态。这些运行缓存与正式输入不加入 Git。
