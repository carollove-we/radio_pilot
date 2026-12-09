"""Radio Pilot desktop window for the existing local WebUI."""

import argparse
import fcntl
import os
import signal
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import Event

from gnu_radio_flowgraph_ir.paths import project_python, project_root

from .desktop_runtime import desktop_services

APP_NAME = "Radio Pilot"
APP_ID = "org.gnuradio.RadioPilot"
ICON = "applications-engineering"


def quote_desktop_arg(value):
    # Exec has both argument quoting and desktop-entry string escaping.
    escaped = "".join("\\" + c if c in '\\"\x60$' else c for c in str(value))
    return '"' + escaped.replace("\\", "\\\\").replace("%", "%%") + '"'


def install_launcher(root):
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    launcher = data_home / "applications" / f"{APP_ID}.desktop"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    arguments = [project_python(), "-m", "gnu_radio_web.desktop", "--project-dir", root]
    executable = " ".join(quote_desktop_arg(arg) for arg in arguments)
    launcher.write_text(
        f"[Desktop Entry]\nType=Application\nName={APP_NAME}\n"
        f"Comment=Design and validate GNU Radio flowgraphs\nExec={executable}\n"
        f"Icon={ICON}\nTerminal=false\nCategories=Science;Engineering;\n",
        encoding="utf-8",
    )
    return launcher


def main(argv=None):
    parser = argparse.ArgumentParser(description="Radio Pilot desktop application for Linux")
    parser.add_argument("--project-dir", type=Path, default=project_root())
    parser.add_argument("--install-launcher", action="store_true", help="install a per-user application menu entry")
    args = parser.parse_args(argv)
    root = args.project_dir.expanduser().resolve()
    os.environ["GRA_ROOT"] = str(root)
    app = None
    stop = Event()
    try:
        if args.install_launcher:
            print(install_launcher(root))
            return 0
        try:
            from .desktop_window import create_application, run_window, show_error
        except ImportError as error:
            raise RuntimeError(
                "Install Qt WebEngine with uv sync --locked --extra desktop --inexact."
            ) from error
        app = create_application(APP_NAME, APP_ID, ICON)
        if not (root / "frontend/dist/index.html").is_file() or not (root / "frontend/dist/assets").is_dir():
            raise RuntimeError("Build the WebUI first with pnpm --dir frontend build.")
        cache = root / ".cache/radio-pilot"
        cache.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            # Use the signal handler during service startup as well as in the Qt event loop.
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(signum, lambda *_: stop.set())
                stack.callback(signal.signal, signum, previous)
            lock = stack.enter_context((cache / "desktop.lock").open("a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Radio Pilot is already open for this workspace.") from error
            return run_window(
                app,
                lambda stopping, on_status=None: desktop_services(
                    root, stopping, on_status=on_status
                ),
                stop,
            )
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        print(f"{APP_NAME}: {error}", file=sys.stderr)
        if app is not None and not stop.is_set():
            show_error(str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
