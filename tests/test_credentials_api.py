import asyncio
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
        if path == "/instance/dispose":
            return True
        raise AssertionError(path)

    async def monitor(self):
        await asyncio.Event().wait()

    async def close(self):
        pass


class CredentialApiTests(unittest.TestCase):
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
