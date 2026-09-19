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

首版锁定 GNU Radio 3.10.9.2，后续通过独立后端适配其他 3.10.x 版本及 GNU Radio 4。

---

## 2. 总体技术路线图

```mermaid
flowchart LR
    A[用户自然语言需求] --> B[Agent 首次介入：意图识别与参数抽取]
    B --> B1[支持范围判定器]
    B1 -->|支持| C[结构化任务规格 Task Spec]
    B1 -->|不支持| B2[返回原因、缺失能力和替代建议]
    C --> D[选择端到端场景或组合拓扑片段]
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
    S --> B1
    W[能力、片段、场景白名单与安全策略] --> B1
    T[原子能力、拓扑片段、端到端场景目录] --> D
    X[GNU Radio 3.10.9.2 基准 .grc] --> K
    X --> N
    S --> E
    U[版本适配器] --> I
    V[安全策略与硬件权限] --> H
    V --> M
```

推荐的生成链路：

```text
自然语言 → Task Spec → 场景匹配/能力组合 → DSP 抽象处理链
          → Flowgraph IR → .grc → Python → 沙箱运行 → 验收报告
```

---

## 3. 建设阶段总览

| 阶段 | 应该做什么 | 需要实现的模块 | 主要输出 | 验收标准 |
|---|---|---|---|---|
| 0. 能力边界定义 | 建立原子能力、拓扑片段和端到端场景三级目录；由 Agent 理解需求，规则引擎判断是否可组合 | 三级 YAML Schema、目录校验器、意图识别、范围判定器 | 能力目录、片段目录、场景目录、支持性判定 | 三级资产可独立校验，能解释支持、不支持和缺失参数 |
| 1. 环境扫描 | 识别版本、模块、OOT 块和硬件 | 环境探测器、块描述扫描器 | 环境快照、块目录 | 准确列出可用块和参数 |
| 2. 块知识库 | 将块定义转换为可检索数据 | YAML 解析器、索引库、检索 API | Block Catalog | 可按功能、端口和类型查询块 |
| 3. IR 设计 | 定义统一、可验证的流图描述 | JSON Schema、Pydantic 模型 | Flowgraph IR | 非法流图在生成前被拒绝 |
| 4. 需求与 DSP 规划 | 自然语言匹配端到端场景，或由原子能力和拓扑片段组合处理链 | 需求解析器、目录检索器、DSP 规划器、组合器 | Task Spec、能力组合、抽象处理链 | 组合结果满足接口契约和场景约束 |
| 5. 块匹配与参数求解 | 将算法映射到真实 GNU Radio 块 | 块匹配器、类型检查器、参数计算器 | 完整 IR | 端口、类型和采样率一致 |
| 6. GRC 生成 | 将 IR 转换成可编辑流图 | GRC 编译器、布局器、版本适配器 | `.grc` 文件 | GRC 可打开并生成代码 |
| 7. 自动验证 | 编译、运行并检查 DSP 结果 | 静态检查器、沙箱、指标分析器 | 验证报告 | 无编译错误且指标满足要求 |
| 8. 自动修复 | 根据诊断修改 IR 并重试 | 日志解析器、错误分类器、Repair Agent | IR Patch、修复记录 | 常见错误能够自动恢复 |
| 9. 产品化 | 提供 API、UI、任务管理和审计 | FastAPI、任务队列、Web 控制台、数据库 | 可部署系统 | 支持完整任务生命周期 |
| 10. 硬件在环 | 接入 USRP 等真实设备 | 设备能力库、审批机制、硬件测试器 | 可运行硬件流图 | 仿真通过后安全运行 |

---

## 4. 阶段 0：建立三级能力目录与项目边界

AM/FM、调制/解调、音频/文件等只能作为功能域，不能直接视为具有唯一标准流图的场景。阶段 0 改为建立“原子能力—拓扑片段—端到端场景”三级资产模型。

