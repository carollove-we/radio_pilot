# 阶段 0 设计：三级能力目录与确定性范围判定

## 1. 目标与边界

阶段 0 回答两个问题：系统白名单中有什么，以及一份由语义智能体提出的需求解释是否能在给定环境和安全策略下成立。

本阶段不定义阶段 3 的 Flowgraph IR，不提供阶段 6 的通用 `.grc` 编译器，也不执行阶段 7 的 DSP 指标验收。提交的 `.grc` 是人工审阅的 GNU Radio 3.10.9.2 对照资产，目录校验器不依赖它们。

语义智能体不在确定性信任边界内。DeepSeek 只产生 `intent-proposal.schema.json` 约束的候选场景、参数或组合建议；`Stage0Agent` 注入可信环境形成 `scope-request`，`ScopeJudge` 才能作最终判定。API 接入细节见 `deepseek-agent.md`。

## 2. 总体结构

```mermaid
flowchart LR
    A[DeepSeek 语义智能体] -->|intent proposal| B[ContractValidator]
    B --> C[ScopeJudge]
    D[Capability 目录] --> E[四层目录校验]
    F[Fragment 目录] --> E
    G[Scenario 目录] --> E
    E --> C
    H[版本矩阵] --> C
    I[环境快照] --> C
    J[安全策略] --> C
    C -->|scope decision| K[调用方]
    G -.独立资产.-> L[3.10.9.2 基准 GRC]
    L --> M[grcc 编译检查]
```

所有目录记录使用 `stage0.gnu-radio-agent/v1`。ID 与记录版本共同构成稳定引用；任何不兼容的字段变化必须升级 `api_version`。

## 3. 三级目录契约

### 3.1 Capability

Capability 是职责原子，而不是 GNU Radio 单块。公开接口由以下字段构成：

- `inputs` / `outputs`：`domain + dtype + semantic + rate`；前三项参与阶段 0 确定性端口兼容检查。
- `parameters`：类型、单位、是否必需及数值边界。
- `constraints`：结构化 DSL，不允许任意表达式或代码。
- `operations`：抽象 DSP 操作。
- `implementation_candidates`：候选块、模块和 GNU Radio 版本，只是阶段 2 映射的种子。
- `acceptance`：局部可测指标，阶段 0 只校验结构，实际测量归阶段 7。

Capability 明确禁止 GRC 坐标、端口序号和序列化状态。

### 3.2 Fragment

Fragment 是内部有向无环图。`nodes` 只引用 Capability 白名单，`connections` 使用 `node.port`。`external_inputs` 和 `external_outputs` 是可组合边界，并通过 `maps_to` 绑定内部端口。

阶段 0 对 Fragment 执行四项检查：引用存在、端口存在、`domain/dtype/semantic` 完全匹配、拓扑无环。采样率数值求解属于阶段 5；本阶段只确认 rate 符号和约束变量可引用。

### 3.3 Scenario

Scenario 是可执行意图模板，由 Source、零个或多个 Fragment、额外 Capability、Sink、关键用户参数、环境依赖和验收条件组成。每个场景必须含 5～10 条自然语言测试指令，并有：

```text
scenario-name/
├── scenario.yaml
├── expected.json
└── gnuradio-3.10.9.2/
    ├── simulation.grc
    └── README.md
```

首批提交 8 个场景、8 个 Fragment 和 22 个 Capability。硬件场景 `scenario.usrp.wbfm_receiver` 的 CI 基准用节流的复数仿真源替换 UHD Source；它验证处理链形状与编译兼容性，不声称验证真实硬件性能。

## 4. 约束 DSL

约束只有 `{left, op, right, message?}` 四个字段。操作符固定为：

```text
eq ne gt gte lt lte multiple_of
```

操作数只能是已声明变量名或数值字面量。禁止 Python、模板表达式和函数调用。`ConstraintValidator` 只验证变量作用域；约束求解器留到阶段 5。

## 5. 确定性范围判定接口

输入契约是 `schemas/scope-request.schema.json`，输出契约是 `schemas/scope-decision.schema.json`。参数必须采用带单位结构，例如：

```yaml
center_frequency:
  value: 9.93e7
  unit: Hz
```

单位由语义智能体在进入判定器前规范化。首版判定器要求单位与目录完全相同，不做隐式换算，以避免同一输入产生不同解释。

判定顺序固定如下：

1. 按置信度降序、场景 ID 升序选择候选。
2. 检查 Scenario 或组合中的每个 ID 是否属于白名单。
3. 先执行安全策略；任意代码拒绝，发射必须通过独立的可信调用上下文批准。
4. 检查关键参数是否缺失；缺失时只返回目录声明的问题。
5. 检查参数类型、单位与范围。
6. 检查 GNU Radio 版本、模块和硬件驱动。
7. 生成排序稳定的 `supported`、`unsupported` 或 `need_more_information`。

