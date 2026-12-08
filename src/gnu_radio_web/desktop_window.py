"""Qt WebEngine view for Radio Pilot's loopback WebUI."""

import os

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtNetwork import QNetworkProxy
from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication, QMessageBox


def create_application(name, desktop_id, icon):
    if not any(os.environ.get(key) for key in ("DISPLAY", "WAYLAND_DISPLAY", "QT_QPA_PLATFORM")):
        raise RuntimeError("Radio Pilot requires a graphical Linux session.")
    app = QApplication([name])
    app.setApplicationName(name)
    app.setDesktopFileName(desktop_id)
    app.setWindowIcon(QIcon.fromTheme(icon))
    QNetworkProxy.setApplicationProxy(QNetworkProxy(QNetworkProxy.ProxyType.NoProxy))
    return app


def show_error(message, parent=None):
    QMessageBox.critical(parent, QApplication.applicationName(), message)


class LocalPage(QWebEnginePage):
    def __init__(self, url, parent):
        super().__init__(parent)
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


def create_window(url):
    target = QUrl(url)
    view = QWebEngineView()
    view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    view.setWindowTitle(QApplication.applicationName())
    view.resize(1240, 850)
    view.setPage(LocalPage(target, view))
    return view


def run_window(app, url, server, stop):
    view = create_window(url)

    def check_services():
        if stop.is_set() or server.poll() is not None:
            view.close()

    timer = QTimer(view)
    timer.timeout.connect(check_services)
    timer.start(200)
    view.show()
    view.load(QUrl(url))
    return_code = app.exec()
    if server.poll() is not None and not stop.is_set():
        raise RuntimeError("The WebUI service exited. See .cache/radio-pilot/web.log.")
    return return_code
