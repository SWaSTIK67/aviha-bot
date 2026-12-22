import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any

from aviha_bot.actions import ACTIONS, NSFW_REFUSAL, ActionMediaClient
from aviha_bot.bot import AvihaBot
from aviha_bot.cogs.commands import (
    ActionCommands,
    AdminCommands,
    MemoryCommands,
    SetupCommands,
)
from aviha_bot.config import Settings
from aviha_bot.database import Database
from aviha_bot.llm import LLMError
from aviha_bot.roasts import ROAST_FALLBACKS, ROAST_MISSING_TARGET
from aviha_bot.updater import PullResult, UpdateError, UpdateStatus

GUILD_ID = 10
CHANNEL_ID = 50
ALICE_ID = 1
BOB_ID = 2
AVIHA_ID = 100
NOW = datetime(2026, 12, 17, 16, 0, tzinfo=timezone.utc)

ENV = {
    "DISCORD_TOKEN": "test-discord-token",
    "DISCORD_GUILD_ID": str(GUILD_ID),
    "LLM_API_KEY": "test-llm-key",
    "LLM_API_BASE": "https://llm.example/v1",
    "LLM_MODEL": "test-model",
}


@dataclass
class FakeUser:
    id: int
    bot: bool = False
    display_name: str = "user"
    name: str = "user"
    guild_permissions: Any = None


AVIHA = FakeUser(AVIHA_ID, bot=True, display_name="Aviha", name="aviha")
ALICE = FakeUser(ALICE_ID, display_name="Alice", name="alice")
BOB = FakeUser(BOB_ID, display_name="Bob", name="bob")
OTHER_BOT = FakeUser(200, bot=True, display_name="OtherBot", name="otherbot")


@dataclass
class FakeGuild:
    id: int = GUILD_ID
    name: str = "Test Server"


@dataclass
class FakeReference:
    message_id: int
    resolved: Any = None


class FakeTyping:
    async def __aenter__(self):
        return None

    async def __aexit__(self, exc_type, exc, tb):
        return False


@dataclass
class FakeSentMessage:
    id: int
    author: FakeUser
    channel: "FakeChannel"
    content: str
    created_at: datetime = NOW
    attachments: list = field(default_factory=list)


@dataclass
class FakeMessage:
    id: int
    author: FakeUser
    content: str
    channel: "FakeChannel | None" = None
    guild: FakeGuild | None = field(default_factory=FakeGuild)
    mentions: list[FakeUser] = field(default_factory=list)
    reference: FakeReference | None = None
    created_at: datetime = NOW
    attachments: list = field(default_factory=list)

    async def reply(self, content, *, mention_author=False, allowed_mentions=None):
        if self.channel is None:
            raise AssertionError("message has no channel")
        return self.channel.record_sent(content, reply_to=self.id)


class FakeChannel:
    def __init__(self, channel_id: int = CHANNEL_ID):
        self.id = channel_id
        self.parent_id = None
        self.parent = None
        self.sent: list[FakeSentMessage] = []
        self.fetch_map: dict[int, FakeMessage] = {}
        self.history_messages: list[FakeMessage] = []
        self._next_sent_id = 900_000

    def typing(self):
        return FakeTyping()

    async def history(self, *, limit, before=None, oldest_first=False):
        candidates = [
            m for m in self.history_messages if before is None or m.id < before.id
        ]
        candidates.sort(key=lambda m: m.id)
        for message in candidates[-limit:]:
            yield message

    async def fetch_message(self, message_id: int):
        return self.fetch_map[message_id]

    def record_sent(self, content: str, *, reply_to: int | None = None) -> FakeSentMessage:
        self._next_sent_id += 1
        sent = FakeSentMessage(
            id=self._next_sent_id, author=AVIHA, channel=self, content=content
        )
        sent.reply_to = reply_to  # type: ignore[attr-defined]
        self.sent.append(sent)
        return sent

    async def send(self, content, *, allowed_mentions=None):
        return self.record_sent(content)


class StubLLM:
    def __init__(self, reply="oh look who finally showed up 🙄", error=None):
        self.reply = reply
        self.error = error
        self.calls: list[list[dict[str, str]]] = []
        self.kwargs: list[dict[str, Any]] = []

    async def complete(self, messages, **kwargs):
        self.calls.append(messages)
        self.kwargs.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.reply

    async def aclose(self):
        return None


class StubExtractor:
    def __init__(self):
        self.calls: list[dict[str, Any]] = []

    async def extract_and_store(self, **kwargs):
        self.calls.append(kwargs)


class StubActionMedia:
    def __init__(self, gif_url: str | None = "https://nekos.best/api/v2/kiss/test.gif"):
        self.gif_url = gif_url
        self.calls: list[str] = []
        self.closed = False

    async def fetch_gif(self, category: str) -> str | None:
        self.calls.append(category)
        return self.gif_url

    async def aclose(self) -> None:
        self.closed = True


def make_bot(
    db: Database,
    llm: StubLLM,
    extractor: StubExtractor,
    action_media: StubActionMedia | None = None,
) -> AvihaBot:
    settings = Settings.from_env(dict(ENV))
    bot = AvihaBot(
        settings=settings,
        database=db,
        llm=llm,  # type: ignore[arg-type]
        memory_extractor=extractor,  # type: ignore[arg-type]
        base_system_prompt="You are Aviha, a chaotic little gremlin.",
        action_media=action_media or StubActionMedia(),  # type: ignore[arg-type]
    )
    bot._connection.user = AVIHA  # type: ignore[assignment]
    return bot


async def _flush_background(bot: AvihaBot) -> None:
    for _ in range(5):
        tasks = [task for task in bot._background_tasks if not task.done()]
        if not tasks:
            return
        await asyncio.gather(*tasks, return_exceptions=True)


_UNSET = object()


