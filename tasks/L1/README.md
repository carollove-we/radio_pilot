# L1 软件 DSP

| 任务 | 输入 | 预期输出 |
|---|---|---|
| [S01 多音生成与频谱分析](S01.md) | `data/S01.cf32` | 生成 IQ、有符号频率轴上的频谱、两个独立峰 |
| [S02 低通与抽取](S02.md) | `data/S02.cf32` | 250 kS/s 的 IQ 和采样率元数据 |
| [S03 宽带 FM 调制解调](S03.md) | `data/S03.wav` | FM IQ、48 kHz 单声道 WAV |
| [S04 突发检测与带宽估计](S04.md) | `data/S04-01.cf32` 至 `data/S04-10.cf32` | 每个片段的信号事件清单 |

数据为合成有限信号。CF32 为小端 `complex64`，每样本依次保存 float32 I、Q，无文件头。采样率和长度见 [输入清单](data/manifest.json)。[真值](data/truth.json) 包含期望频率、合成参数和 S04 事件与噪声窗。验收用真值和程序由评估方保管。盲测时复制题面的「给 Agent」小节，冻结流图后再向运行进程提供相应输入。S01 公开生成自检与盲测使用的参数由评估方在交付后注入。

## 校验、复现与验收

从项目根目录执行。准备数据和评分使用项目 `.venv` 中的 NumPy、SciPy。原始 IQ 及 WAV 已落盘并在 Git 中忽略，清单和真值可随文档版本保存。

```sh
.venv/bin/python tasks/L1/datasets.py verify
.venv/bin/python tasks/L1/datasets.py generate --data-dir /tmp/gra-l1-recreated
.venv/bin/python tasks/L1/evaluate.py S01 /path/to/S01-output
```

最后一条命令将数据级指标和 `passed` 写到标准输出，失败时退出码为 1。把 `S01` 换为其他任务 ID 即可逐项验收。通过 `--data-dir` 指定评估方保管的数据目录。评分前运行 `verify` 核对文件哈希。数据级通过后继续核对流图、审查及生命周期证据，见 [统一评分](../README.md#评分)。
