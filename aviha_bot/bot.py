"""Aviha's Discord client: trigger handling, context, replies, and lifecycle."""

from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable
from datetime import timezone
from typing import Any

import discord
from discord.ext import commands
from dotenv import load_dotenv

from .actions import (
    ACTIONS,
    NSFW_REFUSAL,
    ROAST_ACTION,
    ActionCommand,
    ActionMediaClient,
    parse_action_command,
    starts_with_owo,
)
from .cogs.commands import (
    ActionCommands,
    AdminCommands,
    MemoryCommands,
    SetupCommands,
)
from .config import ConfigError, PROJECT_ROOT, Settings, load_system_prompt
from .database import ClearResult, Database, MessageRecord
from .llm import LLMClient, LLMError
from .memory import MemoryExtractor
from .prompts import (
    PromptMessage,
    build_prompt,
    fallback_reply,
    sanitize_reply,
)
from .roasts import (
    ROAST_MAX_CHARS,
    ROAST_MISSING_TARGET,
    build_roast_prompt,
    roast_fallback,
    sanitize_roast,
)
from .triggers import detect_trigger, strip_bot_mentions

logger = logging.getLogger(__name__)

NO_MENTIONS = discord.AllowedMentions.none()
INVITE_PERMISSIONS = 68608  # View Channels + Send Messages + Read Message History


def _invite_url(application_id: int) -> str:
    return (
        f"https://discord.com/oauth2/authorize?client_id={application_id}"
        f"&permissions={INVITE_PERMISSIONS}&scope=bot%20applications.commands"
    )


def _display_name(user: Any) -> str:
    name = getattr(user, "display_name", None) or getattr(user, "name", None) or "unknown"
    return str(name)


def _safe_text_name(value: Any) -> str:
    name = str(value).replace("\r", " ").replace("\n", " ").strip() or "someone"
    return discord.utils.escape_markdown(name)[:80]


def _safe_name(user: Any) -> str:
    return _safe_text_name(_display_name(user))


def _mention_ids(message: Any) -> list[int]:
    ids: list[int] = []
    for user in getattr(message, "mentions", None) or []:
        try:
            user_id = int(getattr(user, "id"))
        except (TypeError, ValueError):
            continue
        if user_id not in ids:
            ids.append(user_id)
    return ids


def _referenced_author_id(referenced: Any | None, bot_id: int) -> int | None:
    if referenced is None:
        return None
    author = getattr(referenced, "author", None)
    try:
        author_id = int(getattr(author, "id", None))
    except (TypeError, ValueError):
        return None
    return author_id if author_id != bot_id else None


def _message_text(message: Any) -> str:
    content = str(getattr(message, "content", "") or "").strip()
    if content:
        return content
    attachments = getattr(message, "attachments", None) or []
    if attachments:
        return "[attachment]"
    return ""


def _message_to_prompt(message: discord.Message, bot_user_id: int) -> PromptMessage:
    author = message.author
    return PromptMessage(
        author_name=_display_name(author),
        content=_message_text(message),
        is_aviha=author.id == bot_user_id,
        is_bot=bool(getattr(author, "bot", False)),
        message_id=message.id,
        created_at=getattr(message, "created_at", None),
    )


def _record_to_prompt(record: MessageRecord, bot_user_id: int) -> PromptMessage:
    return PromptMessage(
        author_name=record.author_name,
        content=record.content,
        is_aviha=record.is_bot and record.author_id == bot_user_id,
        is_bot=record.is_bot,
        message_id=record.message_id,
        created_at=record.created_at.astimezone(timezone.utc),
    )