def message(
    channel: FakeChannel,
    author: FakeUser,
    content: str,
    *,
    message_id: int,
    mentions: list[FakeUser] | None = None,
    reference: FakeReference | None = None,
    guild: Any = _UNSET,
) -> FakeMessage:
    return FakeMessage(
        id=message_id,
        author=author,
        content=content,
        channel=channel,
        guild=FakeGuild() if guild is _UNSET else guild,
        mentions=mentions or [],
        reference=reference,
    )


def run_flow(
    tmp_path,
    llm: StubLLM,
    extractor: StubExtractor,
    scenario,
    action_media: StubActionMedia | None = None,
) -> None:
    db = Database(tmp_path / "flow.db")

    async def runner():
        bot = make_bot(db, llm, extractor, action_media)
        try:
            await scenario(bot, db)
            await _flush_background(bot)
        finally:
            await bot.close()

    asyncio.run(runner())


def test_ordinary_message_is_logged_but_never_answered(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()

    async def scenario(bot, db):
        first = message(channel, ALICE, "talking to bob", message_id=1)
        channel.fetch_map[1] = first
        await bot._handle_message(first)
        await bot._handle_message(
            message(
                channel,
                BOB,
                "yeah totally",
                message_id=2,
                reference=FakeReference(1),
            )
        )
        assert channel.sent == []
        assert llm.calls == []
        assert extractor.calls == []
        assert db.member_exists(GUILD_ID, ALICE_ID)
        records = db.recent_channel_messages(guild_id=GUILD_ID, channel_id=CHANNEL_ID)
        assert [r.content for r in records] == ["talking to bob", "yeah totally"]

    run_flow(tmp_path, llm, extractor, scenario)


def test_mention_gets_one_reply_with_context_memory_and_extraction(tmp_path):
    llm = StubLLM(reply="Aviha: oh look who finally showed up 🙄")
    extractor, channel = StubExtractor(), FakeChannel()
    channel.history_messages = [
        FakeMessage(40, BOB, "is aviha even awake", channel=channel),
        FakeMessage(41, AVIHA, "unfortunately yes", channel=channel),
    ]

    async def scenario(bot, db):
        db.touch_member(guild_id=GUILD_ID, user_id=ALICE_ID, display_name="Alice", username="alice")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=ALICE_ID, category="preference", content="Loves mango"
        )
        db.touch_member(guild_id=GUILD_ID, user_id=BOB_ID, display_name="Bob", username="bob")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=BOB_ID, category="fact", content="Bob's private secret"
        )

        incoming = message(
            channel,
            ALICE,
            "<@100> remember i love mango?",
            message_id=100,
            mentions=[AVIHA],
        )
        await bot._handle_message(incoming)
        await _flush_background(bot)

        assert len(channel.sent) == 1
        assert channel.sent[0].content == "oh look who finally showed up 🙄"
        assert channel.sent[0].reply_to == 100
        assert len(llm.calls) == 1

        prompt_text = "\n".join(m["content"] for m in llm.calls[0])
        assert "Alice mentioned you directly" in prompt_text
        assert "remember i love mango?" in prompt_text
        assert "Loves mango" in prompt_text
        assert "Bob's private secret" not in prompt_text
        assert "Bob: is aviha even awake" in prompt_text
        assert "Aviha (you): unfortunately yes" in prompt_text

        assert len(extractor.calls) == 1
        assert extractor.calls[0]["user_id"] == ALICE_ID
        assert extractor.calls[0]["incoming_text"] == "remember i love mango?"
        assert extractor.calls[0]["aviha_reply"] == "oh look who finally showed up 🙄"

    run_flow(tmp_path, llm, extractor, scenario)


def test_reply_chain_is_followed_and_answered_once(tmp_path):
    llm, extractor, channel = StubLLM(reply="takes one to know one sweetheart 💀"), StubExtractor(), FakeChannel()
    alice_original = FakeMessage(10, ALICE, "you're annoying", channel=channel)
    aviha_reply = FakeMessage(
        11,
        AVIHA,
        "and yet here you are",
        channel=channel,
        reference=FakeReference(10),
    )
    channel.fetch_map = {10: alice_original, 11: aviha_reply}

    async def scenario(bot, db):
        incoming = message(
            channel,
            ALICE,
            "you started it",
            message_id=12,
            reference=FakeReference(11),
        )
        await bot._handle_message(incoming)
        await _flush_background(bot)

        assert len(channel.sent) == 1
        assert len(llm.calls) == 1
        prompt_text = "\n".join(m["content"] for m in llm.calls[0])
        assert "replied directly to one of your messages" in prompt_text
        assert "Alice: you're annoying" in prompt_text
        assert "Aviha (you): and yet here you are" in prompt_text
        assert prompt_text.index("Alice: you're annoying") < prompt_text.index(
            "Aviha (you): and yet here you are"
        )

    run_flow(tmp_path, llm, extractor, scenario)


