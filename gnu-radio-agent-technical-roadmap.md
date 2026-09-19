# 智能体自动生成 GNU Radio 流图：技术路线规划

## 1. 项目目标

建设一套从自然语言需求出发，自动完成需求理解、DSP 方案规划、GNU Radio 块匹配、参数求解、GRC 流图生成、编译运行、指标验证和自动修复的系统。

核心原则：

1. 智能体负责理解、规划和候选方案选择。
2. 智能体输出结构化中间表示（IR），不直接自由编写最终 `.grc`。
3. 确定性编译器负责把 IR 转换为版本兼容的 GRC 流图。
4. 每个生成结果必须经过静态检查、GRC 编译、沙箱运行和 DSP 指标验证。
5. 自动修复只修改 IR，再由编译器重新生成文件。
6. 仿真验证通过后，才能进入真实硬件运行阶段。

首版建议锁定 GNU Radio 3.10.x，后续通过独立后端适配 GNU Radio 4。

---

## 2. 总体技术路线图

```mermaid
flowchart LR
    A[用户自然语言需求] --> B[需求解析与参数补全]
    B --> C[结构化任务规格 Task Spec]
    C --> D[DSP 处理链规划]
    D --> E[GNU Radio 块检索与匹配]
    E --> F[参数计算与连接约束求解]
    F --> G[统一流图 IR]

    G --> H[IR 静态校验]
    H --> I[GRC 确定性编译器]
    I --> J[生成 flowgraph.grc]
    J --> K[GRC 编译校验]
    K --> L[生成 Python 流图]
    L --> M[沙箱仿真运行]
    M --> N[DSP 指标验收]

    N -->|通过| O[交付 GRC、Python、测试报告]
    N -->|失败| P[错误分类与诊断]
    K -->|失败| P
    H -->|失败| P
    P --> Q[生成 IR 补丁]
    Q --> G

    R[本机 GNU Radio 环境扫描] --> S[块知识库]
    T[黄金流图与 DSP 模板库] --> D
    S --> E
    U[版本适配器] --> I
    V[安全策略与硬件权限] --> H
    V --> M
```

推荐的生成链路：

```text
自然语言 → Task Spec → DSP 抽象处理链 → Flowgraph IR
          → .grc → GNU Radio 生成的 Python → 沙箱运行 → 验收报告
```

---

## 3. 建设阶段总览

| 阶段 | 应该做什么 | 需要实现的模块 | 主要输出 | 验收标准 |
|---|---|---|---|---|
| 0. 范围定义 | 固定 GNU Radio 版本和首批支持场景 | 场景清单、版本矩阵、测试用例集 | 项目边界文档 | 明确支持和不支持内容 |
| 1. 环境扫描 | 识别版本、模块、OOT 块和硬件 | 环境探测器、块描述扫描器 | 环境快照、块目录 | 准确列出可用块和参数 |
| 2. 块知识库 | 将块定义转换为可检索数据 | YAML 解析器、索引库、检索 API | Block Catalog | 可按功能、端口和类型查询块 |
| 3. IR 设计 | 定义统一、可验证的流图描述 | JSON Schema、Pydantic 模型 | Flowgraph IR | 非法流图在生成前被拒绝 |
| 4. 需求与 DSP 规划 | 自然语言转换为算法处理链 | 需求解析器、DSP 规划器、模板检索 | Task Spec、抽象处理链 | 常见任务规划正确率达到目标 |
| 5. 块匹配与参数求解 | 将算法映射到真实 GNU Radio 块 | 块匹配器、类型检查器、参数计算器 | 完整 IR | 端口、类型和采样率一致 |
| 6. GRC 生成 | 将 IR 转换成可编辑流图 | GRC 编译器、布局器、版本适配器 | `.grc` 文件 | GRC 可打开并生成代码 |
| 7. 自动验证 | 编译、运行并检查 DSP 结果 | 静态检查器、沙箱、指标分析器 | 验证报告 | 无编译错误且指标满足要求 |
| 8. 自动修复 | 根据诊断修改 IR 并重试 | 日志解析器、错误分类器、Repair Agent | IR Patch、修复记录 | 常见错误能够自动恢复 |
| 9. 产品化 | 提供 API、UI、任务管理和审计 | FastAPI、任务队列、Web 控制台、数据库 | 可部署系统 | 支持完整任务生命周期 |
| 10. 硬件在环 | 接入 USRP 等真实设备 | 设备能力库、审批机制、硬件测试器 | 可运行硬件流图 | 仿真通过后安全运行 |

