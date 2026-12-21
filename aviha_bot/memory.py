"""LLM-assisted extraction of durable member facts and shared server lore."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from .database import (
    MEMBER_CATEGORIES,
    SHARED_CATEGORIES,
    Database,
    MemoryRecord,
)
from .llm import LLMClient, LLMError

logger = logging.getLogger(__name__)

MAX_EXTRACTED_ITEMS = 3
MAX_MEMBER_FACT_CHARS = 280
MIN_MEMORY_CHARS = 3

_SENSITIVE_RE = re.compile(
    r"(?i)\b("
    r"password|passcode|passphrase|api[\s_-]?key|secret|token|"
    r"credit\s*card|card\s*number|cvv|ssn|social\s*security|"
    r"home\s*address|street\s*address|phone\s*number|bank\s*account|"
    r"private\s*key|seed\s*phrase"
    r")\b"
)
_LONG_DIGITS_RE = re.compile(r"\b\d{9,}\b")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def is_safe_memory_content(content: str) -> bool:
    if _SENSITIVE_RE.search(content):
        return False
    if _LONG_DIGITS_RE.search(content):
        return False
    if _EMAIL_RE.search(content):
        return False
    return True


def _normalize_content(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return " ".join(value.split()).strip()[:MAX_MEMBER_FACT_CHARS]


def parse_memory_json(raw: str) -> dict[str, list[dict[str, str]]]:
    """Parse JSON even when a provider wraps it in prose or a code fence."""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    if start < 0:
        return {"member_memories": [], "shared_memories": []}
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError:
        return {"member_memories": [], "shared_memories": []}
    if not isinstance(data, dict):
        return {"member_memories": [], "shared_memories": []}

    result: dict[str, list[dict[str, str]]] = {
        "member_memories": [],
        "shared_memories": [],
    }
    for key in result:
        items = data.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            category = str(item.get("category", "")).strip().lower()
            content = _normalize_content(item.get("content"))
            if category and content and is_safe_memory_content(content):
                result[key].append({"category": category, "content": content})
    return result


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    member_memories_added: int = 0
    shared_memories_added: int = 0


class MemoryExtractor:
    def __init__(
        self,
        *,
        database: Database,
        llm: LLMClient,
        model: str,
        max_tokens: int = 400,
        enabled: bool = True,
    ) -> None:
        self.database = database
        self.llm = llm
        self.model = model
        self.max_tokens = max_tokens
        self.enabled = enabled

    @staticmethod
    def _existing_notes(records: list[MemoryRecord]) -> str:
        if not records:
            return "none yet"
        return "\n".join(f"- [{record.category}] {record.content}" for record in records)

    def _build_messages(
        self,
        *,
        guild_id: int,
        user_id: int,
        member_name: str,
        incoming_text: str,
        aviha_reply: str,
    ) -> list[dict[str, str]]:
        member_notes = self.database.get_member_memories(
            guild_id=guild_id, user_id=user_id, limit=12
        )
        shared_notes = self.database.get_shared_memories(guild_id=guild_id, limit=10)

        system = """You maintain durable long-term memory for Aviha, an AI character in a small private Discord friend server.

Return ONLY valid JSON with this exact shape:
{
  "member_memories": [{"category": "fact|preference|nickname|running_joke|plan", "content": "..."}],
  "shared_memories": [{"category": "running_joke|group_event|group_lore", "content": "..."}]
}

Rules:
- Extract only durable information worth remembering later. Skip small talk, one-off reactions, and anything obvious from the current chat alone.
- member_memories must describe the CURRENT SPEAKER ONLY, in concise third person. Never record facts about other people in the member list.
- Only record a member fact if the current speaker said it about themselves. Do not treat Aviha's jokes or words as facts about the member.
- shared_memories are only group-wide running jokes, nicknames, events, or lore that involve the friend group. Never put one person's private fact there.
- Never store passwords, tokens, keys, addresses, phone numbers, financial data, health data, or other secrets/sensitive personal information.
- Never invent, infer, or embellish. If nothing is worth remembering, return empty arrays.
- Do not duplicate the existing notes below.
- Maximum 3 member items and 3 shared items. Each content string must be under 280 characters.

Existing private notes about this member:
""" + self._existing_notes(member_notes) + """

Existing shared server memory:
""" + self._existing_notes(shared_notes) + "\n"

        user = (
            "Current speaker: {name}\n\n"
            "<exchange>\n"
            "Member: {incoming}\n"
            "Aviha: {reply}\n"
            "</exchange>\n\n"
            "Return the JSON object now."
        ).format(
            name=member_name,
            incoming=incoming_text[:1800],
            reply=aviha_reply[:1800],
        )
        return [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]

    async def extract_and_store(
        self,
        *,
        guild_id: int,
        user_id: int,
        member_name: str,
        incoming_text: str,
        aviha_reply: str,
        source_message_id: int,
        source_created_at: datetime | None = None,
        now: datetime | None = None,
    ) -> ExtractionResult:
        if not self.enabled or not incoming_text.strip() or not aviha_reply.strip():
            return ExtractionResult()
        if not self.database.member_exists(guild_id, user_id):
            return ExtractionResult()

        messages = self._build_messages(
            guild_id=guild_id,
            user_id=user_id,
            member_name=member_name,
            incoming_text=incoming_text,
            aviha_reply=aviha_reply,
        )
        try:
            raw = await self.llm.complete(
                messages,
                model=self.model,
                max_tokens=self.max_tokens,
                temperature=0.15,
            )
        except LLMError as exc:
            logger.warning("Memory extraction skipped: %s", exc)
            return ExtractionResult()
        except Exception:
            logger.exception("Unexpected memory-extraction API failure")
            return ExtractionResult()

        parsed = parse_memory_json(raw)
        stamp = now or datetime.now(timezone.utc)
        member_added = 0
        shared_added = 0
        seen_member: set[str] = set()
        seen_shared: set[str] = set()

        for item in parsed["member_memories"]:
            if member_added >= MAX_EXTRACTED_ITEMS:
                break
            category = item["category"]
            content = item["content"]
            if category not in MEMBER_CATEGORIES or content.casefold() in seen_member:
                continue
            seen_member.add(content.casefold())
            if self.database.add_member_memory(
                guild_id=guild_id,
                user_id=user_id,
                category=category,
                content=content,
                source_message_id=source_message_id,
                source_created_at=source_created_at,
                created_at=stamp,
            ):
                member_added += 1

        for item in parsed["shared_memories"]:
            if shared_added >= MAX_EXTRACTED_ITEMS:
                break
            category = item["category"]
            content = item["content"]
            if category not in SHARED_CATEGORIES or content.casefold() in seen_shared:
                continue
            seen_shared.add(content.casefold())
            if self.database.add_shared_memory(
                guild_id=guild_id,
                category=category,
                content=content,
                source_message_id=source_message_id,
                source_member_id=user_id,
                source_created_at=source_created_at,
                created_at=stamp,
            ):
                shared_added += 1

        if member_added or shared_added:
            logger.info(
                "Memory updated for user %s: %d private, %d shared",
                user_id,
                member_added,
                shared_added,
            )
        return ExtractionResult(member_added, shared_added)
