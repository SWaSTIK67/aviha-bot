import pytest

from aviha_bot.envfile import (
    DEFAULT_OPENROUTER_BASE_URL,
    DEFAULT_OPENROUTER_FALLBACKS,
    DEFAULT_OPENROUTER_MODEL,
    EnvUpdateError,
    ai_settings_updates,
    update_env_file,
)


def test_ai_settings_default_to_openrouter_and_prime_intellect():
    updates = ai_settings_updates(api_key="sk-or-v1-test-key")

    assert updates == {
        "LLM_API_KEY": "sk-or-v1-test-key",
        "LLM_API_BASE": DEFAULT_OPENROUTER_BASE_URL,
        "LLM_MODEL": DEFAULT_OPENROUTER_MODEL,
        "LLM_MODEL_FALLBACKS": ",".join(DEFAULT_OPENROUTER_FALLBACKS),
        "MEMORY_EXTRACTION_MODEL": DEFAULT_OPENROUTER_MODEL,
    }
    assert updates["LLM_API_BASE"] == "https://openrouter.ai/api/v1"
    assert updates["LLM_MODEL"] == "prime-intellect/intellect-4:free"
    assert "nvidia/nemotron-3-ultra-550b-a55b:free" in updates["LLM_MODEL_FALLBACKS"]


def test_ai_settings_support_custom_models_and_dedupe_fallbacks():
    updates = ai_settings_updates(
        api_key="  sk-or-v1-custom-key  ",
        base_url="https://openrouter.ai/api/v1/",
        model="vendor/model:free",
        fallbacks="vendor/fallback:free, vendor/model:free, vendor/fallback:free, vendor/other:free",
        memory_model="vendor/memory:free",
    )

    assert updates["LLM_API_KEY"] == "sk-or-v1-custom-key"
    assert updates["LLM_API_BASE"] == "https://openrouter.ai/api/v1"
    assert updates["LLM_MODEL"] == "vendor/model:free"
    assert updates["LLM_MODEL_FALLBACKS"] == "vendor/fallback:free,vendor/other:free"
    assert updates["MEMORY_EXTRACTION_MODEL"] == "vendor/memory:free"


def test_ai_settings_allow_clearing_fallbacks_when_only_primary_is_given():
    updates = ai_settings_updates(
        api_key="sk-or-v1-test-key",
        model="vendor/model:free",
        fallbacks="vendor/model:free",
    )
    assert updates["LLM_MODEL_FALLBACKS"] == ""


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"api_key": "short"}, "too short"),
        ({"api_key": "sk-or-v1-key\nDISCORD_TOKEN=bad"}, "control characters"),
        ({"api_key": "sk-or-v1-key", "base_url": "http://openrouter.ai/api/v1"}, "https://"),
        (
            {"api_key": "sk-or-v1-key", "base_url": "https://user:pass@openrouter.ai/api/v1"},
            "username or password",
        ),
        (
            {"api_key": "sk-or-v1-key", "base_url": "https://openrouter.ai/api/v1?x=1"},
            "query string",
        ),
        ({"api_key": "sk-or-v1-key", "model": "model with spaces"}, "model"),
        ({"api_key": "sk-or-v1-key", "memory_model": "a/b\nc"}, "memory model"),
        ({"api_key": "sk-or-v1-key", "fallbacks": "a/b:free,,c/d:free"}, "comma-separated"),
        (
            {
                "api_key": "sk-or-v1-key",
                "fallbacks": ",".join(f"vendor/m{i}:free" for i in range(7)),
            },
            "at most 6",
        ),
    ],
)
def test_ai_settings_reject_unsafe_values(kwargs, match):
    with pytest.raises(EnvUpdateError, match=match):
        ai_settings_updates(**kwargs)


def test_update_env_file_replaces_only_requested_keys(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "# comment stays\n"
        "DISCORD_TOKEN=keep-me\n"
        "LLM_API_KEY=old-key\n"
        "LLM_MODEL=old-model\n"
        "MEMORY_EXTRACTION_MODEL=old-memory\n",
        encoding="utf-8",
    )

    update_env_file(
        env_path,
        {
            "LLM_API_KEY": "sk-or-v1-new-key",
            "LLM_MODEL": "prime-intellect/intellect-4:free",
            "LLM_MODEL_FALLBACKS": "vendor/a:free,vendor/b:free",
        },
    )

    assert env_path.read_text(encoding="utf-8").splitlines() == [
        "# comment stays",
        "DISCORD_TOKEN=keep-me",
        "LLM_API_KEY=sk-or-v1-new-key",
        "LLM_MODEL=prime-intellect/intellect-4:free",
        "MEMORY_EXTRACTION_MODEL=old-memory",
        "",
        "LLM_MODEL_FALLBACKS=vendor/a:free,vendor/b:free",
    ]
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


def test_update_env_file_handles_duplicates_export_and_appends_missing(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text(
        "A=1\nexport LLM_API_KEY = one\n# keep\nLLM_API_KEY=two\n", encoding="utf-8"
    )

    update_env_file(
        env_path,
        {"LLM_API_KEY": "sk-or-v1-new-key", "LLM_MODEL": "prime-intellect/intellect-4:free"},
    )

    assert env_path.read_text(encoding="utf-8").splitlines() == [
        "A=1",
        "export LLM_API_KEY = sk-or-v1-new-key",
        "# keep",
        "LLM_API_KEY=sk-or-v1-new-key",
        "",
        "LLM_MODEL=prime-intellect/intellect-4:free",
    ]


def test_update_env_file_rejects_newlines_and_keeps_original(tmp_path):
    env_path = tmp_path / ".env"
    original = "LLM_API_KEY=old-key\nDISCORD_TOKEN=keep-me\n"
    env_path.write_text(original, encoding="utf-8")

    with pytest.raises(EnvUpdateError, match="invalid characters"):
        update_env_file(env_path, {"LLM_API_KEY": "sk-or-v1-bad\nLEAK=1"})

    assert env_path.read_text(encoding="utf-8") == original
    assert [p.name for p in tmp_path.iterdir()] == [".env"]


def test_update_env_file_rejects_bad_key_names_before_touching_disk(tmp_path):
    env_path = tmp_path / ".env"
    env_path.write_text("A=1\n", encoding="utf-8")

    with pytest.raises(EnvUpdateError, match="invalid environment key"):
        update_env_file(env_path, {"BAD KEY": "value"})

    assert env_path.read_text(encoding="utf-8") == "A=1\n"