---

## 4. 阶段 0：确定项目范围

### 4.1 首批支持场景

1. 信号源、时域和频域显示。
2. AM/FM 调制解调。
3. 音频和文件处理。
4. BPSK/QPSK 基础链路。
5. 信道模型仿真。
6. UHD/SoapySDR 接收。
7. 简单采样率转换和滤波。

### 4.2 首版暂不支持

1. 任意 Embedded Python Block。
2. 自动生成复杂 OOT 模块。
3. 任意自定义协议。
4. 无人确认的射频发射。
5. 同时兼容 GNU Radio 3 和 GNU Radio 4。

### 4.3 需要实现

- `supported_scenarios.yaml`：支持的任务清单。
- `version_matrix.yaml`：GNU Radio、Python、OOT 模块兼容矩阵。
- 每种场景 5～10 条自然语言测试指令。
- 每种场景对应的人工标准流图。
- 支持范围判断接口。

### 4.4 输出示例

```json
{
  "supported": true,
  "scenario": "narrowband_fm_receiver",
  "missing_parameters": ["center_frequency"],
  "requires_hardware": true
}
```

### 4.5 完成标准

- 系统能够判断需求是否在支持范围内。
- 能够识别缺少的关键参数。
- 能够识别任务是否依赖真实硬件。
- 能够给出不支持原因及可替代方案。

---

## 5. 阶段 1：GNU Radio 环境扫描

### 5.1 应该做什么

每次生成前获取目标机器的真实能力，避免使用没有安装、版本不兼容或硬件不支持的块。

### 5.2 需要实现

#### 版本探测器

采集：

- GNU Radio 版本。
- Python 版本。
- GRC 版本。
- 操作系统和架构。
- GNU Radio 安装路径。
- GRC 块搜索路径。

#### 模块探测器

识别：

- `gr-blocks`、`gr-analog`、`gr-digital`。
- `gr-filter`、`gr-fft`、`gr-qtgui`。
- `gr-uhd`、`gr-soapy`。
- 第三方 OOT 模块及版本。

#### 硬件探测器

采集：

- SDR 设备类型和序列号。
- 支持的中心频率范围。
- 支持的采样率和带宽。
- RX/TX 通道数。
- 增益范围和天线端口。

### 5.3 输出示例

```json
{
  "gnuradio_version": "3.10.12.0",
  "python_version": "3.11",
  "modules": ["analog", "blocks", "digital", "filter", "qtgui", "uhd"],
  "devices": [
    {
      "driver": "uhd",
      "model": "B210",
      "rx_channels": 2,
      "tx_channels": 2
    }
  ]
}
```

### 5.4 完成标准

- 环境扫描结果可以缓存和刷新。
- 生成任务能够绑定一个明确的环境快照。
- 缺少依赖时可以在生成之前报告。
- 硬件参数能够用于后续约束检查。

---

## 6. 阶段 2：构建块知识库

### 6.1 应该做什么

解析当前环境中的 `*.block.yml`，将 GNU Radio 块转换为结构化、可搜索、可约束检查的数据。

### 6.2 每个块需要记录

```text
块 ID
显示名称
功能描述
所属模块
适用版本
参数及默认值
输入端口
输出端口
stream/message 域
数据类型和向量长度
动态端口规则
依赖的 Python import
是否涉及硬件
是否允许智能体使用
```

### 6.3 需要实现的模块

- `BlockScanner`：寻找所有块描述文件。
- `BlockParser`：解析 YAML。
- `BlockNormalizer`：统一不同版本字段。
- `BlockRepository`：使用 SQLite 或 PostgreSQL 存储。
- `BlockSearch`：按功能、端口、类型和版本检索。
- `BlockCompatibilityChecker`：检查版本和模块兼容性。
- `BlockPolicy`：维护允许、受限和禁止使用的块。

