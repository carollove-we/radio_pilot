# GNU Radio Agent 技术路线

## 当前实现

项目不维护 Scenario 白名单或穷举式 DSP 静态规则库。Planner 从安装的 Block 目录和
只读环境快照直接生成完整 `flowgraph-ir/v1`。程序只检查 Schema、Block/参数/端口、
类型、快照身份和血缘，不自行选择 DSP 拓扑。Reviewer 独立审查原设计；`plausible`
且无未决矛盾时，确定性程序颁发绑定精确 IR 的薄许可。

在此之后，**先仿真 DSP 核心，再编译完整原图**：

1. Analyst 从获批原 IR 选择核心节点 ID。程序原样投影节点、参数、内部边、引用
   变量与跨核心边界，形成只读 `dsp-core-ir/v1`。
2. Analyst 独立设计 `SimulationPlan`：硬件/GUI 边界外的确定性输入适配器、输出
   采集、Analyst 主动声明且由工具生成并哈希冻结的已知测试信号、指标及运行前解析预测。
   拼合的仿真图要再次通过 Block
   引用与端口类型验证；核心内容不得被改写。
3. 同一 Reviewer 以**第二种协议**审查原 IR、DSP 核心投影、边界、适配器与预测，
   产生单独的 `dsp-experiment-review/v1`。只有 `approved` 才允许生成仿真 GRC。
4. 在主机直接执行 `grcc` 编译仿真图；运行有限输入，采集输出并逐项对照冻结预测。若
   预测不一致，Analyst 先核查自己的推导和测试计划；只有证据指向原 IR 设计缺陷
   才送 Planner 重新设计。
5. DSP 仿真 `passed` 后，对完整原 IR 生成 GRC、主机编译 Python。编译报错若能
   归因于原设计则回 Planner；工具链故障则 `blocked`。全部成功后交付原图
   `.grc`、`.py` 和完整证据链，不把成功结果再送回 Planner。Analyst 用
   `dsp-analysis/v1` 固定其自检、故障归因和交付接收方；Planner 核验引用的证据。

```mermaid
flowchart TD
    P[Planner 完整原 IR] --> R1[Reviewer 原设计审查]
    R1 -->|revise| P
    R1 -->|plausible| A[Analyst DSP 核心 + SimulationPlan + 解析预测]
    A --> R2[Reviewer 实验审查]
    R2 -->|revise_analyst| A
    R2 -->|revise_planner| P
    R2 -->|approved| S[仿真图 GRC → grcc → 主机运行]
    S -->|实验错误| A
    S -->|原设计缺陷| P
    S -->|预测匹配| F[原 IR GRC → grcc]
    F -->|原设计编译缺陷| P
    F -->|成功| D[交付完整 GRC/Python 与证据]
```

Analyst 的解析预测可以从已知输入和 DSP 系统函数计算；它是实现一致性的测试
oracle，不必一律来自独立参考实现。但若系统函数本身不符合用户目标，预测与运行
一致仍可能是错误设计，所以 Reviewer 需要另行审查“设计与目标”的关系。预测、
输入、实验图与审查结果全部按内容 ID 固定，不能运行后改判据。

## 当前执行边界

仿真 GRC 必须使用 Analyst 声明、由工具生成的有限 `.f32`/`.cf32` 测试信号；当前 Runner 仍要求
输出逻辑路径位于 `/tmp`，运行器映射为任务私有目录。按当前用户要求，编译和运行
采用 `host_direct`，保留超时和资源限制，没有文件系统或网络隔离。实验图仍不允许
硬件或 GUI。原图若含硬件或 QT GUI，最终只
生成/编译，不能据此宣称设备、驱动、时钟、射频链路或窗口显示得到验证。

WebUI 和当前 OpenCode 主链路均使用 uv 虚拟环境与主机执行，不依赖 Bubblewrap。
旧兼容诊断 Runner 保留 Bubblewrap；它的 namespace 检查不代表当前主链路。
三道独立审批、硬件门禁、冻结预测、产物哈希和后置编译保持有效。

React WebUI 已实现为现有流程的入口，协议与限制见 [`docs/webui.md`](docs/webui.md)。

## 下一阶段

- 扩展 `SimulationPlan` 的边界模型：采样率、绝对时间、stream tags、消息控制、
  突发与背压。当前复制连接只保证拓扑和端口类型，不证明这些系统属性等价。
- 丰富可执行 oracle：复数频谱、EVM/BER、同步偏差、统计信道和容差来源，并按任务
  选择多个输入向量；每个向量仍须在运行前冻结。
- 引入设备模型或硬件在环验证层，独立于 DSP 仿真；用可复现的设备时钟、控制和
  信道条件验证边界契约，最后才在单独授权下连接真实 SDR。
- 为结果建立分级声明：原设计审查、核心结构一致、指定输入的 DSP 仿真通过、
  完整图可编译、设备模型通过、真实硬件通过。任何低级证据不能自动提升为高级结论。

具体接口、产物与当前限制见 [`docs/interfaces-and-artifacts.md`](docs/interfaces-and-artifacts.md)
和 [`docs/block-search-agent.md`](docs/block-search-agent.md)。
