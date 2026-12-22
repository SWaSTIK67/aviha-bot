"""Live LLM smoke test. Run from the project root: python scripts/smoke_llm.py"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    reconfigure = getattr(_stream, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv

from aviha_bot.config import ConfigError, Settings, load_system_prompt
from aviha_bot.llm import LLMClient, LLMError


async def check() -> int:
    load_dotenv(ROOT / ".env", override=True)
    try:
        settings = Settings.from_env()
        prompt = load_system_prompt(settings.system_prompt_path)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    client = LLMClient(
        api_key=settings.llm_api_key,
        base_url=settings.llm_api_base,
        models=(settings.llm_model, *settings.llm_model_fallbacks),
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
        model_cooldown_seconds=settings.llm_model_cooldown_seconds,
    )
    try:
        reply = await client.complete(
            [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": "Someone just mentioned you and said: hey aviha. Reply in character.",
                },
            ],
            max_tokens=settings.llm_max_tokens,
            temperature=settings.llm_temperature,
        )
    except LLMError as exc:
        print(f"LLM request failed: {exc}", file=sys.stderr)
        return 1
    finally:
        await client.aclose()

    print("LLM smoke test OK")
    print(f"model chain: {' -> '.join((settings.llm_model, *settings.llm_model_fallbacks))}")
    print(f"reply: {reply}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(check()))