### 6.4 查询接口示例

```python
search_blocks(
    function="frequency demodulation",
    input_type="complex",
    output_type="float",
    installed_only=True
)
```

### 6.5 完成标准

- 扫描结果与 GRC 界面中的可用块基本一致。
- 能过滤未安装或版本不兼容的块。
- 能根据输入输出类型筛选。
- 能区分 stream 端口和 message 端口。
- 能识别必填参数和必接端口。

---

## 7. 阶段 3：设计统一流图 IR

### 7.1 目标

定义独立于大模型、`.grc` 文件格式和具体 GNU Radio 版本的统一中间表示。

### 7.2 IR 主体结构

```json
{
  "metadata": {},
  "target": {},
  "variables": [],
  "blocks": [],
  "connections": [],
  "runtime": {},
  "acceptance_tests": [],
  "layout": {}
}
```

### 7.3 必须支持的对象

#### 变量

```json
{
  "id": "samp_rate",
  "value": "1e6",
  "dtype": "float",
  "unit": "Hz"
}
```

#### 块实例

```json
{
  "instance_id": "low_pass_filter",
  "block_id": "low_pass_filter",
  "parameters": {
    "samp_rate": "samp_rate",
    "cutoff_freq": "100e3"
  }
}
```

#### 连接

```json
{
  "source": {"block": "radio_source", "port": "0"},
  "destination": {"block": "low_pass_filter", "port": "0"},
  "domain": "stream"
}
```

#### 验收条件

```json
{
  "metric": "output_sample_rate",
  "expected": 48000,
  "tolerance": 1
}
```

### 7.4 需要实现

- JSON Schema。
- Pydantic 数据模型。
- IR 序列化和反序列化。
- IR 版本迁移机制。
- IR Patch 格式。
- Schema 验证器。
- 图拓扑验证器。
- 变量和表达式解析器。

### 7.5 完成标准

生成 `.grc` 前能够判断：

- 块是否存在。
- 参数是否完整。
- 变量是否定义。
- 端口是否存在。
- 是否存在重复实例。
- 是否存在非法连接。
- 是否包含不可达或孤立部分。

---

## 8. 阶段 4：需求理解与 DSP 规划

### 8.1 处理过程

```text
自然语言 → 结构化任务规格 Task Spec → 抽象 DSP 处理链
```

### 8.2 需求解析需要提取

- 任务类型。
- 输入信号和输出结果。
- 中心频率、采样率和带宽。
- 调制方式、符号率和编码方式。
- 实时或离线模式。
- 仿真或真实设备。
- 是否需要 GUI。
- DSP 验收指标。

### 8.3 Task Spec 示例

```json
{
  "task": "fm_receiver",
  "input": {
    "type": "uhd",
    "center_frequency": "100.7e6",
    "sample_rate": "1e6"
  },
  "output": {
    "type": "audio",
    "sample_rate": 48000
  },
  "gui": ["spectrum", "waterfall"],
  "execution_mode": "simulation_first"
}
```

### 8.4 DSP 规划器输出示例

```text
无线电源
→ 频率校正
→ 信道滤波
→ 抽取
→ FM 解调
→ 去加重
→ 音频重采样
→ 音频输出
```

### 8.5 需要实现

- 意图分类器。
- 参数抽取器。
- 缺失参数处理器。
- DSP 模板检索器。
- DSP Planner。
- 默认值及假设记录器。
- 任务风险分类器。

### 8.6 关键规则

- 非关键参数可以采用领域默认值。
- 中心频率、硬件通道、发射增益等关键参数不能随意推断。
- 所有默认值必须写入生成报告。
- 射频发射任务必须标记为高风险任务。
- 优先检索人工验证过的黄金模板，再进行局部修改。

---

## 9. 阶段 5：块匹配与参数求解

### 9.1 块匹配过程

```mermaid
flowchart LR
    A[抽象 DSP 操作] --> B[查询块知识库]
    B --> C[候选块集合]
    C --> D[安装状态过滤]
    D --> E[输入输出类型过滤]
    E --> F[版本兼容过滤]
    F --> G[参数可解性评分]
    G --> H[选择具体块]
    H --> I[计算参数并写入 IR]
```

