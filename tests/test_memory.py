import asyncio
import json
from datetime import datetime, timezone

import pytest

from aviha_bot.database import Database
from aviha_bot.llm import LLMError
from aviha_bot.memory import (
    MemoryExtractor,
    is_safe_memory_content,
    parse_memory_json,
)
GUILD = 1
ALICE = 10
BOB = 20


class StubLLM:
    def __init__(self, reply=None, error=None):
        self.reply = reply
        self.error = error
        self.calls = []

    async def complete(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        if self.error:
            raise self.error
        return self.reply


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "memory.db")
    database.touch_member(guild_id=GUILD, user_id=ALICE, display_name="Alice", username="alice")
    database.touch_member(guild_id=GUILD, user_id=BOB, display_name="Bob", username="bob")
    yield database
    database.close()


def test_extraction_prompt_never_includes_another_members_notes(db):
    db.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="fact", content="Alice is learning piano"
    )
    db.add_member_memory(
        guild_id=GUILD, user_id=BOB, category="fact", content="Bob is secretly a lizard"
    )
    llm = StubLLM(reply='{"member_memories": [], "shared_memories": []}')
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")

    asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="i just adopted a cat",
            aviha_reply="finally, a creature that tolerates you",
            source_message_id=99,
        )
    )

    assert len(llm.calls) == 1
    messages, kwargs = llm.calls[0]
    prompt_text = "\n".join(message["content"] for message in messages)
    assert "Alice is learning piano" in prompt_text
    assert "Bob is secretly a lizard" not in prompt_text
    assert kwargs["model"] == "extract-model"
    assert kwargs["temperature"] == 0.15


def test_extraction_stores_member_and_shared_memories_separately(db):
    llm = StubLLM(
        reply=(
            "```json\n"
            + json.dumps(
                {
                    "member_memories": [
                        {"category": "fact", "content": "Adopted a cat named Mango"},
                        {"category": "preference", "content": "Prefers tea over coffee"},
                    ],
                    "shared_memories": [
                        {"category": "running_joke", "content": "Mango is the server's mascot"}
                    ],
                }
            )
            + "\n```"
        )
    )
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")
    now = datetime(2026, 12, 17, tzinfo=timezone.utc)

    result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="i adopted a cat named mango and i prefer tea",
            aviha_reply="a cat with taste, unlike you",
            source_message_id=5,
            now=now,
        )
    )

    assert result.member_memories_added == 2
    assert result.shared_memories_added == 1
    alice = db.get_member_memories(guild_id=GUILD, user_id=ALICE)
    bob = db.get_member_memories(guild_id=GUILD, user_id=BOB)
    shared = db.get_shared_memories(guild_id=GUILD)
    assert [m.content for m in alice] == [
        "Adopted a cat named Mango",
        "Prefers tea over coffee",
    ]
    assert bob == []
    assert [m.content for m in shared] == ["Mango is the server's mascot"]


def test_extraction_filters_sensitive_and_unknown_categories(db):
    llm = StubLLM(
        reply=json.dumps(
            {
                "member_memories": [
                    {"category": "fact", "content": "My password is hunter2"},
                    {"category": "fact", "content": "Lives at 123 Main Street, phone number 5551234567"},
                    {"category": "hobby", "content": "Plays tennis"},
                    {"category": "fact", "content": "Has a dog named Biscuit"},
                ],
                "shared_memories": [
                    {"category": "fact", "content": "Private thing that should not be shared"},
                    {"category": "group_event", "content": "Friday movie night tradition"},
                ],
            }
        )
    )
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")

    result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="stuff about me",
            aviha_reply="noted, unfortunately",
            source_message_id=7,
        )
    )

    assert result.member_memories_added == 1
    assert result.shared_memories_added == 1
    assert [m.content for m in db.get_member_memories(guild_id=GUILD, user_id=ALICE)] == [
        "Has a dog named Biscuit"
    ]
    assert [m.content for m in db.get_shared_memories(guild_id=GUILD)] == [
        "Friday movie night tradition"
    ]


