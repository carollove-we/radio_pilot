"""Radio Pilot desktop window for the existing local WebUI."""

import argparse
import fcntl
import os
import signal
import sys
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from urllib.parse import urlsplit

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


def load_gtk():
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        gi.require_version("WebKit2", "4.1")
        from gi.repository import Gio, GLib, Gtk, WebKit2
    except (ImportError, ValueError) as error:
        raise RuntimeError("Install python3-gi, gir1.2-gtk-3.0 and gir1.2-webkit2-4.1.") from error
    GLib.set_prgname(APP_ID)
    available, _ = Gtk.init_check()
    if not available:
        raise RuntimeError("Radio Pilot requires a graphical Linux session.")
    return Gtk, WebKit2, GLib, Gio


def show_error(Gtk, message, parent=None):
    dialog = Gtk.MessageDialog(
        transient_for=parent, modal=True, message_type=Gtk.MessageType.ERROR,
        buttons=Gtk.ButtonsType.CLOSE, text=APP_NAME,
    )
    dialog.format_secondary_text(message)
    dialog.run()
    dialog.destroy()


def create_window(Gtk, WebKit2, GLib, Gio, url):
    window = Gtk.Window(title=APP_NAME)
    window.set_default_size(1240, 850)
    window.set_icon_name(ICON)
    context = WebKit2.WebContext.new_ephemeral()
    context.get_website_data_manager().set_network_proxy_settings(
        WebKit2.NetworkProxyMode.NO_PROXY, None
    )
    view = WebKit2.WebView.new_with_context(context)
    window.add(view)
    local = urlsplit(url)

    def navigate(_view, decision, kind):
        if kind not in {
            WebKit2.PolicyDecisionType.NAVIGATION_ACTION,
            WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION,
        }:
            return False
        action = decision.get_navigation_action()
        target = action.get_request().get_uri()
        address = urlsplit(target)
        if (address.scheme, address.netloc) == (local.scheme, local.netloc):
            if kind == WebKit2.PolicyDecisionType.NEW_WINDOW_ACTION:
                decision.ignore()
                view.load_uri(target)
                return True
            return False
        decision.ignore()
        if address.scheme in {"http", "https"} and action.is_user_gesture():
            try:
                Gio.AppInfo.launch_default_for_uri(target, None)
            except GLib.Error as error:
                show_error(Gtk, str(error), window)
        return True

    view.connect("decide-policy", navigate)
    return window, view


def run_window(Gtk, WebKit2, GLib, Gio, url, server, stop):
    window, view = create_window(Gtk, WebKit2, GLib, Gio, url)

    def check_services():
        if stop.is_set() or server.poll() is not None:
            window.destroy()
        return True

    timer = GLib.timeout_add(200, check_services)

    def close(_window):
        GLib.source_remove(timer)
        Gtk.main_quit()

    window.connect("destroy", close)
    window.show_all()
    view.load_uri(url)
    Gtk.main()
    if server.poll() is not None and not stop.is_set():
        raise RuntimeError("The WebUI service exited. See .cache/radio-pilot/web.log.")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Radio Pilot desktop application for Linux")
    parser.add_argument("--project-dir", type=Path, default=project_root())
    parser.add_argument("--install-launcher", action="store_true", help="install a per-user application menu entry")
    args = parser.parse_args(argv)
    root = args.project_dir.expanduser().resolve()
    os.environ["GRA_ROOT"] = str(root)
    Gtk = None
    stop = Event()
    try:
        if args.install_launcher:
            print(install_launcher(root))
            return 0
        Gtk, WebKit2, GLib, Gio = load_gtk()
        if not (root / "frontend/dist/index.html").is_file() or not (root / "frontend/dist/assets").is_dir():
            raise RuntimeError("Build the WebUI first with pnpm --dir frontend build.")
        cache = root / ".cache/radio-pilot"
        cache.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            # Use the signal handler during service startup as well as in GTK.
            for signum in (signal.SIGINT, signal.SIGTERM):
                previous = signal.signal(signum, lambda *_: stop.set())
                stack.callback(signal.signal, signum, previous)
            lock = stack.enter_context((cache / "desktop.lock").open("a"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError("Radio Pilot is already open for this workspace.") from error
            url, server = stack.enter_context(desktop_services(root, stop.is_set))
            run_window(Gtk, WebKit2, GLib, Gio, url, server, stop)
        return 0
    except KeyboardInterrupt:
        return 130
    except (OSError, RuntimeError) as error:
        print(f"{APP_NAME}: {error}", file=sys.stderr)
        if Gtk is not None and not stop.is_set():
            show_error(Gtk, str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
