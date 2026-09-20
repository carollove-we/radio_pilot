# GNU Radio Agent — Phase 0

本仓库目前实现技术路线第 4 节的阶段 0：三级能力目录、确定性目录校验、白名单范围判定，以及 GNU Radio 3.10.9.2 基准流图。

`experiment/block-search-agent` 分支另行提供一个更开放的实验：直接扫描本机
`*.block.yml`，建立带中英文 DSP 语义的 Block 搜索索引，并通过只读自定义工具接入
OpenCode。该实验不生成 IR、不执行旧的 Scenario 范围判定，也不探测硬件。入口见
[`docs/block-search-agent.md`](docs/block-search-agent.md)。

## 快速验收

本机 GNU Radio 使用系统 Python，因此默认以 `/usr/bin/python3` 运行：

```bash
make check
```

也可以逐个验证组件：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli validate-catalog catalog --schemas schemas
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli validate-config
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli decide examples/scope-request-wbfm.yaml
PYTHONPATH=src /usr/bin/python3 -m unittest tests.test_graph_validation -v
```

完整组件边界、接口和验收方法见 [`docs/stage-0-design.md`](docs/stage-0-design.md)。

## DeepSeek 智能体全流程

API 密钥只从环境变量读取，不写入配置或报告：

```bash
export DEEPSEEK_API_KEY='...'
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-check \
  '用 USRP 收听 99.3 MHz 调频广播'
```

`agent-check` 默认先扫描本机 GNU Radio、UHD 和 SoapySDR 环境，不再使用模拟 B210。也可先保存扫描快照：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli \
  scan-environment --output environment.local.yaml

PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-check \
  '用 USRP 收听 99.3 MHz 调频广播' \
  --environment environment.local.yaml
```

默认使用官方 `https://api.deepseek.com/chat/completions` 和 `deepseek-flash`。可用 `DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL` 覆盖。完整目录检验默认每个场景调用一次 API：

```bash
make deepseek-suite
```

使用 `agent-suite --all-utterances` 会检查全部 40 条指令并产生相应 API 费用。真实 API 烟雾测试必须显式启用：

```bash
DEEPSEEK_API_KEY='...' make deepseek-live
```

如需让回归测试显式使用模拟 B210，而不是本机扫描结果：

```bash
PYTHONPATH=src /usr/bin/python3 -m gnu_radio_agent_stage0.cli agent-suite \
  --fixture-environment examples/environment-full.yaml
```

详细的信任边界、失败处理和报告结构见 [`docs/deepseek-agent.md`](docs/deepseek-agent.md)。
