# 最小部署方案

推荐先采用本次实际验证的 Ubuntu 24.04 主机部署：发行版安装 GNU Radio，uv 管理项目依赖，OpenCode 与 Web 各一个进程。QtGUI 任务运行在有显示会话的主机上；仅运行本次文件实验则不需要显示器或 SDR。

## GNU Radio 与 Python 放在哪里

GNU Radio 保留发行版位置，不复制进项目。本机实测版本为 3.10.9.2，安装前缀 `/usr`，Python 模块在 `/usr/lib/python3/dist-packages/gnuradio`，`grcc` 在 `/usr/bin/grcc`。目标机可用发行版的 [GNU Radio 软件包](https://packages.ubuntu.com/noble/comm/gnuradio)安装。

项目 `.venv` 使用同一发行版的 `/usr/bin/python3`，开启 `--system-site-packages`，项目依赖仍由 `uv.lock` 锁定。已有 `make sync` 正是这两个步骤；不要将另一台机器的 `.venv` 打包复制，也不要让 uv 自动下载的另一套 Python 替换与原生绑定匹配的解释器。uv 的解释器选择见[官方环境文档](https://docs.astral.sh/uv/pip/environments/)。

## 交付与启动

交付源码、`uv.lock`、构建好的 `frontend/dist`，并固定使用本项目已验证的 OpenCode 1.18.31。API key 通过目标机页面配置；不要打包本机 auth 存储或带有个人连接设置的配置。

在目标机安装 GNU Radio、uv、make，并在项目根目录执行：

```bash
sudo apt install gnuradio make python3-numpy python3-scipy python3-matplotlib
make sync
make check-dsp-runtime
make block-index
make environment-scan
```

使用IIO设备时安装系统运行库与探测工具：`sudo apt install libiio0 libiio-utils`。
`make sync` 会将匹配libiio 0.x的官方 `pylibiio` 绑定安装到项目 `.venv`；还需要本机 GNU Radio 提供 `gnuradio.iio`。网络设备未广播时执行 `uv run --locked gra-environment scan --iio-uri ip:192.168.2.1`，地址使用实际设备值。该命令连接控制上下文，不设置收发参数或启动流。

如果没有交付前端构建产物，额外安装 Node/pnpm 后，在 `frontend/` 执行 `pnpm install --frozen-lockfile` 和 `pnpm build`。

有图形会话的 Linux 主机可以使用 [Radio Pilot 桌面版](desktop.md)。下面是浏览器模式的启动步骤。

两个终端分别运行：

```bash
OPENCODE=/实际安装位置/opencode make opencode
```

```bash
make web
```

打开 `http://127.0.0.1:8010`，通过 API settings 保存模型连接。长期运行时把这两条命令交给两个 systemd 服务，设置固定 `WorkingDirectory` 和实际 `PATH` 即可。QtGUI 服务还需要访问操作者的显示会话。

## 移动目录与自定义安装

业务资产保存为项目相对路径，文件 I/O 时由同一个项目根目录解析。默认根目录取源码所在项目，可通过 `GRA_ROOT` 指定。已有绝对路径的历史或外部输入保留兼容；运行器私有日志与临时文件也不强制改成业务路径。

块扫描器已通过 `gnuradio-config-info --prefix` 等现有发现逻辑定位 GRC 定义，不需要把 `/usr/share/gnuradio` 写进每个模块。如果使用自编译 GNU Radio，先确保选定解释器能 `import gnuradio`、`grcc` 可用，再重新扫描；本次未验收自定义前缀组合。

移动项目或更换 GNU Radio 后重新建立索引、扫描环境、生成与审查流图。生成的 GRC/Python 会在 I/O 边界解析出具体路径，审批也绑定环境及文件哈希，因此不能直接迁移旧编译产物和审批。
