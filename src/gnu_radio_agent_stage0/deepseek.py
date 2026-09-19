from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Protocol


class DeepSeekError(RuntimeError):
    """Safe public error that never includes the API key."""


class JsonTransport(Protocol):
    def post_json(self, url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]: ...


class UrllibJsonTransport:
    def post_json(self, url: str, headers: dict[str, str], payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            retryable = error.code == 429 or error.code >= 500
            kind = "transient" if retryable else "request"
            raise DeepSeekError(f"DeepSeek {kind} HTTP error: {error.code}") from error
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
            raise DeepSeekError(f"DeepSeek transport error: {type(error).__name__}") from error


@dataclass(frozen=True)
class DeepSeekConfig:
    api_key: str
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    timeout_seconds: float = 45.0
    max_tokens: int = 2048
    attempts: int = 3

    @classmethod
    def from_env(cls) -> "DeepSeekConfig":
        api_key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not api_key:
            raise DeepSeekError("DEEPSEEK_API_KEY is not configured")
        return cls(
            api_key=api_key,
            base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-flash"),
        )


@dataclass(frozen=True)
class DeepSeekResult:
    value: dict[str, Any]
    model: str
    request_id: str | None
    usage: dict[str, Any]


class DeepSeekChatClient:
    """Small JSON-output client for DeepSeek's OpenAI-compatible Chat API."""

    def __init__(
        self,
        config: DeepSeekConfig,
        transport: JsonTransport | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ):
        if not config.api_key:
            raise DeepSeekError("DeepSeek API key must not be empty")
        if not config.base_url.startswith("https://"):
            raise DeepSeekError("DeepSeek base URL must use HTTPS")
        self.config = config
        self.transport = transport or UrllibJsonTransport()
        self.sleeper = sleeper

    def complete_json(self, system_prompt: str, user_prompt: str) -> DeepSeekResult:
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "response_format": {"type": "json_object"},
            "stream": False,
            "temperature": 0,
            "max_tokens": self.config.max_tokens,
        }
        endpoint = self.config.base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        last_error: DeepSeekError | None = None
        for attempt in range(self.config.attempts):
            try:
                response = self.transport.post_json(endpoint, headers, payload, self.config.timeout_seconds)
                return self._parse(response)
            except DeepSeekError as error:
                last_error = error
                if attempt + 1 < self.config.attempts:
                    self.sleeper(min(2**attempt, 4))
        raise last_error or DeepSeekError("DeepSeek request failed")

    @staticmethod
    def _parse(response: dict[str, Any]) -> DeepSeekResult:
        try:
            choice = response["choices"][0]
            if choice.get("finish_reason") != "stop":
                raise DeepSeekError(f"DeepSeek incomplete response: {choice.get('finish_reason')}")
            content = choice["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise DeepSeekError("DeepSeek returned empty JSON content")
            value = json.loads(content)
            if not isinstance(value, dict):
                raise DeepSeekError("DeepSeek JSON output must be an object")
            usage = response.get("usage", {})
            if not isinstance(usage, dict):
                usage = {}
            return DeepSeekResult(value, str(response.get("model", "unknown")), response.get("id"), usage)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as error:
            raise DeepSeekError("DeepSeek response does not match the Chat Completions contract") from error
