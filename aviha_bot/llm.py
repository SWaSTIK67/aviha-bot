"""Async OpenAI-compatible chat-completions client with retries and model fallback."""

from __future__ import annotations

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

logger = logging.getLogger(__name__)

SleepFunc = Callable[[float], Awaitable[None]]
ClockFunc = Callable[[], float]

DEFAULT_MODEL_COOLDOWN_SECONDS = 300.0
MAX_MODEL_COOLDOWN_SECONDS = 86_400.0

_QUOTA_HINTS = (
    "rate limit",
    "rate-limit",
    "ratelimit",
    "quota",
    "usage limit",
    "too many requests",
    "insufficient credit",
    "out of credit",
    "temporarily rate-limited",
    "capacity",
)


class LLMError(RuntimeError):
    """A safe, user-agnostic LLM failure. Messages never include credentials."""


class LLMRateLimitError(LLMError):
    """The provider kept rate-limiting us after every available model was tried."""


class LLMResponseError(LLMError):
    """The provider returned an unusable response body."""


def build_endpoint(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


@dataclass(frozen=True, slots=True)
class _Failure:
    """One model's final failure, plus whether another model should be tried."""

    error: LLMError
    rotate: bool
    cooldown: float | None = None
    apply_cooldown: bool = False


class LLMClient:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str | None = None,
        models: Sequence[str] | None = None,
        timeout_seconds: float = 45.0,
        max_retries: int = 2,
        model_cooldown_seconds: float = DEFAULT_MODEL_COOLDOWN_SECONDS,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: SleepFunc | None = None,
        clock: ClockFunc | None = None,
    ) -> None:
        if not api_key:
            raise ValueError("api_key is required")

        configured: list[str] = []
        if model:
            configured.append(str(model))
        if models:
            configured.extend(str(item) for item in models)
        ordered: list[str] = []
        for item in configured:
            name = item.strip()
            if name and name not in ordered:
                ordered.append(name)
        if not ordered:
            raise ValueError("at least one model is required")

        self._api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.endpoint = build_endpoint(base_url)
        self.models = tuple(ordered)
        self.model = self.models[0]
        self.max_retries = max(0, int(max_retries))
        self.model_cooldown_seconds = max(0.0, float(model_cooldown_seconds))
        self._sleep: SleepFunc = sleep or asyncio.sleep
        self._clock: ClockFunc = clock or time.monotonic
        self._cooldown_until: dict[str, float] = {}
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=min(10.0, timeout_seconds)),
            transport=transport,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "User-Agent": "Aviha/1.0",
            },
        )

    def _redact(self, text: str) -> str:
        if self._api_key:
            text = text.replace(self._api_key, "[redacted]")
        return text

    def _error_snippet(self, response: httpx.Response) -> str:
        try:
            raw = response.text
        except Exception:  # pragma: no cover - defensive
            raw = ""
        return self._redact(" ".join(raw.split())[:300])

    @staticmethod
    def _retry_after_header(response: httpx.Response) -> float | None:
        header = response.headers.get("Retry-After")
        if not header:
            return None
        try:
            return max(float(header), 0.0)
        except ValueError:
            pass
        try:
            target = parsedate_to_datetime(header)
            date_header = response.headers.get("Date")
            now = parsedate_to_datetime(date_header) if date_header else datetime.now(timezone.utc)
            if target.tzinfo is None:
                target = target.replace(tzinfo=timezone.utc)
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            return max((target - now).total_seconds(), 0.0)
        except Exception:
            return None

    @classmethod
    def _retry_after_seconds(cls, response: httpx.Response, attempt: int) -> float:
        header = cls._retry_after_header(response)
        if header is not None:
            return min(header, 20.0)
        return min(2.0**attempt + random.uniform(0.0, 0.35), 10.0)

    def _backoff_seconds(self, attempt: int) -> float:
        return min(2.0**attempt + random.uniform(0.0, 0.35), 10.0)

    @staticmethod
    def _looks_like_limit_error(status: int, snippet: str) -> bool:
        if status in {402, 404, 429}:
            return True
        lowered = snippet.lower()
        return any(hint in lowered for hint in _QUOTA_HINTS)

    def _ordered_candidates(self, requested: str | None) -> list[str]:
        ordered = list(self.models)
        if requested and requested not in ordered:
            ordered.insert(0, requested)
        elif requested:
            ordered.remove(requested)
            ordered.insert(0, requested)

        now = self._clock()
        available = [name for name in ordered if self._cooldown_until.get(name, 0.0) <= now]
        cooling = [name for name in ordered if self._cooldown_until.get(name, 0.0) > now]
        cooling.sort(key=lambda name: self._cooldown_until[name])
        return available + cooling

    def _mark_cooldown(self, model: str, seconds: float | None) -> None:
        if self.model_cooldown_seconds <= 0:
            return
        duration = self.model_cooldown_seconds if seconds is None else seconds
        duration = min(max(duration, 1.0), MAX_MODEL_COOLDOWN_SECONDS)
        self._cooldown_until[model] = self._clock() + duration
        logger.warning(
            "Model %s is cooling down for %.0fs after a rate/usage limit",
            model,
            duration,
        )

    @staticmethod
    def _extract_text(data: Any) -> str:
        if not isinstance(data, dict):
            raise LLMResponseError("LLM API returned a non-object JSON response.")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LLMResponseError("LLM API response contained no choices.")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        if not isinstance(message, dict):
            raise LLMResponseError("LLM API response contained no message.")
        content = message.get("content")
        if isinstance(content, str):
            text = content.strip()
        elif isinstance(content, list):
            parts: list[str] = []
            for part in content:
                if isinstance(part, str):
                    parts.append(part)
                elif isinstance(part, dict) and isinstance(part.get("text"), str):
                    parts.append(part["text"])
            text = "".join(parts).strip()
        else:
            text = ""
        if not text:
            raise LLMResponseError("LLM API returned an empty message.")
        return text

    async def _complete_with_model(
        self,
        chosen_model: str,
        messages: Sequence[dict[str, str]],
        *,
        max_tokens: int,
        temperature: float,
        can_rotate: bool,
    ) -> str | _Failure:
        payload: dict[str, Any] = {
            "model": chosen_model,
            "messages": list(messages),
            "max_tokens": int(max_tokens),
            "temperature": float(temperature),
        }

        last_error: LLMError | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = await self._client.post(self.endpoint, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = LLMError(f"Could not reach the LLM API: {type(exc).__name__}")
                if attempt >= self.max_retries:
                    return _Failure(last_error, rotate=can_rotate)
                logger.warning(
                    "LLM transport error on %s (%s); retrying attempt %d",
                    chosen_model,
                    type(exc).__name__,
                    attempt + 1,
                )
                await self._sleep(self._backoff_seconds(attempt))
                continue

            status = response.status_code

            if status == 429:
                retry_after = self._retry_after_header(response)
                last_error = LLMRateLimitError(
                    f"Model {chosen_model} hit its rate or usage limit."
                )
                if can_rotate:
                    return _Failure(
                        last_error, rotate=True, cooldown=retry_after, apply_cooldown=True
                    )
                if attempt < self.max_retries:
                    delay = self._retry_after_seconds(response, attempt)
                    logger.warning(
                        "LLM API returned 429 on %s; retrying in %.2fs (attempt %d/%d)",
                        chosen_model,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await self._sleep(delay)
                    continue
                return _Failure(
                    last_error, rotate=False, cooldown=retry_after, apply_cooldown=True
                )

            if 500 <= status < 600:
                snippet = self._error_snippet(response)
                last_error = LLMError(f"LLM API returned HTTP {status}: {snippet}")
                if attempt < self.max_retries:
                    delay = self._backoff_seconds(attempt)
                    logger.warning(
                        "LLM API returned %d on %s; retrying in %.2fs (attempt %d/%d)",
                        status,
                        chosen_model,
                        delay,
                        attempt + 1,
                        self.max_retries,
                    )
                    await self._sleep(delay)
                    continue
                return _Failure(last_error, rotate=can_rotate)

            if status >= 400:
                snippet = self._error_snippet(response)
                error = LLMError(f"LLM API returned HTTP {status}: {snippet}")
                if can_rotate and self._looks_like_limit_error(status, snippet):
                    return _Failure(error, rotate=True, apply_cooldown=True)
                raise error

            try:
                data = response.json()
            except ValueError as exc:
                error = LLMResponseError("LLM API returned invalid JSON.")
                if can_rotate:
                    return _Failure(error, rotate=True, apply_cooldown=True)
                raise error from exc

            try:
                return self._extract_text(data)
            except LLMResponseError as exc:
                if can_rotate:
                    return _Failure(exc, rotate=True, apply_cooldown=True)
                raise

        return _Failure(
            last_error or LLMError("LLM API request failed."),
            rotate=can_rotate,
        )

    async def complete(
        self,
        messages: Sequence[dict[str, str]],
        *,
        model: str | None = None,
        max_tokens: int = 300,
        temperature: float = 0.95,
    ) -> str:
        """Call chat/completions and return the assistant text.

        Tries the requested model first (when given), then the configured fallback
        chain. A model that is rate-limited, unavailable, repeatedly failing, or
        returning unusable content is skipped and cooled down. Authentication and
        malformed-request errors fail immediately instead of rotating.
        """
        requested = model.strip() if model else None
        candidates = self._ordered_candidates(requested)

        last_error: LLMError | None = None
        for index, chosen_model in enumerate(candidates):
            can_rotate = index < len(candidates) - 1
            result = await self._complete_with_model(
                chosen_model,
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                can_rotate=can_rotate,
            )
            if isinstance(result, str):
                return result

            last_error = result.error
            if result.apply_cooldown:
                self._mark_cooldown(chosen_model, result.cooldown)
            if not result.rotate or not can_rotate:
                break
            logger.warning(
                "Switching from %s to the next model after: %s",
                chosen_model,
                result.error,
            )

        raise last_error or LLMError("LLM API request failed.")

    async def aclose(self) -> None:
        await self._client.aclose()