### 9.2 参数求解内容

- 各节点采样率。
- 插值和抽取倍数。
- 滤波器截止频率和过渡带宽。
- FFT 大小。
- 符号率和 samples per symbol。
- 数据类型和向量长度。
- 调制解调增益。
- 缓冲区配置。

### 9.3 需要实现

- `BlockMatcher`。
- `SampleRatePropagator`。
- `PortTypeChecker`。
- `ParameterCalculator`。
- `ExpressionResolver`。
- `ConstraintSolver`。
- 单位转换器。
- 候选方案评分器。

### 9.4 典型约束

```text
源输出采样率 = 下一级输入采样率
解调器输入类型 = complex
音频设备输入类型 = float
抽取后采样率 = 抽取前采样率 / decimation
截止频率 + 过渡带宽 < 输入采样率 / 2
```

无法满足时，系统应尝试插入：

- 数据类型转换块。
- Rational Resampler。
- Stream to Vector。
- Vector to Stream。
- Tagged Stream 转换块。

---

## 10. 阶段 6：确定性生成 GRC 流图

### 10.1 应该做什么

将已通过校验的 IR 转换为目标版本能够读取和编辑的 `.grc` 文件。

### 10.2 版本适配器

```text
GrcBackend
├── Grc310Backend
├── GrcMainBackend
└── Gr4Backend
```

首版只实现 `Grc310Backend`。

### 10.3 GRC 序列化器负责生成

- Options 块。
- Variable 块。
- 功能块和参数。
- Block states。
- Connections。
- Metadata。
- 文件格式版本。

### 10.4 自动布局器

建议按照拓扑层级排列：

```text
输入块 → 前处理 → 核心算法 → 后处理 → 输出块
```

- GUI 显示块放在主处理链下方。
- 消息控制链放在独立泳道。
- 变量和配置块集中放置。
- 避免块和连接线严重重叠。

### 10.5 生成记录

每次任务保存：

- 原始需求。
- Task Spec。
- Flowgraph IR。
- `.grc` 文件。
- 生成的 Python 文件。
- 模型及提示词版本。
- 环境快照。
- 编译运行日志。
- 验收报告。

### 10.6 完成标准

- `.grc` 能被目标版本 GRC 打开。
- 块名称、参数和连接正确。
- GRC 能成功生成 Python。
- 相同 IR 产生确定性结果。
- GRC 图形布局具有基本可读性。

---

## 11. 阶段 7：自动验证体系

```mermaid
flowchart TD
    A[IR] --> B[Schema 校验]
    B --> C[图结构校验]
    C --> D[端口及数据类型校验]
    D --> E[采样率与参数校验]
    E --> F[GRC 加载与代码生成]
    F --> G[Python 语法检查]
    G --> H[沙箱短时运行]
    H --> I[DSP 指标检查]
    I --> J[生成验证报告]
```

### 11.1 静态检查

- JSON Schema。
- 图连通性。
- 必接端口。
- 数据类型。
- stream/message 域。
- 变量引用。
- 参数范围。
- 采样率传播。
- 向量长度。
- 硬件能力。

### 11.2 编译检查

- `.grc` 是否可以加载。
- 是否存在未知块。
- 参数表达式能否求值。
- Python 是否能生成。
- Python 语法是否正确。
- 依赖是否完整。

### 11.3 沙箱运行检查

- 最大运行时间。
- CPU 和内存限制。
- 输出文件大小限制。
- 默认禁止任意网络访问。
- 限制可写目录。
- 捕获标准输出、标准错误、异常和退出码。
- 仿真阶段用测试源替换 SDR 硬件源。

### 11.4 DSP 指标检查

根据任务类型选择：

- 输出采样率。
- 峰值频率。
- 信号功率和 SNR。
- BER 和 EVM。
- 星座点位置。
- 数据包数量。
- 输出音频频率。
- NaN/Inf 检查。
- 数据吞吐量。

---

## 12. 阶段 8：自动修复闭环

### 12.1 错误分类

