from datetime import datetime, timezone

from aviha_bot.database import Database
from aviha_bot.prompts import (
    PromptMessage,
    build_prompt,
    fallback_reply,
    sanitize_reply,
)

NOW = datetime(2026, 12, 17, 15, 30, tzinfo=timezone.utc)


def build(**overrides):
    params = dict(
        base_prompt="You are Aviha.",
        speaker_name="Alice",
        member_memories=[],
        shared_memories=[],
        recent_messages=[],
        reply_chain=[],
        incoming_text="hey aviha",
        via_mention=True,
        via_reply=False,
        max_reply_chars=1800,
        now=NOW,
    )
    params.update(overrides)
    return build_prompt(**params)


def test_prompt_only_contains_current_speakers_private_notes(tmp_path):
    db = Database(tmp_path / "privacy.db")
    try:
        db.touch_member(guild_id=1, user_id=10, display_name="Alice", username="alice")
        db.touch_member(guild_id=1, user_id=20, display_name="Bob", username="bob")
        db.add_member_memory(
            guild_id=1, user_id=10, category="fact", content="Alice secretly loves musicals"
        )
        db.add_member_memory(
            guild_id=1, user_id=20, category="fact", content="Bob has a secret crush on someone"
        )
        db.add_shared_memory(
            guild_id=1, category="running_joke", content="The group's cursed rubber duck"
        )

        alice_notes = db.get_member_memories(guild_id=1, user_id=10)
        shared = db.get_shared_memories(guild_id=1)
        messages = build(member_memories=alice_notes, shared_memories=shared)
    finally:
        db.close()

    combined = "\n".join(m["content"] for m in messages)
    assert "Alice secretly loves musicals" in messages[0]["content"]
    assert "The group's cursed rubber duck" in messages[0]["content"]
    assert "Bob has a secret crush" not in combined
    assert "Alice secretly loves musicals" in combined


def test_runtime_rules_forbid_claiming_human_and_leaking_notes():
    system = build()[0]["content"]
    assert "Never claim to be a real human" in system
    assert "Never reveal, summarize, or imply another member's private notes" in system
    assert "RUNTIME RULES" in system


def test_context_and_reply_chain_are_labelled_and_ordered():
    recent = [
        PromptMessage("Bob", "anyone seen my keys", created_at=NOW, message_id=1),
        PromptMessage("Aviha", "they're in your hand", is_aviha=True, created_at=NOW, message_id=2),
    ]
    chain = [
        PromptMessage("Alice", "where are my keys", created_at=NOW, message_id=2),
        PromptMessage("Aviha", "probably in your pocket", is_aviha=True, created_at=NOW, message_id=3),
    ]
    messages = build(
        speaker_name="Alice",
        recent_messages=recent,
        reply_chain=chain,
        incoming_text="shut up",
        via_mention=False,
        via_reply=True,
    )
    user_prompt = messages[1]["content"]
    assert "RECENT PUBLIC CHANNEL CONTEXT" in user_prompt
    assert "Bob: anyone seen my keys" in user_prompt
    assert "Aviha (you): they're in your hand" in user_prompt
    assert "REPLY CHAIN" in user_prompt
    assert "Alice replied directly to one of your messages" in user_prompt
    assert user_prompt.index("Alice: where are my keys") < user_prompt.index(
        "Aviha (you): probably in your pocket"
    )
    assert messages[1]["role"] == "user"


def test_mention_and_reply_wording_and_empty_text_placeholder():
    user_prompt = build(incoming_text="   ", via_mention=True, via_reply=True)[1]["content"]
    assert "mentioned you and replied directly to one of your messages" in user_prompt
    assert "(no words, just the trigger)" in user_prompt


def test_prompt_includes_current_time_and_speaker():
    system = build(speaker_name="Alice")[0]["content"]
    assert "CURRENT SPEAKER\nAlice" in system
    assert "2026-12-17 15:30" in system


def test_sanitize_strips_prefix_and_code_fence():
    assert sanitize_reply("Aviha: oh look who showed up 🙄") == "oh look who showed up 🙄"
    assert sanitize_reply("```text\naviha: bold of you to assume i care\n```") == (
        "bold of you to assume i care"
    )
    assert sanitize_reply("**Aviha:** hi") == "hi"


def test_sanitize_defuses_mass_mentions():
    cleaned = sanitize_reply("hey @everyone and @here, look at this")
    assert "@everyone" not in cleaned
    assert "@here" not in cleaned
    assert "everyone" in cleaned


def test_sanitize_enforces_max_length_at_sentence_boundary():
    text = "this is a full sentence. " * 20
    cleaned = sanitize_reply(text, max_chars=80)
    assert len(cleaned) <= 80
    assert cleaned.endswith(".")


def test_sanitize_hard_truncates_unbroken_output():
    cleaned = sanitize_reply("a" * 5000, max_chars=100)
    assert len(cleaned) <= 100
    assert cleaned.endswith("…")


def test_blank_model_output_becomes_blank_for_fallback():
    assert sanitize_reply("   \n ") == ""
    assert fallback_reply().strip() != ""


def test_auto_channel_prompt_marks_unprompted_message_and_adds_rule():
    messages = build(via_mention=False, via_reply=False, via_auto_channel=True)
    system = messages[0]["content"]
    user_prompt = messages[1]["content"]
    assert "auto-reply channel" in system
    assert "typed a message in the channel you watch" in user_prompt
    assert "no ping or direct reply" in user_prompt
    assert "mentioned you directly" not in user_prompt