`ScopeJudge` 不读取时钟、随机数、网络或进程环境。同一请求、目录、版本矩阵、安全策略和环境快照会得到字节级可稳定序列化的结果。

### 5.1 白名单组合

当没有现成 Scenario 时，智能体可提交一个线性 `composition.pipeline`。`CompositionValidator` 要求：

- 第一个元素是没有输入端口的 Source Capability。
- 最后一个元素是没有输出端口的 Sink Capability。
- 中间元素只能是白名单 Capability 或 Fragment。
- 相邻元素只有一个外部输入和一个外部输出，且端口契约兼容。

任意分支、汇合或反馈组合不在阶段 0 的轻量接口中；它们应先成为经过审阅的 Fragment，后续再由 Flowgraph IR 表达。

## 6. 组件和独立验证入口

| 组件 | 公开接口 | 不负责 | 独立验证 |
|---|---|---|---|
| `CatalogLoader` | `load(root) -> Catalog` | 语义校验 | `tests.test_reference_validation` 的夹具加载 |
| `SchemaValidator` | `validate_document/record/catalog` | 跨记录引用 | `tests.test_schema_validation` |
| `ReferenceValidator` | `validate(catalog)` | 端口和拓扑 | `tests.test_reference_validation` |
| `GraphValidator` | `validate_fragment/validate` | 采样率求解 | `tests.test_graph_validation` |
| `ConstraintValidator` | `validate_record/validate` | 约束求解 | `tests.test_constraint_validation` |
| `CompositionValidator` | `validate(pipeline)`, `expand(pipeline)` | 非线性拓扑 | `tests.test_composition` |
| `ContractValidator` | `validate(schema_name, document)` | 业务判定 | Schema 与配置测试 |
| `ScopeJudge` | `decide(request) -> decision` | 自然语言理解 | `tests.test_scope` |
| `DeepSeekChatClient` | `complete_json(system, user)` | 范围裁决 | `tests.test_deepseek` |
| `DeepSeekIntentAnalyzer` | `analyze(text) -> IntentAnalysis` | 环境和安全判断 | `tests.test_deepseek` |
| `Stage0Agent` | `inspect(text, environment, approvals)` | DSP 运行验收 | 模拟全流程及显式 live 测试 |
| 基准 GRC | `simulation.grc` | 通用 GRC 生成 | `tests.test_assets` 调用 `grcc` |

集成入口 `validation.validate_catalog()` 只编排四类目录校验器，不隐藏单组件接口。CLI 只是薄适配层：

- `validate-catalog`：验证三级目录。
- `validate-config`：验证版本矩阵和安全策略。
- `decide`：先验证请求契约，再调用 `ScopeJudge`，最后验证输出契约。

CLI 的 `--approve-operation transmit` 代表可信操作者输入，不属于 `scope-request`，不能由语义智能体生成。生产适配器应在认证授权后构造同等的 `approved_operations` 集合。

## 7. 安全与信任边界

- 智能体的候选、置信度、参数和替代建议均是不可信输入。
- 智能体不能新增目录记录、改写安全策略或伪造环境快照。
- `arbitrary_code` 永久拒绝；`transmit` 即使目录存在也需要独立的可信审批上下文。
- 首批目录没有发射硬件 Sink，因此审批令牌本身不能扩大能力范围。
- Embedded Python Block、复杂 OOT 生成和 GNU Radio 4 明确在版本矩阵之外。

## 8. 完成判据对应关系

| 路线要求 | 阶段 0 证据 |
|---|---|
| 场景或白名单组合判断 | `ScopeJudge` + `CompositionValidator` |
| 缺少关键参数 | `need_more_information` 及最少问题列表 |
| 硬件依赖识别 | Scenario `requires_hardware`、驱动检查和环境快照 |
| 不支持原因与替代接口 | 稳定 `reason_code/reason/alternatives` 字段 |
| 确定性 | 固定判定顺序、排序输出和重复调用测试 |
| 白名单与安全不可绕过 | 未知场景、安全操作和硬件缺失测试 |
| 每场景 5～10 条指令 | Scenario Schema 与资产测试 |
| GNU Radio 3.10.9.2 对照 | 8 个 `simulation.grc` 全部通过本机 `grcc` |

## 9. 后续阶段接口

阶段 1 的最小扫描适配器现已实现：按 `environment-snapshot.schema.json` 提供版本、模块、探针证据和设备快照。生产 CLI 默认实时扫描，fixture 必须显式选择；完整的设备能力范围、通道、天线和增益扫描仍属于阶段 1 后续工作。阶段 2 可在不改变 Capability 语义接口的前提下扩展实现候选。阶段 3 应消费判定通过后的场景/组合和已规范化参数，生成独立 Flowgraph IR，不应把阶段 0 YAML 当作 GRC 序列化模型。