class AvihaBot(commands.Bot):
    def __init__(
        self,
        *,
        settings: Settings,
        database: Database,
        llm: LLMClient,
        memory_extractor: MemoryExtractor,
        base_system_prompt: str,
        action_media: ActionMediaClient | None = None,
    ) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True

        super().__init__(
            command_prefix=settings.command_prefix,
            intents=intents,
            allowed_mentions=NO_MENTIONS,
            help_command=None,
        )
        self.settings = settings
        self.database = database
        self.llm = llm
        self.memory_extractor = memory_extractor
        self.base_system_prompt = base_system_prompt
        self.action_media = action_media if action_media is not None else ActionMediaClient()
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._cleanup_done = False
        self._reply_retry_attempts = 3
        self.tree.on_error = self._on_app_command_error

    # ------------------------------------------------------------- lifecycle

    async def setup_hook(self) -> None:
        await super().setup_hook()
        await self.add_cog(MemoryCommands(self))
        await self.add_cog(ActionCommands(self))
        await self.add_cog(SetupCommands(self))
        await self.add_cog(AdminCommands(self))

        guild = discord.Object(id=self.settings.guild_id)
        try:
            self.tree.clear_commands(guild=guild)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            logger.info("Synced %d slash command(s) to guild %s", len(synced), guild.id)
        except discord.Forbidden:
            logger.error(
                "Could not sync slash commands to guild %s: missing access. "
                "Invite Aviha to that server and restart, or check DISCORD_GUILD_ID.",
                guild.id,
            )
        except discord.HTTPException:
            logger.exception("Slash-command sync failed; mention/reply handling still works")

        try:
            removed = self.database.prune_processed(older_than_days=45)
            if removed:
                logger.info("Pruned %d expired processed-message records", removed)
        except Exception:
            logger.exception("Could not prune processed-message records")

    async def on_ready(self) -> None:
        if self.user is None:
            return
        logger.info("Aviha is online as %s (id=%s)", self.user, self.user.id)
        guild = self.get_guild(self.settings.guild_id)
        if guild is None:
            logger.warning(
                "Aviha is not in configured guild %s (or the guild is not cached). "
                "Invite her here, then restart: %s",
                self.settings.guild_id,
                _invite_url(self.user.id),
            )
        else:
            logger.info("Connected to guild: %s", guild.name)

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        try:
            settings = self.database.get_guild_settings(channel.guild.id)
        except Exception:
            logger.exception("Could not read guild settings after channel deletion")
            return
        if settings.auto_channel_id == channel.id:
            self.database.clear_guild_settings(channel.guild.id)
            logger.info(
                "Auto-reply channel %s was deleted; Aviha is back to mention/reply mode",
                channel.id,
            )

    async def close(self) -> None:
        if not self._cleanup_done:
            self._cleanup_done = True
            tasks = list(self._background_tasks)
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            try:
                await self.llm.aclose()
            except Exception:
                logger.debug("LLM client shutdown error", exc_info=True)
            try:
                await self.action_media.aclose()
            except Exception:
                logger.debug("Action media client shutdown error", exc_info=True)
            try:
                self.database.close()
            except Exception:
                logger.debug("Database shutdown error", exc_info=True)
        await super().close()

    # -------------------------------------------------------------- helpers

    def is_guild_allowed(self, guild_id: int | None) -> bool:
        return guild_id is not None and int(guild_id) == self.settings.guild_id

    def is_channel_allowed(self, channel: Any) -> bool:
        allowed = self.settings.allowed_channel_ids
        if not allowed:
            return True
        if channel is None:
            return False
        channel_id = getattr(channel, "id", None)
        if channel_id in allowed:
            return True
        parent_id = getattr(channel, "parent_id", None)
        if parent_id in allowed:
            return True
        parent = getattr(channel, "parent", None)
        return getattr(parent, "id", None) in allowed

    def clear_member_memory(self, guild_id: int, user_id: int) -> ClearResult:
        result = self.database.clear_member_data(guild_id=guild_id, user_id=user_id)
        logger.info(
            "Cleared memory for user %s: %d notes, %d messages, %d bot replies",
            user_id,
            result.member_memories,
            result.messages,
            result.bot_replies,
        )
        return result

    async def _resolve_reference(self, message: discord.Message) -> discord.Message | None:
        reference = message.reference
        if reference is None:
            return None
        resolved = reference.resolved
        if resolved is not None and getattr(resolved, "author", None) is not None:
            return resolved
        message_id = getattr(reference, "message_id", None)
        if message_id is None:
            return None
        try:
            fetched = await message.channel.fetch_message(message_id)
        except (discord.NotFound, discord.Forbidden):
            return None
        except discord.HTTPException:
            logger.warning("Could not fetch referenced message %s", message_id)
            return None
        return fetched

    async def _collect_reply_chain(
        self, message: discord.Message, immediate: discord.Message | None
    ) -> list[PromptMessage]:
        if self.user is None or immediate is None:
            return []
        chain: list[discord.Message] = []
        seen: set[int] = {message.id}
        current: discord.Message | None = immediate
        while current is not None and len(chain) < 4 and current.id not in seen:
            seen.add(current.id)
            chain.append(current)
            current = await self._resolve_reference(current)
        chain.reverse()
        return [_message_to_prompt(item, self.user.id) for item in chain]

    async def _collect_recent_context(
        self, message: discord.Message, limit: int
    ) -> list[PromptMessage]:
        if self.user is None or limit <= 0:
            return []

        live: list[PromptMessage] = []
        try:
            async for old in message.channel.history(
                limit=limit, before=message, oldest_first=False
            ):
                if old.id == message.id:
                    continue
                text = _message_text(old)
                if not text:
                    continue
                live.append(_message_to_prompt(old, self.user.id))
            live.sort(key=lambda item: item.message_id or 0)
            return live[-limit:]
        except (discord.Forbidden, discord.HTTPException):
            logger.debug("Live history unavailable; using SQLite context fallback", exc_info=True)

        records = self.database.recent_channel_messages(
            guild_id=self.settings.guild_id,
            channel_id=message.channel.id,
            before_message_id=message.id,
            limit=limit,
        )
        return [_record_to_prompt(record, self.user.id) for record in records]

    async def _complete_llm(
        self,
        prompt_messages: list[dict[str, str]],
        message: discord.Message,
        **overrides: Any,
    ) -> str:
        kwargs = {
            "max_tokens": self.settings.llm_max_tokens,
            "temperature": self.settings.llm_temperature,
        }
        kwargs.update(overrides)
        try:
            async with message.channel.typing():
                return await self.llm.complete(prompt_messages, **kwargs)
        except discord.HTTPException:
            logger.debug("Typing indicator failed; continuing without it", exc_info=True)
            return await self.llm.complete(prompt_messages, **kwargs)

    # ---------------------------------------------------------- reply sending

    async def _send_with_retry(
        self,
        send_call: Callable[[], Awaitable[discord.Message]],
        label: str,
    ) -> discord.Message | None:
        for attempt in range(1, self._reply_retry_attempts + 1):
            try:
                return await send_call()
            except discord.NotFound:
                raise
            except discord.HTTPException as exc:
                status = getattr(exc, "status", None)
                retryable = status == 429 or (status is not None and 500 <= status < 600)
                if retryable and attempt < self._reply_retry_attempts:
                    if status == 429:
                        retry_after = getattr(exc, "retry_after", 1.0) or 1.0
                        delay = min(max(float(retry_after), 0.0), 15.0) + 0.25
                        logger.warning(
                            "Discord rate limited %s send; waiting %.2fs (attempt %d)",
                            label,
                            delay,
                            attempt,
                        )
                    else:
                        delay = 1.5 * attempt
                        logger.warning(
                            "Discord returned %s while sending %s; retrying in %.1fs",
                            status,
                            label,
                            delay,
                        )
                    await asyncio.sleep(delay)
                    continue
                if retryable:
                    logger.error("Discord %s send failed after retries (status %s)", label, status)
                    return None
                raise
        return None

    async def _send_reply(self, message: discord.Message, text: str) -> discord.Message | None:
        reply_call = lambda: message.reply(  # noqa: E731
            text, mention_author=False, allowed_mentions=NO_MENTIONS
        )
        try:
            sent = await self._send_with_retry(reply_call, "reply")
            if sent is not None:
                return sent
        except discord.NotFound:
            logger.info("Triggering message disappeared; falling back to channel send")

        channel_call = lambda: message.channel.send(  # noqa: E731
            text, allowed_mentions=NO_MENTIONS
        )
        try:
            return await self._send_with_retry(channel_call, "channel")
        except discord.NotFound:
            logger.warning("Channel disappeared before reply could be sent")
            return None

    def _log_bot_reply(
        self,
        sent: Any,
        *,
        guild_id: int,
        reply_text: str,
        reply_to_id: int | None,
    ) -> None:
        bot_user = self.user
        try:
            self.database.log_message(
                message_id=sent.id,
                guild_id=guild_id,
                channel_id=sent.channel.id,
                author_id=bot_user.id if bot_user is not None else 0,
                author_name=getattr(sent.author, "display_name", "Aviha"),
                is_bot=True,
                content=reply_text,
                created_at=getattr(sent, "created_at", None),
                reply_to_id=reply_to_id,
            )
        except Exception:
            logger.exception("Could not log sent reply %s", getattr(sent, "id", "?"))

    def _find_member(
        self, message: Any, user_id: int, referenced: Any | None = None
    ) -> Any | None:
        for user in getattr(message, "mentions", None) or []:
            if getattr(user, "id", None) == user_id:
                return user

        author = getattr(message, "author", None)
        if getattr(author, "id", None) == user_id:
            return author

        referenced_author = getattr(referenced, "author", None)
        if getattr(referenced_author, "id", None) == user_id:
            return referenced_author

        reference = getattr(message, "reference", None)
        resolved = getattr(reference, "resolved", None)
        author = getattr(resolved, "author", None)
        if getattr(author, "id", None) == user_id:
            return author

        guild = getattr(message, "guild", None)
        get_member = getattr(guild, "get_member", None)
        if callable(get_member):
            try:
                member = get_member(user_id)
            except Exception:
                member = None
            if member is not None:
                return member
        return None

    def _resolve_action_target(
        self,
        message: Any,
        command: ActionCommand,
        *,
        target: Any | None,
        referenced: Any | None,
    ) -> tuple[Any | None, int | None, str | None]:
        target_id = getattr(target, "id", None) or command.target_id
        if target is None and target_id is not None:
            target = self._find_member(message, target_id, referenced=referenced)
        plain_name: str | None = None
        if target is None and target_id is None and command.target_name:
            guild = getattr(message, "guild", None)
            lookup = getattr(guild, "get_member_named", None)
            if callable(lookup):
                try:
                    target = lookup(command.target_name)
                except Exception:
                    target = None
            if target is None:
                plain_name = command.target_name
        return target, target_id, plain_name

    async def _generate_roast(
        self, message: Any, *, target_name: str, target_id: int | None
    ) -> str:
        author = getattr(message, "author", None)
        requester_name = _display_name(author)
        author_id = getattr(author, "id", None)
        max_chars = min(self.settings.max_reply_chars, ROAST_MAX_CHARS)
        prompt_messages = build_roast_prompt(
            requester_name=requester_name,
            target_name=target_name,
            max_reply_chars=max_chars,
            self_roast=target_id is not None and target_id == author_id,
        )
        try:
            raw = await self._complete_llm(
                prompt_messages,
                message,
                max_tokens=min(self.settings.llm_max_tokens, 320),
            )
        except LLMError as exc:
            logger.error(
                "Roast request failed for message %s: %s",
                getattr(message, "id", "?"),
                exc,
            )
            return roast_fallback()
        except Exception:
            logger.exception(
                "Unexpected error while generating roast for %s",
                getattr(message, "id", "?"),
            )
            return roast_fallback()

        roast = sanitize_roast(raw, max_chars=max_chars)
        if not roast:
            logger.warning(
                "Roast output was empty or blocked for message %s",
                getattr(message, "id", "?"),
            )
            return roast_fallback()
        return roast

    async def execute_action_command(
        self,
        message: Any,
        command: ActionCommand,
        *,
        target: Any | None = None,
        referenced: Any | None = None,
    ) -> discord.Message | None:
        """Send one action reply: a SFW GIF, a roast, a refusal, or a fallback."""
        if command.blocked:
            reply_text = NSFW_REFUSAL
        else:
            target, target_id, plain_name = self._resolve_action_target(
                message, command, target=target, referenced=referenced
            )
            if target is None and target_id is None and plain_name is None:
                reply_text = (
                    ROAST_MISSING_TARGET
                    if command.name == ROAST_ACTION
                    else ACTIONS[command.name].missing_target
                )
            else:
                target_display = (
                    _display_name(target) if target is not None else (plain_name or "someone")
                )
                target_name = _safe_text_name(target_display)
                if command.name == ROAST_ACTION:
                    roast = await self._generate_roast(
                        message, target_name=target_display, target_id=target_id
                    )
                    reply_text = f"roasting **{target_name}** 🔥\n{roast}"
                else:
                    action = ACTIONS[command.name]
                    try:
                        gif_url = await self.action_media.fetch_gif(action.category)
                    except Exception:
                        logger.exception("Action gif fetch crashed for %s", action.name)
                        gif_url = None
                    if gif_url:
                        author_name = _safe_name(getattr(message, "author", None))
                        reply_text = (
                            f"**{author_name}** {action.verb} **{target_name}** "
                            f"{action.emoji}\n{gif_url}"
                        )
                    else:
                        reply_text = action.fallback

        try:
            sent = await self._send_reply(message, reply_text)
        except discord.Forbidden:
            logger.error(
                "Missing permission to send action reply in channel %s",
                getattr(getattr(message, "channel", None), "id", "?"),
            )
            return None
        except discord.HTTPException as exc:
            logger.error(
                "Could not send action reply for message %s: %s",
                getattr(message, "id", "?"),
                exc,
            )
            return None

        if sent is None:
            logger.error(
                "Action reply for message %s was not delivered", getattr(message, "id", "?")
            )
            return None

        logger.info(
            "Action %s used by %s on message %s",
            command.name,
            _display_name(getattr(message, "author", None)),
            getattr(message, "id", "?"),
        )
        guild = getattr(message, "guild", None)
        if guild is not None:
            self._log_bot_reply(
                sent,
                guild_id=int(guild.id),
                reply_text=reply_text,
                reply_to_id=getattr(message, "id", None),
            )
        return sent

    # ---------------------------------------------------------- memory tasks

    def _spawn_memory_extraction(
        self,
        *,
        guild_id: int,
        user_id: int,
        member_name: str,
        incoming_text: str,
        aviha_reply: str,
        source_message_id: int,
        source_created_at: datetime | None = None,
    ) -> None:
        async def runner() -> None:
            await self.memory_extractor.extract_and_store(
                guild_id=guild_id,
                user_id=user_id,
                member_name=member_name,
                incoming_text=incoming_text,
                aviha_reply=aviha_reply,
                source_message_id=source_message_id,
                source_created_at=source_created_at,
            )

        task = asyncio.create_task(runner(), name=f"memory-extract-{source_message_id}")
        self._background_tasks.add(task)
        task.add_done_callback(self._on_memory_task_done)

    def _on_memory_task_done(self, task: asyncio.Task[Any]) -> None:
        self._background_tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "Background memory extraction failed",
                exc_info=(type(error), error, error.__traceback__),
            )

    # ------------------------------------------------------------- on_message

    async def on_message(self, message: discord.Message) -> None:
        try:
            await self._handle_message(message)
        except Exception:
            logger.exception(
                "Unhandled error while processing message %s", getattr(message, "id", "?")
            )

    async def _handle_message(self, message: discord.Message) -> None:
        bot_user = self.user
        if bot_user is None:
            return
        author = message.author
        if author is None or author.bot or author.id == bot_user.id:
            return

        guild = message.guild
        if guild is None or not self.is_guild_allowed(guild.id):
            return
        if not self.is_channel_allowed(message.channel):
            return

        content = message.content or ""
        prefix = self.settings.command_prefix

        # Explicit commands are the only exception to mention/reply-only.
        if prefix and content.startswith(prefix):
            await self.process_commands(message)
            return

        author_name = _display_name(author)
        reply_to_id = message.reference.message_id if message.reference is not None else None
        self.database.touch_member(
            guild_id=guild.id,
            user_id=author.id,
            display_name=author_name,
            username=str(getattr(author, "name", author_name))[:100],
            increment=True,
        )
        self.database.log_message(
            message_id=message.id,
            guild_id=guild.id,
            channel_id=message.channel.id,
            author_id=author.id,
            author_name=author_name,
            is_bot=False,
            content=content,
            created_at=message.created_at,
            reply_to_id=reply_to_id,
        )

        referenced = await self._resolve_reference(message) if message.reference is not None else None
        guild_settings = self.database.get_guild_settings(guild.id)
        decision = detect_trigger(
            message,
            bot_user,
            referenced,
            auto_channel_id=guild_settings.auto_channel_id,
            outside_mentions=guild_settings.outside_mentions,
        )
        mention_ids = _mention_ids(message)
        target_fallback_id = _referenced_author_id(referenced, bot_user.id)

        locked_out = (
            guild_settings.auto_channel_id is not None
            and not decision.via_auto_channel
            and not guild_settings.outside_mentions
        )
        if locked_out:
            logger.debug(
                "Ignoring message %s outside locked auto-reply channel %s",
                message.id,
                guild_settings.auto_channel_id,
            )
            return

        if decision.via_auto_channel and not _message_text(message):
            logger.debug("Ignoring empty auto-channel message %s", message.id)
            return

        if not decision.should_respond:
            if starts_with_owo(content):
                action_command = parse_action_command(
                    content,
                    bot_id=bot_user.id,
                    author_id=author.id,
                    mention_ids=mention_ids,
                    target_fallback_id=target_fallback_id,
                )
                if action_command is not None:
                    if not self.database.claim_message(message.id):
                        logger.info("Ignoring already-processed message %s", message.id)
                        return
                    logger.info(
                        "Action command detected: message=%s author=%s action=%s",
                        message.id,
                        author_name,
                        action_command.name,
                    )
                    await self.execute_action_command(
                        message, action_command, referenced=referenced
                    )
                    return
            logger.debug(
                "No trigger for message %s in channel %s (author=%s)",
                message.id,
                message.channel.id,
                author_name,
            )
            return
        logger.info(
            "Trigger detected: message=%s author=%s via=%s",
            message.id,
            author_name,
            decision.reason,
        )

        # Idempotency guard: one message can never produce more than one reply,
        # even if mention and reply detection both fire or an event is replayed.
        if not self.database.claim_message(message.id):
            logger.info("Ignoring already-processed message %s", message.id)
            return

        incoming_text = strip_bot_mentions(content, bot_user)
        action_command = parse_action_command(
            incoming_text,
            bot_id=bot_user.id,
            author_id=author.id,
            mention_ids=mention_ids,
            target_fallback_id=target_fallback_id,
        )
        if action_command is not None:
            logger.info(
                "Action command detected: message=%s author=%s action=%s",
                message.id,
                author_name,
                action_command.name,
            )
            await self.execute_action_command(message, action_command, referenced=referenced)
            return

        recent_messages = await self._collect_recent_context(
            message, self.settings.context_message_limit
        )
        reply_chain = await self._collect_reply_chain(message, referenced)
        member_memories = self.database.get_member_memories(
            guild_id=guild.id,
            user_id=author.id,
            limit=self.settings.member_memory_limit,
        )
        shared_memories = self.database.get_shared_memories(
            guild_id=guild.id,
            limit=self.settings.shared_memory_limit,
        )

        prompt_messages = build_prompt(
            base_prompt=self.base_system_prompt,
            speaker_name=author_name,
            member_memories=member_memories,
            shared_memories=shared_memories,
            recent_messages=recent_messages,
            reply_chain=reply_chain,
            incoming_text=incoming_text,
            via_mention=decision.via_mention,
            via_reply=decision.via_reply,
            via_auto_channel=decision.via_auto_channel,
            max_reply_chars=self.settings.max_reply_chars,
        )

        used_fallback = False
        try:
            raw_reply = await self._complete_llm(prompt_messages, message)
            reply_text = sanitize_reply(raw_reply, max_chars=self.settings.max_reply_chars)
            if not reply_text:
                used_fallback = True
                reply_text = fallback_reply()
        except LLMError as exc:
            logger.error("LLM request failed for message %s: %s", message.id, exc)
            used_fallback = True
            reply_text = fallback_reply()
        except Exception:
            logger.exception("Unexpected error while generating reply for %s", message.id)
            used_fallback = True
            reply_text = fallback_reply()

        try:
            sent = await self._send_reply(message, reply_text)
        except discord.Forbidden:
            logger.error("Missing permission to reply in channel %s", message.channel.id)
            return
        except discord.HTTPException as exc:
            logger.error("Could not send reply for message %s: %s", message.id, exc)
            return

        if sent is None:
            logger.error("Reply for message %s was not delivered", message.id)
            return

        logger.info("Replied to message %s (via %s)", message.id, decision.reason)

        self._log_bot_reply(
            sent,
            guild_id=guild.id,
            reply_text=reply_text,
            reply_to_id=message.id,
        )

        if not used_fallback and incoming_text.strip():
            self._spawn_memory_extraction(
                guild_id=guild.id,
                user_id=author.id,
                member_name=author_name,
                incoming_text=incoming_text,
                aviha_reply=reply_text,
                source_message_id=message.id,
                source_created_at=message.created_at,
            )

    # ---------------------------------------------------------- command errors

    async def on_command_error(
        self, ctx: commands.Context, error: commands.CommandError
    ) -> None:
        if isinstance(error, (commands.CommandNotFound, commands.CheckFailure)):
            return
        if isinstance(error, commands.MemberNotFound):
            command_name = getattr(getattr(ctx, "command", None), "name", "")
            if command_name == ROAST_ACTION:
                hint = ROAST_MISSING_TARGET
            else:
                action = ACTIONS.get(command_name)
                hint = action.missing_target if action is not None else None
            if hint is not None:
                try:
                    await ctx.reply(
                        hint,
                        mention_author=False,
                        allowed_mentions=NO_MENTIONS,
                    )
                except discord.HTTPException:
                    logger.debug("Could not send action target hint", exc_info=True)
                return
        logger.error(
            "Prefix command error for %s: %s",
            getattr(ctx, "command", None),
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        try:
            await ctx.reply(
                "something broke. not my fault.",
                mention_author=False,
                allowed_mentions=NO_MENTIONS,
            )
        except discord.HTTPException:
            logger.debug("Could not send command error reply", exc_info=True)

    async def _on_app_command_error(
        self, interaction: discord.Interaction, error: Exception
    ) -> None:
        logger.error(
            "Slash command error: %s",
            error,
            exc_info=(type(error), error, error.__traceback__),
        )
        message = "something broke on my end. try again in a sec."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(
                    message, ephemeral=True, allowed_mentions=NO_MENTIONS
                )
            else:
                await interaction.response.send_message(
                    message, ephemeral=True, allowed_mentions=NO_MENTIONS
                )
        except discord.HTTPException:
            logger.debug("Could not send slash command error reply", exc_info=True)


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        force=True,
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


def main() -> int:
    # override=True matters after os.execv restarts: the previous process already
    # exported old .env values into the inherited environment, and `/setai` must
    # be able to apply freshly written values from disk.
    load_dotenv(PROJECT_ROOT / ".env", override=True)

    try:
        settings = Settings.from_env()
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    configure_logging(settings.log_level)

    try:
        base_prompt = load_system_prompt(settings.system_prompt_path)
    except ConfigError as exc:
        logger.error("%s", exc)
        return 2

    database = Database(settings.database_path)
    llm = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_api_base,
        models=(settings.llm_model, *settings.llm_model_fallbacks),
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        model_cooldown_seconds=settings.llm_model_cooldown_seconds,
    )
    extractor = MemoryExtractor(
        database=database,
        llm=llm,
        model=settings.memory_extraction_model,
        max_tokens=settings.memory_extraction_max_tokens,
        enabled=settings.memory_extraction_enabled,
    )
    bot = AvihaBot(
        settings=settings,
        database=database,
        llm=llm,
        memory_extractor=extractor,
        base_system_prompt=base_prompt,
    )

    model_chain = " -> ".join((settings.llm_model, *settings.llm_model_fallbacks))
    logger.info(
        "Starting Aviha | guild=%s | models=%s | memory extraction=%s",
        settings.guild_id,
        model_chain,
        "on" if settings.memory_extraction_enabled else "off",
    )
    try:
        bot.run(settings.discord_token, log_handler=None)
    except discord.LoginFailure:
        logger.error("Discord rejected DISCORD_TOKEN. Check the value in .env.")
        return 1
    except discord.PrivilegedIntentsRequired:
        logger.error(
            "Discord requires the Message Content Intent. Enable it under "
            "Bot > Privileged Gateway Intents in the Developer Portal."
        )
        return 1
    finally:
        database.close()
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