def test_mention_plus_reply_still_produces_exactly_one_response(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    aviha_message = FakeMessage(20, AVIHA, "i was joking obviously", channel=channel)
    channel.fetch_map = {20: aviha_message}

    async def scenario(bot, db):
        incoming = message(
            channel,
            ALICE,
            "<@100> sure you were",
            message_id=21,
            mentions=[AVIHA],
            reference=FakeReference(20),
        )
        await bot._handle_message(incoming)
        await bot._handle_message(incoming)  # duplicate event delivery
        await _flush_background(bot)

        assert len(channel.sent) == 1
        assert len(llm.calls) == 1
        prompt_text = "\n".join(m["content"] for m in llm.calls[0])
        assert "mentioned you and replied directly to one of your messages" in prompt_text

    run_flow(tmp_path, llm, extractor, scenario)


def test_reply_to_someone_else_is_ignored(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    bob_message = FakeMessage(30, BOB, "i think pineapple pizza is good", channel=channel)
    channel.fetch_map = {30: bob_message}

    async def scenario(bot, db):
        incoming = message(
            channel,
            ALICE,
            "you're wrong",
            message_id=31,
            reference=FakeReference(30),
        )
        await bot._handle_message(incoming)
        assert channel.sent == []
        assert llm.calls == []

    run_flow(tmp_path, llm, extractor, scenario)


def test_self_bot_and_dm_messages_are_ignored(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()

    async def scenario(bot, db):
        await bot._handle_message(
            message(channel, AVIHA, "<@100> talking to myself", message_id=40, mentions=[AVIHA])
        )
        await bot._handle_message(
            message(channel, OTHER_BOT, "<@100> bot ping", message_id=41, mentions=[AVIHA])
        )
        await bot._handle_message(
            message(
                channel,
                ALICE,
                "<@100> hello in dms",
                message_id=42,
                mentions=[AVIHA],
                guild=None,
            )
        )
        assert channel.sent == []
        assert llm.calls == []

    run_flow(tmp_path, llm, extractor, scenario)


def test_memory_isolation_between_two_speakers_in_same_channel(tmp_path):
    llm = StubLLM(reply="noted, unfortunately")
    extractor, channel = StubExtractor(), FakeChannel()

    async def scenario(bot, db):
        db.touch_member(guild_id=GUILD_ID, user_id=ALICE_ID, display_name="Alice", username="alice")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=ALICE_ID, category="fact", content="Alice is a pastry chef"
        )
        db.touch_member(guild_id=GUILD_ID, user_id=BOB_ID, display_name="Bob", username="bob")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=BOB_ID, category="fact", content="Bob collects vintage maps"
        )

        await bot._handle_message(
            message(channel, ALICE, "<@100> hi", message_id=50, mentions=[AVIHA])
        )
        await bot._handle_message(
            message(channel, BOB, "<@100> hi", message_id=51, mentions=[AVIHA])
        )
        await _flush_background(bot)

        assert len(llm.calls) == 2
        alice_prompt = "\n".join(m["content"] for m in llm.calls[0])
        bob_prompt = "\n".join(m["content"] for m in llm.calls[1])
        assert "Alice is a pastry chef" in alice_prompt
        assert "Bob collects vintage maps" not in alice_prompt
        assert "Bob collects vintage maps" in bob_prompt
        assert "Alice is a pastry chef" not in bob_prompt
        # Each speaker's private notes stay in their own reply prompt.
        assert "PRIVATE NOTES ABOUT ALICE" in alice_prompt
        assert "PRIVATE NOTES ABOUT BOB" in bob_prompt

    run_flow(tmp_path, llm, extractor, scenario)


def test_llm_failure_sends_one_in_character_fallback_and_skips_extraction(tmp_path):
    llm = StubLLM(error=LLMError("provider is down"))
    extractor, channel = StubExtractor(), FakeChannel()

    async def scenario(bot, db):
        await bot._handle_message(
            message(channel, ALICE, "<@100> hello", message_id=60, mentions=[AVIHA])
        )
        await _flush_background(bot)
        assert len(channel.sent) == 1
        assert "fuzzy" in channel.sent[0].content
        assert "provider is down" not in channel.sent[0].content
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario)


def test_forgetme_commands_register_and_clear_only_the_caller(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()

    class FakeContext:
        def __init__(self):
            self.guild = FakeGuild()
            self.channel = channel
            self.author = ALICE
            self.replies = []

        async def reply(self, content, **kwargs):
            self.replies.append((content, kwargs))

    class FakeResponse:
        def __init__(self):
            self.sent = None

        async def send_message(self, content, **kwargs):
            self.sent = (content, kwargs)

    class FakeInteraction:
        def __init__(self):
            self.guild = FakeGuild()
            self.channel = channel
            self.user = ALICE
            self.response = FakeResponse()

    def seed(db):
        db.touch_member(guild_id=GUILD_ID, user_id=ALICE_ID, display_name="Alice", username="alice")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=ALICE_ID, category="fact", content="Alice note"
        )
        db.touch_member(guild_id=GUILD_ID, user_id=BOB_ID, display_name="Bob", username="bob")
        db.add_member_memory(guild_id=GUILD_ID, user_id=BOB_ID, category="fact", content="Bob note")
        db.add_shared_memory(guild_id=GUILD_ID, category="group_lore", content="Shared lore")

    async def scenario(bot, db):
        seed(db)
        cog = MemoryCommands(bot)
        await bot.add_cog(cog)
        assert "forgetme" in {command.name for command in bot.commands}
        assert "forgetme" in {command.name for command in bot.tree.get_commands()}

        ctx = FakeContext()
        await MemoryCommands.forgetme_prefix.callback(cog, ctx)
        assert len(ctx.replies) == 1
        assert "done" in ctx.replies[0][0]
        assert ctx.replies[0][1]["mention_author"] is False
        assert db.get_member_memories(guild_id=GUILD_ID, user_id=ALICE_ID) == []
        assert db.get_member_memories(guild_id=GUILD_ID, user_id=BOB_ID)[0].content == "Bob note"
        assert db.get_shared_memories(guild_id=GUILD_ID)[0].content == "Shared lore"

        # Slash command is ephemeral and clears the caller's newly recreated notes.
        db.touch_member(guild_id=GUILD_ID, user_id=ALICE_ID, display_name="Alice", username="alice")
        db.add_member_memory(
            guild_id=GUILD_ID, user_id=ALICE_ID, category="fact", content="Another Alice note"
        )
        interaction = FakeInteraction()
        await MemoryCommands.forgetme_slash.callback(cog, interaction)
        content, kwargs = interaction.response.sent
        assert "done" in content
        assert kwargs["ephemeral"] is True
        assert db.get_member_memories(guild_id=GUILD_ID, user_id=ALICE_ID) == []
        assert db.get_member_memories(guild_id=GUILD_ID, user_id=BOB_ID)[0].content == "Bob note"

    run_flow(tmp_path, llm, extractor, scenario)


