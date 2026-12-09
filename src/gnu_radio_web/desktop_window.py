"""Qt WebEngine view for Radio Pilot's loopback WebUI."""

import os
from threading import Event, Lock, Thread

from PyQt6 import sip
from PyQt6.QtCore import QEvent, Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtNetwork import QNetworkProxy
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import (
    QApplication,
    QLabel,
    QMessageBox,
    QProgressBar,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .desktop_runtime import query_active_tasks


def create_application(name, desktop_id, icon):
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("Radio Pilot requires a graphical Linux session.")
    app = QApplication([name])
    app.setApplicationName(name)
    app.setDesktopFileName(desktop_id)
    app.setWindowIcon(QIcon.fromTheme(icon))
    QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
    return app


def create_profile():
    profile = QWebEngineProfile()
    profile.setHttpCacheType(QWebEngineProfile.HttpCacheType.NoCache)
    profile.setPersistentCookiesPolicy(
        QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
    )
    return profile


def show_error(message, parent=None):
    QMessageBox.critical(parent, QApplication.applicationName(), message)


def close_prompt_spec(url, starting, active_lookup=query_active_tasks):
    if starting:
        return (
            False,
            "Radio Pilot 正在启动本机服务，确定要取消并关闭窗口吗？",
            "取消启动并关闭",
        )
    active = active_lookup(url) if url else None
    running = []
    if active:
        if active.get("agents"):
            running.append(f"Agent 对话：{active['agents']}")
        if active.get("flowgraphs"):
            running.append(f"流图运行：{active['flowgraphs']}")
        if active.get("experiments"):
            running.append(f"实验执行：{active['experiments']}")
    if running:
        details = "、".join(running)
        return (
            True,
            f"当前仍有任务正在运行（{details}）。\n\n关闭窗口将立即终止这些任务并停止本机服务，确定要关闭吗？",
            "强制关闭",
        )
    return (
        False,
        "关闭窗口将停止 Radio Pilot 本机服务，确定要关闭吗？",
        "关闭",
    )


def confirm_close(parent, url, starting, active_lookup=query_active_tasks):
    is_warning, message, confirm_label = close_prompt_spec(
        url, starting, active_lookup=active_lookup
    )
    dialog = QMessageBox(parent)
    dialog.setWindowTitle(QApplication.applicationName())
    dialog.setIcon(
        QMessageBox.Icon.Warning if is_warning else QMessageBox.Icon.Question
    )
    dialog.setText(message)
    confirm_role = (
        QMessageBox.ButtonRole.DestructiveRole
        if is_warning
        else QMessageBox.ButtonRole.AcceptRole
    )
    confirm_button = dialog.addButton(confirm_label, confirm_role)
    cancel_button = dialog.addButton("取消", QMessageBox.ButtonRole.RejectRole)
    dialog.setDefaultButton(cancel_button)
    dialog.setEscapeButton(cancel_button)
    dialog.exec()
    return dialog.clickedButton() == confirm_button


class LocalPage(QWebEnginePage):
    def __init__(self, profile, url, parent):
        super().__init__(profile, parent)
        self.origin = self.origin_of(url)
        self.settings().setUnknownUrlSchemePolicy(
            QWebEngineSettings.UnknownUrlSchemePolicy.DisallowUnknownUrlSchemes
        )
        self.newWindowRequested.connect(self.open_new_window)

    @staticmethod
    def origin_of(url):
        return url.scheme(), url.host(), url.port(80)

    def is_local(self, url):
        return not url.userInfo() and self.origin_of(url) == self.origin

    def open_external(self, url):
        if url.scheme() in {"http", "https"} and not QDesktopServices.openUrl(url):
            QTimer.singleShot(0, lambda: show_error(f"Could not open {url.toDisplayString()}."))

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        if self.is_local(url):
            return True
        if is_main_frame and navigation_type == self.NavigationType.NavigationTypeLinkClicked:
            self.open_external(url)
        return False

    def open_new_window(self, request):
        if not request.isUserInitiated():
            return
        url = request.requestedUrl()
        if self.is_local(url):
            self.setUrl(url)
        else:
            self.open_external(url)


class WelcomeWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("welcomeScreen")
        self.setStyleSheet(
            "#welcomeScreen { background: #ffffff; }"
            "QLabel#welcomeTitle { color: #181818; font-size: 28px; font-weight: 600; }"
            "QLabel#welcomeSubtitle { color: #666666; font-size: 14px; }"
            "QLabel#welcomeStatus { color: #444444; font-size: 13px; }"
            "QProgressBar {"
            "  border: none; border-radius: 3px; background: #ededed; max-height: 6px;"
            "}"
            "QProgressBar::chunk { border-radius: 3px; background: #202020; }"
        )
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(14)

        title = QLabel(QApplication.applicationName() or "Radio Pilot", self)
        title.setObjectName("welcomeTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)

        subtitle = QLabel("正在启动本机服务，请稍候，无需重复打开…", self)
        subtitle.setObjectName("welcomeSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)

        progress = QProgressBar(self)
        progress.setRange(0, 0)
        progress.setFixedWidth(260)
        progress.setTextVisible(False)

        self.status_label = QLabel("正在准备本机环境…", self)
        self.status_label.setObjectName("welcomeStatus")
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        layout.addWidget(title)
        layout.addWidget(subtitle)
        layout.addWidget(progress, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.status_label)

    def set_status(self, text: str):
        self.status_label.setText(text)


class DesktopWindow(QStackedWidget):
    def __init__(self, profile, *, close_confirmer=confirm_close):
        super().__init__()
        self._profile = profile
        self._close_confirmer = close_confirmer
        self._force_close = False
        self._ready = False
        self._service_url = None
        self.view = None
        self.welcome = WelcomeWidget(self)
        self.addWidget(self.welcome)
        self.setCurrentWidget(self.welcome)
        self.setWindowTitle(QApplication.applicationName())
        self.resize(1240, 850)

    def set_status(self, message: str):
        self.welcome.set_status(message)

    def open_url(self, url: str):
        self._ready = True
        self._service_url = url
        self.welcome.set_status("正在加载界面…")
        target = QUrl(url)
        view = QWebEngineView(self)
        view.setPage(LocalPage(self._profile, target, view))
        self.view = view
        self.addWidget(view)

        def show_loaded(_ok):
            try:
                view.loadFinished.disconnect(show_loaded)
            except TypeError:
                pass
            if not sip.isdeleted(self) and not sip.isdeleted(view):
                self.setCurrentWidget(view)

        view.loadFinished.connect(show_loaded)
        view.load(target)

    def force_close(self):
        self._force_close = True
        self.close()

    def closeEvent(self, event):
        if self._force_close:
            event.accept()
            return
        if self._close_confirmer(self, self._service_url, not self._ready):
            event.accept()
        else:
            event.ignore()


def run_window(app, service_factory, stop, *, close_confirmer=confirm_close):
    profile = create_profile()
    window = DesktopWindow(profile, close_confirmer=close_confirmer)
    lock = Lock()
    abort_startup = Event()
    shutdown = Event()
    state = {
        "status": "正在准备本机环境…",
        "url": None,
        "server": None,
        "ready": False,
        "startup_error": None,
    }

    def set_status(message: str):
        with lock:
            state["status"] = message

    def stopping():
        return stop.is_set() or abort_startup.is_set()

    def worker():
        try:
            with service_factory(stopping, on_status=set_status) as (url, server):
                with lock:
                    state["url"] = url
                    state["server"] = server
                    state["ready"] = True
                shutdown.wait()
        except BaseException as error:  # noqa: BLE001 - forward worker errors to the main thread
            with lock:
                state["startup_error"] = error

    thread = Thread(target=worker, name="radio-pilot-services")
    thread.start()

    last_status = None
    loaded = False
    server_crashed = False

    def poll_services():
        nonlocal last_status, loaded, server_crashed
        with lock:
            status = state["status"]
            url = state["url"]
            server = state["server"]
            ready = state["ready"]
            startup_error = state["startup_error"]
        if not loaded and status != last_status:
            last_status = status
            window.set_status(status)
        if stop.is_set():
            window.force_close()
            return
        if startup_error is not None:
            window.force_close()
            return
        if ready and not loaded:
            loaded = True
            window.open_url(url)
        if loaded and server is not None and server.poll() is not None:
            server_crashed = True
            window.force_close()

    timer = QTimer(window)
    timer.timeout.connect(poll_services)
    timer.start(100)
    window.show()
    try:
        return_code = app.exec()
    finally:
        if not sip.isdeleted(timer):
            timer.stop()
        with lock:
            ready = state["ready"]
            server = state["server"]
            if ready and server is not None and server.poll() is not None and not stop.is_set():
                server_crashed = True
        abort_startup.set()
        shutdown.set()
        thread.join()
        if not sip.isdeleted(window):
            window.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()
        if not sip.isdeleted(profile):
            profile.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        app.processEvents()

    with lock:
        startup_error = state["startup_error"]
    if startup_error is not None:
        if isinstance(startup_error, KeyboardInterrupt) and not stop.is_set():
            return 0
        raise startup_error
    if server_crashed and not stop.is_set():
        raise RuntimeError("The WebUI service exited. See .cache/radio-pilot/web.log.")
    return return_code
