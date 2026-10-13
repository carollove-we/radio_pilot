import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from gnu_radio_web.app import create_app
from gnu_radio_web.settings import Settings


class CredentialBridge:
    def __init__(self, *_):
        self.refresh = None
        self.statuses = {}
        self.errors = {}
        self.configuration_lock = asyncio.Lock()
        self.stored = None

    async def request(self, method, path, **kwargs):
        if path == "/config":
            return {
                "model": "custom/model",
                "provider": {
                    "custom": {"name": "Custom", "options": {"apiKey": "config-secret"}}
                },
            }
        if path == "/provider":
            return {"connected": ["custom"], "all": [{"key": "provider-secret"}]}
        if path == "/session/status":
            return {}
        if method == "PUT" and path == "/auth/custom":
            self.stored = kwargs["json"]["key"]
            return True
        if method == "PUT" and path.startswith("/auth/"):
            self.stored = kwargs["json"]["key"]
            return True
        if method == "DELETE" and path.startswith("/auth/"):
            self.stored = None
            return True
        if path == "/instance/dispose":
            return True
        raise AssertionError(path)

    async def monitor(self):
        await asyncio.Event().wait()

    async def close(self):
        pass


class CredentialApiTests(unittest.TestCase):
    def test_create_connection_edit_url_and_clear_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = {
                "default_agent": "gnu-radio-block-planner",
                "permission": {"*": "deny"},
            }
            (root / "opencode.json").write_text(json.dumps(config))
            app = create_app(Settings(root), CredentialBridge)
            with TestClient(app) as client:
                saved = client.put(
                    "/api/settings/connection",
                    json={
                        "provider_id": "my-relay",
                        "provider_name": "My relay",
                        "base_url": "http://localhost:1234/v1",
                        "model_id": "my-model",
                        "api_key": "test-private-key",
                    },
                )
                self.assertEqual(200, saved.status_code, saved.text)
                self.assertNotIn("test-private-key", saved.text)
                status = client.get("/api/settings/connection")
                self.assertEqual("no-store", status.headers["cache-control"])
                self.assertEqual("my-relay/my-model", status.json()["model"])
                self.assertEqual(
                    "http://localhost:1234/v1",
                    status.json()["providers"][0]["base_url"],
                )
                self.assertNotIn("test-private-key", status.text)
                updated = client.put(
                    "/api/settings/connection",
                    json={
                        "provider_id": "my-relay",
                        "base_url": "https://new.example/v1",
                        "model_id": "other-model",
                        "api_key": None,
                    },
                )
                self.assertEqual(200, updated.status_code, updated.text)
                self.assertEqual("test-private-key", app.state.tasks.bridge.stored)
                self.assertEqual(
                    200, client.delete("/api/settings/connection").status_code
                )
                self.assertIsNone(app.state.tasks.bridge.stored)
                status = client.get("/api/settings/connection").json()
                self.assertEqual([], status["providers"])
                self.assertIsNone(status["model"])

    def test_invalid_urls_keys_models_and_foreign_origins_cannot_change_configuration(
        self,
    ):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Settings(Path(directory)), CredentialBridge)
            with TestClient(app) as client:
                payload = {
                    "provider_id": "custom",
                    "base_url": "https://valid.example/v1",
                    "model_id": "model",
                    "api_key": "test-private-key",
                }
                for url in (
                    "file:///tmp/key",
                    "https://private-test-key@host/v1",
                    "https://host/v1?key=private-test-key",
                    "https://host:bad/v1",
                    "javascript:alert(1)",
                ):
                    response = client.put(
                        "/api/settings/connection", json={**payload, "base_url": url}
                    )
                    self.assertEqual(422, response.status_code)
                    self.assertNotIn("private-test-key", response.text)
                for field, value in (
                    ("model_id", "model with spaces"),
                    ("api_key", "private-test-key\n"),
                    ("provider_id", "../other"),
                ):
                    response = client.put(
                        "/api/settings/connection", json={**payload, field: value}
                    )
                    self.assertEqual(422, response.status_code)
                    self.assertNotIn("private-test-key", response.text)
                for method in (client.put, client.delete):
                    options = {"json": payload} if method == client.put else {}
                    self.assertEqual(
                        403,
                        method(
                            "/api/settings/connection",
                            headers={"Origin": "https://untrusted.example"},
                            **options,
                        ).status_code,
                    )
                self.assertIsNone(app.state.tasks.bridge.stored)

    def test_save_validation_origin_and_responses_do_not_expose_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            app = create_app(Settings(Path(directory)), CredentialBridge)
            with TestClient(app) as client:
                status = client.get("/api/settings/api-key")
                self.assertEqual("no-store", status.headers["cache-control"])
                self.assertNotIn("secret", status.text)
                saved = client.put(
                    "/api/settings/api-key",
                    json={"provider_id": "custom", "api_key": "new-secret"},
                )
                self.assertEqual(200, saved.status_code)
                self.assertNotIn("new-secret", saved.text)
                self.assertEqual("new-secret", app.state.tasks.bridge.stored)
                denied = client.put(
                    "/api/settings/api-key",
                    headers={"Origin": "https://untrusted.example"},
                    json={"provider_id": "custom", "api_key": "attacker-secret"},
                )
                self.assertEqual(403, denied.status_code)
                invalid = client.put(
                    "/api/settings/api-key",
                    json={"provider_id": "custom", "api_key": "bad-secret\n"},
                )
                self.assertEqual(422, invalid.status_code)
                self.assertNotIn("bad-secret", invalid.text)