def test_disallowed_channel_is_completely_ignored(tmp_path):
    env = dict(ENV)
    env["ALLOWED_CHANNEL_IDS"] = "777"
    llm, extractor = StubLLM(), StubExtractor()
    channel = FakeChannel(channel_id=CHANNEL_ID)

    db = Database(tmp_path / "restricted.db")

    async def runner():
        settings = Settings.from_env(env)
        bot = AvihaBot(
            settings=settings,
            database=db,
            llm=llm,  # type: ignore[arg-type]
            memory_extractor=extractor,  # type: ignore[arg-type]
            base_system_prompt="You are Aviha.",
        )
        bot._connection.user = AVIHA  # type: ignore[assignment]
        try:
            await bot._handle_message(
                message(channel, ALICE, "<@100> hello", message_id=70, mentions=[AVIHA])
            )
            assert channel.sent == []
            assert llm.calls == []
            assert db.recent_channel_messages(guild_id=GUILD_ID, channel_id=CHANNEL_ID) == []
        finally:
            await bot.close()

    asyncio.run(runner())


def test_owo_kiss_sends_one_anime_gif_reply_without_llm(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/kiss/abc.gif")

    async def scenario(bot, db):
        incoming = message(channel, ALICE, "owo kiss <@2>", message_id=200, mentions=[BOB])
        await bot._handle_message(incoming)
        await bot._handle_message(incoming)  # duplicate event delivery

        assert len(channel.sent) == 1
        sent = channel.sent[0]
        assert sent.reply_to == 200
        assert (
            sent.content
            == "**Alice** kisses **Bob** 💋\nhttps://nekos.best/api/v2/kiss/abc.gif"
        )
        assert media.calls == ["kiss"]
        assert llm.calls == []
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_mention_action_kill_and_missing_target_prompt(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/shoot/boom.gif")

    async def scenario(bot, db):
        await bot._handle_message(
            message(
                channel,
                ALICE,
                "<@100> kill <@2>",
                message_id=201,
                mentions=[AVIHA, BOB],
            )
        )
        assert len(channel.sent) == 1
        assert (
            channel.sent[0].content
            == "**Alice** eliminates **Bob** 💥\nhttps://nekos.best/api/v2/shoot/boom.gif"
        )
        assert media.calls == ["shoot"]

        await bot._handle_message(
            message(channel, ALICE, "<@100> kiss", message_id=202, mentions=[AVIHA])
        )
        assert len(channel.sent) == 2
        assert channel.sent[1].content == ACTIONS["kiss"].missing_target
        assert media.calls == ["shoot"]  # no gif was fetched for a missing target
        assert llm.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_action_supports_self_target_and_reply_target(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/hug/cozy.gif")
    bob_message = FakeMessage(210, BOB, "rough day", channel=channel)
    channel.fetch_map[210] = bob_message

    async def scenario(bot, db):
        await bot._handle_message(message(channel, ALICE, "owo hug me", message_id=211))
        assert len(channel.sent) == 1
        assert (
            channel.sent[0].content
            == "**Alice** hugs **Alice** 🫂\nhttps://nekos.best/api/v2/hug/cozy.gif"
        )

        await bot._handle_message(
            message(
                channel,
                ALICE,
                "owo hug",
                message_id=212,
                reference=FakeReference(210),
            )
        )
        assert len(channel.sent) == 2
        assert (
            channel.sent[1].content
            == "**Alice** hugs **Bob** 🫂\nhttps://nekos.best/api/v2/hug/cozy.gif"
        )
        assert media.calls == ["hug", "hug"]
        assert llm.calls == []
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_action_gif_failure_uses_in_character_fallback(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia(None)

    async def scenario(bot, db):
        await bot._handle_message(
            message(channel, ALICE, "owo kill <@2>", message_id=215, mentions=[BOB])
        )
        assert len(channel.sent) == 1
        assert channel.sent[0].content == ACTIONS["kill"].fallback
        assert "http" not in channel.sent[0].content
        assert media.calls == ["shoot"]
        assert llm.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_explicit_action_requests_get_sfw_refusal_without_media_or_llm(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/kiss/should-not-be-used.gif")

    async def scenario(bot, db):
        for index, (content, mentions) in enumerate(
            [
                ("owo fuck <@2>", [BOB]),
                ("<@100> fuck <@2>", [AVIHA, BOB]),
                ("owo sex", []),
                ("owo hentai <@2>", [BOB]),
            ],
            start=230,
        ):
            await bot._handle_message(
                message(channel, ALICE, content, message_id=index, mentions=mentions)
            )

        assert len(channel.sent) == 4
        assert all(sent.content == NSFW_REFUSAL for sent in channel.sent)
        assert all("http" not in sent.content for sent in channel.sent)
        assert "sfw" in NSFW_REFUSAL
        assert media.calls == []
        assert llm.calls == []
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_action_word_in_ordinary_sentence_goes_to_llm_not_action(tmp_path):
    llm = StubLLM(reply="who am i killing, exactly?")
    extractor, channel = StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/kill/nope.gif")

    async def scenario(bot, db):
        await bot._handle_message(
            message(
                channel,
                ALICE,
                "<@100> kill it",
                message_id=240,
                mentions=[AVIHA],
            )
        )
        assert len(llm.calls) == 1
        assert channel.sent[0].content == "who am i killing, exactly?"
        assert media.calls == []

        # These are not action commands and not triggers, so they stay ignored.
        for index, (content, mentions) in enumerate(
            [
                ("kill <@2>", [BOB]),
                ("owo dance <@2>", [BOB]),
                ("owo kiss <@2> <b>", [BOB]),
            ],
            start=241,
        ):
            await bot._handle_message(
                message(channel, ALICE, content, message_id=index, mentions=mentions)
            )
        assert len(channel.sent) == 1
        assert len(llm.calls) == 1
        assert media.calls == []

        # A mention trigger with trailing words is still normal chat.
        llm.reply = "bob who? explain yourself"
        await bot._handle_message(
            message(channel, ALICE, "<@100> kiss bob", message_id=243, mentions=[AVIHA])
        )
        assert len(channel.sent) == 2
        assert channel.sent[1].content == "bob who? explain yourself"
        assert len(llm.calls) == 2
        assert media.calls == []

        # A real action command still works afterward.
        await bot._handle_message(
            message(channel, ALICE, "owo kiss <@2>", message_id=244, mentions=[BOB])
        )
        assert len(channel.sent) == 3
        assert "**Alice** kisses **Bob** 💋" in channel.sent[2].content
        assert media.calls == ["kiss"]
        assert len(llm.calls) == 2

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_owo_form_accepts_plain_typed_targets_safely(tmp_path):
    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/hug/plain.gif")

    async def scenario(bot, db):
        await bot._handle_message(
            message(channel, ALICE, "owo hug #anyone", message_id=260)
        )
        assert len(channel.sent) == 1
        assert (
            channel.sent[0].content
            == "**Alice** hugs **anyone** 🫂\nhttps://nekos.best/api/v2/hug/plain.gif"
        )

        await bot._handle_message(
            message(channel, ALICE, "owo kill **__loud__**", message_id=261)
        )
        assert len(channel.sent) == 2
        # Markdown in a typed target is escaped so it cannot format the reply.
        assert "**Alice** eliminates **\\*\\*\\_\\_loud\\_\\_\\*\\***" in channel.sent[1].content

        await bot._handle_message(
            message(channel, ALICE, "owo hug @bob", message_id=262)
        )
        assert len(channel.sent) == 3
        assert "**Alice** hugs **bob** 🫂" in channel.sent[2].content
        assert media.calls == ["hug", "shoot", "hug"]
        assert llm.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_action_prefix_commands_register_and_unknown_member_gets_hint(tmp_path):
    from types import SimpleNamespace

    from discord.ext import commands

    llm, extractor, channel = StubLLM(), StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/kiss/cmd.gif")

    class FakeContext:
        def __init__(self, message, author=ALICE):
            self.guild = FakeGuild()
            self.channel = channel
            self.author = author
            self.message = message
            self.replies = []

        async def reply(self, content, **kwargs):
            self.replies.append((content, kwargs))

    async def scenario(bot, db):
        cog = ActionCommands(bot)
        await bot.add_cog(cog)
        await bot.add_cog(MemoryCommands(bot))
        await bot.add_cog(SetupCommands(bot))
        await bot.add_cog(AdminCommands(bot))
        assert {"forgetme", "kiss", "kill", "hug", "roast"}.issubset(
            {command.name for command in bot.commands}
        )
        assert {command.name for command in bot.tree.get_commands()} == {
            "forgetme",
            "setup",
            "pull",
            "setai",
        }

        ctx = FakeContext(FakeMessage(250, ALICE, "!kiss <@2>", channel=channel))
        await ActionCommands.kiss_prefix.callback(cog, ctx, BOB)
        assert len(channel.sent) == 1
        assert (
            channel.sent[0].content
            == "**Alice** kisses **Bob** 💋\nhttps://nekos.best/api/v2/kiss/cmd.gif"
        )

        ctx_missing = FakeContext(FakeMessage(251, ALICE, "!hug", channel=channel))
        await ActionCommands.hug_prefix.callback(cog, ctx_missing, None)
        assert len(channel.sent) == 2
        assert channel.sent[1].content == ACTIONS["hug"].missing_target
        assert media.calls == ["kiss"]

        error_ctx = FakeContext(FakeMessage(252, ALICE, "!kill nobody", channel=channel))
        error_ctx.command = SimpleNamespace(name="kill")
        await bot.on_command_error(error_ctx, commands.MemberNotFound("nobody"))
        assert len(error_ctx.replies) == 1
        assert error_ctx.replies[0][0] == ACTIONS["kill"].missing_target
        assert error_ctx.replies[0][1]["mention_author"] is False

        roast_error_ctx = FakeContext(FakeMessage(253, ALICE, "!roast nobody", channel=channel))
        roast_error_ctx.command = SimpleNamespace(name="roast")
        await bot.on_command_error(roast_error_ctx, commands.MemberNotFound("nobody"))
        assert len(roast_error_ctx.replies) == 1
        assert roast_error_ctx.replies[0][0] == ROAST_MISSING_TARGET

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_roast_command_generates_llm_roast_without_memory_extraction(tmp_path):
    llm = StubLLM(reply="bob has the survival instincts of a wet paper bag 💀")
    extractor, channel = StubExtractor(), FakeChannel()
    media = StubActionMedia("https://nekos.best/api/v2/kiss/nope.gif")

    class FakeContext:
        def __init__(self, message):
            self.guild = FakeGuild()
            self.channel = channel
            self.author = ALICE
            self.message = message
            self.replies = []

        async def reply(self, content, **kwargs):
            self.replies.append((content, kwargs))

    async def scenario(bot, db):
        cog = ActionCommands(bot)
        await bot.add_cog(cog)

        ctx = FakeContext(FakeMessage(300, ALICE, "!roast <@2>", channel=channel))
        await ActionCommands.roast_prefix.callback(cog, ctx, BOB)
        assert len(channel.sent) == 1
        assert channel.sent[0].content == (
            "roasting **Bob** 🔥\nbob has the survival instincts of a wet paper bag 💀"
        )
        assert len(llm.calls) == 1
        prompt_text = "\n".join(m["content"] for m in llm.calls[0])
        assert "TARGET: Bob" in prompt_text
        assert "REQUESTED BY: Alice" in prompt_text
        assert "ROAST RULES" in prompt_text
        assert "PRIVATE NOTES" not in prompt_text
        assert llm.kwargs[0]["max_tokens"] <= 320
        assert extractor.calls == []
        assert media.calls == []

        llm.reply = "bob, you are the human equivalent of a loading screen."
        await bot._handle_message(
            message(
                channel,
                ALICE,
                "<@100> roast <@2>",
                message_id=301,
                mentions=[AVIHA, BOB],
            )
        )
        assert len(channel.sent) == 2
        assert channel.sent[1].content == (
            "roasting **Bob** 🔥\nbob, you are the human equivalent of a loading screen."
        )
        assert len(llm.calls) == 2
        assert extractor.calls == []

        llm.reply = "anyone here has the vibes of an npc."
        await bot._handle_message(message(channel, ALICE, "owo roast #anyone", message_id=302))
        assert len(channel.sent) == 3
        assert channel.sent[2].content == (
            "roasting **anyone** 🔥\nanyone here has the vibes of an npc."
        )

        llm.reply = "alice, you asked for this..."
        await bot._handle_message(message(channel, ALICE, "owo roast me", message_id=303))
        assert len(channel.sent) == 4
        assert channel.sent[3].content == "roasting **Alice** 🔥\nalice, you asked for this..."
        self_prompt = "\n".join(m["content"] for m in llm.calls[3])
        assert "asked you to roast them" in self_prompt

        await bot._handle_message(
            message(channel, ALICE, "<@100> roast", message_id=304, mentions=[AVIHA])
        )
        assert len(channel.sent) == 5
        assert channel.sent[4].content == ROAST_MISSING_TARGET
        assert len(llm.calls) == 4

        ctx_missing = FakeContext(FakeMessage(305, ALICE, "!roast", channel=channel))
        await ActionCommands.roast_prefix.callback(cog, ctx_missing, None)
        assert len(channel.sent) == 6
        assert channel.sent[5].content == ROAST_MISSING_TARGET
        assert len(llm.calls) == 4

        assert media.calls == []
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def test_roast_falls_back_when_llm_fails_or_output_is_blocked(tmp_path):
    llm = StubLLM(error=LLMError("provider is down"))
    extractor, channel = StubExtractor(), FakeChannel()
    media = StubActionMedia(None)

    async def scenario(bot, db):
        await bot._handle_message(
            message(channel, ALICE, "owo roast <@2>", message_id=310, mentions=[BOB])
        )
        assert len(channel.sent) == 1
        header, roast = channel.sent[0].content.split("\n", 1)
        assert header == "roasting **Bob** 🔥"
        assert roast in ROAST_FALLBACKS

        llm.error = None
        llm.reply = "bob you fucking suck"
        await bot._handle_message(
            message(channel, ALICE, "owo roast <@2>", message_id=311, mentions=[BOB])
        )
        assert len(channel.sent) == 2
        header, roast = channel.sent[1].content.split("\n", 1)
        assert header == "roasting **Bob** 🔥"
        assert roast in ROAST_FALLBACKS
        assert "fuck" not in channel.sent[1].content
        assert media.calls == []
        assert extractor.calls == []

    run_flow(tmp_path, llm, extractor, scenario, media)


def _setup_interaction(channel, user, guild=None):
    class FakeResponse:
        def __init__(self):
            self.sent = None

        async def send_message(self, content, **kwargs):
            self.sent = (content, kwargs)

    class FakeInteraction:
        def __init__(self):
            self.guild = guild or FakeGuild()
            self.channel = channel
            self.user = user
            self.response = FakeResponse()

    return FakeInteraction()


def test_setup_locks_auto_replies_to_one_channel_and_resets(tmp_path):
    llm, extractor, locked = StubLLM(reply="hi hi hi"), StubExtractor(), FakeChannel(60)
    other = FakeChannel(61)
    admin = FakeUser(
        300,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )

    async def scenario(bot, db):
        cog = SetupCommands(bot)
        await bot.add_cog(cog)

        interaction = _setup_interaction(locked, admin)
        await SetupCommands.setup_slash.callback(
            cog, interaction, channel=locked, outside_mentions=None, reset=False
        )
        content, kwargs = interaction.response.sent
        assert "<#60>" in content
        assert "direct pings outside that channel: off" in content
        assert kwargs["ephemeral"] is True
        settings = db.get_guild_settings(GUILD_ID)
        assert settings.auto_channel_id == 60
        assert settings.outside_mentions is False

        # Any ordinary message in the locked channel gets exactly one reply.
        incoming = message(locked, ALICE, "just talking to myself", message_id=400)
        await bot._handle_message(incoming)
        await bot._handle_message(incoming)  # duplicate event delivery
        await _flush_background(bot)
        assert len(locked.sent) == 1
        assert len(llm.calls) == 1
        prompt_text = "\n".join(m["content"] for m in llm.calls[0])
        assert "typed a message in the channel you watch" in prompt_text
        assert "no ping or direct reply" in prompt_text
        assert extractor.calls[0]["incoming_text"] == "just talking to myself"

        # Ordinary messages and even direct pings elsewhere stay silent.
        await bot._handle_message(message(other, ALICE, "hello", message_id=401))
        await bot._handle_message(
            message(other, ALICE, "<@100> hey", message_id=402, mentions=[AVIHA])
        )
        await bot._handle_message(message(locked, OTHER_BOT, "beep", message_id=403))
        assert other.sent == []
        assert len(locked.sent) == 1
        assert len(llm.calls) == 1

        # Reset unlocks her and restores mention/reply behavior.
        reset_interaction = _setup_interaction(locked, admin)
        await SetupCommands.setup_slash.callback(
            cog, reset_interaction, channel=None, outside_mentions=None, reset=True
        )
        reset_text, _ = reset_interaction.response.sent
        assert "unlocked" in reset_text
        assert db.get_guild_settings(GUILD_ID).auto_channel_id is None

        await bot._handle_message(message(locked, ALICE, "still ordinary", message_id=404))
        assert len(locked.sent) == 1
        llm.reply = "yes i'm still here"
        await bot._handle_message(
            message(locked, ALICE, "<@100> you there?", message_id=405, mentions=[AVIHA])
        )
        assert len(locked.sent) == 2
        assert locked.sent[1].content == "yes i'm still here"

    run_flow(tmp_path, llm, extractor, scenario)


def test_setup_requires_manage_server_and_can_allow_outside_pings(tmp_path):
    llm, extractor, locked = StubLLM(reply="over here?"), StubExtractor(), FakeChannel(60)
    other = FakeChannel(61)
    denied_user = FakeUser(
        301,
        display_name="Denied",
        name="denied",
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )
    admin = FakeUser(
        302,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )

    async def scenario(bot, db):
        cog = SetupCommands(bot)
        await bot.add_cog(cog)

        denied = _setup_interaction(locked, denied_user)
        await SetupCommands.setup_slash.callback(
            cog, denied, channel=locked, outside_mentions=None, reset=False
        )
        denied_text, _ = denied.response.sent
        assert "manage server" in denied_text
        assert db.get_guild_settings(GUILD_ID).auto_channel_id is None

        allowed = _setup_interaction(locked, admin)
        await SetupCommands.setup_slash.callback(
            cog, allowed, channel=locked, outside_mentions=True, reset=False
        )
        settings = db.get_guild_settings(GUILD_ID)
        assert settings.auto_channel_id == 60
        assert settings.outside_mentions is True

        # Direct pings outside still work when explicitly enabled...
        await bot._handle_message(
            message(other, ALICE, "<@100> hey", message_id=410, mentions=[AVIHA])
        )
        assert len(other.sent) == 1
        assert other.sent[0].content == "over here?"

        # ...but ordinary chat outside never does.
        await bot._handle_message(message(other, ALICE, "anyone up", message_id=411))
        assert len(other.sent) == 1

        # Turning outside pings off silences other channels again.
        update = _setup_interaction(locked, admin)
        await SetupCommands.setup_slash.callback(
            cog, update, channel=None, outside_mentions=False, reset=False
        )
        await bot._handle_message(
            message(other, ALICE, "<@100> still there?", message_id=412, mentions=[AVIHA])
        )
        assert len(other.sent) == 1
        assert len(llm.calls) == 1

    run_flow(tmp_path, llm, extractor, scenario)


def test_setup_status_and_channel_allowlist_guard(tmp_path):
    llm, extractor, locked = StubLLM(), StubExtractor(), FakeChannel(60)
    admin = FakeUser(
        303,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )
    env = dict(ENV)
    env["ALLOWED_CHANNEL_IDS"] = "60"
    db = Database(tmp_path / "setup-allowlist.db")

    async def runner():
        settings = Settings.from_env(env)
        bot = AvihaBot(
            settings=settings,
            database=db,
            llm=llm,  # type: ignore[arg-type]
            memory_extractor=extractor,  # type: ignore[arg-type]
            base_system_prompt="You are Aviha.",
        )
        bot._connection.user = AVIHA  # type: ignore[assignment]
        try:
            cog = SetupCommands(bot)
            await bot.add_cog(cog)

            status = _setup_interaction(locked, admin)
            await SetupCommands.setup_slash.callback(
                cog, status, channel=None, outside_mentions=None, reset=False
            )
            status_text, _ = status.response.sent
            assert "not set" in status_text

            blocked_channel = FakeChannel(61)
            blocked = _setup_interaction(blocked_channel, admin)
            await SetupCommands.setup_slash.callback(
                cog, blocked, channel=blocked_channel, outside_mentions=None, reset=False
            )
            blocked_text, _ = blocked.response.sent
            assert "ALLOWED_CHANNEL_IDS" in blocked_text
            assert db.get_guild_settings(GUILD_ID).auto_channel_id is None
        finally:
            await bot.close()

    asyncio.run(runner())


class StubUpdater:
    def __init__(self, status=None, *, check_error=None, pull_error=None, pull_result=None):
        self.status = status or UpdateStatus(
            branch="main",
            upstream="origin/main",
            local_rev="abc1234",
            remote_rev="def5678",
            behind=2,
            dirty=False,
        )
        self.check_error = check_error
        self.pull_error = pull_error
        self.pull_result = pull_result or PullResult(
            output="Fast-forward", local_rev="def5678"
        )
        self.checked = 0
        self.pulled = 0
        self.restarted = 0

    async def check(self):
        self.checked += 1
        if self.check_error is not None:
            raise self.check_error
        return self.status

    async def pull(self):
        self.pulled += 1
        if self.pull_error is not None:
            raise self.pull_error
        return self.pull_result

    def restart(self):
        self.restarted += 1


def _pull_interaction(user, guild=None):
    class FakeFollowup:
        def __init__(self):
            self.sent = []

        async def send(self, content, **kwargs):
            self.sent.append((content, kwargs))

    class FakeResponse:
        def __init__(self):
            self.sent = None
            self.deferred = None

        async def send_message(self, content, **kwargs):
            self.sent = (content, kwargs)

        async def defer(self, **kwargs):
            self.deferred = kwargs

    class FakeInteraction:
        def __init__(self):
            self.guild = guild or FakeGuild()
            self.channel = FakeChannel(60)
            self.user = user
            self.response = FakeResponse()
            self.followup = FakeFollowup()

    return FakeInteraction()


def test_pull_command_checks_pulls_and_restarts(tmp_path):
    llm, extractor = StubLLM(), StubExtractor()
    updater = StubUpdater()
    admin = FakeUser(
        400,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )

    async def scenario(bot, db):
        cog = AdminCommands(bot, updater=updater, restart_delay=0)
        await bot.add_cog(cog)

        interaction = _pull_interaction(admin)
        await AdminCommands.pull_slash.callback(cog, interaction)
        assert interaction.response.deferred == {"ephemeral": True, "thinking": True}
        assert len(interaction.followup.sent) == 1
        content, kwargs = interaction.followup.sent[0]
        assert "pulled 2 update(s) on `main`" in content
        assert "abc1234 -> def5678" in content
        assert "restarting now" in content
        assert kwargs["ephemeral"] is True
        assert updater.checked == 1
        assert updater.pulled == 1
        assert updater.restarted == 1

        # A second check with nothing new reports up-to-date and does not restart.
        updater.status = UpdateStatus(
            branch="main",
            upstream="origin/main",
            local_rev="def5678",
            remote_rev="def5678",
            behind=0,
            dirty=False,
        )
        second = _pull_interaction(admin)
        await AdminCommands.pull_slash.callback(cog, second)
        second_text, _ = second.followup.sent[0]
        assert "already up to date" in second_text
        assert updater.pulled == 1
        assert updater.restarted == 1

    run_flow(tmp_path, llm, extractor, scenario)


def test_pull_command_refuses_dirty_tree_and_reports_errors(tmp_path):
    llm, extractor = StubLLM(), StubExtractor()
    admin = FakeUser(
        401,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )
    denied = FakeUser(
        402,
        display_name="Denied",
        name="denied",
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )
    dirty_updater = StubUpdater(
        status=UpdateStatus(
            branch="main",
            upstream="origin/main",
            local_rev="abc1234",
            remote_rev="def5678",
            behind=1,
            dirty=True,
        )
    )
    failing_check = StubUpdater(check_error=UpdateError("github is down"))
    failing_pull = StubUpdater(pull_error=UpdateError("non-fast-forward"))

    async def scenario(bot, db):
        cog = AdminCommands(bot, updater=dirty_updater, restart_delay=0)
        await bot.add_cog(cog)
        dirty_interaction = _pull_interaction(admin)
        await AdminCommands.pull_slash.callback(cog, dirty_interaction)
        dirty_text, _ = dirty_interaction.followup.sent[0]
        assert "local changes" in dirty_text
        assert dirty_updater.pulled == 0
        assert dirty_updater.restarted == 0

        denied_interaction = _pull_interaction(denied)
        await AdminCommands.pull_slash.callback(cog, denied_interaction)
        denied_text, denied_kwargs = denied_interaction.response.sent
        assert "manage server" in denied_text
        assert denied_kwargs["ephemeral"] is True
        assert denied_interaction.response.deferred is None
        assert denied_interaction.followup.sent == []

        cog.updater = failing_check
        check_interaction = _pull_interaction(admin)
        await AdminCommands.pull_slash.callback(cog, check_interaction)
        check_text, _ = check_interaction.followup.sent[0]
        assert "couldn't check for updates" in check_text
        assert "github is down" in check_text
        assert failing_check.restarted == 0

        cog.updater = failing_pull
        pull_interaction = _pull_interaction(admin)
        await AdminCommands.pull_slash.callback(cog, pull_interaction)
        pull_text, _ = pull_interaction.followup.sent[0]
        assert "pull failed" in pull_text
        assert "non-fast-forward" in pull_text
        assert failing_pull.restarted == 0

    run_flow(tmp_path, llm, extractor, scenario)


def _env_values(path):
    return dict(
        line.split("=", 1)
        for line in path.read_text(encoding="utf-8").splitlines()
        if "=" in line and not line.lstrip().startswith("#")
    )


def test_setai_updates_env_without_leaking_key_and_restarts(tmp_path):
    llm, extractor = StubLLM(), StubExtractor()
    updater = StubUpdater()
    secret = "sk-or-v1-super-secret-test-key"
    admin = FakeUser(
        410,
        display_name="Admin",
        name="admin",
        guild_permissions=SimpleNamespace(manage_guild=True, administrator=False),
    )
    denied = FakeUser(
        411,
        display_name="Denied",
        name="denied",
        guild_permissions=SimpleNamespace(manage_guild=False, administrator=False),
    )

    async def scenario(bot, db):
        env_path = tmp_path / ".env"
        env_path.write_text(
            "DISCORD_TOKEN=keep-me\nLLM_API_KEY=old-key\nLLM_MODEL=old-model\n",
            encoding="utf-8",
        )
        cog = AdminCommands(
            bot, updater=updater, restart_delay=0, env_path=env_path
        )
        await bot.add_cog(cog)

        denied_interaction = _pull_interaction(denied)
        await AdminCommands.setai_slash.callback(
            cog, denied_interaction, key=secret
        )
        denied_text, denied_kwargs = denied_interaction.response.sent
        assert "manage server" in denied_text
        assert secret not in denied_text
        assert denied_kwargs["ephemeral"] is True
        assert denied_interaction.response.deferred is None
        assert updater.restarted == 0
        assert _env_values(env_path)["LLM_API_KEY"] == "old-key"

        interaction = _pull_interaction(admin)
        await AdminCommands.setai_slash.callback(cog, interaction, key=secret)
        assert interaction.response.deferred == {"ephemeral": True, "thinking": True}
        content, kwargs = interaction.followup.sent[0]
        assert "ai settings saved" in content
        assert "prime-intellect/intellect-4:free" in content
        assert secret not in content
        assert kwargs["ephemeral"] is True
        assert updater.restarted == 1

        values = _env_values(env_path)
        assert values["DISCORD_TOKEN"] == "keep-me"
        assert values["LLM_API_KEY"] == secret
        assert values["LLM_API_BASE"] == "https://openrouter.ai/api/v1"
        assert values["LLM_MODEL"] == "prime-intellect/intellect-4:free"
        assert values["LLM_MODEL_FALLBACKS"] == (
            "nvidia/nemotron-3-ultra-550b-a55b:free,"
            "recursive/flint-v1.1:free,"
            "nvidia/nemotron-3.5-super-vl:free"
        )
        assert values["MEMORY_EXTRACTION_MODEL"] == "prime-intellect/intellect-4:free"

        before = env_path.read_text(encoding="utf-8")
        bad = _pull_interaction(admin)
        bad_secret = "sk-or-v1-bad\nLEAK=1"
        await AdminCommands.setai_slash.callback(cog, bad, key=bad_secret)
        bad_text, _ = bad.followup.sent[0]
        assert "couldn't update ai settings" in bad_text
        assert "sk-or-v1-bad" not in bad_text
        assert env_path.read_text(encoding="utf-8") == before
        assert updater.restarted == 1

    run_flow(tmp_path, llm, extractor, scenario)
