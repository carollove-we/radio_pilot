"""Keep credentials in OpenCode's auth store, never in task artifacts or responses."""

import asyncio
import copy
import json
import os
import tempfile
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

from .errors import WebError


class Credentials:
    def __init__(self, bridge, root: Path | None = None):
        self.bridge = bridge
        self.lock = getattr(bridge, "configuration_lock", asyncio.Lock())
        self.path = root / "opencode.json" if root is not None else None

    def project_config(self):
        if self.path is None:
            raise WebError(
                "CONFIGURATION_UNAVAILABLE", "Project configuration is unavailable", 503
            )
        if self.path.is_symlink():
            raise WebError(
                "CONFIGURATION_UNAVAILABLE",
                "Project configuration must be a regular file",
                409,
            )
        if self.path.exists():
            return json.loads(self.path.read_text())
        return {"$schema": "https://opencode.ai/config.json"}

    def write_config(self, config):
        self.project_config()  # Check the destination before replacing it.
        descriptor, temporary = tempfile.mkstemp(
            prefix=".opencode-", dir=self.path.parent
        )
        try:
            with os.fdopen(descriptor, "w") as stream:
                json.dump(config, stream, ensure_ascii=False, indent=2)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    async def idle(self):
        statuses = await self.bridge.request("GET", "/session/status")
        if any(s.get("type") in {"busy", "retry"} for s in statuses.values()):
            raise WebError(
                "AGENT_BUSY",
                "Stop active Agent tasks before changing the API connection",
                409,
            )

    async def reload(self):
        try:
            await self.bridge.request("POST", "/instance/dispose")
        except WebError:
            raise WebError(
                "API_CONFIGURATION_RELOAD_FAILED",
                "Configuration saved; restart OpenCode to reload the connection",
                502,
            ) from None

    @staticmethod
    def public_url(value):
        if not isinstance(value, str):
            return ""
        try:
            parsed = urlsplit(value)
            if parsed.username is not None or parsed.password is not None:
                return ""
            return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
        except ValueError:
            return ""

    async def status(self):
        config = await self.bridge.request("GET", "/config")
        if self.path is not None and self.path.exists():
            config = self.project_config()
        providers = await self.bridge.request("GET", "/provider")
        connected = set(providers.get("connected", []))
        return {
            "model": config.get("model"),
            "providers": [
                {
                    "id": id,
                    "name": item.get("name", id),
                    "configured": id in connected,
                    "base_url": self.public_url(
                        item.get("options", {}).get("baseURL", "")
                    ),
                    "models": list(item.get("models", {})),
                }
                for id, item in config.get("provider", {}).items()
            ],
            "storage": "OpenCode local credential store",
        }

    async def configure(self, request):
        async with self.lock:
            await self.idle()
            previous = self.project_config()
            config = copy.deepcopy(previous)
            providers = config.setdefault("provider", {})
            old = providers.get(request.provider_id, {})
            # Inline credentials are migrated to OpenCode's private auth store.
            key = (
                request.api_key.get_secret_value().strip()
                if request.api_key
                else old.get("options", {}).get("apiKey")
            )
            provider = copy.deepcopy(old)
            provider.update(
                {
                    "npm": "@ai-sdk/openai-compatible",
                    "name": request.provider_name.strip() or request.provider_id,
                    "env": [],
                    "options": {"baseURL": request.base_url},
                }
            )
            provider.setdefault("models", {})[request.model_id] = {
                **provider.get("models", {}).get(request.model_id, {}),
                "name": request.model_id,
            }
            providers[request.provider_id] = provider
            config["model"] = request.provider_id + "/" + request.model_id
            config["enabled_providers"] = list(providers)
            config.pop("disabled_providers", None)
            config.pop("small_model", None)
            for agent in config.get("agent", {}).values():
                if isinstance(agent, dict):
                    agent.pop("model", None)
            await asyncio.to_thread(self.write_config, config)
            if key:
                try:
                    result = await self.bridge.request(
                        "PUT",
                        "/auth/" + quote(request.provider_id, safe=""),
                        json={"type": "api", "key": key},
                    )
                    if result is not True:
                        raise WebError(
                            "API_CONFIGURATION_FAILED",
                            "OpenCode did not confirm saving the credential",
                            502,
                        )
                except WebError:
                    await asyncio.to_thread(self.write_config, previous)
                    raise WebError(
                        "API_CONFIGURATION_FAILED",
                        "OpenCode could not save the connection credential",
                        502,
                    ) from None
            await self.reload()
            return {
                "saved": True,
                "provider_id": request.provider_id,
                "model": config["model"],
            }

    async def clear(self):
        async with self.lock:
            await self.idle()
            config = self.project_config()
            ids = list(config.get("provider", {}))
            for provider in ids:
                try:
                    result = await self.bridge.request(
                        "DELETE", "/auth/" + quote(provider, safe="")
                    )
                    if result is not True:
                        raise WebError(
                            "API_CONFIGURATION_CLEAR_FAILED",
                            "OpenCode did not confirm removing the credential",
                            502,
                        )
                except WebError:
                    raise WebError(
                        "API_CONFIGURATION_CLEAR_FAILED",
                        "OpenCode could not remove a project credential; retry Clear",
                        502,
                    ) from None
            config["provider"] = {}
            config["enabled_providers"] = []
            config.pop("model", None)
            config.pop("small_model", None)
            config.pop("disabled_providers", None)
            for agent in config.get("agent", {}).values():
                if isinstance(agent, dict):
                    agent.pop("model", None)
            await asyncio.to_thread(self.write_config, config)
            await self.reload()
            return {"cleared": True, "model": None, "providers": []}

    async def save(self, request):
        async with self.lock:
            config = await self.bridge.request("GET", "/config")
            if request.provider_id not in config.get("provider", {}):
                raise WebError("UNKNOWN_PROVIDER", "Choose a configured provider")
            statuses = await self.bridge.request("GET", "/session/status")
            if any(s.get("type") in {"busy", "retry"} for s in statuses.values()):
                raise WebError(
                    "AGENT_BUSY",
                    "Wait for active Agent tasks to finish before changing credentials",
                    409,
                )
            try:
                result = await self.bridge.request(
                    "PUT",
                    "/auth/" + quote(request.provider_id, safe=""),
                    json={
                        "type": "api",
                        "key": request.api_key.get_secret_value().strip(),
                    },
                )
            except WebError:
                # Upstream diagnostics may echo submitted credentials.
                raise WebError(
                    "API_KEY_UPDATE_FAILED",
                    "OpenCode could not save the credential",
                    502,
                ) from None
            if result is not True:
                raise WebError(
                    "API_KEY_UPDATE_FAILED",
                    "OpenCode did not confirm saving the credential",
                    502,
                )
            # Rebuild the directory's cached provider SDK for the next model request.
            try:
                await self.bridge.request("POST", "/instance/dispose")
            except WebError:
                raise WebError(
                    "API_KEY_RELOAD_FAILED",
                    "Key saved; restart OpenCode to reload its provider connection",
                    502,
                ) from None
            return {"saved": True, "provider_id": request.provider_id}
