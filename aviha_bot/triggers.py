"""Pure trigger rules: Aviha only speaks when directly addressed."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class TriggerDecision:
    should_respond: bool
    via_mention: bool = False
    via_reply: bool = False
    via_auto_channel: bool = False

    @property
    def reason(self) -> str:
        parts: list[str] = []
        if self.via_mention and self.via_reply:
            parts.append("mentioned and replied")
        elif self.via_mention:
            parts.append("mentioned")
        elif self.via_reply:
            parts.append("replied")
        if self.via_auto_channel:
            parts.append("auto channel")
        return " and ".join(parts) if parts else "none"


def _id_of(value: Any) -> int | None:
    raw = getattr(value, "id", None)
    try:
        return int(raw) if raw is not None else None
    except (TypeError, ValueError):
        return None


def bot_is_mentioned(message: Any, bot_user: Any) -> bool:
    """Detect a real mention, with a raw-content fallback for reliability."""
    bot_id = _id_of(bot_user)
    if bot_id is None:
        return False

    for mentioned in getattr(message, "mentions", None) or []:
        if _id_of(mentioned) == bot_id:
            return True

    content = str(getattr(message, "content", "") or "")
    return bool(re.search(rf"<@!?{bot_id}>", content))


def is_reply_to_bot(message: Any, bot_user: Any, referenced_message: Any | None) -> bool:
    """A direct Discord reply to one of Aviha's messages counts as a trigger."""
    if referenced_message is None:
        return False
    if getattr(message, "reference", None) is None:
        return False
    bot_id = _id_of(bot_user)
    author = getattr(referenced_message, "author", None)
    author_id = _id_of(author)
    return bot_id is not None and author_id == bot_id


def is_ignored_author(message: Any, bot_user: Any) -> bool:
    author = getattr(message, "author", None)
    if author is None:
        return True
    if getattr(author, "bot", False):
        return True
    return _id_of(author) == _id_of(bot_user)


def detect_trigger(
    message: Any,
    bot_user: Any,
    referenced_message: Any | None = None,
    *,
    auto_channel_id: int | None = None,
    outside_mentions: bool = False,
) -> TriggerDecision:
    """Single source of truth for whether one Discord message should get a reply.

    ``auto_channel_id`` is the channel Aviha watches for ordinary messages. When it
    is set, direct mentions/replies in every other channel are ignored unless
    ``outside_mentions`` is true.
    """
    if getattr(message, "guild", None) is None:
        return TriggerDecision(False)
    if is_ignored_author(message, bot_user):
        return TriggerDecision(False)

    via_mention = bot_is_mentioned(message, bot_user)
    via_reply = is_reply_to_bot(message, bot_user, referenced_message)
    channel_id = _id_of(getattr(message, "channel", None))
    via_auto_channel = (
        auto_channel_id is not None
        and channel_id is not None
        and channel_id == int(auto_channel_id)
    )

    if auto_channel_id is not None and not via_auto_channel and not outside_mentions:
        return TriggerDecision(False)

    return TriggerDecision(
        via_auto_channel or via_mention or via_reply,
        via_mention,
        via_reply,
        via_auto_channel,
    )


def strip_bot_mentions(content: str, bot_user: Any) -> str:
    """Remove the trigger mention so the LLM sees the actual message."""
    bot_id = _id_of(bot_user)
    if bot_id is None:
        return content.strip()
    cleaned = re.sub(rf"<@!?{bot_id}>", " ", content)
    return re.sub(r"[ \t]+", " ", cleaned).strip()
