"""Typed, environment-driven configuration for Aviha."""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(ValueError):
    """Raised when required configuration is missing or malformed."""


def _env(env: Mapping[str, str], key: str, default: str = "") -> str:
    return str(env.get(key, default)).strip()


def _required(env: Mapping[str, str], key: str) -> str:
    value = _env(env, key)
    if not value:
        raise ConfigError(f"{key} is required. Copy .env.example to .env and fill it in.")
    return value


def _as_int(env: Mapping[str, str], key: str, default: int, minimum: int, maximum: int) -> int:
    raw = _env(env, key)
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be an integer, got {raw!r}.") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{key} must be between {minimum} and {maximum}.")
    return value


def _as_float(
    env: Mapping[str, str], key: str, default: float, minimum: float, maximum: float
) -> float:
    raw = _env(env, key)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}.") from exc
    if not minimum <= value <= maximum:
        raise ConfigError(f"{key} must be between {minimum} and {maximum}.")
    return value


def _as_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = _env(env, key).lower()
    if not raw:
        return default
    if raw in {"1", "true", "yes", "on"}:
        return True
    if raw in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{key} must be true or false, got {raw!r}.")


def _as_model_list(env: Mapping[str, str], key: str) -> tuple[str, ...]:
    raw = _env(env, key)
    if not raw:
        return ()
    models: list[str] = []
    for part in raw.split(","):
        name = part.strip()
        if name and name not in models:
            models.append(name)
    return tuple(models)


def _as_id_set(env: Mapping[str, str], key: str) -> frozenset[int]:
    raw = _env(env, key)
    if not raw:
        return frozenset()
    ids: set[int] = set()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            ids.add(int(part))
        except ValueError as exc:
            raise ConfigError(f"{key} contains an invalid Discord ID: {part!r}.") from exc
    return frozenset(ids)


def _path(env: Mapping[str, str], key: str, default: str) -> Path:
    raw = _env(env, key) or default
    path = Path(raw).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def _validate_base_url(value: str) -> str:
    if not value.startswith(("http://", "https://")):
        raise ConfigError("LLM_API_BASE must start with http:// or https://.")
    return value.rstrip("/")


@dataclass(frozen=True, slots=True)
class Settings:
    discord_token: str = field(repr=False)
    guild_id: int
    allowed_channel_ids: frozenset[int]
    llm_api_key: str = field(repr=False)
    llm_api_base: str
    llm_model: str
    llm_model_fallbacks: tuple[str, ...]
    llm_timeout_seconds: float
    llm_max_tokens: int
    llm_temperature: float
    llm_max_retries: int
    llm_model_cooldown_seconds: float
    system_prompt_path: Path
    database_path: Path
    memory_extraction_enabled: bool
    memory_extraction_model: str
    memory_extraction_max_tokens: int
    context_message_limit: int
    member_memory_limit: int
    shared_memory_limit: int
    max_reply_chars: int
    command_prefix: str
    log_level: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        source = os.environ if env is None else env

        guild_raw = _required(source, "DISCORD_GUILD_ID")
        try:
            guild_id = int(guild_raw)
        except ValueError as exc:
            raise ConfigError("DISCORD_GUILD_ID must be a Discord server ID.") from exc
        if guild_id <= 0:
            raise ConfigError("DISCORD_GUILD_ID must be a positive Discord server ID.")

        llm_model = _env(source, "LLM_MODEL", "gpt-4o-mini")
        if not llm_model:
            raise ConfigError("LLM_MODEL cannot be empty.")
        llm_model_fallbacks = tuple(
            name for name in _as_model_list(source, "LLM_MODEL_FALLBACKS") if name != llm_model
        )

        command_prefix = _env(source, "COMMAND_PREFIX", "!")
        if not command_prefix or any(ch.isspace() for ch in command_prefix):
            raise ConfigError("COMMAND_PREFIX must be non-empty and contain no whitespace.")

        log_level = _env(source, "LOG_LEVEL", "INFO").upper()
        if not isinstance(getattr(logging, log_level, None), int):
            raise ConfigError(f"Unknown LOG_LEVEL: {log_level!r}.")

        max_reply_chars = _as_int(source, "MAX_REPLY_CHARS", 1800, 100, 2000)
        if max_reply_chars > 2000:
            raise ConfigError("MAX_REPLY_CHARS cannot exceed Discord's 2000 character limit.")

        return cls(
            discord_token=_required(source, "DISCORD_TOKEN"),
            guild_id=guild_id,
            allowed_channel_ids=_as_id_set(source, "ALLOWED_CHANNEL_IDS"),
            llm_api_key=_required(source, "LLM_API_KEY"),
            llm_api_base=_validate_base_url(
                _env(source, "LLM_API_BASE", "https://api.openai.com/v1")
            ),
            llm_model=llm_model,
            llm_model_fallbacks=llm_model_fallbacks,
            llm_timeout_seconds=_as_float(source, "LLM_TIMEOUT_SECONDS", 45.0, 5.0, 180.0),
            llm_max_tokens=_as_int(source, "LLM_MAX_TOKENS", 300, 32, 4096),
            llm_temperature=_as_float(source, "LLM_TEMPERATURE", 0.95, 0.0, 2.0),
            llm_max_retries=_as_int(source, "LLM_MAX_RETRIES", 2, 0, 5),
            llm_model_cooldown_seconds=_as_float(
                source, "LLM_MODEL_COOLDOWN_SECONDS", 300.0, 0.0, 86_400.0
            ),
            system_prompt_path=_path(source, "SYSTEM_PROMPT_FILE", "prompts/system_prompt.txt"),
            database_path=_path(source, "DATABASE_PATH", "data/aviha.db"),
            memory_extraction_enabled=_as_bool(source, "MEMORY_EXTRACTION_ENABLED", True),
            memory_extraction_model=_env(source, "MEMORY_EXTRACTION_MODEL") or llm_model,
            memory_extraction_max_tokens=_as_int(
                source, "MEMORY_EXTRACTION_MAX_TOKENS", 400, 64, 2048
            ),
            context_message_limit=_as_int(source, "CONTEXT_MESSAGE_LIMIT", 18, 0, 50),
            member_memory_limit=_as_int(source, "MEMBER_MEMORY_LIMIT", 20, 0, 100),
            shared_memory_limit=_as_int(source, "SHARED_MEMORY_LIMIT", 15, 0, 100),
            max_reply_chars=max_reply_chars,
            command_prefix=command_prefix,
            log_level=log_level,
        )


def load_system_prompt(path: Path) -> str:
    try:
        prompt = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError as exc:
        raise ConfigError(f"System prompt file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"Could not read system prompt file {path}: {exc.strerror or exc}") from exc
    if not prompt:
        raise ConfigError(f"System prompt file is empty: {path}")
    return prompt
