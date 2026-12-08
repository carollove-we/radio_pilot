import os
import socket
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from gnu_radio_web.desktop_runtime import desktop_services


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
            with (
                patch.dict(os.environ, {
                    "GRA_ROOT": str(root),
                    "GRA_OPENCODE_URL": "http://127.0.0.1:0",
                }),
                patch("gnu_radio_web.desktop_runtime.WEB_PORT", 0),
                httpx.Client(timeout=2, trust_env=False) as client,
            ):
                with desktop_services(root, lambda: False) as (url, server):
                    self.assertEqual(client.get(url + "/api/health").json()["status"], "ok")
                    self.assertEqual(client.get(url).text, "<title>Radio Pilot</title>")
                    self.assertEqual(client.get(url + "/assets/smoke.txt").text, "Radio Pilot")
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
