import asyncio

import httpx

from aviha_bot.actions import (
    ACTIONS,
    ALLOWED_CATEGORIES,
    NSFW_REFUSAL,
    ActionCommand,
    ActionMediaClient,
    parse_action_command,
    starts_with_owo,
)

BOT_ID = 100
ALICE_ID = 1
BOB_ID = 2
CAROL_ID = 3


def test_parse_plain_owo_action_commands():
    assert parse_action_command(
        "owo kiss <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="kiss", target_id=BOB_ID)
    assert parse_action_command(
        "OWO, KILL <@!2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="kill", target_id=BOB_ID)
    assert parse_action_command(
        "  owo   hug   <@2>  ", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="hug", target_id=BOB_ID)
    assert parse_action_command(
        "owo kill <@2>!!!", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="kill", target_id=BOB_ID)
    assert parse_action_command(
        "owo kiss @bob", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="kiss", target_name="bob")
    assert parse_action_command(
        "owo kiss #anyone", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="kiss", target_name="anyone")
    assert parse_action_command(
        "owo kill it", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="kill", target_name="it")
    assert parse_action_command(
        "owo hug my friend", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="hug", target_name="my friend")
    # A mention always wins over plain text typed after it.
    assert parse_action_command(
        "owo kiss @bob please", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="kiss", target_id=BOB_ID)


def test_parse_after_bot_mention_is_stripped():
    assert parse_action_command(
        "kiss <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    ) == ActionCommand(name="kiss", target_id=BOB_ID)
    assert parse_action_command(
        "kill <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOT_ID, BOB_ID]
    ) == ActionCommand(name="kill", target_id=BOB_ID)


def test_parse_self_targets_and_reply_fallback():
    assert parse_action_command(
        "owo hug me", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="hug", target_id=ALICE_ID)
    assert parse_action_command(
        "owo hug myself", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="hug", target_id=ALICE_ID)
    assert parse_action_command(
        "kiss me", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="kiss", target_id=ALICE_ID)
    assert parse_action_command(
        "owo hug me please", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="hug", target_id=ALICE_ID)
    assert parse_action_command(
        "owo hug myself!", bot_id=BOT_ID, author_id=ALICE_ID
    ) == ActionCommand(name="hug", target_id=ALICE_ID)
    assert parse_action_command(
        "owo kiss", bot_id=BOT_ID, author_id=ALICE_ID, target_fallback_id=BOB_ID
    ) == ActionCommand(name="kiss", target_id=BOB_ID)
    assert parse_action_command("owo kiss", bot_id=BOT_ID, author_id=ALICE_ID) == ActionCommand(
        name="kiss", target_id=None
    )


def test_parse_target_priority_filters_bot_and_keeps_first_member():
    assert parse_action_command(
        "owo kiss <@100> <@2>",
        bot_id=BOT_ID,
        author_id=ALICE_ID,
        mention_ids=[BOT_ID, BOB_ID],
    ) == ActionCommand(name="kiss", target_id=BOB_ID)
    assert parse_action_command(
        "owo kiss <@2> <@3>",
        bot_id=BOT_ID,
        author_id=ALICE_ID,
        mention_ids=[BOB_ID, CAROL_ID],
    ) == ActionCommand(name="kiss", target_id=BOB_ID)
    assert parse_action_command(
        "owo kiss me <@2>",
        bot_id=BOT_ID,
        author_id=ALICE_ID,
        mention_ids=[BOB_ID],
    ) == ActionCommand(name="kiss", target_id=BOB_ID)


def test_parse_blocked_explicit_requests():
    for text in ("owo fuck <@2>", "owo sex", "owo hentai <@2>", "OWO fuck me", "owo horny"):
        command = parse_action_command(
            text, bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
        )
        assert command is not None
        assert command.blocked is True
    refused = parse_action_command(
        "owo fuck <@2>", bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
    )
    assert refused == ActionCommand(name="fuck", target_id=BOB_ID, blocked=True)


def test_parse_returns_none_for_non_action_text():
    for text in (
        "",
        "owo",
        "owo   ",
        "owo <@2> kiss",
        "owo dance <@2>",
        "owo kisses <@2>",
        "owo kiss <@2> <script>",
        "owo kiss <#123456789>",
        "owo kiss " + "x" * 41,
        "hello owo kiss <@2>",
        "<@2> kiss",
        # Mention-trigger style (no owo prefix) stays strict for trailing words.
        "kill it",
        "kiss bob",
        "hug me please",
        "kill <@2> please",
    ):
        assert parse_action_command(
            text, bot_id=BOT_ID, author_id=ALICE_ID, mention_ids=[BOB_ID]
        ) is None, text


def test_starts_with_owo():
    assert starts_with_owo("owo kiss <@2>")
    assert starts_with_owo("  OwO, hug me")
    assert not starts_with_owo("hello owo")
    assert not starts_with_owo("owokiss")
    assert not starts_with_owo("")


def test_action_definitions_are_sfw_and_allowlisted():
    assert set(ACTIONS) == {"kiss", "kill", "hug"}
    assert ALLOWED_CATEGORIES == {"kiss", "shoot", "hug"}
    assert "sfw" in NSFW_REFUSAL
    assert "http" not in NSFW_REFUSAL


async def _no_sleep(seconds: float) -> None:
    return None


def test_media_client_fetches_allowlisted_category():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(
            200,
            json={"results": [{"url": "https://nekos.best/api/v2/kiss/a.gif"}]},
        )

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=_no_sleep)
        try:
            assert await client.fetch_gif("kiss") == "https://nekos.best/api/v2/kiss/a.gif"
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert seen == ["https://nekos.best/api/v2/kiss"]


def test_media_client_refuses_non_allowlisted_categories_without_request():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"results": [{"url": "https://nekos.best/x.gif"}]})

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=_no_sleep)
        try:
            for category in ("hentai", "nsfw", "fuck", "explode", ""):
                assert await client.fetch_gif(category) is None
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert seen == []


