from datetime import datetime, timezone

import pytest

from aviha_bot.database import Database


GUILD = 10
ALICE = 1
BOB = 2


@pytest.fixture()
def db(tmp_path):
    database = Database(tmp_path / "aviha-test.db")
    yield database
    database.close()


def add_member(database, user_id, name):
    database.touch_member(
        guild_id=GUILD,
        user_id=user_id,
        display_name=name,
        username=name.lower(),
    )


def test_individual_memories_are_isolated_per_member(db):
    add_member(db, ALICE, "Alice")
    add_member(db, BOB, "Bob")

    assert db.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="preference", content="Likes pineapple pizza"
    )
    assert db.add_member_memory(
        guild_id=GUILD, user_id=BOB, category="preference", content="Hates pineapple pizza"
    )

    alice_notes = db.get_member_memories(guild_id=GUILD, user_id=ALICE)
    bob_notes = db.get_member_memories(guild_id=GUILD, user_id=BOB)

    assert [note.content for note in alice_notes] == ["Likes pineapple pizza"]
    assert [note.content for note in bob_notes] == ["Hates pineapple pizza"]


def test_memories_persist_across_database_reopen(tmp_path):
    path = tmp_path / "persistent.db"
    first = Database(path)
    add_member(first, ALICE, "Alice")
    first.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="fact", content="Has a cat named Mango"
    )
    first.add_shared_memory(
        guild_id=GUILD, category="running_joke", content="Tuesday is soup night"
    )
    first.close()

    second = Database(path)
    try:
        notes = second.get_member_memories(guild_id=GUILD, user_id=ALICE)
        shared = second.get_shared_memories(guild_id=GUILD)
        assert [n.content for n in notes] == ["Has a cat named Mango"]
        assert [n.content for n in shared] == ["Tuesday is soup night"]
    finally:
        second.close()


def test_shared_memory_is_separate_from_individual_memory(db):
    add_member(db, ALICE, "Alice")
    db.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="fact", content="Alice is learning guitar"
    )
    db.add_shared_memory(
        guild_id=GUILD, category="group_lore", content="The group's movie night ended in a power cut"
    )

    assert [n.content for n in db.get_member_memories(guild_id=GUILD, user_id=ALICE)] == [
        "Alice is learning guitar"
    ]
    shared = db.get_shared_memories(guild_id=GUILD)
    assert [n.content for n in shared] == ["The group's movie night ended in a power cut"]


def test_member_memory_requires_member_profile(db):
    assert (
        db.add_member_memory(
            guild_id=GUILD, user_id=ALICE, category="fact", content="This should not attach"
        )
        is False
    )
    assert db.get_member_memories(guild_id=GUILD, user_id=ALICE) == []


def test_duplicate_memories_are_ignored_case_insensitively(db):
    add_member(db, ALICE, "Alice")
    assert db.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="fact", content="Loves spicy food"
    )
    assert not db.add_member_memory(
        guild_id=GUILD, user_id=ALICE, category="preference", content="loves spicy food"
    )
    assert len(db.get_member_memories(guild_id=GUILD, user_id=ALICE)) == 1