```mermaid
flowchart TD
    A[原子能力 Capability] --> B[可组合拓扑片段 Fragment]
    B --> C[端到端场景 Scenario]
    C --> D[阶段 3 Flowgraph IR]
    D --> E[阶段 6 GNU Radio .grc]

    A1[AM 包络解调] --> B1[AM 音频接收片段]
    A2[信道滤波] --> B1
    A3[音频重采样] --> B1
    B1 --> C1[IQ 文件解调为 WAV]
    B1 --> C2[USRP AM 广播接收]
    B1 --> C3[AM 仿真环回]
```

### 4.1 原子能力 Capability

原子能力描述一个职责明确、输入输出契约稳定的 DSP 操作。这里的“原子”是架构职责原子化，并不要求对应唯一 GNU Radio 块。

例如 `demod.am.envelope` 可以由以下多个块共同实现：

```text
Complex to Mag → DC Blocker → Low Pass Filter → Rational Resampler
```

首批原子能力建议包括：

| 功能域 | 原子能力示例 |
|---|---|
| Source | 复数单音源、音频源、IQ 文件源、WAV 源、SDR 源 |
| Sink | 音频输出、IQ 文件输出、WAV 输出、Null Sink、频谱和瀑布图 |
| Filter/Rate | 频移、低通、带通、抽取、插值、有理重采样 |
| Modulation | AM DSB-LC、AM DSB-SC、NBFM、WBFM、BPSK、QPSK 调制 |
| Demodulation | AM 包络、AM 相干、USB/LSB、NBFM、WBFM、BPSK、QPSK 解调 |
| Channel/Measurement | AWGN、频偏、衰落、功率、频率、BER、EVM 测量 |

AM/FM 必须进一步区分制式和算法，不能只定义通用的“AM 解调器”或“FM 解调器”。首版至少区分：

- `demod.am.envelope`：带载波 DSB-LC 包络解调。
- `demod.am.coherent`：DSB-SC 相干解调。
- `demod.ssb.usb` 与 `demod.ssb.lsb`。
- `demod.fm.narrowband`：窄带 FM。
- `demod.fm.wideband`：宽带 FM。
- `demod.fm.broadcast_stereo`：立体声广播 FM，可列入后续版本。

原子能力 YAML 只描述：

- capability ID 和语义说明。
- 输入输出 domain、dtype、semantic 和 sample rate 契约。
- 参数定义和单位。
- 前置条件及约束。
- 所需抽象操作。
- 可接受的实现候选。
- 局部验收指标。

禁止在原子能力 YAML 中写入 GRC 坐标、GNU Radio states、具体端口序号或版本化序列化字段，避免它退化为重复的 Flowgraph IR。

### 4.2 可组合拓扑片段 Fragment

拓扑片段由多个原子能力组成，描述一个可复用但未必能独立运行的子系统，例如：

```text
AM 音频接收片段：信道滤波 → AM 包络解调 → 音频滤波 → 重采样
NBFM 接收片段：信道选择 → NBFM 解调 → 去加重 → 音频重采样
BPSK 接收片段：同步 → 匹配滤波 → 载波恢复 → 判决 → 解码
```

每个 Fragment 必须定义：

- 外部输入输出契约。
- 所包含的 capability 实例。
- 能力之间的抽象连接。
- 可配置参数和默认值。
- 跨节点约束，例如采样率关系。
- 片段级验收指标。

首版建议建立 8～12 个标准片段，包括 AM、NBFM、WBFM、BPSK、QPSK 的发送/接收片段、信道选择片段和音频预处理片段。

### 4.3 端到端场景 Scenario、基准 `.grc` 与阶段 0 实现

端到端场景由 Source、一个或多个 Fragment、Sink 和验收条件组成，原则上必须可执行。首批建议包括：

