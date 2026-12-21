"""SFW action commands (kiss, kill, hug) backed by anime GIFs from nekos.best."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

ACTION_API_BASE = "https://nekos.best/api/v2"
ACTION_USER_AGENT = "Aviha/1.0"


@dataclass(frozen=True, slots=True)
class ActionDef:
    name: str
    category: str
    verb: str
    emoji: str
    missing_target: str
    fallback: str


ACTIONS: dict[str, ActionDef] = {
    "kiss": ActionDef(
        name="kiss",
        category="kiss",
        verb="kisses",
        emoji="💋",
        missing_target="who should i kiss? mention them~ 😚",
        fallback="the gif didn't load, but imagine a really cute kiss~ 😚",
    ),
    "kill": ActionDef(
        name="kill",
        category="shoot",
        verb="eliminates",
        emoji="💥",
        missing_target="who am i eliminating? mention them~ 💥",
        fallback="the gif didn't load... consider them cooked anyway 💀",
    ),
    "hug": ActionDef(
        name="hug",
        category="hug",
        verb="hugs",
        emoji="🫂",
        missing_target="who needs a hug? mention them~ 🤗",
        fallback="the hug gif didn't load... sending the biggest hug anyway~ 🤗",
    ),
}

# Only these nekos.best categories may ever be requested.
ALLOWED_CATEGORIES: frozenset[str] = frozenset(action.category for action in ACTIONS.values())

# Text-only actions handled by the LLM instead of a GIF.
ROAST_ACTION = "roast"
TEXT_ACTIONS: frozenset[str] = frozenset({ROAST_ACTION})

# Explicit/NSFW action requests are refused; the bot stays SFW.
BLOCKED_ACTIONS: frozenset[str] = frozenset(
    {
        "fuck",
        "fucked",
        "fucking",
        "sex",
        "sexy",
        "hentai",
        "nsfw",
        "porn",
        "nudes",
        "nude",
        "fap",
        "masturbate",
        "blowjob",
        "cum",
        "orgasm",
        "rape",
        "creampie",
        "boobs",
        "tits",
        "pussy",
        "dick",
        "cock",
        "horny",
        "sext",
        "sexting",
        "onlyfans",
        "rule34",
        "r34",
        "sexual",
    }
)
NSFW_REFUSAL = "mmm~ nice try, but i keep it sfw~ try kiss, kill, or hug instead 😚"

_MENTION_RE = re.compile(r"<@!?(\d+)>")
_OWO_PREFIX_RE = re.compile(r"^owo\b[\s,:.!~\-]*", re.IGNORECASE)
_OWO_START_RE = re.compile(r"^\s*owo\b", re.IGNORECASE)
_WORD_RE = re.compile(r"^([a-zA-Z]+)\b")
_SELF_TARGETS = frozenset({"me", "myself"})
_PLAIN_TARGET_STRIP = " \t~!.,;:-"
_PLAIN_TARGET_MAX_CHARS = 40
_PLAIN_TARGET_BAD_CHARS = frozenset("<>`@\r\n")


@dataclass(frozen=True, slots=True)
class ActionCommand:
    name: str
    target_id: int | None = None
    blocked: bool = False
    target_name: str | None = None


def _ordered_unique(values: Sequence[int]) -> list[int]:
    ordered: list[int] = []
    for value in values:
        if value not in ordered:
            ordered.append(value)
    return ordered


def starts_with_owo(text: str) -> bool:
    """True when a message uses the plain-text ``owo <action>`` command form."""
    return bool(_OWO_START_RE.match(text or ""))


def _plain_target(rest: str) -> str | None:
    """Return a cleaned plain-text target ('' when absent), or None if unsafe."""
    candidate = rest.strip().strip(_PLAIN_TARGET_STRIP)
    while candidate[:1] in {"@", "#"}:
        candidate = candidate[1:].strip()
    candidate = " ".join(candidate.split())
    if not candidate:
        return ""
    if len(candidate) > _PLAIN_TARGET_MAX_CHARS:
        return None
    if any(ch in _PLAIN_TARGET_BAD_CHARS for ch in candidate):
        return None
    return candidate


def parse_action_command(
    text: str,
    *,
    bot_id: int | None = None,
    author_id: int | None = None,
    mention_ids: Sequence[int] = (),
    target_fallback_id: int | None = None,
) -> ActionCommand | None:
    """Parse ``kiss @user`` / ``owo kiss @user`` / ``owo kiss bob`` / ``kiss me``.

    Returns ``None`` when the text is not an action command. After a mention
    trigger (no ``owo`` prefix) only mentions, ``me``, or nothing may follow, so
    ordinary sentences like ``"@aviha kill it"`` still go to the normal chat
    path. The ``owo <action>`` form also accepts a plain typed target after the
    action (``owo kiss #anyone``, ``owo kiss bob``). ``blocked`` marks
    explicit/NSFW requests so the caller can refuse them without fetching media.
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    owo_mode = _OWO_PREFIX_RE.match(raw) is not None
    cleaned = _OWO_PREFIX_RE.sub("", raw, count=1).strip()
    if not cleaned:
        return None
    match = _WORD_RE.match(cleaned)
    if match is None:
        return None
    word = match.group(1).lower()
    if word not in ACTIONS and word not in BLOCKED_ACTIONS and word not in TEXT_ACTIONS:
        return None

    rest = cleaned[match.end() :]
    raw_ids = [int(value) for value in _MENTION_RE.findall(rest)]
    plain = _plain_target(_MENTION_RE.sub("", rest))
    if plain is None:
        return None
    plain_lower = plain.lower()
    self_target = plain_lower in _SELF_TARGETS or (
        owo_mode and plain_lower.startswith(("me ", "myself "))
    )
    if not owo_mode and plain and not self_target:
        return None

    ids: list[int] = []
    for value in (*mention_ids, *raw_ids):
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    targets = [uid for uid in _ordered_unique(ids) if uid != bot_id]
    target_name: str | None = None
    if targets:
        target_id: int | None = targets[0]
    elif self_target:
        target_id = author_id
    elif plain and owo_mode:
        target_id = None
        target_name = plain
    else:
        target_id = target_fallback_id
    return ActionCommand(
        name=word,
        target_id=target_id,
        blocked=word in BLOCKED_ACTIONS,
        target_name=target_name,
    )


class ActionMediaClient:
    """Small async client for fetching one SFW anime GIF URL."""

    def __init__(
        self,
        *,
        base_url: str = ACTION_API_BASE,
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._sleep = sleep or asyncio.sleep
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds)),
            transport=transport,
            headers={"User-Agent": ACTION_USER_AGENT, "Accept": "application/json"},
        )

    async def fetch_gif(self, category: str) -> str | None:
        if category not in ALLOWED_CATEGORIES:
            logger.warning("Refusing non-allowlisted action category: %s", category)
            return None

        for attempt in range(2):
            try:
                response = await self._client.get(f"{self.base_url}/{category}")
            except httpx.HTTPError as exc:
                if attempt == 0:
                    await self._sleep(0.25)
                    continue
                logger.warning("Action gif request failed for %s: %s", category, exc)
                return None

            if response.status_code == 200:
                return self._parse_gif_url(response, category)

            if response.status_code >= 500 and attempt == 0:
                await self._sleep(0.25)
                continue

            logger.warning(
                "Action gif API returned HTTP %s for %s", response.status_code, category
            )
            return None
        return None

    @staticmethod
    def _parse_gif_url(response: httpx.Response, category: str) -> str | None:
        try:
            payload = response.json()
        except ValueError:
            logger.warning("Action gif API returned invalid JSON for %s", category)
            return None
        results = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(results, list) or not results or not isinstance(results[0], dict):
            logger.warning("Action gif API returned no results for %s", category)
            return None
        url = str(results[0].get("url") or "").strip()
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "https" and (host == "nekos.best" or host.endswith(".nekos.best")):
            return url
        logger.warning("Action gif API returned an unexpected URL for %s", category)
        return None

    async def aclose(self) -> None:
        await self._client.aclose()