def test_clear_member_memory_only_clears_that_member(db):
    add_member(db, ALICE, "Alice")
    add_member(db, BOB, "Bob")
    db.add_member_memory(guild_id=GUILD, user_id=ALICE, category="fact", content="Alice fact")
    db.add_member_memory(guild_id=GUILD, user_id=BOB, category="fact", content="Bob fact")
    db.add_shared_memory(guild_id=GUILD, category="group_lore", content="Shared lore")

    db.log_message(
        message_id=101,
        guild_id=GUILD,
        channel_id=50,
        author_id=ALICE,
        author_name="Alice",
        is_bot=False,
        content="alice message",
        created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    db.log_message(
        message_id=102,
        guild_id=GUILD,
        channel_id=50,
        author_id=BOB,
        author_name="Bob",
        is_bot=False,
        content="bob message",
        created_at=datetime(2026, 1, 1, 0, 1, tzinfo=timezone.utc),
    )
    db.log_message(
        message_id=103,
        guild_id=GUILD,
        channel_id=50,
        author_id=999,
        author_name="Aviha",
        is_bot=True,
        content="aviha reply to alice",
        created_at=datetime(2026, 1, 1, 0, 2, tzinfo=timezone.utc),
        reply_to_id=101,
    )

    result = db.clear_member_data(guild_id=GUILD, user_id=ALICE)

    assert result.member_memories == 1
    assert result.members == 1
    assert result.messages == 1
    assert result.bot_replies == 1
    assert db.get_member_memories(guild_id=GUILD, user_id=ALICE) == []
    assert db.get_member_memories(guild_id=GUILD, user_id=BOB)[0].content == "Bob fact"
    assert db.get_shared_memories(guild_id=GUILD)[0].content == "Shared lore"
    remaining = db.recent_channel_messages(guild_id=GUILD, channel_id=50, limit=20)
    assert [m.content for m in remaining] == ["bob message"]


def test_clear_unknown_member_reports_nothing_cleared(db):
    result = db.clear_member_data(guild_id=GUILD, user_id=123456)
    assert result.total == 0


def test_claim_message_allows_exactly_one_response(db):
    assert db.claim_message(777) is True
    assert db.claim_message(777) is False
    assert db.is_processed(777) is True
    assert db.is_processed(778) is False


def test_recent_channel_messages_are_scoped_and_chronological(db):
    for message_id, channel_id, content in [
        (10, 1, "one"),
        (11, 1, "two"),
        (12, 2, "other channel"),
        (13, 1, "three"),
    ]:
        db.log_message(
            message_id=message_id,
            guild_id=GUILD,
            channel_id=channel_id,
            author_id=ALICE,
            author_name="Alice",
            is_bot=False,
            content=content,
        )
    records = db.recent_channel_messages(
        guild_id=GUILD, channel_id=1, before_message_id=13, limit=10
    )
    assert [record.content for record in records] == ["one", "two"]


def test_stale_extraction_from_before_clear_is_blocked_even_after_member_returns(db):
    add_member(db, ALICE, "Alice")
    cleared_at = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    db.clear_member_data(guild_id=GUILD, user_id=ALICE, cleared_at=cleared_at)
    add_member(db, ALICE, "Alice")  # a new message arrives after the clear

    stale = datetime(2026, 1, 1, 11, 59, tzinfo=timezone.utc)
    fresh = datetime(2026, 1, 1, 12, 1, tzinfo=timezone.utc)

    assert not db.add_member_memory(
        guild_id=GUILD,
        user_id=ALICE,
        category="fact",
        content="Stale private fact",
        source_created_at=stale,
    )
    assert not db.add_shared_memory(
        guild_id=GUILD,
        category="group_lore",
        content="Stale shared lore",
        source_member_id=ALICE,
        source_created_at=stale,
    )
    assert db.add_member_memory(
        guild_id=GUILD,
        user_id=ALICE,
        category="fact",
        content="Fresh private fact",
        source_created_at=fresh,
    )
    assert db.add_shared_memory(
        guild_id=GUILD,
        category="group_lore",
        content="Fresh shared lore",
        source_member_id=ALICE,
        source_created_at=fresh,
    )
    assert [n.content for n in db.get_member_memories(guild_id=GUILD, user_id=ALICE)] == [
        "Fresh private fact"
    ]
    assert [n.content for n in db.get_shared_memories(guild_id=GUILD)] == ["Fresh shared lore"]


def test_guild_auto_channel_persists_and_can_be_reset(tmp_path):
    path = tmp_path / "settings.db"
    first = Database(path)
    try:
        default = first.get_guild_settings(GUILD)
        assert default.guild_id == GUILD
        assert default.auto_channel_id is None
        assert default.outside_mentions is False
        assert default.updated_at is None

        saved = first.set_guild_auto_channel(guild_id=GUILD, channel_id=1234)
        assert saved.auto_channel_id == 1234
        assert saved.outside_mentions is False
        assert saved.updated_at is not None
    finally:
        first.close()

    second = Database(path)
    try:
        reopened = second.get_guild_settings(GUILD)
        assert reopened.auto_channel_id == 1234
        assert reopened.outside_mentions is False

        updated = second.set_guild_outside_mentions(guild_id=GUILD, enabled=True)
        assert updated.auto_channel_id == 1234
        assert updated.outside_mentions is True

        changed = second.set_guild_auto_channel(
            guild_id=GUILD, channel_id=5678, outside_mentions=False
        )
        assert changed.auto_channel_id == 5678
        assert changed.outside_mentions is False

        second.clear_guild_settings(GUILD)
        cleared = second.get_guild_settings(GUILD)
        assert cleared.auto_channel_id is None
        assert cleared.outside_mentions is False
    finally:
        second.close()