def test_media_client_retries_server_error_then_succeeds():
    sleeps: list[float] = []
    calls: list[int] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, text="busy")
        return httpx.Response(
            200,
            json={"results": [{"url": "https://nekos.best/api/v2/hug/b.gif"}]},
        )

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=fake_sleep)
        try:
            assert await client.fetch_gif("hug") == "https://nekos.best/api/v2/hug/b.gif"
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_media_client_retries_network_error_then_succeeds():
    sleeps: list[float] = []
    calls: list[int] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectError("connection reset", request=request)
        return httpx.Response(
            200,
            json={"results": [{"url": "https://nekos.best/api/v2/shoot/c.gif"}]},
        )

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=fake_sleep)
        try:
            assert await client.fetch_gif("shoot") == "https://nekos.best/api/v2/shoot/c.gif"
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert len(calls) == 2
    assert sleeps == [0.25]


def test_media_client_returns_none_after_persistent_failure():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(500, text="nope")

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=_no_sleep)
        try:
            assert await client.fetch_gif("shoot") is None
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert len(calls) == 2


def test_media_client_does_not_retry_not_found():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404, json={"message": "nope"})

    async def scenario():
        client = ActionMediaClient(transport=httpx.MockTransport(handler), sleep=_no_sleep)
        try:
            assert await client.fetch_gif("kiss") is None
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert len(calls) == 1


def test_media_client_rejects_unexpected_payloads_and_hosts():
    payloads = [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": [{"url": "https://evil.example/a.gif"}]}),
        httpx.Response(200, json={"results": [{"url": "http://nekos.best/a.gif"}]}),
        httpx.Response(200, json={"results": [{"url": "https://nekos.best.evil.example/a.gif"}]}),
        httpx.Response(200, json={"results": ["https://nekos.best/a.gif"]}),
    ]

    for payload in payloads:
        def handler(request: httpx.Request, payload=payload) -> httpx.Response:
            return payload

        async def scenario():
            client = ActionMediaClient(
                transport=httpx.MockTransport(handler), sleep=_no_sleep
            )
            try:
                assert await client.fetch_gif("kiss") is None
            finally:
                await client.aclose()

        asyncio.run(scenario())
