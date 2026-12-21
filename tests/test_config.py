from pathlib import Path

import pytest

from aviha_bot.config import ConfigError, PROJECT_ROOT, Settings, load_system_prompt


BASE_ENV = {
    "DISCORD_TOKEN": "discord-token-value",
    "DISCORD_GUILD_ID": "123456789012345678",
    "LLM_API_KEY": "llm-secret-value",
    "LLM_API_BASE": "https://api.openai.com/v1/",
}


def test_minimal_settings_parse_with_defaults():
    settings = Settings.from_env(dict(BASE_ENV))
    assert settings.guild_id == 123456789012345678
    assert settings.llm_api_base == "https://api.openai.com/v1"
    assert settings.llm_model == "gpt-4o-mini"
    assert settings.llm_model_fallbacks == ()
    assert settings.llm_model_cooldown_seconds == 300.0
    assert settings.memory_extraction_model == settings.llm_model
    assert settings.memory_extraction_enabled is True
    assert settings.allowed_channel_ids == frozenset()
    assert settings.database_path == PROJECT_ROOT / "data" / "aviha.db"
    assert settings.system_prompt_path == PROJECT_ROOT / "prompts" / "system_prompt.txt"
    assert settings.max_reply_chars == 1800


def test_empty_optional_paths_fall_back_to_defaults():
    env = dict(BASE_ENV)
    env["DATABASE_PATH"] = ""
    env["SYSTEM_PROMPT_FILE"] = ""
    settings = Settings.from_env(env)
    assert settings.database_path == PROJECT_ROOT / "data" / "aviha.db"
    assert settings.system_prompt_path == PROJECT_ROOT / "prompts" / "system_prompt.txt"


def test_secrets_are_hidden_from_settings_repr():
    settings = Settings.from_env(dict(BASE_ENV))
    text = repr(settings)
    assert "discord-token-value" not in text
    assert "llm-secret-value" not in text


def test_optional_values_parse():
    env = dict(BASE_ENV)
    env.update(
        {
            "ALLOWED_CHANNEL_IDS": "111, 222,333",
            "LLM_MODEL": "custom-model",
            "MEMORY_EXTRACTION_ENABLED": "false",
            "MEMORY_EXTRACTION_MODEL": "cheap-model",
            "MAX_REPLY_CHARS": "1500",
            "LLM_TEMPERATURE": "0.4",
            "COMMAND_PREFIX": "?",
        }
    )
    settings = Settings.from_env(env)
    assert settings.allowed_channel_ids == frozenset({111, 222, 333})
    assert settings.memory_extraction_enabled is False
    assert settings.memory_extraction_model == "cheap-model"
    assert settings.max_reply_chars == 1500
    assert settings.llm_temperature == 0.4
    assert settings.command_prefix == "?"


def test_model_fallbacks_parse_in_order_and_drop_primary_and_duplicates():
    env = dict(BASE_ENV)
    env["LLM_MODEL"] = "primary-model"
    env["LLM_MODEL_FALLBACKS"] = " backup-a , primary-model,backup-b, backup-a ,,"
    env["LLM_MODEL_COOLDOWN_SECONDS"] = "45"
    settings = Settings.from_env(env)
    assert settings.llm_model_fallbacks == ("backup-a", "backup-b")
    assert settings.llm_model_cooldown_seconds == 45.0


@pytest.mark.parametrize("missing", ["DISCORD_TOKEN", "DISCORD_GUILD_ID", "LLM_API_KEY"])
def test_missing_required_values_raise(missing):
    env = dict(BASE_ENV)
    env[missing] = ""
    with pytest.raises(ConfigError):
        Settings.from_env(env)


@pytest.mark.parametrize(
    "key,value",
    [
        ("LLM_API_BASE", "ftp://example.com"),
        ("LLM_TEMPERATURE", "5"),
        ("MAX_REPLY_CHARS", "3000"),
        ("MEMORY_EXTRACTION_ENABLED", "maybe"),
        ("DISCORD_GUILD_ID", "not-an-id"),
        ("ALLOWED_CHANNEL_IDS", "123,nope"),
        ("COMMAND_PREFIX", " "),
        ("LOG_LEVEL", "LOUD"),
        ("LLM_MODEL_COOLDOWN_SECONDS", "-1"),
    ],
)
def test_invalid_values_raise_clear_errors(key, value):
    env = dict(BASE_ENV)
    env[key] = value
    with pytest.raises(ConfigError):
        Settings.from_env(env)


def test_load_system_prompt_reads_file_and_rejects_missing(tmp_path):
    prompt_file = tmp_path / "prompt.txt"
    prompt_file.write_text("  You are Aviha.  \n", encoding="utf-8")
    assert load_system_prompt(prompt_file) == "You are Aviha."
    with pytest.raises(ConfigError):
        load_system_prompt(tmp_path / "missing.txt")
    with pytest.raises(ConfigError):
        load_system_prompt(tmp_path)  # a directory, not a readable prompt file
    empty = tmp_path / "empty.txt"
    empty.write_text("   ", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_system_prompt(empty)


def test_bundled_system_prompt_exists_and_is_substantial():
    prompt = load_system_prompt(Path(PROJECT_ROOT) / "prompts" / "system_prompt.txt")
    assert "fictional AI character" in prompt
    assert "HOW YOU TEXT" in prompt
    assert len(prompt) > 1000
