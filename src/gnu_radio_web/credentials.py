"""Keep credentials in OpenCode's auth store, never in task artifacts or responses."""

import asyncio
from urllib.parse import quote

from .errors import WebError


class Credentials:
    def __init__(self, bridge):
        self.bridge = bridge
        self.lock = getattr(bridge, "configuration_lock", asyncio.Lock())

    async def status(self):
        config = await self.bridge.request("GET", "/config")
        providers = await self.bridge.request("GET", "/provider")
        connected = set(providers.get("connected", []))
        return {
            "model": config.get("model"),
            "providers": [
                {"id": id, "name": item.get("name", id), "configured": id in connected}
                for id, item in config.get("provider", {}).items()
            ],
            "storage": "OpenCode local credential store",
        }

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
