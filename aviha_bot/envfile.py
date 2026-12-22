"""Safe runtime updates for AI provider settings stored in `.env`.

Secrets must never be committed to git. This module only writes the five LLM
keys Aviha needs to the local, gitignored `.env` file, preserving every other
line and replacing the file atomically.
"""

from __future__ import annotations

import os
import re
import stat
import tempfile
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_OPENROUTER_MODEL = "prime-intellect/intellect-4:free"
DEFAULT_OPENROUTER_FALLBACKS = (
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "recursive/flint-v1.1:free",
    "nvidia/nemotron-3.5-super-vl:free",
)
MAX_FALLBACK_MODELS = 6

_ASSIGNMENT = re.compile(r"^(\s*(?:export\s+)?)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*).*$")
_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_MODEL_ID = re.compile(r"^[A-Za-z0-9~][A-Za-z0-9._:/@~+-]{0,127}$")


class EnvUpdateError(ValueError):
    """A safe, value-free explanation for a rejected or failed `.env` update."""


def _clean_text(label: str, value: str, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise EnvUpdateError(f"{label} must be text.")
    cleaned = value.strip()
    if not cleaned:
        raise EnvUpdateError(f"{label} cannot be empty.")
    if any(ch in cleaned for ch in ("\n", "\r", "\x00")) or any(
        ch.isspace() for ch in cleaned
    ):
        raise EnvUpdateError(f"{label} cannot contain spaces or control characters.")
    if len(cleaned) > max_length:
        raise EnvUpdateError(f"{label} is too long.")
    return cleaned


def _clean_model(label: str, value: str) -> str:
    cleaned = _clean_text(label, value, max_length=128)
    if not _MODEL_ID.fullmatch(cleaned):
        raise EnvUpdateError(f"{label} is not a valid model id.")
    return cleaned


def _clean_base_url(value: str) -> str:
    cleaned = _clean_text("base URL", value, max_length=500)
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        raise EnvUpdateError("base URL must start with https:// and include a host.")
    if parsed.username or parsed.password:
        raise EnvUpdateError("base URL cannot include a username or password.")
    if parsed.query or parsed.fragment:
        raise EnvUpdateError("base URL cannot include a query string or fragment.")
    if "`" in cleaned:
        raise EnvUpdateError("base URL contains invalid characters.")
    return cleaned.rstrip("/")


def _clean_fallbacks(model: str, raw: str | None) -> tuple[str, ...]:
    if raw is None or not raw.strip():
        requested = list(DEFAULT_OPENROUTER_FALLBACKS)
    else:
        requested = [part.strip() for part in raw.split(",")]
        if any(not part for part in requested):
            raise EnvUpdateError(
                "fallback models must be comma-separated with no empty entries."
            )

    chain: list[str] = []
    for item in requested:
        cleaned = _clean_model("fallback model", item)
        if cleaned != model and cleaned not in chain:
            chain.append(cleaned)
    if len(chain) > MAX_FALLBACK_MODELS:
        raise EnvUpdateError(f"use at most {MAX_FALLBACK_MODELS} fallback models.")
    return tuple(chain)


def ai_settings_updates(
    *,
    api_key: str,
    base_url: str | None = None,
    model: str | None = None,
    fallbacks: str | None = None,
    memory_model: str | None = None,
) -> dict[str, str]:
    """Validate and return the `.env` keys for an AI provider update."""
    cleaned_key = _clean_text("API key", api_key, max_length=1024)
    if len(cleaned_key) < 8:
        raise EnvUpdateError("API key looks too short.")

    cleaned_base = _clean_base_url(base_url or DEFAULT_OPENROUTER_BASE_URL)
    primary = _clean_model("model", model or DEFAULT_OPENROUTER_MODEL)
    chain = _clean_fallbacks(primary, fallbacks)
    memory = _clean_model("memory model", memory_model or primary)

    return {
        "LLM_API_KEY": cleaned_key,
        "LLM_API_BASE": cleaned_base,
        "LLM_MODEL": primary,
        "LLM_MODEL_FALLBACKS": ",".join(chain),
        "MEMORY_EXTRACTION_MODEL": memory,
    }


def update_env_file(path: str | Path, updates: Mapping[str, str]) -> None:
    """Atomically update assignments in `.env`, preserving comments and ordering."""
    if not updates:
        return

    validated: dict[str, str] = {}
    for key, value in updates.items():
        if not isinstance(key, str) or not _ENV_KEY.fullmatch(key):
            raise EnvUpdateError("invalid environment key.")
        if not isinstance(value, str) or any(ch in value for ch in ("\r", "\n", "\x00")):
            raise EnvUpdateError(f"{key} contains invalid characters.")
        validated[key] = value

    env_path = Path(path)
    try:
        try:
            original = env_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            original = ""
        except UnicodeDecodeError as exc:
            raise EnvUpdateError(".env is not valid UTF-8.") from exc

        lines = original.splitlines()
        rewritten: list[str] = []
        seen: set[str] = set()
        for line in lines:
            match = _ASSIGNMENT.match(line)
            if match:
                key = match.group(2)
                if key in validated:
                    rewritten.append(f"{match.group(1)}{key}{match.group(3)}{validated[key]}")
                    seen.add(key)
                    continue
            rewritten.append(line)

        missing = [key for key in validated if key not in seen]
        if missing:
            if rewritten and rewritten[-1].strip():
                rewritten.append("")
            for key in missing:
                rewritten.append(f"{key}={validated[key]}")

        content = "\n".join(rewritten) + "\n"
        env_path.parent.mkdir(parents=True, exist_ok=True)
        mode = stat.S_IMODE(env_path.stat().st_mode) if env_path.exists() else 0o600

        fd, temp_name = tempfile.mkstemp(
            prefix=f".{env_path.name}.", suffix=".tmp", dir=str(env_path.parent)
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_path, mode)
            except OSError:
                pass
            os.replace(temp_path, env_path)
        except BaseException:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    except EnvUpdateError:
        raise
    except OSError as exc:
        raise EnvUpdateError("could not write the .env file.") from exc
