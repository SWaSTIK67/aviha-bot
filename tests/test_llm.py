import asyncio
import json

import httpx
import pytest

from aviha_bot.llm import (
    LLMClient,
    LLMError,
    LLMRateLimitError,
    LLMResponseError,
    build_endpoint,
)


async def _no_sleep(_seconds: float) -> None:
    return None


def make_client(handler, **overrides):
    params = dict(
        api_key="test-secret-key",
        base_url="https://llm.example/v1",
        model="test-model",
        max_retries=2,
        transport=httpx.MockTransport(handler),
        sleep=_no_sleep,
    )
    params.update(overrides)
    return LLMClient(**params)


def ok_response(text="oh look who finally showed up 🙄"):
    return httpx.Response(200, json={"choices": [{"message": {"content": text}}]})


def test_build_endpoint_handles_base_and_full_paths():
    assert build_endpoint("https://api.openai.com/v1") == (
        "https://api.openai.com/v1/chat/completions"
    )
    assert build_endpoint("https://api.openai.com/v1/") == (
        "https://api.openai.com/v1/chat/completions"
    )
    assert build_endpoint("https://x.test/v1/chat/completions") == (
        "https://x.test/v1/chat/completions"
    )


def test_complete_sends_auth_model_and_messages():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("authorization")
        captured["content_type"] = request.headers.get("content-type")
        captured["payload"] = json.loads(request.content)
        return ok_response("takes one to know one sweetheart 💀")

    async def run():
        client = make_client(handler)
        try:
            text = await client.complete(
                [
                    {"role": "system", "content": "You are Aviha."},
                    {"role": "user", "content": "you're annoying"},
                ],
                max_tokens=123,
                temperature=0.7,
            )
        finally:
            await client.aclose()
        return text

    text = asyncio.run(run())
    assert text == "takes one to know one sweetheart 💀"
    assert captured["url"] == "https://llm.example/v1/chat/completions"
    assert captured["auth"] == "Bearer test-secret-key"
    assert captured["content_type"] == "application/json"
    assert captured["payload"]["model"] == "test-model"
    assert captured["payload"]["max_tokens"] == 123
    assert captured["payload"]["temperature"] == 0.7
    assert captured["payload"]["messages"][0] == {"role": "system", "content": "You are Aviha."}
    assert captured["payload"]["messages"][1]["content"] == "you're annoying"


def test_retries_429_then_succeeds():
    calls = {"count": 0}
    sleeps = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0.0"}, json={"error": "slow down"})
        return ok_response("fine, i'm here")

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    async def run():
        client = make_client(handler, sleep=fake_sleep)
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "fine, i'm here"
    assert calls["count"] == 2
    assert len(sleeps) == 1
    assert sleeps[0] == 0.0  # honors Retry-After: 0 without real waiting in tests


def test_retries_server_error_then_succeeds():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(503, text="upstream down")
        return ok_response("back")

    async def run():
        client = make_client(handler)
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "back"
    assert calls["count"] == 2


def test_persistent_429_raises_rate_limit_error_after_retries():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "slow down"})

    async def run():
        client = make_client(handler)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMRateLimitError):
        asyncio.run(run())
    assert calls["count"] == 3  # initial request + 2 retries


def test_client_error_is_not_retried_and_redacts_key():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        return httpx.Response(401, text="bad key test-secret-key")

    async def run():
        client = make_client(handler)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMError) as excinfo:
        asyncio.run(run())
    assert calls["count"] == 1
    assert "test-secret-key" not in str(excinfo.value)
    assert "[redacted]" in str(excinfo.value)


def test_transport_error_is_retried_then_raised():
    calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        raise httpx.ConnectError("no route", request=request)

    async def run():
        client = make_client(handler, max_retries=1)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMError):
        asyncio.run(run())
    assert calls["count"] == 2


def test_content_parts_are_joined():
    response = httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"content": [{"type": "text", "text": "hello "}, {"text": "there"}]}}
            ]
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return response

    async def run():
        client = make_client(handler)
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "hello there"


def test_empty_or_malformed_response_raises_response_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": []})

    async def run():
        client = make_client(handler)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMResponseError):
        asyncio.run(run())


def test_invalid_json_raises_response_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    async def run():
        client = make_client(handler)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMResponseError):
        asyncio.run(run())


def test_model_list_dedupes_and_keeps_primary_first():
    async def run():
        client = make_client(
            lambda request: ok_response("x"),
            model="primary",
            models=["primary", "backup", "backup"],
        )
        try:
            assert client.model == "primary"
            assert client.models == ("primary", "backup")
        finally:
            await client.aclose()

    asyncio.run(run())


def test_429_rotates_to_next_model_immediately():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "primary":
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "limited"})
        return ok_response("backup reporting in")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "backup reporting in"
    assert calls == ["primary", "backup"]


def test_rate_limited_model_is_skipped_on_following_requests():
    calls = []
    now = [1000.0]

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "primary":
            return httpx.Response(429, json={"error": "limited"})
        return ok_response("backup here")

    async def run():
        client = make_client(
            handler,
            model=None,
            models=["primary", "backup"],
            clock=lambda: now[0],
            model_cooldown_seconds=300,
        )
        try:
            first = await client.complete([{"role": "user", "content": "one"}])
            second = await client.complete([{"role": "user", "content": "two"}])
            now[0] += 301
            third = await client.complete([{"role": "user", "content": "three"}])
        finally:
            await client.aclose()
        return first, second, third

    assert asyncio.run(run()) == ("backup here", "backup here", "backup here")
    assert calls == ["primary", "backup", "backup", "primary", "backup"]


def test_auth_error_fails_without_trying_fallbacks():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(401, text="bad key")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMError):
        asyncio.run(run())
    assert calls == ["primary"]


def test_bad_request_fails_without_trying_fallbacks():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(400, text="invalid messages")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMError):
        asyncio.run(run())
    assert calls == ["primary"]


@pytest.mark.parametrize("status", [400, 402, 404])
def test_quota_or_unavailable_model_errors_rotate_to_next_model(status):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "primary":
            return httpx.Response(status, json={"error": {"message": "usage limit reached"}})
        return ok_response("backup available")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "backup available"
    assert calls == ["primary", "backup"]


def test_all_models_rate_limited_raises_rate_limit_error():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content)["model"])
        return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "limited"})

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"], max_retries=0)
        try:
            await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    with pytest.raises(LLMRateLimitError):
        asyncio.run(run())
    assert calls == ["primary", "backup"]


def test_server_errors_rotate_to_next_model_after_retries():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "primary":
            return httpx.Response(503, text="upstream down")
        return ok_response("backup survived")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"], max_retries=1)
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "backup survived"
    assert calls == ["primary", "primary", "backup"]


def test_empty_response_rotates_to_next_model():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "primary":
            return httpx.Response(200, json={"choices": [{"message": {"content": None}}]})
        return ok_response("actual words")

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            return await client.complete([{"role": "user", "content": "hi"}])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "actual words"
    assert calls == ["primary", "backup"]


def test_explicit_model_uses_fallbacks_when_limited():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        chosen = json.loads(request.content)["model"]
        calls.append(chosen)
        if chosen == "extract-model":
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "limited"})
        return ok_response('{"member_memories": []}')

    async def run():
        client = make_client(handler, model=None, models=["primary", "backup"])
        try:
            return await client.complete(
                [{"role": "user", "content": "hi"}], model="extract-model"
            )
        finally:
            await client.aclose()

    assert asyncio.run(run()) == '{"member_memories": []}'
    assert calls == ["extract-model", "primary"]