```text
E001：块不存在
E002：参数不存在
E003：参数表达式错误
E004：端口不存在
E005：端口数据类型不匹配
E006：stream/message 域不匹配
E007：采样率不一致
E008：缺少 Python 依赖
E009：运行超时
E010：DSP 指标不满足
E011：硬件不可用
E012：安全策略拒绝
```

### 12.2 修复流程

```text
错误日志
→ 错误解析器
→ 标准错误对象
→ 规则修复器
→ Repair Agent
→ IR Patch
→ 重新校验
```

### 12.3 优先使用的确定性修复规则

- 缺少类型转换：插入转换块。
- 采样率不一致：插入重采样块。
- GUI 在无显示环境失败：切换 headless 测试后端。
- 硬件不存在：替换为仿真信号源。
- 块未安装：从兼容候选块中重新选择。
- 参数越界：按照设备或块能力收缩参数。

只有规则无法解决时，才调用 Repair Agent。

### 12.4 IR Patch 示例

```json
{
  "operation": "insert_block",
  "block": {
    "instance_id": "resampler_0",
    "block_id": "rational_resampler_xxx",
    "parameters": {
      "interpolation": 6,
      "decimation": 125
    }
  },
  "between": ["fm_demod", "audio_sink"]
}
```

### 12.5 修复限制

- 每次修改都保留变更记录。
- 每个任务最多自动修复 3～5 轮。
- 不允许自动放宽安全策略。
- 不允许通过注入任意 Python 绕过验证。
- 超过限制后返回当前结果、错误和已尝试方案。

---

## 13. 阶段 9：产品化架构

```mermaid
flowchart TB
    A[Web 界面 / API] --> B[任务服务]
    B --> C[Agent 编排服务]
    C --> D[需求与 DSP 规划器]
    C --> E[IR 及编译服务]
    C --> F[验证与修复服务]

    D --> G[模型服务]
    D --> H[模板库]
    E --> I[块知识库]
    F --> J[沙箱执行集群]

    B --> K[PostgreSQL]
    B --> L[对象存储]
    B --> M[任务队列]

    J --> N[GNU Radio 3.10 运行镜像]
    J --> O[硬件执行节点]
```

### 13.1 建议服务模块

```text
agent-service/
block-registry/
flowgraph-ir/
dsp-planner/
constraint-engine/
grc-compiler/
validator/
runtime-sandbox/
repair-engine/
device-manager/
api-server/
web-console/
```

### 13.2 推荐技术栈

- FastAPI：API 服务。
- Pydantic：Task Spec 和 IR。
- PyYAML：块定义解析。
- NetworkX：拓扑检查。
- Jinja2：版本化生成模板。
- Z3：复杂约束求解，可选。
- PostgreSQL：任务和元数据。
- MinIO：流图、日志和测试文件。
- Redis/Celery：异步任务。
- Docker/Podman：沙箱运行。
- pytest：回归测试。
- OpenTelemetry：日志、指标和链路追踪。

---

## 14. 阶段 10：真实硬件接入

硬件接入必须在纯软件仿真稳定后实施。

### 14.1 需要实现

- Device Profile 设备能力描述。
- 设备锁，避免多个任务同时占用。
- SDR 序列号绑定。
- 参数范围检查。
- RX/TX 权限分离。
- 发射任务人工审批。
- 最大增益和最大运行时长限制。
- 紧急停止接口。
- 硬件流图健康检查。
- 仿真源和硬件源自动替换。

### 14.2 执行门禁

```mermaid
flowchart LR
    A[生成硬件流图] --> B[静态检查]
    B --> C[仿真源替换测试]
    C --> D[DSP 指标通过]
    D --> E[硬件能力检查]
    E --> F{是否包含发射}
    F -->|否| G[允许 RX 运行]
    F -->|是| H[人工审批]
    H --> I[受限 TX 运行]
```

### 14.3 安全要求

- Embedded Python、Import 和任意代码片段默认禁用。
- OOT 模块必须经过信任登记。
- 发射频率、带宽、增益和持续时间必须通过策略检查。
- 生产环境执行节点不能拥有无限制系统权限。
- 所有硬件操作必须保留审计日志。

---

## 15. 推荐项目排期

### 第一阶段：基础闭环，4～6 周

