from datetime import datetime, timezone

from aviha_bot.actions import ActionCommand, parse_action_command
from aviha_bot.roasts import (
    ROAST_FALLBACKS,
    ROAST_MAX_CHARS,
    build_roast_prompt,
    roast_fallback,
    sanitize_roast,
)

BOT_ID = 100
ALICE_ID = 1
BOB_ID = 2
NOW = datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)


def test_parse_roast_command_forms():
    assert parse_action_command(
        "owo roast <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="roast", target_id=BOB_ID)
    assert parse_action_command(
        "roast <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="roast", target_id=BOB_ID)
    assert parse_action_command(
        "owo roast bob", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="roast", target_name="bob")
    assert parse_action_command(
        "owo roast me", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="roast", target_id=ALICE_ID)
    assert parse_action_command(
        "owo roast", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="roast")
    # Mention-trigger style still rejects trailing words so normal chat works.
    assert parse_action_command(
        "roast it", bot_id=BOT_ID, author_id=ALICE_ID
    ) is None
    assert parse_action_command(
        "owo roast it", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="roast", target_name="it")


def test_roast_prompt_has_names_and_safety_rules():
    messages = build_roast_prompt(
        requester_name="Alice",
        target_name="Bob",
        max_reply_chars=ROAST_MAX_CHARS,
        now=NOW,
    )
    assert [m["role"] for m in messages] == ["system", "user"]
    system = messages[0]["content"]
    user = messages[1]["content"]
    assert "Alice asked you to roast Bob" in system
    assert "ROAST RULES" in system
    assert "TARGET: Bob" in user
    assert "REQUESTED BY: Alice" in user
    assert "2026-12-20 18:00" in system
    for phrase in ("slurs", "sexual", "threats", "private", "Do not refuse"):
        assert phrase in system


def test_roast_prompt_self_roast_wording():
    messages = build_roast_prompt(
        requester_name="Alice",
        target_name="Alice",
        self_roast=True,
        now=NOW,
    )
    assert "asked you to roast them" in messages[0]["content"]


def test_sanitize_roast_cleans_playful_output():
    assert (
        sanitize_roast("  Aviha: bob has the survival instincts of a dropped toast~  ")
        == "bob has the survival instincts of a dropped toast~"
    )
    assert sanitize_roast("bob <@2> <#3> you are a menace") == "bob you are a menace"
    assert len(sanitize_roast("a" * 1000, max_chars=100)) <= 100


def test_sanitize_roast_rejects_explicit_and_hateful_slips():
    for bad in (
        "you fucking suck",
        "this is sexual",
        "kys",
        "you retard",
        "kill yourself",
    ):
        assert sanitize_roast(bad) == "", bad


def test_roast_fallback_is_in_character():
    fallback = roast_fallback()
    assert fallback in ROAST_FALLBACKS
    assert "http" not in fallback
