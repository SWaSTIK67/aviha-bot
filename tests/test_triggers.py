from dataclasses import dataclass, field
from types import SimpleNamespace

from aviha_bot.triggers import (
    bot_is_mentioned,
    detect_trigger,
    strip_bot_mentions,
)


@dataclass
class FakeUser:
    id: int
    bot: bool = False


@dataclass
class FakeReference:
    message_id: int


@dataclass
class FakeMessage:
    author: FakeUser
    content: str = ""
    mentions: list[FakeUser] = field(default_factory=list)
    guild: object | None = field(default_factory=object)
    reference: FakeReference | None = None
    message_id: int = 0
    channel: object | None = field(default_factory=lambda: SimpleNamespace(id=50))


AVIHA = FakeUser(100, bot=True)
ALICE = FakeUser(1)
BOB = FakeUser(2)
OTHER_BOT = FakeUser(200, bot=True)
DM = None
AUTO_CHANNEL_ID = 50


def msg(
    author=ALICE,
    content="",
    mentions=None,
    guild=object(),
    reference=None,
    message_id=999,
    channel=None,
):
    return FakeMessage(
        author=author,
        content=content,
        mentions=mentions or [],
        guild=guild,
        reference=reference,
        channel=SimpleNamespace(id=50) if channel is None else channel,
    )


def referenced(author=AVIHA, content="what's up"):
    return FakeMessage(author=author, content=content, message_id=500)


def test_direct_mention_triggers():
    decision = detect_trigger(msg(content="<@100> hey aviha", mentions=[AVIHA]), AVIHA)
    assert decision.should_respond is True
    assert decision.via_mention is True
    assert decision.via_reply is False


def test_raw_mention_fallback_triggers_even_if_mentions_list_is_empty():
    assert bot_is_mentioned(msg(content="hello <@!100>"), AVIHA) is True
    decision = detect_trigger(msg(content="hello <@!100>"), AVIHA)
    assert decision.should_respond is True
    assert decision.via_mention is True


def test_direct_reply_to_aviha_triggers():
    message = msg(content="you wish", reference=FakeReference(500))
    decision = detect_trigger(message, AVIHA, referenced(AVIHA))
    assert decision.should_respond is True
    assert decision.via_reply is True
    assert decision.via_mention is False


def test_mention_and_reply_produce_one_combined_decision():
    message = msg(content="<@100> rude", mentions=[AVIHA], reference=FakeReference(500))
    decision = detect_trigger(message, AVIHA, referenced(AVIHA))
    assert decision.should_respond is True
    assert decision.via_mention is True
    assert decision.via_reply is True
    assert decision.reason == "mentioned and replied"


def test_ordinary_message_never_triggers():
    decision = detect_trigger(msg(content="hey bob what's up"), AVIHA)
    assert decision.should_respond is False
    assert decision.reason == "none"


def test_message_between_other_members_never_triggers():
    message = msg(content="alice said something", mentions=[BOB])
    decision = detect_trigger(message, AVIHA)
    assert decision.should_respond is False


def test_reply_to_another_member_never_triggers():
    message = msg(content="yeah true", reference=FakeReference(600))
    decision = detect_trigger(message, AVIHA, referenced(BOB))
    assert decision.should_respond is False


def test_reply_to_another_bot_never_triggers():
    message = msg(content="good bot", reference=FakeReference(600))
    decision = detect_trigger(message, AVIHA, referenced(OTHER_BOT))
    assert decision.should_respond is False


def test_unresolved_reply_does_not_trigger():
    message = msg(content="what do you mean", reference=FakeReference(500))
    decision = detect_trigger(message, AVIHA, None)
    assert decision.should_respond is False


def test_reference_without_actual_discord_reply_does_not_trigger():
    # A referenced object alone is not enough; Discord's reply field must be present.
    decision = detect_trigger(msg(content="something"), AVIHA, referenced(AVIHA))
    assert decision.should_respond is False


def test_aviha_never_replies_to_herself():
    message = msg(author=AVIHA, content="<@100> talking to myself", mentions=[AVIHA])
    decision = detect_trigger(message, AVIHA)
    assert decision.should_respond is False


def test_other_bot_messages_are_ignored_even_with_mention():
    message = msg(author=OTHER_BOT, content="<@100> automated ping", mentions=[AVIHA])
    decision = detect_trigger(message, AVIHA)
    assert decision.should_respond is False


def test_direct_messages_are_ignored():
    message = msg(content="<@100> hello in dms", mentions=[AVIHA], guild=DM)
    decision = detect_trigger(message, AVIHA)
    assert decision.should_respond is False


def test_strip_bot_mentions_removes_only_aviha_mention():
    text = strip_bot_mentions("  <@100>  hey <@!100> what's up  ", AVIHA)
    assert text == "hey what's up"


def test_ordinary_message_in_auto_channel_triggers():
    decision = detect_trigger(
        msg(content="anyone want pizza", channel=SimpleNamespace(id=AUTO_CHANNEL_ID)),
        AVIHA,
        auto_channel_id=AUTO_CHANNEL_ID,
        outside_mentions=False,
    )
    assert decision.should_respond is True
    assert decision.via_auto_channel is True
    assert decision.via_mention is False
    assert decision.via_reply is False
    assert decision.reason == "auto channel"


def test_auto_channel_silences_other_channels_when_outside_mentions_off():
    ordinary = msg(content="hello", channel=SimpleNamespace(id=51))
    mention = msg(
        content="<@100> hi", mentions=[AVIHA], channel=SimpleNamespace(id=51)
    )
    for message in (ordinary, mention):
        decision = detect_trigger(
            message,
            AVIHA,
            auto_channel_id=AUTO_CHANNEL_ID,
            outside_mentions=False,
        )
        assert decision.should_respond is False
        assert decision.via_auto_channel is False


def test_auto_channel_can_still_allow_direct_pings_outside():
    ordinary = detect_trigger(
        msg(content="hello", channel=SimpleNamespace(id=51)),
        AVIHA,
        auto_channel_id=AUTO_CHANNEL_ID,
        outside_mentions=True,
    )
    assert ordinary.should_respond is False

    mention = detect_trigger(
        msg(content="<@100> hi", mentions=[AVIHA], channel=SimpleNamespace(id=51)),
        AVIHA,
        auto_channel_id=AUTO_CHANNEL_ID,
        outside_mentions=True,
    )
    assert mention.should_respond is True
    assert mention.via_mention is True
    assert mention.via_auto_channel is False


def test_auto_channel_mention_keeps_both_flags():
    decision = detect_trigger(
        msg(
            content="<@100> hey",
            mentions=[AVIHA],
            channel=SimpleNamespace(id=AUTO_CHANNEL_ID),
        ),
        AVIHA,
        auto_channel_id=AUTO_CHANNEL_ID,
        outside_mentions=False,
    )
    assert decision.should_respond is True
    assert decision.via_auto_channel is True
    assert decision.via_mention is True
    assert decision.reason == "mentioned and auto channel"


def test_auto_channel_ignores_bots_and_dms():
    bot_message = msg(
        author=OTHER_BOT,
        content="automated",
        channel=SimpleNamespace(id=AUTO_CHANNEL_ID),
    )
    dm_message = msg(
        content="hello",
        guild=DM,
        channel=SimpleNamespace(id=AUTO_CHANNEL_ID),
    )
    for message in (bot_message, dm_message):
        decision = detect_trigger(
            message,
            AVIHA,
            auto_channel_id=AUTO_CHANNEL_ID,
            outside_mentions=False,
        )
        assert decision.should_respond is False
