"""Provider-agnostic LLM client.

Design goals:
  * One tiny surface: ``await client.complete(system, user, kind=..., mock=...)``.
  * Runs with **no API key** — every call site supplies a ``mock`` fallback used
    in mock mode, on cache miss under budget pressure, or on provider error.
  * Aggressive caching: identical prompts are answered for free.
  * Budget guard: a hard cap on real calls per rolling minute. When the cap is
    hit we degrade to the mock fallback instead of blocking the simulation.

Adding a new provider = implement one ``_call_<provider>`` coroutine.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from .config import Settings

MockFallback = Callable[[], str] | str

# Approximate USD per million tokens (input, output). These are estimates for the
# budget read-out — edit them to match your plan's actual pricing.
PRICING: dict[str, tuple[float, float]] = {
    "claude-haiku-4-5-20251001": (1.0, 5.0),
    "_default": (1.0, 5.0),
}


@dataclass
class LLMStats:
    real_calls: int = 0
    cache_hits: int = 0
    mock_calls: int = 0
    budget_skips: int = 0
    errors: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    est_cost_usd: float = 0.0

    @property
    def free_calls(self) -> int:
        """Calls that would have cost money but didn't (cache/mock/budget)."""
        return self.cache_hits + self.mock_calls + self.budget_skips

    def as_dict(self) -> dict:
        return {
            "real_calls": self.real_calls,
            "cache_hits": self.cache_hits,
            "mock_calls": self.mock_calls,
            "budget_skips": self.budget_skips,
            "errors": self.errors,
            "free_calls": self.free_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "est_cost_usd": round(self.est_cost_usd, 4),
        }


class LLMClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.stats = LLMStats()
        self._cache: dict[str, str] = {}
        self._call_times: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._anthropic = None  # lazily constructed
        self._provider = settings.provider.lower()

    # ------------------------------------------------------------------ #
    @property
    def mock_mode(self) -> bool:
        return self.settings.mock_mode

    def _budget_ok(self) -> bool:
        """True if a real call is allowed under the per-minute cap."""
        now = time.monotonic()
        window = now - 60.0
        while self._call_times and self._call_times[0] < window:
            self._call_times.popleft()
        return len(self._call_times) < self.settings.max_calls_per_minute

    @staticmethod
    def _key(system: str, user: str, model: str) -> str:
        h = hashlib.sha256()
        h.update(model.encode())
        h.update(b"\x00")
        h.update(system.encode())
        h.update(b"\x00")
        h.update(user.encode())
        return h.hexdigest()

    @staticmethod
    def _resolve_mock(mock: MockFallback) -> str:
        return mock() if callable(mock) else mock

    async def complete(
        self,
        system: str,
        user: str,
        *,
        kind: str = "generic",
        mock: MockFallback,
        cache_key: str | None = None,
        max_tokens: int = 300,
    ) -> str:
        """Return a completion string, never raising for provider issues.

        ``mock`` is required: it is the canned answer used whenever a real call
        can't or shouldn't happen. This is what makes the whole sim runnable
        without an API key.
        """
        key = cache_key or self._key(system, user, self.settings.model)

        if self.settings.cache and key in self._cache:
            self.stats.cache_hits += 1
            return self._cache[key]

        result: str
        if self.mock_mode:
            self.stats.mock_calls += 1
            result = self._resolve_mock(mock)
        else:
            async with self._lock:
                allowed = self._budget_ok()
                if allowed:
                    self._call_times.append(time.monotonic())
            if not allowed:
                self.stats.budget_skips += 1
                result = self._resolve_mock(mock)
            else:
                try:
                    result = await self._call_provider(system, user, max_tokens)
                    self.stats.real_calls += 1
                except Exception:  # noqa: BLE001 — never crash the sim on LLM error
                    self.stats.errors += 1
                    result = self._resolve_mock(mock)

        if self.settings.cache:
            self._cache[key] = result
        return result

    # ------------------------------------------------------------------ #
    async def _call_provider(self, system: str, user: str, max_tokens: int) -> str:
        if self._provider == "claude":
            return await self._call_claude(system, user, max_tokens)
        raise ValueError(f"Unknown provider: {self._provider!r}")

    async def _call_claude(self, system: str, user: str, max_tokens: int) -> str:
        if self._anthropic is None:
            from anthropic import AsyncAnthropic  # imported lazily; optional dep

            self._anthropic = AsyncAnthropic(api_key=self.settings.anthropic_api_key)

        resp = await self._anthropic.messages.create(
            model=self.settings.model,
            max_tokens=max_tokens,
            # Mark the (stable) persona/system prompt as cacheable so Anthropic's
            # prompt caching bills only the changing user turn on repeat calls.
            system=[{"type": "text", "text": system,
                     "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user}],
        )
        self._record_usage(getattr(resp, "usage", None))
        parts = [b.text for b in resp.content if getattr(b, "type", None) == "text"]
        return "".join(parts).strip()

    def _record_usage(self, usage) -> None:
        if usage is None:
            return
        in_tok = getattr(usage, "input_tokens", 0) or 0
        out_tok = getattr(usage, "output_tokens", 0) or 0
        # Cached reads, when present, are cheap — count them but they bill less.
        in_tok += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.stats.input_tokens += in_tok
        self.stats.output_tokens += out_tok
        rate_in, rate_out = PRICING.get(self.settings.model, PRICING["_default"])
        self.stats.est_cost_usd += (in_tok * rate_in + out_tok * rate_out) / 1_000_000