1. AM 仿真环回。
2. AM IQ 文件解调为 WAV。
3. NBFM 仿真环回。
4. WBFM IQ 文件解调。
5. USRP WBFM 接收。
6. BPSK 仿真链路。
7. QPSK 仿真链路。
8. 音频文件滤波和重采样。

阶段 0 需要实现独立于阶段 3 Flowgraph IR 和阶段 6 `.grc` 编译器的轻量目录及校验体系：

- `capability.schema.json` 和 Capability YAML 校验器。
- `fragment.schema.json` 和 Fragment YAML 校验器。
- `scenario.schema.json` 和 Scenario YAML 校验器。
- 引用完整性、无环性、接口契约和约束变量校验。
- `version_matrix.yaml`：GNU Radio、Python 和 OOT 模块兼容矩阵。
- 每个端到端场景 5～10 条自然语言测试指令。
- 支持范围和可组合性判断接口。

同时，为首批端到端场景人工制作 GNU Radio 3.10.9.2 基准 `.grc`。这些文件是后续自动生成结果的可执行对照，会提前覆盖部分块选择、参数计算、GRC 生成和运行验证工作，但不是阶段 0 YAML 校验器的依赖。

每个首批场景至少交付：

```text
scenario-name/
├── scenario.yaml
├── expected.json
└── gnuradio-3.10.9.2/
    ├── simulation.grc
    └── README.md
```

有硬件需求的场景可另外提供 `hardware/uhd-b210.grc`，但必须保留无硬件可运行的 `simulation.grc` 作为 CI 基准。

首版仍不支持：任意 Embedded Python Block、自动生成复杂 OOT 模块、任意自定义协议、未经确认的射频发射，以及 GNU Radio 4 文件生成。

### 4.4 智能体首次介入：支持范围判定

从本步骤开始需要智能体参与。用户通常不会严格按照 capability、fragment 或 scenario ID 提出需求，因此必须先由智能体理解自然语言，判断是匹配已有端到端场景，还是需要组合多个片段和原子能力，再交给确定性规则引擎完成最终判定。

智能体在此处负责：

1. 识别用户意图，将自由文本映射到候选端到端场景或能力组合。
2. 提取中心频率、采样率、带宽、调制方式、输入输出和硬件类型等参数。
3. 识别缺失参数、歧义和用户隐含约束。
4. 为候选场景、片段和能力给出置信度及判断依据。
5. 在不支持时生成可理解的替代建议，但不能自行扩大系统能力范围。

确定性程序在此处负责：

1. 查询 Capability、Fragment 和 Scenario 目录，确认所需能力是否全部在白名单内且能够组合。
2. 查询版本矩阵和环境快照，确认所需模块、块及硬件是否存在。
3. 执行安全策略，区分仿真、接收、发射和任意代码执行任务。
4. 对智能体抽取的参数进行类型、单位和范围检查。
5. 给出最终的 `supported`、`unsupported` 或 `need_more_information` 状态。

判定链路如下：

```mermaid
flowchart LR
    A[用户自然语言] --> B[需求理解 Agent]
    B --> C[候选场景或能力组合与初步参数]
    C --> D[确定性范围判定器]
    E[Capability / Fragment / Scenario 目录] --> D
    F[环境与块知识库] --> D
    G[安全策略] --> D
    D -->|支持| H[生成初步 Task Spec]
    D -->|信息不足| I[提出最少量关键问题]
    D -->|不支持| J[说明原因与可选替代方案]
```

这里必须坚持“智能体理解语义、规则引擎做最终裁决”。不能仅凭模型回答“可以实现”，就进入后续流图生成。

### 4.5 输出示例

```json
{
  "status": "supported",
  "matched_scenario": "scenario.usrp.wbfm_receiver",
  "required_fragments": ["fragment.receiver.wbfm_audio"],
  "required_capabilities": [
    "source.sdr.uhd",
    "filter.channel.low_pass",
    "demod.fm.wideband",
    "rate_conversion.rational",
    "sink.audio"
  ],
  "missing_parameters": ["center_frequency"],
  "requires_hardware": true
}
```

