import importlib.util
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from gnu_radio_web.app import create_app
from gnu_radio_web.desktop_runtime import desktop_services, query_active_tasks
from gnu_radio_web.settings import Settings


class DesktopServicesTests(unittest.TestCase):
    def test_serves_existing_ui_and_releases_listener(self):
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".venv").symlink_to(project / ".venv", target_is_directory=True)
            (root / "src").symlink_to(project / "src", target_is_directory=True)
            dist = root / "frontend/dist"
            (dist / "assets").mkdir(parents=True)
            (dist / "index.html").write_text("<title>Radio Pilot</title>", encoding="utf-8")
            (dist / "assets/smoke.txt").write_text("Radio Pilot", encoding="utf-8")
            statuses = []
            with (
                patch.dict(os.environ, {
                    "GRA_ROOT": str(root),
                    "GRA_OPENCODE_URL": "http://127.0.0.1:0",
                }),
                patch("gnu_radio_web.desktop_runtime.WEB_PORT", 0),
                httpx.Client(timeout=2, trust_env=False) as client,
            ):
                with desktop_services(
                    root, lambda: False, on_status=statuses.append
                ) as (url, server):
                    health = client.get(url + "/api/health").json()
                    self.assertEqual(health["status"], "ok")
                    self.assertEqual(
                        health["active"],
                        {"agents": 0, "flowgraphs": 0, "experiments": 0},
                    )
                    self.assertEqual(
                        query_active_tasks(url),
                        {"agents": 0, "flowgraphs": 0, "experiments": 0},
                    )
                    index = client.get(url)
                    self.assertEqual(index.text, "<title>Radio Pilot</title>")
                    self.assertEqual(index.headers.get("cache-control"), "no-cache")
                    self.assertEqual(client.get(url + "/assets/smoke.txt").text, "Radio Pilot")
                    self.assertTrue(statuses)
                    self.assertIsNone(server.poll())
                self.assertIsNotNone(server.poll())
                with self.assertRaises(httpx.ConnectError):
                    client.get(url + "/api/health")

    def test_occupied_web_port_fails_before_starting_opencode(self):
        with tempfile.TemporaryDirectory() as folder, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with (
                patch("gnu_radio_web.desktop_runtime.WEB_PORT", listener.getsockname()[1]),
                patch("gnu_radio_web.desktop_runtime.ensure_opencode") as ensure_opencode,
            ):
                with self.assertRaisesRegex(RuntimeError, "Cannot bind the desktop WebUI"):
                    with desktop_services(Path(folder), lambda: False):
                        self.fail("the desktop service cannot own the occupied port")
                ensure_opencode.assert_not_called()

    def test_health_reports_active_agents_flowgraphs_and_experiments(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            settings = Settings(
                root=root,
                opencode_url="http://127.0.0.1:0",
            )
            app = create_app(settings)
            tasks = app.state.tasks
            tasks.bridge.statuses["task-a"] = "running"
            tasks.bridge.stopping.add("task-b")
            tasks.runtime_running.update({"task-c", "task-d"})
            tasks.final_running.add("task-c")
            client = TestClient(app)
            health = client.get("/api/health").json()
            self.assertEqual(
                health["active"],
                {"agents": 2, "flowgraphs": 1, "experiments": 1},
            )


@unittest.skipUnless(
    importlib.util.find_spec("PyQt6.QtWebEngineWidgets"),
    "requires PyQt6 WebEngine",
)
class DesktopWindowTests(unittest.TestCase):
    def test_close_prompt_spec_covers_startup_idle_and_active_tasks(self):
        from gnu_radio_web.desktop_window import close_prompt_spec

        is_warning, message, label = close_prompt_spec(None, starting=True)
        self.assertFalse(is_warning)
        self.assertIn("正在启动", message)
        self.assertEqual("取消启动并关闭", label)

        is_warning, message, label = close_prompt_spec(
            "http://127.0.0.1:8010",
            starting=False,
            active_lookup=lambda _url: {"agents": 0, "flowgraphs": 0, "experiments": 0},
        )
        self.assertFalse(is_warning)
        self.assertIn("停止", message)
        self.assertEqual("关闭", label)

        is_warning, message, label = close_prompt_spec(
            "http://127.0.0.1:8010",
            starting=False,
            active_lookup=lambda _url: {"agents": 1, "flowgraphs": 2, "experiments": 0},
        )
        self.assertTrue(is_warning)
        self.assertIn("Agent 对话：1", message)
        self.assertIn("流图运行：2", message)
        self.assertEqual("强制关闭", label)

    def _run_offscreen_qt(self, script):
        env = {
            **os.environ,
            "QT_QPA_PLATFORM": "offscreen",
            "QTWEBENGINE_DISABLE_SANDBOX": "1",
        }
        result = subprocess.run(
            [sys.executable, "-c", script],
            capture_output=True,
            text=True,
            timeout=20,
            env=env,
            check=False,
        )
        self.assertEqual(0, result.returncode, result.stdout + "\n" + result.stderr)
        self.assertNotIn("Release of profile requested", result.stderr)
        return result

    def test_welcome_screen_isolated_profile_and_close_guard_in_offscreen_qt(self):
        # 1. Isolated off-the-record NoCache profile + welcome screen + close confirmation
        result = self._run_offscreen_qt(
            """
from PyQt6.QtCore import QEvent
from PyQt6.QtWebEngineCore import QWebEngineProfile
from PyQt6.QtWidgets import QApplication
from gnu_radio_web.desktop_window import DesktopWindow, create_profile

app = QApplication(["Radio Pilot"])
app.setApplicationName("Radio Pilot")
profile = create_profile()
assert profile.isOffTheRecord(), "profile must be off-the-record"
assert profile.httpCacheType() == QWebEngineProfile.HttpCacheType.NoCache
assert (
    profile.persistentCookiesPolicy()
    == QWebEngineProfile.PersistentCookiesPolicy.NoPersistentCookies
)

prompts = []
def fake_confirm(_parent, url, starting):
    prompts.append((url, starting))
    return len(prompts) >= 2

win = DesktopWindow(profile, close_confirmer=fake_confirm)
win.show()
assert win.currentWidget() is win.welcome
win.set_status("正在启动 OpenCode 服务…")
assert win.welcome.status_label.text() == "正在启动 OpenCode 服务…"
win.close()
assert win.isVisible()
win.close()
assert not win.isVisible()
assert prompts == [(None, True), (None, True)]
win.deleteLater()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
profile.deleteLater()
app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
app.processEvents()
print("CLOSE_GUARD_OK")
"""
        )
        self.assertIn("CLOSE_GUARD_OK", result.stdout)

        # 2. Full run_window happy path: welcome shown before service is ready, loads URL, cleans up
        result = self._run_offscreen_qt(
            """
import contextlib, http.server, socketserver, threading, time
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication
from gnu_radio_web.desktop_window import run_window

app = QApplication(["Radio Pilot"])
app.setApplicationName("Radio Pilot")

class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(b"<html><body><h1>Ready</h1></body></html>")
    def log_message(self, *args):
        pass

httpd = socketserver.TCPServer(("127.0.0.1", 0), Handler)
port = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()

class FakeProcess:
    def poll(self):
        return None

cleaned = threading.Event()
stop_ok = threading.Event()

@contextlib.contextmanager
def healthy_service(stopping, on_status=None):
    if on_status:
        on_status("正在启动 Radio Pilot Web 后端…")
    time.sleep(0.15)
    try:
        yield f"http://127.0.0.1:{port}/", FakeProcess()
    finally:
        cleaned.set()

QTimer.singleShot(800, stop_ok.set)
rc = run_window(app, healthy_service, stop_ok, close_confirmer=lambda *_: False)
assert rc == 0
assert cleaned.is_set()
httpd.shutdown()
httpd.server_close()
print("HAPPY_PATH_OK")
"""
        )
        self.assertIn("HAPPY_PATH_OK", result.stdout)

        # 3. Startup failure propagates cleanly without mutating stop (so error dialog still displays)
        result = self._run_offscreen_qt(
            """
import contextlib, threading
from PyQt6.QtWidgets import QApplication
from gnu_radio_web.desktop_window import run_window

app = QApplication(["Radio Pilot"])
app.setApplicationName("Radio Pilot")
stop = threading.Event()

@contextlib.contextmanager
def failing_service(stopping, on_status=None):
    if on_status:
        on_status("正在绑定本地端口…")
    raise RuntimeError("port occupied")
    yield

try:
    run_window(app, failing_service, stop, close_confirmer=lambda *_: False)
except RuntimeError as exc:
    assert str(exc) == "port occupied"
else:
    raise AssertionError("expected RuntimeError")
assert not stop.is_set()
print("STARTUP_ERROR_OK")
"""
        )
        self.assertIn("STARTUP_ERROR_OK", result.stdout)