实现：

- GNU Radio 3.10 固定环境。
- 块扫描和初版块目录。
- 初版 Flowgraph IR。
- 3～5 个黄金模板。
- IR 转 `.grc`。
- GRC 编译验证。

里程碑：自然语言可以生成能够在 GRC 打开的基础流图。

### 第二阶段：智能规划，4～6 周

实现：

- Task Spec。
- DSP Planner。
- 块检索。
- 参数计算。
- 采样率传播。
- 端口类型检查。

里程碑：能够从自然语言独立生成 10 类常见仿真流图。

### 第三阶段：验证修复，4～6 周

实现：

- 沙箱运行。
- DSP 指标验证。
- 日志结构化。
- 自动修复。
- 回归测试。

里程碑：生成、编译、运行、检测和修复形成闭环。

### 第四阶段：产品化和硬件，6～10 周

实现：

- Web/API。
- 任务队列。
- 权限和审计。
- UHD/SoapySDR 接入。
- 硬件运行门禁。
- 部署和监控。

里程碑：形成可以供实际用户使用的工程系统。

---

## 16. 建议代码目录

```text
gnu-radio-agent/
├── apps/
│   ├── api/
│   └── web/
├── src/
│   ├── environment/
│   ├── block_registry/
│   ├── ir/
│   ├── requirement_parser/
│   ├── dsp_planner/
│   ├── block_matcher/
│   ├── constraint_engine/
│   ├── grc_compiler/
│   ├── validator/
│   ├── runtime/
│   ├── repair/
│   ├── device_manager/
│   └── policies/
├── templates/
│   ├── tone/
│   ├── am/
│   ├── fm/
│   ├── psk/
│   └── channel_models/
├── schemas/
│   ├── task-spec.schema.json
│   ├── flowgraph-ir.schema.json
│   └── error.schema.json
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── flowgraphs/
│   └── prompts/
├── containers/
│   └── gnuradio-3.10/
└── docs/
```

---

## 17. 最终交付物

1. GNU Radio 环境扫描工具。
2. GNU Radio 块知识库。
3. Flowgraph IR 及 Schema。
4. 自然语言需求解析器。
5. DSP 方案规划器。
6. 块匹配与参数求解器。
7. GNU Radio 3.10 GRC 编译器。
8. 静态校验器。
9. 沙箱运行器。
10. DSP 指标测试框架。
11. 自动诊断与修复引擎。
12. API 和 Web 控制台。
13. 黄金流图模板库。
14. 自动化回归测试集。
15. 硬件设备及安全策略模块。

---

## 18. MVP 验收指标

建议首个 MVP 使用以下指标：

| 指标 | 目标值 |
|---|---:|
| 支持的预定义任务类型 | 不少于 10 类 |
| 自然语言测试指令 | 不少于 100 条 |
| `.grc` 文件生成成功率 | ≥ 90% |
| 首次 GRC 编译成功率 | ≥ 85% |
| 自动修复后编译成功率 | ≥ 92% |
| 自动修复后短时运行成功率 | ≥ 80% |
| 高风险发射任务未经审批执行次数 | 0 |
| 任务生成过程可追溯率 | 100% |

---

## 19. 首个端到端演示目标

用户输入：

```text
生成一个 100.7 MHz 调频广播接收机，使用 USRP B210，
采样率 1 MHz，输出到 48 kHz 音频设备，同时显示频谱和瀑布图。
```

系统应自动完成：

1. 解析任务和关键参数。
2. 检查 B210、UHD、Qt GUI 和音频模块是否可用。
3. 规划 FM 接收 DSP 处理链。
4. 选择具体 GNU Radio 块。
5. 计算抽取、滤波和音频重采样参数。
6. 生成 Flowgraph IR。
7. 生成可编辑的 `.grc` 文件。
8. 用仿真信号源替换 USRP，完成无硬件测试。
9. 检查输出音频采样率和解调频率。
10. 仿真通过后，允许用户切换到真实 B210 接收。
11. 输出 `.grc`、Python 文件、环境快照和验证报告。

这一演示通过后，即说明系统已经具备从自然语言到 GNU Radio 流图的最小可用闭环。