如果信息不足，应使用第三种状态：

```json
{
  "status": "need_more_information",
  "scenario_candidates": [
    {"scenario": "scenario.usrp.wbfm_receiver", "confidence": 0.93}
  ],
  "missing_parameters": ["center_frequency"],
  "questions": ["需要接收的中心频率是多少？"]
}
```

### 4.6 完成标准

- 系统能够判断需求是否匹配已有场景，或能否由白名单内的片段和原子能力组合实现。
- 能够识别缺少的关键参数。
- 能够识别任务是否依赖真实硬件。
- 能够给出不支持原因及可替代方案。
- 同一结构化输入在同一环境快照和规则版本下得到确定性判定结果。
- 智能体不能绕过能力、片段、场景白名单及安全策略。

### 4.7 从本步骤开始的智能体参与方式

智能体从 4.4 开始进入主流程，但后续不是所有工作都交给智能体。系统应在“智能体判断”和“确定性程序执行”之间保持清晰边界。

| 后续环节 | 智能体职责 | 确定性程序职责 | 参与模式 |
|---|---|---|---|
| 支持范围判定 | 识别意图、提取参数，匹配场景或提出能力组合 | 查询三级目录、环境和安全策略，作最终裁决 | 智能体 + 程序 |
| 环境扫描 | 一般不参与 | 扫描版本、模块、块和硬件 | 程序为主 |
| 块知识库构建 | 可辅助归纳块的语义标签 | 解析 YAML、建立索引、验证端口和参数 | 程序为主 |
| Task Spec 生成 | 理解需求、补全非关键默认值 | Schema、类型、单位和范围校验 | 智能体 + 程序 |
| DSP 处理链规划 | 选择端到端场景，或组合拓扑片段和原子能力 | 校验接口契约、组合约束和可行性 | 智能体为主，程序校验 |
| GNU Radio 块匹配 | 根据语义推荐候选块 | 从本机目录过滤并选择合法块 | 智能体 + 程序 |
| 参数求解 | 可解释计算目标 | 计算采样率、抽取、插值、滤波器和类型约束 | 程序为主 |
| IR 生成 | 输出受 Schema 约束的结构化草案 | 完整性、拓扑和语义校验 | 智能体 + 程序 |
| `.grc` 生成 | 不直接生成最终文件 | 版本适配、序列化和自动布局 | 程序 |
| 编译和运行验证 | 不直接判断通过 | 执行 GRC 编译、沙箱运行和指标测试 | 程序 |
| 自动修复 | 处理复杂、规则无法覆盖的错误 | 优先应用确定性修复规则 | 规则优先，智能体兜底 |
| 结果说明 | 解释方案、假设和失败原因 | 汇总真实日志与指标 | 智能体 + 程序 |

因此，从 4.4 开始，智能体成为流程中的持续参与者，但不成为编译、权限和安全判断的最终权威。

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

解析当前环境中的 `*.block.yml`，将 GNU Radio 块转换为结构化、可搜索、可约束检查的数据，并建立“原子能力 → 一个或多个 GNU Radio 实现候选”的映射。能力目录表达系统想做什么，块知识库表达当前 GNU Radio 环境可以怎样实现。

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
- `CapabilityImplementationRegistry`：维护 capability 到单块或复合块实现方案的映射。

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
- 每个首批原子能力至少存在一个可用实现方案，或被明确标记为当前环境不可实现。
- 支持一个 capability 映射到多个实现方案，以及一个实现方案由多个 GNU Radio 块组成。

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
自然语言 → 结构化任务规格 Task Spec
          → 匹配 Scenario 或组合 Fragment/Capability
          → 抽象 DSP 处理链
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
- Capability、Fragment 和 Scenario 三级目录检索器。
- 拓扑组合器与接口契约检查器。
- DSP Planner。
- 默认值及假设记录器。
- 任务风险分类器。

