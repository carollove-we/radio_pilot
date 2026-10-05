import json
import unittest
from unittest.mock import AsyncMock

from gnu_radio_web.credentials import Credentials
from gnu_radio_web.errors import WebError
from gnu_radio_web.models import ApiKey


class CredentialTests(unittest.IsolatedAsyncioTestCase):
    async def test_status_never_returns_provider_keys(self):
        bridge = AsyncMock()
        bridge.request.side_effect = [
            {
                "model": "custom/model",
                "provider": {
                    "custom": {"name": "Custom", "options": {"apiKey": "private"}}
                },
            },
            {"connected": ["custom"], "all": [{"key": "also-private"}]},
        ]
        status = await Credentials(bridge).status()
        self.assertTrue(status["providers"][0]["configured"])
        self.assertNotIn("private", json.dumps(status))

    async def test_save_uses_runtime_auth_endpoint_and_never_echoes_key(self):
        bridge = AsyncMock()
        bridge.request.side_effect = [{"provider": {"custom": {}}}, {}, True, True]
        result = await Credentials(bridge).save(
            ApiKey(provider_id="custom", api_key="test-secret")
        )
        self.assertNotIn("test-secret", json.dumps(result))
        bridge.request.assert_any_await(
            "PUT", "/auth/custom", json={"type": "api", "key": "test-secret"}
        )

    async def test_busy_runtime_preserves_current_credential(self):
        bridge = AsyncMock()
        bridge.request.side_effect = [
            {"provider": {"custom": {}}},
            {"ses": {"type": "busy"}},
        ]
        with self.assertRaises(WebError) as caught:
            await Credentials(bridge).save(
                ApiKey(provider_id="custom", api_key="test-secret")
            )
        self.assertEqual(409, caught.exception.status)
        self.assertEqual(2, bridge.request.await_count)

    async def test_upstream_key_echo_is_redacted(self):
        bridge = AsyncMock()
        bridge.request.side_effect = [
            {"provider": {"custom": {}}},
            {},
            WebError("ERROR", "test-secret", upstream="test-secret"),
        ]
        with self.assertRaises(WebError) as caught:
            await Credentials(bridge).save(
                ApiKey(provider_id="custom", api_key="test-secret")
            )
        self.assertNotIn("test-secret", json.dumps(caught.exception.payload()))
