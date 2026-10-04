"""Model layer: one tiny interface, a Gemini implementation, a scripted fake for tests.

The agent only knows `complete(messages) -> ModelReply`. Swapping provider, or
using the fake in tests, never touches the agent loop.
"""
import json
from dataclasses import dataclass
from typing import Any, Optional, Protocol
from langchain_core.messages import BaseMessage
from app.config import settings

# USD per 1M tokens as (input, output), standard paid tier, read from
# https://ai.google.dev/gemini-api/docs/pricing on 2026-10-04. Prices change, so treat
# results as estimates. A model missing here reports cost as "n/a" (never a guess).
PRICES: dict[str, tuple[float, float]] = {
    'gemini-3.5-flash-lite': (0.30, 2.50),
    'gemini-3.5-flash': (1.50, 9.00),
}
UNCONFIGURED = 'unconfigured'


class ModelUnavailable(Exception):
    """No usable model: no key configured, or the name is not whitelisted."""


@dataclass
class ModelReply:
    text: str
    input_tokens: Optional[int] = None      # None when the provider does not report usage
    output_tokens: Optional[int] = None


class ChatModel(Protocol):
    async def complete(self, messages: list[BaseMessage]) -> ModelReply: ...


@dataclass
class Usage:
    """Running total for one agent run."""
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    reported: bool = False

    def add(self, reply: ModelReply) -> None:
        self.calls += 1
        if reply.input_tokens is not None or reply.output_tokens is not None:
            self.reported = True
            self.input_tokens += reply.input_tokens or 0
            self.output_tokens += reply.output_tokens or 0

    def cost(self, model: str) -> Optional[float]:
        if not self.reported or model not in PRICES:
            return None
        price_in, price_out = PRICES[model]
        return round((self.input_tokens * price_in + self.output_tokens * price_out) / 1_000_000, 6)


def _text(content: Any) -> str:
    """Gemini may return a string or a list of content parts."""
    if isinstance(content, str):
        return content
    parts = [p if isinstance(p, str) else p.get('text', '') for p in content or []]
    return ''.join(parts)


class GeminiModel:
    def __init__(self, name: str):
        from langchain_google_genai import ChatGoogleGenerativeAI   # lazy: keyless runs/tests stay light
        self.name = name
        self._llm = ChatGoogleGenerativeAI(
            model=name, google_api_key=settings.gemini_api_key,   # 3.x models use fixed sampling defaults
            max_output_tokens=settings.max_output_tokens,
            response_mime_type='application/json',   # asks for JSON text; we still validate it ourselves
            thinking_level='minimal',                # thinking tokens would eat the output-token cap
            max_retries=1, timeout=15)

    async def complete(self, messages: list[BaseMessage]) -> ModelReply:
        reply = await self._llm.ainvoke(messages)
        usage = reply.usage_metadata or {}
        return ModelReply(_text(reply.content), usage.get('input_tokens'), usage.get('output_tokens'))


class FakeModel:
    """Returns scripted replies in order. Items may be str, dict (sent as JSON) or an Exception."""

    def __init__(self, script: list):
        self.script = list(script)
        self.calls: list[list[BaseMessage]] = []

    async def complete(self, messages: list[BaseMessage]) -> ModelReply:
        self.calls.append(messages)
        if not self.script:
            raise RuntimeError('FakeModel script exhausted')
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return ModelReply(item if isinstance(item, str) else json.dumps(item), 10, 5)


def available_models() -> list[str]:
    """Only whitelisted names, and only when a key exists. Never exposes the key."""
    names = [n.strip() for n in settings.allowed_models.split(',') if n.strip()]
    if settings.model_name and settings.model_name not in names:
        names.insert(0, settings.model_name)
    return names if settings.gemini_api_key and names else [UNCONFIGURED]


def default_model() -> str:
    models = available_models()
    return settings.model_name if settings.model_name in models else models[0]


_cache: dict[str, ChatModel] = {}


def get_model(name: str) -> ChatModel:
    if name == UNCONFIGURED or name not in available_models():
        raise ModelUnavailable(f"Model '{name}' is not configured or not allowed.")
    if name not in _cache:
        _cache[name] = GeminiModel(name)
    return _cache[name]