### 8.6 关键规则

- 非关键参数可以采用领域默认值。
- 中心频率、硬件通道、发射增益等关键参数不能随意推断。
- 所有默认值必须写入生成报告。
- 射频发射任务必须标记为高风险任务。
- 优先匹配人工验证过的端到端 Scenario；无法直接匹配时，再组合标准 Fragment 和原子 Capability。
- 组合规划只使用白名单内的能力和片段，不能由模型临时发明不存在的 capability ID。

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

    J --> N[GNU Radio 3.10.9.2 运行镜像]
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

- GNU Radio 3.10.9.2 固定环境。
- 20～30 个首批原子能力及 Capability Schema。
- 8～12 个可组合拓扑片段及 Fragment Schema。
- 7～10 个端到端场景及 Scenario Schema。
- 三级目录的独立校验器。
- 块扫描和初版块目录。
- 首批端到端场景的人工基准 `simulation.grc`。
- 初版 Flowgraph IR，以及能力到 GNU Radio 实现的映射。
- IR 转 `.grc`。
- GRC 编译验证。

里程碑：三级目录可以脱离 IR 和 `.grc` 编译器独立校验；首批基准流图能够由 GNU Radio 3.10.9.2 打开、编译和运行；自然语言能够生成基础流图。

### 第二阶段：智能规划，4～6 周

实现：

- Task Spec。
- DSP Planner。
- 块检索。
- 参数计算。
- 采样率传播。
- 端口类型检查。

里程碑：能够从自然语言匹配端到端场景，或组合片段和原子能力，独立生成不少于 7 个基准场景的仿真流图。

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
├── catalog/
│   ├── capabilities/
│   │   ├── sources/
│   │   ├── filters/
│   │   ├── modulation/
│   │   ├── demodulation/
│   │   ├── rate_conversion/
│   │   ├── channels/
│   │   └── sinks/
│   ├── fragments/
│   └── scenarios/
├── fixtures/
│   └── gnuradio-3.10.9.2/
│       ├── capabilities/
│       ├── fragments/
│       └── scenarios/
├── schemas/
│   ├── capability.schema.json
│   ├── fragment.schema.json
│   ├── scenario.schema.json
│   ├── task-spec.schema.json
│   ├── flowgraph-ir.schema.json
│   └── error.schema.json
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── flowgraphs/
│   └── prompts/
├── containers/
│   └── gnuradio-3.10.9.2/
└── docs/
```

---

## 17. 最终交付物

1. GNU Radio 环境扫描工具。
2. GNU Radio 块知识库。
3. 原子能力目录及 Capability Schema。
4. 可组合拓扑片段目录及 Fragment Schema。
5. 端到端场景目录及 Scenario Schema。
6. GNU Radio 3.10.9.2 人工基准 `.grc` 测试夹具。
7. Flowgraph IR 及 Schema。
8. 自然语言需求解析器。
9. DSP 方案规划和拓扑组合器。
10. Capability 到 GNU Radio 实现的映射库。
11. 块匹配与参数求解器。
12. GNU Radio 3.10.9.2 GRC 编译器。
13. 静态校验器。
14. 沙箱运行器。
15. DSP 指标测试框架。
16. 自动诊断与修复引擎。
17. API 和 Web 控制台。
18. 自动化回归测试集。
19. 硬件设备及安全策略模块。

---

## 18. MVP 验收指标

建议首个 MVP 使用以下指标：

| 指标 | 目标值 |
|---|---:|
| 已定义且通过 Schema 校验的原子能力 | 20～30 个 |
| 已定义且通过接口校验的拓扑片段 | 8～12 个 |
| 可执行端到端基准场景 | 不少于 7 个 |
| GNU Radio 3.10.9.2 基准 `.grc` 打开和编译成功率 | 100% |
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
