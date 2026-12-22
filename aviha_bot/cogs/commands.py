"""Explicit commands. These are the only intentional exception to mention/reply-only."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import discord
from discord import app_commands
from discord.ext import commands

from ..actions import ActionCommand
from ..config import PROJECT_ROOT
from ..envfile import EnvUpdateError, ai_settings_updates, update_env_file
from ..updater import GitUpdater, UpdateError

if TYPE_CHECKING:
    from ..bot import AvihaBot

logger = logging.getLogger(__name__)

_NO_MENTIONS = discord.AllowedMentions.none()


def _forget_text(cleared_anything: bool) -> str:
    if cleared_anything:
        return (
            "done. wiped my notes on you and the chat logs i had for you. "
            "group lore stays shared, unfortunately for you."
        )
    return "i had nothing on you anyway. mysterious."


class MemoryCommands(commands.Cog):
    def __init__(self, bot: "AvihaBot") -> None:
        self.bot = bot

    @commands.command(name="forgetme")
    @commands.guild_only()
    async def forgetme_prefix(self, ctx: commands.Context) -> None:
        if ctx.guild is None or not self.bot.is_guild_allowed(ctx.guild.id):
            return
        if not self.bot.is_channel_allowed(ctx.channel):
            return
        result = self.bot.clear_member_memory(ctx.guild.id, ctx.author.id)
        try:
            await ctx.reply(
                _forget_text(result.total > 0),
                mention_author=False,
                allowed_mentions=_NO_MENTIONS,
            )
        except discord.HTTPException:
            logger.exception("Failed to send prefix forgetme confirmation")

    @app_commands.command(
        name="forgetme",
        description="Clear Aviha's private memory of you and your chat logs.",
    )
    @app_commands.guild_only()
    async def forgetme_slash(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or not self.bot.is_guild_allowed(interaction.guild.id):
            await interaction.response.send_message(
                "i don't work here.", ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
            return
        if not self.bot.is_channel_allowed(interaction.channel):
            await interaction.response.send_message(
                "not in this channel.", ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
            return
        result = self.bot.clear_member_memory(interaction.guild.id, interaction.user.id)
        await interaction.response.send_message(
            _forget_text(result.total > 0),
            ephemeral=True,
            allowed_mentions=_NO_MENTIONS,
        )


class ActionCommands(commands.Cog):
    """SFW prefix action commands: !kiss, !kill, !hug, !roast."""
    def __init__(self, bot: "AvihaBot") -> None:
        self.bot = bot

    async def _run(
        self,
        ctx: commands.Context,
        action_name: str,
        target: discord.Member | None,
    ) -> None:
        if ctx.guild is None or not self.bot.is_guild_allowed(ctx.guild.id):
            return
        if not self.bot.is_channel_allowed(ctx.channel):
            return
        command = ActionCommand(name=action_name, target_id=getattr(target, "id", None))
        await self.bot.execute_action_command(ctx.message, command, target=target)

    @commands.command(name="kiss")
    @commands.guild_only()
    async def kiss_prefix(
        self, ctx: commands.Context, target: discord.Member | None = None
    ) -> None:
        await self._run(ctx, "kiss", target)

    @commands.command(name="kill")
    @commands.guild_only()
    async def kill_prefix(
        self, ctx: commands.Context, target: discord.Member | None = None
    ) -> None:
        await self._run(ctx, "kill", target)

    @commands.command(name="hug")
    @commands.guild_only()
    async def hug_prefix(
        self, ctx: commands.Context, target: discord.Member | None = None
    ) -> None:
        await self._run(ctx, "hug", target)

    @commands.command(name="roast")
    @commands.guild_only()
    async def roast_prefix(
        self, ctx: commands.Context, target: discord.Member | None = None
    ) -> None:
        await self._run(ctx, "roast", target)


class SetupCommands(commands.Cog):
    """`/setup` locks Aviha's automatic replies to one channel."""

    def __init__(self, bot: "AvihaBot") -> None:
        self.bot = bot

    @staticmethod
    def _status_text(settings) -> str:
        if settings.auto_channel_id is None:
            return (
                "auto-reply channel: not set.\n"
                "right now i only answer direct pings, replies, and commands.\n"
                "use `/setup channel:#your-channel` to lock me into one channel."
            )
        outside = "on" if settings.outside_mentions else "off"
        return (
            f"auto-reply channel: <#{settings.auto_channel_id}>\n"
            f"direct pings outside that channel: {outside}\n"
            "use `/setup channel:#channel` to change it, or `/setup reset:true` to unlock me."
        )

    async def _reply(self, interaction: discord.Interaction, text: str) -> None:
        try:
            await interaction.response.send_message(
                text, ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
        except discord.HTTPException:
            logger.debug("Could not send setup response", exc_info=True)

    @app_commands.command(
        name="setup",
        description="Lock Aviha into one channel where she replies to every message.",
    )
    @app_commands.describe(
        channel="Channel where Aviha should answer every message without a ping.",
        outside_mentions=(
            "Also answer direct @mentions and replies in other channels. "
            "Off by default when locked."
        ),
        reset="Remove the auto-reply channel and go back to mention/reply only.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def setup_slash(
        self,
        interaction: discord.Interaction,
        channel: discord.TextChannel | None = None,
        outside_mentions: bool | None = None,
        reset: bool = False,
    ) -> None:
        guild = interaction.guild
        if guild is None or not self.bot.is_guild_allowed(guild.id):
            await self._reply(interaction, "i don't work here.")
            return

        permissions = getattr(interaction.user, "guild_permissions", None)
        can_manage = bool(
            getattr(permissions, "manage_guild", False)
            or getattr(permissions, "administrator", False)
        )
        if not can_manage:
            await self._reply(
                interaction, "only someone with manage server can lock me in a channel."
            )
            return

        database = self.bot.database
        if reset:
            database.clear_guild_settings(guild.id)
            await self._reply(
                interaction,
                "unlocked. i'll only speak when you ping me, reply to me, or use a command.",
            )
            return

        if channel is None and outside_mentions is None:
            await self._reply(interaction, self._status_text(database.get_guild_settings(guild.id)))
            return

        if channel is not None:
            channel_guild = getattr(channel, "guild", None) or guild
            if getattr(channel_guild, "id", None) != guild.id:
                await self._reply(interaction, "that channel is from another server.")
                return
            if not self.bot.is_channel_allowed(channel):
                await self._reply(
                    interaction,
                    "that channel is blocked by my `ALLOWED_CHANNEL_IDS` setting.",
                )
                return

            bot_member = getattr(guild, "me", None)
            permissions_for = getattr(channel, "permissions_for", None)
            if bot_member is not None and callable(permissions_for):
                channel_permissions = permissions_for(bot_member)
                if not (
                    getattr(channel_permissions, "view_channel", True)
                    and getattr(channel_permissions, "send_messages", True)
                    and getattr(channel_permissions, "read_message_history", True)
                ):
                    await self._reply(
                        interaction,
                        "i can't read or send messages there. check my channel permissions first.",
                    )
                    return

            settings = database.set_guild_auto_channel(
                guild_id=guild.id,
                channel_id=channel.id,
                outside_mentions=outside_mentions,
            )
        else:
            current = database.get_guild_settings(guild.id)
            if current.auto_channel_id is None:
                await self._reply(
                    interaction, "pick a channel first: `/setup channel:#your-channel`."
                )
                return
            settings = database.set_guild_outside_mentions(
                guild_id=guild.id, enabled=bool(outside_mentions)
            )

        await self._reply(interaction, self._status_text(settings))


class AdminCommands(commands.Cog):
    """`/pull` checks GitHub and restarts; `/setai` updates `.env` and restarts."""

    def __init__(
        self,
        bot: "AvihaBot",
        *,
        updater: GitUpdater | None = None,
        restart_delay: float = 1.5,
        env_path: str | Path | None = None,
    ) -> None:
        self.bot = bot
        self.updater = updater or GitUpdater(PROJECT_ROOT)
        self.restart_delay = restart_delay
        self.env_path = Path(env_path) if env_path is not None else PROJECT_ROOT / ".env"
        self._pull_lock = asyncio.Lock()

    @staticmethod
    def _can_manage(interaction: discord.Interaction) -> bool:
        permissions = getattr(interaction.user, "guild_permissions", None)
        return bool(
            getattr(permissions, "manage_guild", False)
            or getattr(permissions, "administrator", False)
        )

    async def _followup(self, interaction: discord.Interaction, text: str) -> None:
        try:
            await interaction.followup.send(
                text, ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
        except discord.HTTPException:
            logger.debug("Could not send admin command follow-up", exc_info=True)

    @app_commands.command(
        name="pull",
        description="Check GitHub for updates, pull them, and restart Aviha.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def pull_slash(self, interaction: discord.Interaction) -> None:
        guild = interaction.guild
        if guild is None or not self.bot.is_guild_allowed(guild.id):
            await interaction.response.send_message(
                "i don't work here.", ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
            return
        if not self._can_manage(interaction):
            await interaction.response.send_message(
                "only someone with manage server can update me.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        if self._pull_lock.locked():
            await interaction.response.send_message(
                "a pull is already running. give me a sec.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self._pull_lock:
            try:
                status = await self.updater.check()
            except UpdateError as exc:
                await self._followup(interaction, f"couldn't check for updates: {exc}")
                return
            except Exception:
                logger.exception("Unexpected update check failure")
                await self._followup(
                    interaction, "couldn't check for updates. check the bot logs."
                )
                return

            if not status.available:
                await self._followup(
                    interaction,
                    f"already up to date on `{status.branch}` ({status.local_rev}).",
                )
                return

            if status.dirty:
                await self._followup(
                    interaction,
                    "i have local changes on the VPS, so i won't pull. "
                    "commit or stash them first.",
                )
                return

            try:
                result = await self.updater.pull()
            except UpdateError as exc:
                await self._followup(interaction, f"pull failed: {exc}")
                return
            except Exception:
                logger.exception("Unexpected git pull failure")
                await self._followup(interaction, "pull failed. check the bot logs.")
                return

            await self._followup(
                interaction,
                f"pulled {status.behind} update(s) on `{status.branch}` "
                f"({status.local_rev} -> {result.local_rev}). restarting now...",
            )

        if self.restart_delay > 0:
            await asyncio.sleep(self.restart_delay)
        self.updater.restart()

    @app_commands.command(
        name="setai",
        description="Update the AI provider key/model in .env and restart Aviha.",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    @app_commands.describe(
        key="New API key. Saved only to the gitignored .env file.",
        base_url="HTTPS OpenAI-compatible API base (default: OpenRouter).",
        model="Primary model (default: prime-intellect/intellect-4:free).",
        fallbacks="Comma-separated fallback models (default: built-in free chain).",
        memory_model="Memory extraction model (default: same as primary).",
    )
    async def setai_slash(
        self,
        interaction: discord.Interaction,
        key: str,
        base_url: str | None = None,
        model: str | None = None,
        fallbacks: str | None = None,
        memory_model: str | None = None,
    ) -> None:
        guild = interaction.guild
        if guild is None or not self.bot.is_guild_allowed(guild.id):
            await interaction.response.send_message(
                "i don't work here.", ephemeral=True, allowed_mentions=_NO_MENTIONS
            )
            return
        if not self._can_manage(interaction):
            await interaction.response.send_message(
                "only someone with manage server can change my ai settings.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return
        if self._pull_lock.locked():
            await interaction.response.send_message(
                "another admin update is already running. give me a sec.",
                ephemeral=True,
                allowed_mentions=_NO_MENTIONS,
            )
            return

        await interaction.response.defer(ephemeral=True, thinking=True)

        async with self._pull_lock:
            try:
                updates = ai_settings_updates(
                    api_key=key,
                    base_url=base_url,
                    model=model,
                    fallbacks=fallbacks,
                    memory_model=memory_model,
                )
            except EnvUpdateError as exc:
                await self._followup(interaction, f"couldn't update ai settings: {exc}")
                return

            try:
                await asyncio.to_thread(update_env_file, self.env_path, updates)
            except EnvUpdateError as exc:
                await self._followup(interaction, f"couldn't save ai settings: {exc}")
                return
            except Exception:
                logger.exception("Unexpected .env update failure")
                await self._followup(
                    interaction, "couldn't save ai settings. check the bot logs."
                )
                return

            fallback_csv = updates["LLM_MODEL_FALLBACKS"]
            fallback_count = len(fallback_csv.split(",")) if fallback_csv else 0
            await self._followup(
                interaction,
                f"ai settings saved: `{updates['LLM_MODEL']}` with "
                f"{fallback_count} fallback(s). restarting now...",
            )

        if self.restart_delay > 0:
            await asyncio.sleep(self.restart_delay)
        self.updater.restart()
