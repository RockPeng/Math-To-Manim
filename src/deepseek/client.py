"""DeepSeek chat-completions client with local function-tool handling."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_TIMEOUT = 600.0
MAX_TOOL_ROUNDS = 6
PING_PROMPT = "Reply with the single word pong."

Transport = Callable[[str, dict, dict, float], dict]


class DeepSeekClientError(RuntimeError):
    """Raised when a DeepSeek request or response is invalid."""


def load_env_file(path: Path | None = None) -> dict[str, str]:
    """Read simple KEY=VALUE entries from a local .env without logging values."""
    env_path = path or Path.cwd() / ".env"
    if not env_path.is_file():
        return {}
    values = {}
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def _effective_env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    if env is not None:
        return env
    values = load_env_file()
    values.update(os.environ)
    return values


def resolve_api_key(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    if env is None:
        key = os.environ.get("DEEPSEEK_API_KEY")
        if key and key.strip():
            return key.strip(), "DEEPSEEK_API_KEY"
        key = load_env_file().get("DEEPSEEK_API_KEY")
        if key and key.strip():
            return key.strip(), ".env"
        return None, None

    key = env.get("DEEPSEEK_API_KEY")
    if key and key.strip():
        return key.strip(), "DEEPSEEK_API_KEY"
    return None, None


@dataclass(frozen=True)
class DeepSeekSettings:
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    timeout: float = DEFAULT_TIMEOUT
    api_key: str | None = None
    key_source: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "DeepSeekSettings":
        source = _effective_env(env)
        key, key_source = resolve_api_key(env)
        try:
            timeout = float(source.get("DEEPSEEK_TIMEOUT") or DEFAULT_TIMEOUT)
        except ValueError as exc:
            raise DeepSeekClientError("DEEPSEEK_TIMEOUT must be a number of seconds") from exc
        if timeout <= 0:
            raise DeepSeekClientError("DEEPSEEK_TIMEOUT must be greater than zero")
        return cls(
            model=source.get("DEEPSEEK_MODEL") or DEFAULT_MODEL,
            base_url=(source.get("DEEPSEEK_BASE_URL") or DEFAULT_BASE_URL).rstrip("/"),
            timeout=timeout,
            api_key=key,
            key_source=key_source,
        )


@dataclass(frozen=True)
class FunctionTool:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., dict]

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


@dataclass
class StageReply:
    text: str
    tool_calls: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    exchanges: list[dict] = field(default_factory=list)


def post_json(url: str, headers: dict, body: dict, timeout: float) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
        except OSError:
            pass
        raise DeepSeekClientError(f"DeepSeek returned HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise DeepSeekClientError(f"could not reach DeepSeek: {exc.reason}") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise DeepSeekClientError("DeepSeek reply was not valid JSON") from exc
    if not isinstance(payload, dict):
        raise DeepSeekClientError("DeepSeek reply was not a JSON object")
    return payload


def _arguments(call: dict) -> dict:
    function = call.get("function")
    arguments = function.get("arguments") if isinstance(function, dict) else None
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError:
            return {}
    return arguments if isinstance(arguments, dict) else {}


class DeepSeekClient:
    """Synchronous client for DeepSeek's OpenAI-compatible endpoint."""

    def __init__(
        self,
        *,
        api_key: str | None,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = DEFAULT_TIMEOUT,
        key_source: str | None = "explicit",
        transport: Transport | None = None,
    ):
        self.api_key = api_key.strip() if api_key and api_key.strip() else None
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.key_source = key_source if self.api_key else None
        self._transport = transport or post_json

    @classmethod
    def from_env(
        cls, env: Mapping[str, str] | None = None, *, transport: Transport | None = None
    ) -> "DeepSeekClient":
        settings = DeepSeekSettings.from_env(env)
        return cls(
            api_key=settings.api_key,
            model=settings.model,
            base_url=settings.base_url,
            timeout=settings.timeout,
            key_source=settings.key_source,
            transport=transport,
        )

    @property
    def endpoint(self) -> str:
        return f"{self.base_url}/chat/completions"

    def _post(self, body: dict, timeout: float | None = None) -> dict:
        if not self.api_key:
            raise DeepSeekClientError("set DEEPSEEK_API_KEY before making a live request")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "application/json",
        }
        try:
            return self._transport(self.endpoint, headers, body, timeout or self.timeout)
        except DeepSeekClientError as exc:
            message = str(exc).replace(self.api_key, "[redacted]") if self.api_key else str(exc)
            raise DeepSeekClientError(message) from exc

    def complete(
        self,
        *,
        instructions: str,
        text: str,
        tools: Sequence[FunctionTool] = (),
        max_tokens: int = 8192,
        thinking: dict | None = None,
    ) -> StageReply:
        if not self.api_key:
            raise DeepSeekClientError("set DEEPSEEK_API_KEY before making a live request")
        if max_tokens <= 0:
            raise DeepSeekClientError("max_tokens must be greater than zero")
        handlers = {tool.name: tool.handler for tool in tools}
        messages = [
            {"role": "system", "content": instructions},
            {"role": "user", "content": text},
        ]
        reply = StageReply(text="")

        for round_number in range(MAX_TOOL_ROUNDS + 1):
            body = {"model": self.model, "messages": messages, "max_tokens": max_tokens}
            if thinking is not None:
                body["thinking"] = thinking
            if tools:
                body["tools"] = [tool.schema() for tool in tools]
                body["tool_choice"] = "auto"
            reply.raw = self._post(body)
            reply.exchanges.append(
                {
                    "request": {"url": self.endpoint, "body": body},
                    "response": reply.raw,
                }
            )
            choices = reply.raw.get("choices") or []
            if not choices or not isinstance(choices[0].get("message"), dict):
                raise DeepSeekClientError("DeepSeek reply did not contain an assistant message")
            message = choices[0]["message"]
            reply.text = message.get("content") or ""
            calls = message.get("tool_calls") or []
            if not calls:
                return reply
            if not handlers:
                raise DeepSeekClientError("DeepSeek requested a tool that this stage does not allow")
            if round_number == MAX_TOOL_ROUNDS:
                raise DeepSeekClientError("DeepSeek exceeded the local tool-call round limit")

            assistant_message = {
                "role": "assistant",
                "content": message.get("content"),
                "tool_calls": calls,
            }
            if message.get("reasoning_content"):
                assistant_message["reasoning_content"] = message["reasoning_content"]
            messages.append(assistant_message)
            for call in calls:
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                name = function.get("name", "")
                handler = handlers.get(name)
                if handler is None:
                    result = {"error": f"tool {name!r} is not available in this stage"}
                else:
                    try:
                        result = handler(**_arguments(call))
                    except Exception as exc:  # tool boundary: return actionable failure to the model
                        result = {"error": f"{type(exc).__name__}: {exc}"}
                reply.tool_calls.append(
                    {"id": call.get("id"), "name": name, "arguments": function.get("arguments")}
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.get("id"),
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
        raise DeepSeekClientError("DeepSeek tool loop ended without a final assistant reply")

    def ping(self) -> tuple[bool, str]:
        if not self.api_key:
            return False, "set DEEPSEEK_API_KEY before making a live request"
        try:
            reply = self._post(
                {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": "You are a connectivity probe."},
                        {"role": "user", "content": PING_PROMPT},
                    ],
                    "max_tokens": 32,
                },
                timeout=min(self.timeout, 45.0),
            )
        except DeepSeekClientError as exc:
            return False, str(exc)
        message = (reply.get("choices") or [{}])[0].get("message") or {}
        said = (message.get("content") or "").strip().lower()
        if "pong" in said:
            return True, f"pong from {self.model}"
        return False, f"expected pong, got: {' '.join(said.split())[:80]!r}"