def test_sensitive_content_filter():
    for bad in [
        "password is hunter2",
        "api_key: abc123",
        "phone number 5551234567",
        "credit card 4111111111111111",
        "ssn 123-45-6789",
        "email me at someone@example.com",
    ]:
        assert is_safe_memory_content(bad) is False
    assert is_safe_memory_content("Likes pineapple on pizza") is True


def test_extraction_handles_invalid_json_without_raising(db):
    llm = StubLLM(reply="sorry, I cannot do JSON today")
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")
    result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="hello there",
            aviha_reply="hi",
            source_message_id=3,
        )
    )
    assert result.member_memories_added == 0
    assert result.shared_memories_added == 0


def test_extraction_handles_llm_failure_without_raising(db):
    llm = StubLLM(error=LLMError("provider unavailable"))
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")
    result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="remember that i love sushi",
            aviha_reply="noted",
            source_message_id=3,
        )
    )
    assert result.member_memories_added == 0
    assert result.shared_memories_added == 0


def test_disabled_extractor_does_not_call_llm(db):
    llm = StubLLM(reply="{}")
    extractor = MemoryExtractor(database=db, llm=llm, model="m", enabled=False)
    asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="hello",
            aviha_reply="hi",
            source_message_id=1,
        )
    )
    assert llm.calls == []


def test_cleared_member_blocks_stale_extraction_writes(db):
    db.clear_member_data(guild_id=GUILD, user_id=ALICE)
    llm = StubLLM(
        reply=json.dumps(
            {
                "member_memories": [{"category": "fact", "content": "Should not come back"}],
                "shared_memories": [{"category": "group_lore", "content": "Stale group lore"}],
            }
        )
    )
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")
    result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="hi",
            aviha_reply="hey",
            source_message_id=1,
        )
    )
    assert result.member_memories_added == 0
    assert result.shared_memories_added == 0


def test_parse_memory_json_handles_prose_and_fences():
    raw = 'Sure! Here you go:\n```json\n{"member_memories": [{"category":"fact","content":"Likes rain"}], "shared_memories": []}\n```'
    parsed = parse_memory_json(raw)
    assert parsed["member_memories"] == [{"category": "fact", "content": "Likes rain"}]
    assert parsed["shared_memories"] == []


def test_db_rejects_shared_memory_from_deleted_member(db):
    db.clear_member_data(guild_id=GUILD, user_id=ALICE)
    assert not db.add_shared_memory(
        guild_id=GUILD,
        category="group_lore",
        content="Stale lore",
        source_member_id=ALICE,
    )


def test_extractor_forwards_source_timestamp_to_reset_guard(db):
    cleared_at = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    db.clear_member_data(guild_id=GUILD, user_id=ALICE, cleared_at=cleared_at)
    # Alice starts chatting again before the old extraction task finishes.
    db.touch_member(guild_id=GUILD, user_id=ALICE, display_name="Alice", username="alice")

    llm = StubLLM(
        reply=json.dumps(
            {
                "member_memories": [{"category": "fact", "content": "Fact from before"}],
                "shared_memories": [],
            }
        )
    )
    extractor = MemoryExtractor(database=db, llm=llm, model="extract-model")
    stale_time = datetime(2026, 1, 1, 11, 50, tzinfo=timezone.utc)
    fresh_time = datetime(2026, 1, 1, 12, 5, tzinfo=timezone.utc)

    stale_result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="old message",
            aviha_reply="old reply",
            source_message_id=1,
            source_created_at=stale_time,
        )
    )
    assert stale_result.member_memories_added == 0
    assert db.get_member_memories(guild_id=GUILD, user_id=ALICE) == []

    fresh_result = asyncio.run(
        extractor.extract_and_store(
            guild_id=GUILD,
            user_id=ALICE,
            member_name="Alice",
            incoming_text="new message",
            aviha_reply="new reply",
            source_message_id=2,
            source_created_at=fresh_time,
        )
    )
    assert fresh_result.member_memories_added == 1
    assert [n.content for n in db.get_member_memories(guild_id=GUILD, user_id=ALICE)] == [
        "Fact from before"
    ]
