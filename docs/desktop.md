# Radio Pilot 桌面版

Linux 桌面版使用 PyQt6 和 Qt WebEngine，在原生窗口中打开现有 WebUI。会话、设计产物、API 连接配置和 GNU Radio 环境与浏览器模式共用。

## 安装与启动

Ubuntu 24.04 和 Linux Mint 22 的 X11 环境需要 Qt 的 XCB 光标库。

```bash
sudo apt install libxcb-cursor0
```

按 [项目构建步骤](../README.md#从-github-获取并构建) 准备 GNU Radio、使用系统 Python 的项目 `.venv`、OpenCode 和前端依赖。然后在项目根目录安装桌面依赖并启动。

```bash
uv sync --locked --extra desktop --inexact
make desktop
```

桌面依赖由 `uv.lock` 固定。Qt WebEngine 仅用于桌面窗口，GNU Radio 的 QtGUI 流图继续使用发行版提供的 Qt 环境。

首次打开后可在窗口内通过 `API settings` 配置模型。桌面版使用 `frontend/dist`，前端源码更新后执行 `pnpm --dir frontend build`。已有构建产物时，也可直接执行 `.venv/bin/python -m gnu_radio_web.desktop`。

如需从系统应用菜单启动，在项目根目录执行 `make desktop-install`，然后搜索 **Radio Pilot**。入口写入 `$XDG_DATA_HOME/applications/org.gnuradio.RadioPilot.desktop`，默认数据目录为 `~/.local/share`。移动项目后重新安装菜单入口即可。

## 本机服务

- 桌面版在 `127.0.0.1:8010` 启动 Web 后端，Planner 的 Runner 工具也回连此地址。端口被浏览器模式的 Web 后端占用时，先停止该后端。
- 默认复用 `127.0.0.1:4096` 上已启动的 OpenCode。该地址空闲时由桌面版启动项目中的 OpenCode，默认路径为 `.cache/tools/opencode-v1.18.31/opencode`。从终端启动时可以用 `OPENCODE=/实际安装位置/opencode make desktop` 指定可执行文件，或用 `GRA_OPENCODE_URL` 指向另行管理的 OpenCode 服务。另行管理的 OpenCode 也应为同一项目提供服务，并将 Runner 指向 `http://127.0.0.1:8010`。
- 关闭窗口时，桌面版停止自己启动的 Web 后端和 OpenCode。桌面版的启动日志位于项目的 `.cache/radio-pilot/web.log` 和 `.cache/radio-pilot/opencode.log`，从应用菜单启动时也可查看这两个文件。
