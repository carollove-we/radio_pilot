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


class ConnectionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.config = {
            "default_agent": "gnu-radio-block-planner",
            "share": "disabled",
            "permission": {"*": "deny", "question": "allow"},
            "model": "old/old-model",
            "small_model": "old/old-small",
            "provider": {
                "old": {
                    "name": "Old",
                    "npm": "@ai-sdk/openai-compatible",
                    "models": {"old-model": {}},
                    "options": {"baseURL": "https://old.example/v1"},
                }
            },
            "agent": {
                "dsp-reviewer": {
                    "model": "old/old-model",
                    "permission": {"websearch": "allow"},
                }
            },
        }
        (self.root / "opencode.json").write_text(json.dumps(self.config))
        self.bridge = AsyncMock()
        self.bridge.request.side_effect = self.respond
        self.credentials = Credentials(self.bridge, self.root)

    async def respond(self, method, path, **kwargs):
        if path == "/session/status":
            return {}
        if path == "/config":
            return self.config
        if path == "/provider":
            return {"connected": ["old", "custom-relay"]}
        return True

    async def test_custom_url_model_and_key_are_saved_without_permissions_changes(self):
        from gnu_radio_web.models import ApiConnection

        result = await self.credentials.configure(
            ApiConnection(
                provider_id="custom-relay",
                provider_name="My relay",
                base_url="https://relay.example/v1/",
                model_id="vendor/model-v2",
                api_key="private-test-key",
            )
        )
        config = json.loads((self.root / "opencode.json").read_text())
        self.assertEqual("custom-relay/vendor/model-v2", config["model"])
        self.assertEqual(
            "https://relay.example/v1",
            config["provider"]["custom-relay"]["options"]["baseURL"],
        )
        self.assertEqual(self.config["permission"], config["permission"])
        self.assertEqual(self.config["default_agent"], config["default_agent"])
        self.assertNotIn("model", config["agent"]["dsp-reviewer"])
        self.assertNotIn("small_model", config)
        self.assertNotIn("private-test-key", json.dumps(config) + json.dumps(result))
        self.bridge.request.assert_any_await(
            "PUT", "/auth/custom-relay", json={"type": "api", "key": "private-test-key"}
        )
        self.bridge.request.assert_any_await("POST", "/instance/dispose")
        status = await self.credentials.status()
        self.assertEqual("custom-relay/vendor/model-v2", status["model"])
        self.assertEqual("https://relay.example/v1", status["providers"][1]["base_url"])

    async def test_empty_key_keeps_saved_credential_and_local_services_can_omit_a_key(
        self,
    ):
        from gnu_radio_web.models import ApiConnection

        await self.credentials.configure(
            ApiConnection(
                provider_id="old",
                base_url="http://localhost:1234/v1",
                model_id="local-model",
            )
        )
        self.assertFalse(
            any(call.args[0] == "PUT" for call in self.bridge.request.await_args_list)
        )
        config = json.loads((self.root / "opencode.json").read_text())
        self.assertEqual(
            "http://localhost:1234/v1", config["provider"]["old"]["options"]["baseURL"]
        )

    async def test_clear_deletes_only_project_credentials_and_disables_model_fallback(
        self,
    ):
        result = await self.credentials.clear()
        config = json.loads((self.root / "opencode.json").read_text())
        self.assertTrue(result["cleared"])
        self.assertEqual({}, config["provider"])
        self.assertEqual([], config["enabled_providers"])
        self.assertNotIn("model", config)
        self.assertNotIn("small_model", config)
        self.assertEqual(self.config["permission"], config["permission"])
        self.bridge.request.assert_any_await("DELETE", "/auth/old")
        self.assertEqual(
            ["/auth/old"],
            [
                call.args[1]
                for call in self.bridge.request.await_args_list
                if call.args[0] == "DELETE"
            ],
        )

    async def test_save_and_clear_are_blocked_while_any_agent_is_active(self):
        from gnu_radio_web.models import ApiConnection

        original = (self.root / "opencode.json").read_bytes()
        self.bridge.request.side_effect = None
        self.bridge.request.return_value = {"child-session": {"type": "busy"}}
        for action in (
            self.credentials.clear(),
            self.credentials.configure(
                ApiConnection(
                    provider_id="custom",
                    base_url="https://new.example/v1",
                    model_id="new",
                )
            ),
        ):
            with self.assertRaises(WebError) as caught:
                await action
            self.assertEqual(409, caught.exception.status)
        self.assertEqual(original, (self.root / "opencode.json").read_bytes())
        self.assertTrue(
            all(call.args[0] == "GET" for call in self.bridge.request.await_args_list)
        )

    async def test_failed_credential_save_restores_connection_and_redacts_error(self):
        from gnu_radio_web.models import ApiConnection

        original = json.loads((self.root / "opencode.json").read_text())

        async def fail(method, path, **kwargs):
            if method == "PUT":
                raise WebError("FAIL", "private-test-key", upstream="private-test-key")
            return {}

        self.bridge.request.side_effect = fail
        with self.assertRaises(WebError) as caught:
            await self.credentials.configure(
                ApiConnection(
                    provider_id="custom",
                    base_url="https://new.example/v1",
                    model_id="new",
                    api_key="private-test-key",
                )
            )
        self.assertEqual(
            original, json.loads((self.root / "opencode.json").read_text())
        )
        self.assertNotIn("private-test-key", json.dumps(caught.exception.payload()))

    async def test_inline_credentials_are_migrated_into_the_auth_store(self):
        from gnu_radio_web.models import ApiConnection

        self.config["provider"]["old"]["options"]["apiKey"] = "inline-secret"
        (self.root / "opencode.json").write_text(json.dumps(self.config))
        await self.credentials.configure(
            ApiConnection(
                provider_id="old", base_url="https://new.example/v1", model_id="new"
            )
        )
        self.assertNotIn("inline-secret", (self.root / "opencode.json").read_text())
        self.bridge.request.assert_any_await(
            "PUT", "/auth/old", json={"type": "api", "key": "inline-secret"}
        )

    async def test_missing_model_allows_empty_session_but_prevents_agent_execution(
        self,
    ):
        from gnu_radio_web.events import Events
        from gnu_radio_web.opencode import OpenCode
        from gnu_radio_web.settings import Settings

        await self.credentials.clear()
        bridge = OpenCode(Settings(self.root), Events(), None)
        try:
            from unittest.mock import AsyncMock, patch
            with patch.object(bridge, "request", new=AsyncMock(return_value={"id": "blank"})) as request:
                self.assertEqual({"id": "blank"}, await bridge.create())
                request.assert_awaited_once_with("POST", "/session", json={})
            with self.assertRaises(WebError) as caught:
                await bridge.capture("blank", "A first question")
            self.assertEqual("API_CONFIGURATION_MISSING", caught.exception.code)
            with self.assertRaises(WebError):
                await bridge.continue_task("task-old", "existing-session")
        finally:
            await bridge.close()

    async def test_existing_session_uses_new_model_for_capture_and_continuation(self):
        from unittest.mock import patch

        from gnu_radio_web.events import Events
        from gnu_radio_web.models import ApiConnection
        from gnu_radio_web.opencode import OpenCode
        from gnu_radio_web.settings import Settings

        bridge = OpenCode(Settings(self.root), Events(), None)
        bridge.request = AsyncMock(return_value={})
        try:
            await bridge.capture("same-session", "First message")
            self.assertEqual(
                {"providerID": "old", "modelID": "old-model"},
                bridge.request.await_args.kwargs["json"]["model"],
            )
            await self.credentials.configure(
                ApiConnection(
                    provider_id="custom-relay",
                    base_url="https://new.example/v1",
                    model_id="vendor/new-model",
                )
            )
            await bridge.capture("same-session", "Next message")
            with patch(
                "gnu_radio_web.opencode.stage_context",
                return_value={"active_ir": None, "instruction": "Read TaskSpec"},
            ):
                await bridge.continue_task("task-old", "same-session")
            messages = [
                call
                for call in bridge.request.await_args_list
                if call.args[0] == "POST"
            ]
            self.assertEqual(3, len(messages))
            for call in messages[1:]:
                self.assertIn("/session/same-session/", call.args[1])
                self.assertEqual(
                    {"providerID": "custom-relay", "modelID": "vendor/new-model"},
                    call.kwargs["json"]["model"],
                )
        finally:
            await bridge.close()
