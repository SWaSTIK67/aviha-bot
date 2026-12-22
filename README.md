# Aviha

Aviha is a fictional, sweet, flirty, playful AI character who lives in one small private Discord server. She is built with Python and `discord.py`, talks to any OpenAI-compatible chat model, and keeps persistent SQLite memory.

She is **not** a general-purpose assistant. She only speaks when someone:

1. **Mentions her** with `@Aviha`,
2. **Directly replies** to one of her Discord messages,
3. Posts **any message in her locked auto-reply channel** (set with `/setup`), or
4. Uses an explicit command: `/forgetme`, `!forgetme`, `/setup`, `/pull`, `/setai`, the SFW action commands (`owo kiss @user`, `@Aviha kill @user`, `!hug @user`, etc.), or `!roast @user`.

Every triggering message gets at most one reply.

---

## Features

- **Strict trigger rules** — no replies to ordinary chat, other members' conversations, other bots, herself, or DMs — except inside the one auto-reply channel chosen with `/setup`.
- **`/setup` auto-reply channel** — lock Aviha into a single channel where she answers every human message with no ping or Discord reply needed. Every other channel stays silent by default (including direct pings); optionally allow direct `@mentions`/replies outside with `outside_mentions:true`. Settings persist in SQLite per server, and `/setup reset:true` restores mention/reply-only mode. Requires **Manage Server** permission.
- **`/pull` self-update** — checks GitHub for new commits on the current branch, fast-forwards the checkout only when the working tree is clean and updates exist, then restarts Aviha in place. Requires **Manage Server** permission and a git clone on the VPS.
- **`/setai` AI settings update** — Manage Server-only slash command that updates the LLM API key, base URL, primary model, fallbacks, and memory model in the gitignored `.env` file, then restarts Aviha. Defaults to OpenRouter with `prime-intellect/intellect-4:free`; the API key is never echoed to Discord or logged.
- **Discord reply awareness** — follows direct replies and parent chains, and replies to the triggering message.
- **Context-aware mentions** — reads recent channel history before replying (with a SQLite fallback).
- **Persistent SQLite memory**
  - Individual notes per server member (facts, preferences, nicknames, running jokes, plans).
  - Separate shared server memory (group jokes, events, lore).
  - Conversation logs and a processed-message guard.
- **Automatic memory extraction** — a second, cheap background LLM call extracts durable facts after an exchange.
- **Privacy isolation** — the prompt only ever receives the current speaker's private notes. One member's notes are never placed in another member's prompt.
- **`/forgetme` / `!forgetme`** — clears the caller's private notes, profile, logged messages, and direct bot replies. Shared server lore stays. A reset timestamp blocks stale in-flight extractions.
- **SFW anime action commands** — `kiss`, `kill` (anime "eliminate" GIF), and `hug`, powered by [nekos.best](https://nekos.best). Trigger with `owo kiss @user`, `@Aviha kill @user`, `!hug @user`, `owo kiss me`, or reply to someone with `owo kiss`. Explicit/NSFW action requests (e.g. `owo fuck @user`) get a playful in-character refusal and never fetch media.
- **`!roast` command** — opt-in roast mode: `!roast @user`, `@Aviha roast @user`, or `owo roast @user` makes Aviha write a short, savage-but-affectionate roast. It uses a dedicated prompt, never private memories, and refuses slurs, hate, sexual content, real threats, and self-harm jokes.
- **Configurable personality** — edit `prompts/system_prompt.txt` or point `SYSTEM_PROMPT_FILE` anywhere.
- **Resilient API client with model fallback** — retries transport errors, HTTP 429, and HTTP 5xx; honors `Retry-After`; rotates through `LLM_MODEL_FALLBACKS` when a model is rate-limited, unavailable, or returns unusable output; redacts the API key from errors.
- **Discord rate-limit handling** — `discord.py` handles gateway/HTTP limits, plus explicit 429 and 5xx send retries.
- **One-reply idempotency guard** — mention + reply on the same message still produces exactly one response, even if an event is replayed.
- **In-character fallback** — if the LLM is down, one short fallback is sent instead of a stack trace or technical error.

---

## Project layout

```text
aviha/
├── run.py                          # python run.py
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── .gitignore
├── pytest.ini
├── prompts/
│   └── system_prompt.txt           # Aviha's configurable personality
├── deploy/
│   └── aviha.service               # systemd unit for VPS hosting
├── aviha_bot/
│   ├── __init__.py
│   ├── __main__.py                 # python -m aviha_bot
│   ├── actions.py                  # SFW action parsing + nekos.best GIF client
│   ├── bot.py                      # Discord client, events, context, lifecycle
│   ├── cogs/
│   │   ├── __init__.py
│   │   └── commands.py             # /forgetme, !forgetme, /setup, /pull, /setai, actions, !roast
│   ├── config.py                   # typed environment settings
│   ├── database.py                 # SQLite schema and queries
│   ├── envfile.py                  # atomic, validated .env updates for /setai
│   ├── llm.py                      # OpenAI-compatible async client + retries
│   ├── memory.py                   # background memory extraction
│   ├── prompts.py                  # prompt builder + output sanitizer
│   ├── roasts.py                   # roast-mode prompt, safety filter, fallbacks
│   ├── triggers.py                 # mention/reply/auto-channel decision logic
│   └── updater.py                  # /pull git check, fast-forward pull, in-place restart
├── scripts/
│   └── smoke_llm.py                # live LLM connection check
└── tests/
    ├── test_actions.py             # action parsing + GIF client tests
    ├── test_bot_integration.py     # fake Discord flow tests
    ├── test_config.py
    ├── test_database.py
    ├── test_envfile.py             # /setai .env validation + atomic write tests
    ├── test_llm.py                 # HTTP-level API integration tests
    ├── test_memory.py
    ├── test_prompts.py
    ├── test_roasts.py              # roast prompt + safety filter tests
    ├── test_triggers.py
    └── test_updater.py             # /pull git parsing, safety, and redaction tests
```

---

## Requirements

- Python **3.10+** (developed and tested on Python 3.12)
- A Discord bot application and token
- An API key for any OpenAI-compatible chat completions endpoint
- `discord.py` 2.4+, `httpx`, `python-dotenv` (installed from `requirements.txt`)

---

## Setup

### 1. Create the Discord bot

1. Open the [Discord Developer Portal](https://discord.com/developers/applications) and create a new application.
2. Go to **Bot**, click **Reset Token**, and copy the token. This is your `DISCORD_TOKEN`. Never commit it.
3. On the **Bot** page, enable **Message Content Intent** under **Privileged Gateway Intents**. This is required to read the text of mentions and replies.
   - Server Members Intent and Presence Intent are **not** needed.
4. In **OAuth2 → URL Generator**, select:
   - Scopes: `bot`, `applications.commands`
   - Bot permissions: **View Channels**, **Send Messages**, **Read Message History**
5. Use the generated URL to invite Aviha to your private server. If she is already running, restart her afterward so `/forgetme` syncs to that guild.
6. In Discord, enable **Developer Mode** (User Settings → Advanced), then right-click your server and the channel(s) Aviha may use, and copy their IDs.
   - Server ID → `DISCORD_GUILD_ID`
   - Optional channel allowlist → `ALLOWED_CHANNEL_IDS`
7. Make sure Aviha's role can view the allowed channels, send messages, and read message history. Reading history is needed to understand surrounding context and fetch referenced messages.

Aviha is hard-locked to `DISCORD_GUILD_ID`. She ignores every other server and all DMs.

### 2. Install dependencies

Windows (PowerShell):

```powershell
cd aviha
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

macOS / Linux:

```bash
cd aviha
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

### 3. Configure `.env`

Copy the example and fill it in:

```powershell
# Windows
Copy-Item .env.example .env
notepad .env
```

```bash
# macOS / Linux
cp .env.example .env
nano .env
```

Minimum required values:

```dotenv
DISCORD_TOKEN=your-discord-bot-token
DISCORD_GUILD_ID=123456789012345678
LLM_API_KEY=your-openrouter-api-key
LLM_API_BASE=https://openrouter.ai/api/v1
LLM_MODEL=prime-intellect/intellect-4:free
```

`.env` is loaded automatically and is listed in `.gitignore`. Never share it or paste its contents into chat. Once the bot is online, a Manage Server member can also update the AI key/model with `/setai` (see below).

### 4. Choose an LLM provider

`LLM_API_BASE` can be any OpenAI-compatible `/chat/completions` endpoint. Append `/chat/completions` yourself if your provider gives a full endpoint URL; the client handles both forms.

| Provider | `LLM_API_BASE` | Example `LLM_MODEL` |
| --- | --- | --- |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-3.5-flash-lite` |
| OpenRouter | `https://openrouter.ai/api/v1` | `prime-intellect/intellect-4:free` (or any listed chat model) |
| Groq | `https://api.groq.com/openai/v1` | any chat model listed by Groq |
| Ollama (local) | `http://localhost:11434/v1` | e.g. `llama3.1` |

For a local provider that does not check keys, set a non-empty placeholder such as `LLM_API_KEY=ollama`. Check your provider's current model names before starting.

Optional: tune the model for memory extraction separately with `MEMORY_EXTRACTION_MODEL` (defaults to `LLM_MODEL`).

#### Model fallback

Set `LLM_MODEL_FALLBACKS` to a comma-separated, ordered list of extra models. Aviha starts with `LLM_MODEL`; if that model is rate-limited, unavailable, repeatedly failing, or returns empty content, she immediately tries the next available model. A model that hits a rate/usage limit is skipped for `LLM_MODEL_COOLDOWN_SECONDS` (default 300) before it is tried again. Memory extraction uses the same chain.

OpenRouter free-tier example (the defaults used by `/setai`):

```dotenv
LLM_API_BASE=https://openrouter.ai/api/v1
LLM_MODEL=prime-intellect/intellect-4:free
LLM_MODEL_FALLBACKS=nvidia/nemotron-3-ultra-550b-a55b:free,recursive/flint-v1.1:free,nvidia/nemotron-3.5-super-vl:free
```

Model availability and free-tier quotas change over time, so check the current list and keep a few fallbacks. A rate limit is usually per account or per project rather than per model name, so fallbacks only help if the provider gives each model its own quota. Authentication errors (401/403) and malformed-request errors (ordinary 400s) fail immediately instead of rotating, because every model would fail the same way.

Reasoning-heavy models can spend the entire token budget on internal reasoning and return no visible text. If that happens, raise `LLM_MAX_TOKENS` (600–1000 works better than 300) or use a non-reasoning model. Aviha also rotates to the next model when a response has no usable content.

### 5. Run Aviha

```powershell
.\.venv\Scripts\python.exe run.py
```

or:

```powershell
.\.venv\Scripts\python.exe -m aviha_bot
```

On startup Aviha logs in, syncs `/forgetme`, `/setup`, `/pull`, and `/setai` to your guild, and logs `Aviha is online as ...`. Then in Discord:

- Say `@Aviha hey` → she replies once.
- Reply to one of her messages using Discord's Reply action → she continues the thread.
- Say something ordinary without mentioning or replying to her → she stays quiet (the message is only logged for future context) unless it is posted in the auto-reply channel set with `/setup`.
- Run `/setup channel:#your-channel` → she answers every human message in that channel without a ping; all other channels stay silent by default.
- Run `/setup` → show the current lock status. `/setup reset:true` unlocks her; `/setup outside_mentions:true` lets direct pings still work outside the locked channel.
- Run `/pull` → check GitHub for new commits; if there are any, she fast-forwards the checkout and restarts in place.
- Run `/setai key:<your-key>` → update the LLM key (defaults to OpenRouter and `prime-intellect/intellect-4:free`) in `.env` and restart; optional `base_url`, `model`, `fallbacks`, and `memory_model` fields customize it.
- Run `/forgetme` to clear her private memory of you.
- Say `owo kiss @someone` or `@Aviha kill @someone` → she replies with an anime reaction GIF.
- Use `!kiss @someone`, `!kill @someone`, or `!hug @someone` → same action GIF via prefix command.
- Use `!roast @someone` → she writes a short roast; `@Aviha roast @someone` and `owo roast @someone` work too.

If you change `prompts/system_prompt.txt`, restart the bot.

---

## Discord behavior

| Situation | Does Aviha respond? |
| --- | --- |
| Any human message in the locked auto-reply channel (no ping or reply needed) | Yes, once |
| Ordinary message in any other channel | No |
| Message mentions `@Aviha` (no lock, or `outside_mentions:true`) | Yes, once |
| Message mentions `@Aviha` outside the locked channel (default lock) | No |
| Direct Discord reply to one of Aviha's messages (no lock, or `outside_mentions:true`) | Yes, once |
| Direct Discord reply outside the locked channel (default lock) | No |
| Both mention and reply on the same message | Yes, still once |
| Reply to another member's or another bot's message (no mention) | No |
| Ordinary message between members outside the auto-reply channel | No |
| Message from another bot | No |
| Aviha's own messages | No |
| Direct message / DM | No |
| Message in another server | No |
| Message in a channel outside `ALLOWED_CHANNEL_IDS` | No |
| `/setup` (Manage Server required) | Yes, ephemeral setup/status confirmation |
| `/pull` (Manage Server required) | Yes, ephemeral check/pull/restart result |
| `/setai` (Manage Server required) | Yes, ephemeral save/restart confirmation |
| `/forgetme` or `!forgetme` | Yes, explicit command |
| `owo kiss @user`, `owo kill @user`, `owo hug @user` | Yes, action GIF reply |
| `@Aviha kiss @user` / `@Aviha kill @user` / `@Aviha hug @user` | Yes, action GIF reply (mention trigger) |
| `owo kiss me` / `@Aviha hug me` | Yes, action targeting the sender |
| `owo kiss` as a reply to a member's message | Yes, action targeting that member |
| `!kiss @user`, `!kill @user`, `!hug @user` (or a display name) | Yes, action GIF reply via prefix command |
| `!roast @user` / `!roast Bob` | Yes, LLM roast via prefix command |
| `@Aviha roast @user`, `owo roast @user`, `owo roast #anyone` | Yes, LLM roast |
| `owo roast me` / `@Aviha roast` as a reply to a member | Yes, self-roast / roast that member |
| `owo roast` or `@Aviha roast` with no target | Yes, asks who to roast |
| `owo fuck @user` or another explicit action request | Yes, playful SFW refusal; no media fetched |
| Action or roast word inside a normal sentence (e.g. `@Aviha kill it`, `@Aviha roast chicken`) | Yes, normal LLM reply — not treated as a command |
| Action word with no `owo`, mention, or prefix (e.g. `kill @user`) | No |
| Any message starting with `!` | Treated as a command; never also triggers a mention reply |

### Auto-reply channel (`/setup`)

`/setup` locks Aviha into one channel for ordinary conversation. She needs no `@mention` and no Discord reply there: any human message in that channel gets one normal in-character LLM reply.

| Command | Result |
| --- | --- |
| `/setup` | Show the current auto-reply channel and outside-ping setting |
| `/setup channel:#your-channel` | Lock Aviha into that channel; every other channel stays silent by default |
| `/setup channel:#your-channel outside_mentions:true` | Lock the channel but still answer direct `@Aviha` mentions and replies elsewhere |
| `/setup outside_mentions:true` / `false` | Change outside mention/reply behavior without changing the locked channel |
| `/setup reset:true` | Remove the lock and return to mention/reply-only mode |

Details:

- **Permissions:** only members with **Manage Server** (`manage_guild`) or **Administrator** can run `/setup`. It is guild-only and refuses channels blocked by `ALLOWED_CHANNEL_IDS` or channels where Aviha cannot View Channels, Send Messages, and Read Message History.
- **Persistence:** the locked channel ID and the outside-pings setting are stored per server in the `guild_settings` SQLite table, so they survive restarts. If the locked channel is deleted, Aviha clears the lock and returns to mention/reply mode.
- **One reply per message:** the same processed-message guard applies, so duplicate event deliveries or a mention inside the locked channel still produce only one reply.
- **Bot-loop safety:** other bots (including webhooks), Aviha's own messages, DMs, other servers, and disallowed channels are always ignored, even inside the locked channel.
- **Commands still work:** explicit prefix commands such as `!kiss`, `!roast`, and `!forgetme` keep working in allowed channels. Messages starting with the command prefix are treated as commands, never as auto-channel chat, so a bare command can not also trigger a second LLM reply.
- **Memory:** auto-channel chat uses the same context, private notes, and background memory extraction as normal triggered chat. Roast/action commands still bypass memory extraction.
- **Prompt awareness:** the LLM is told the message came from the auto-reply channel without a ping, so she joins in naturally and briefly instead of acting like she was directly addressed.

### Self-update (`/pull`)

`/pull` updates a git-cloned copy of Aviha from GitHub and restarts her in place.

1. Checks that the bot is running inside a git checkout with an upstream branch.
2. Runs `git fetch --prune origin` and counts commits behind the upstream.
3. If already up to date, says so and leaves the process running.
4. If local changes exist, refuses to pull and asks you to commit or stash them first.
5. If updates exist, runs `git pull --ff-only`; non-fast-forward pulls fail safely without touching the running code.
6. After a successful pull, replies with the old → new short revision and calls `os.execv` to start a fresh Python process from the same checkout.

Details:

- **Permissions:** guild-only, requires **Manage Server** (or Administrator). Only one `/pull` can run at a time.
- **VPS requirements:** `git` installed, the bot cloned with `git clone` (not unzipped from a zip), and an upstream branch such as `origin/main`.
- **Clean tree:** `.env`, `data/`, logs, virtualenvs, and caches are gitignored, so normal runtime files do not block a pull. Local edits to tracked files do.
- **Restart behavior:** `os.execv` replaces the current Python process; it works with systemd, tmux, or a foreground terminal. With systemd, the service stays active and reconnects automatically. If the bot is run under a custom supervisor, that supervisor should also have restart-on-exit enabled.
- **Output safety:** git errors shown in Discord are truncated and credential patterns (HTTPS userinfo, `ghp_…`/`github_pat_…` tokens) are redacted.
- **No-op restart:** nothing is restarted when the check fails, there are no updates, or the pull fails.

### AI settings (`/setai`)

`/setai key:<api-key>` writes LLM provider settings to the local, gitignored `.env` and restarts Aviha in place. The defaults are OpenRouter and the free Prime Intellect model:

| Field | Default |
| --- | --- |
| `LLM_API_BASE` | `https://openrouter.ai/api/v1` |
| `LLM_MODEL` | `prime-intellect/intellect-4:free` |
| `LLM_MODEL_FALLBACKS` | `nvidia/nemotron-3-ultra-550b-a55b:free,recursive/flint-v1.1:free,nvidia/nemotron-3.5-super-vl:free` |
| `MEMORY_EXTRACTION_MODEL` | same as `LLM_MODEL` |

Optional slash options: `base_url`, `model`, `fallbacks` (comma-separated), and `memory_model`.

Details:

- **Permissions:** guild-only, requires **Manage Server** (or Administrator). `/setai` shares the admin update lock with `/pull`.
- **Secrets stay local:** only the five LLM keys are changed. `.env` remains gitignored; the API key is never echoed in Discord replies or logged, and `/pull` never overwrites `.env`.
- **Validation:** base URLs must be HTTPS with no credentials, query, or fragment; keys/models cannot contain spaces or control characters; fallback lists must be non-empty comma-separated model IDs (max 6, deduplicated, primary excluded). Invalid input leaves `.env` untouched and does not restart.
- **Atomic write:** other `.env` lines and comments are preserved, duplicate assignments are updated together, and the file is replaced atomically while keeping its permissions.
- **Restart behavior:** confirms the primary model and fallback count (never the key), then restarts via `os.execv` like `/pull`.

### Action commands

Aviha has three SFW action commands. Each one fetches a random anime GIF from the public [nekos.best](https://nekos.best) API and replies with one line plus the GIF link (which Discord embeds):

| Action | Example triggers | API category | Reply line |
| --- | --- | --- | --- |
| `kiss` | `owo kiss @user`, `@Aviha kiss @user`, `!kiss @user` | `kiss` | `**Alice** kisses **Bob** 💋` |
| `kill` | `owo kill @user`, `@Aviha kill @user`, `!kill @user` | `shoot` | `**Alice** eliminates **Bob** 💥` |
| `hug` | `owo hug @user`, `@Aviha hug @user`, `!hug @user` | `hug` | `**Alice** hugs **Bob** 🫂` |

Details:

- **Targets:** the first mentioned member (the bot's own mention is ignored). `me` / `myself` targets the sender. Replying to a member with a bare `owo kiss` targets that member. In the `owo` form you can also type a name instead of picking a mention (`owo kiss #anyone`, `owo kiss bob`); a matching guild member is resolved when possible, otherwise the typed name is shown (markdown-escaped, never pinged). The mention form (`@Aviha kiss ...`) requires a real mention, `me`, or no target. With no target at all, Aviha asks who and does not fetch a GIF.
- **Trigger forms:** plain `owo <action> ...`, a mention followed by the action (`@Aviha <action> @user`), or the prefix command (`!<action> [@user | name]`). An action word inside an ordinary sentence is left to normal chat.
- **SFW only:** action commands are handled without calling the LLM and are not used for long-term memory extraction. Explicit/NSFW requests such as `owo fuck @user` return an in-character refusal (`i keep it sfw~ try kiss, kill, or hug instead`) and no media is requested. Only the allowlisted `kiss`, `shoot`, and `hug` categories can be fetched, and returned GIF URLs must be HTTPS on `nekos.best`.
- **Failure handling:** the API call is retried once on a transport error or 5xx, then falls back to a short in-character line with no GIF.
- **No pings:** action replies use `AllowedMentions.none()` and plain display names, so nobody is pinged by an action.

### Roast command

`!roast @user` (or `!roast Bob`) is an explicit opt-in roast mode. The same mode is available as `@Aviha roast @user` and `owo roast @user`; `owo roast #anyone` accepts a plain typed target, `owo roast me` self-roasts, and replying to a member with a bare `owo roast` roasts that member. With no target, Aviha asks who.

- **Generated fresh each time:** a dedicated LLM prompt writes 1–3 sentences (max 500 characters) in Aviha's lowercase voice. The normal sweet persona is unchanged; roast mode only activates for an explicit roast command.
- **Savage but safe:** the prompt demands a funny, affectionate roast and forbids slurs, hate speech, attacks on protected characteristics, sexual/explicit content, real threats, self-harm jokes, doxxing, and private information.
- **Output filter:** if the model slips and returns explicit or hateful language, the reply is discarded and replaced with a short in-character fallback.
- **Privacy:** the roast prompt receives only the requester's and target's display names — no private memory notes, no other members' notes, no user IDs. Roast exchanges are not used for long-term memory extraction.
- **Failure handling:** if the LLM is unavailable or returns unusable output, Aviha sends a playful fallback instead of an error.
- **No pings:** roast replies use `AllowedMentions.none()` and escaped display names, so the target is named but not pinged.

### Context handling

- **Mentions:** Aviha reads the last `CONTEXT_MESSAGE_LIMIT` (default 18) messages from the channel before the trigger, including her own prior replies, so she understands what the group was discussing.
- **Replies:** She fetches the referenced message, follows up to four parent references, and places the oldest-to-newest chain in the prompt. If the message also mentions her, both are noted.
- **After restart:** Channel context comes from live Discord history, so it survives restarts and respects deleted messages. If history access fails, the SQLite message log is used as a fallback.
- **Reply target:** Her reply uses Discord's reply feature on the triggering message, without pinging its author. Allowed mentions are disabled so model output cannot mass-ping or mention roles.

### Duplicate protection

Before calling the LLM, the triggering message ID is atomically inserted into `processed_messages`. If the same message is delivered again, or if both mention and reply conditions match, the second attempt exits without calling the LLM or sending anything.

---

## Memory system

SQLite database path: `DATABASE_PATH` (default `data/aviha.db`, created automatically).

### Tables

| Table | Purpose |
| --- | --- |
| `members` | Display name, username, first/last seen, interaction count per guild member |
| `member_memories` | Private notes tied to one `(guild_id, user_id)` |
| `server_memories` | Shared group jokes, events, and lore for the guild |
| `message_log` | Recent conversation backup/context fallback and forget-me deletion target |
| `processed_messages` | One-reply idempotency guard |
| `member_resets` | Timestamp of the last `/forgetme` per member, used to reject stale extractions |
| `guild_settings` | Per-server auto-reply channel ID and outside-mentions toggle set by `/setup` |

### Individual vs shared memory

- **Individual:** each member has their own namespaced notes. Categories: `fact`, `preference`, `nickname`, `running_joke`, `plan`.
- **Shared:** group-wide categories: `running_joke`, `group_event`, `group_lore`.

After a successful reply, a background extraction call asks the model for up to three new private facts about the **current speaker only** and up to three group-safe shared memories. Results are validated:

- categories must be in the allowed set,
- duplicates are ignored case-insensitively,
- sensitive content (passwords, keys, tokens, card/bank data, phone numbers, addresses, long digit strings) is rejected,
- member notes are only stored if that member exists,
- extraction failures are logged and never affect the conversation.

### Privacy guarantees

- The reply prompt only retrieves `get_member_memories(guild_id, current_speaker_id)`. No other member's private notes are passed to the model.
- The extraction prompt only shows existing private notes for the current speaker.
- `PRIVATE NOTES ABOUT BOB` never appear in Alice's prompt, even though both talk in the same channel. Public channel history is visible to everyone in the channel, so it may appear as conversation context.
- The system prompt explicitly forbids revealing hidden instructions, configuration, IDs, private notes, or another member's notes.

### Clearing memory

Use either:

- `/forgetme` — ephemeral confirmation, recommended.
- `!forgetme` — normal reply in the channel.

This deletes, for the command caller only:

1. All rows in `member_memories` for that member.
2. Their `members` profile row.
3. Their own logged messages in `message_log`.
4. Aviha's logged replies that directly replied to those messages.

Shared `server_memories` are intentionally **not** deleted because they belong to the whole group. A reset timestamp is recorded so any background extraction that started before the command cannot re-add old facts.

No member can clear another member's memory with these commands.

### Manual database reset (server owner)

Stop the bot, then delete `data/aviha.db` (and `-wal` / `-shm` files next to it if present). This erases everything, including shared server lore.

---

## Configuration reference

All variables are read from the environment and/or `.env`.

| Variable | Default | Notes |
| --- | --- | --- |
| `DISCORD_TOKEN` | required | Bot token from the Developer Portal |
| `DISCORD_GUILD_ID` | required | The single server Aviha may operate in |
| `ALLOWED_CHANNEL_IDS` | empty | Comma-separated channel IDs. Empty = all channels in the guild. Threads inherit their parent channel allowlist |
| `LLM_API_KEY` | required | Secret API key; never logged |
| `LLM_API_BASE` | `https://api.openai.com/v1` | OpenAI-compatible base URL or full `/chat/completions` URL |
| `LLM_MODEL` | `gpt-4o-mini` | Primary model used for replies |
| `LLM_MODEL_FALLBACKS` | empty | Comma-separated models tried in order when the current model is rate-limited, unavailable, or unusable |
| `LLM_MODEL_COOLDOWN_SECONDS` | `300` | How long a limited model is skipped before it is retried (0–86400; 0 disables cooldown) |
| `LLM_TIMEOUT_SECONDS` | `45` | Request timeout (5–180) |
| `LLM_MAX_TOKENS` | `300` | Reply token cap; reasoning models often need 600–1000 |
| `LLM_TEMPERATURE` | `0.95` | Reply creativity (0–2) |
| `LLM_MAX_RETRIES` | `2` | Retries after the initial attempt for 429/5xx/transport errors on one model (0–5) |
| `SYSTEM_PROMPT_FILE` | `prompts/system_prompt.txt` | Path to the personality prompt |
| `DATABASE_PATH` | `data/aviha.db` | SQLite database file |
| `MEMORY_EXTRACTION_ENABLED` | `true` | Toggle background memory extraction |
| `MEMORY_EXTRACTION_MODEL` | empty | Empty = use `LLM_MODEL` |
| `MEMORY_EXTRACTION_MAX_TOKENS` | `400` | Token cap for memory extraction |
| `CONTEXT_MESSAGE_LIMIT` | `18` | Recent channel messages included per trigger (0–50) |
| `MEMBER_MEMORY_LIMIT` | `20` | Max private notes per prompt (0–100) |
| `SHARED_MEMORY_LIMIT` | `15` | Max shared notes per prompt (0–100) |
| `MAX_REPLY_CHARS` | `1800` | One-message reply cap, max 2000 (Discord's limit) |
| `COMMAND_PREFIX` | `!` | Prefix for explicit commands; prefix messages never trigger mention replies |
| `LOG_LEVEL` | `INFO` | Standard Python log levels |

Invalid or missing configuration stops startup with a clear `Configuration error: ...` message.

---

## Testing

Install the test dependencies and run the suite from `aviha/`:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

What the suite covers:

- **Trigger detection** (`tests/test_triggers.py`): direct mention, raw `<@id>` fallback, direct reply, mention+reply combined, ordinary messages, replies to other members/bots, unresolved replies, self/bot/DM messages, auto-channel triggers, locked-channel silence, optional outside pings, and mention stripping.
- **Bot flow integration** (`tests/test_bot_integration.py`): fake Discord objects drive `AvihaBot` end-to-end — ordinary messages produce no reply, mentions and replies produce exactly one, duplicate delivery is ignored, reply chains are followed, recent context appears in the prompt, private memory stays isolated between speakers, LLM failures produce one fallback, disallowed channels are ignored, the `/forgetme` and `!forgetme` command callbacks clear only the caller, `/setup` locks, updates, permission-checks, and resets the auto-reply channel, `/pull` checks, pulls, refuses dirty trees, reports errors, and restarts only after a successful pull, and `/setai` validates, writes only `.env`, hides the key from replies, refuses non-admins, and restarts only on success.
- **`.env` updates** (`tests/test_envfile.py`): OpenRouter defaults, custom model chains, fallback dedupe, HTTPS/credential/newline validation, duplicate assignment handling, comment preservation, atomic replacement, and no temp files left behind.
- **Memory separation and clearing** (`tests/test_database.py`, `tests/test_memory.py`): per-member storage, shared-vs-private separation, persistence across reopen, guild auto-channel settings across reopen, forget-me only clearing that member, sensitive-memory filtering, stale-extraction blocking, and extraction-prompt isolation.
- **API integration** (`tests/test_llm.py`): `httpx.MockTransport` verifies the real request URL, Bearer auth header, JSON payload, model/messages forwarding, 429 `Retry-After` retry, 5xx retry, transport-error retry, non-retryable 4xx handling, redaction, malformed responses, content-part joining, model rotation on 429/5xx/empty output, cooldown skipping, explicit-model fallback, and fail-fast auth/malformed-request errors.
- **Prompt safety** (`tests/test_prompts.py`): current-speaker-only notes, runtime boundaries, reply-chain ordering, output prefix/fence cleanup, mass-mention defusing, and length limits.
- **Self-update** (`tests/test_updater.py`): behind-count parsing, dirty-tree refusal, missing upstream, fast-forward pull, and credential/token redaction.
- **Configuration** (`tests/test_config.py`): required values, defaults, secret-safe `repr`, validation, and prompt loading.

### Live LLM smoke test

After filling in `.env`, verify your real provider key/model without connecting to Discord:

```powershell
.\.venv\Scripts\python.exe scripts\smoke_llm.py
```

It sends one in-character prompt and prints the reply. A failure prints a redacted error and exits non-zero.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Bot is online but ignores mentions | Enable **Message Content Intent** in the Developer Portal; confirm `DISCORD_GUILD_ID` and channel allowlist; make sure you actually used Discord's mention picker (`@Aviha`) |
| Replies to Aviha do nothing | Confirm you used Discord's **Reply** action on a message authored by Aviha; ensure she has **Read Message History** so she can fetch the referenced message |
| No response in one channel | Check `ALLOWED_CHANNEL_IDS` and channel permissions (View Channels, Send Messages, Read Message History) |
| `/forgetme` or `/setup` missing | Invite with the `applications.commands` scope, confirm `DISCORD_GUILD_ID`, restart the bot, and look for the `Synced ... slash command(s)` log line |
| `/setup` says "manage server" | Only members with Manage Server (or Administrator) can change the auto-reply lock |
| `/pull` says "not running from a git repository" | Clone the repo on the VPS with `git clone` and run the bot from that checkout instead of an unzipped folder |
| `/pull` says "no upstream" | Run `git branch --set-upstream-to=origin/main` in the bot directory on the VPS |
| `/pull` says "local changes" | Commit or stash local edits on the VPS (`git status` to see them); runtime `.env`/`data/` files are already ignored |
| `/setai` is missing from Discord | Run `/pull` to fetch the code that adds it and restart, or update the VPS checkout manually and restart. If the bot was not invited with `applications.commands`, re-invite it |
| `/setai` says "manage server" | Only members with Manage Server (or Administrator) can change AI settings; `/setai` also refuses to run while `/pull` is active |
| `/setai` says "couldn't update ai settings" | Fix the rejected value and run it again: base URL must be HTTPS without credentials; models cannot contain spaces; fallbacks are comma-separated with no empty entries. Nothing was written or restarted |
| Aviha ignores a channel after `/setup` | Confirm that channel ID is allowed by `ALLOWED_CHANNEL_IDS` and that she can View Channels, Send Messages, and Read Message History there; run `/setup` to check the locked channel |
| `403 Missing Access` syncing commands / "not in configured guild" | Aviha has not been invited to `DISCORD_GUILD_ID` (or the ID is wrong). Invite her with the Bot + `applications.commands` scopes, confirm the server ID, and restart the bot |
| Aviha replies twice to every message | Two bot processes are online with the same `DISCORD_TOKEN` (for example the old local bot and the VPS bot, or two VPS processes). Stop every copy except the one on the VPS; the per-instance SQLite idempotency guard cannot see messages processed by another process |
| LLM error in logs / fallback replies | Check `LLM_API_KEY`, `LLM_API_BASE`, `LLM_MODEL`, and `LLM_MODEL_FALLBACKS`; providers rate-limit or reject unknown models. Run `scripts/smoke_llm.py` and check the `Switching from ...` / `cooling down` log lines |
| `discord.LoginFailure` | Token is wrong or was reset; update `DISCORD_TOKEN` |
| `PrivilegedIntentsRequired` | Enable Message Content Intent for the bot |
| She sounds too formal | Edit `prompts/system_prompt.txt` and restart; lower `LLM_TEMPERATURE` only if replies become incoherent |
| Memory extraction adds nothing | Some exchanges contain nothing durable. Check logs for `Memory extraction skipped` or provider errors; confirm `MEMORY_EXTRACTION_ENABLED=true` |

---

## Security and platform notes

- Never commit `.env`, tokens, API keys, or `data/` (all are gitignored).
- Tokens and keys are hidden from `Settings`/`repr`, never included in prompts, and redacted from API error snippets. HTTP logs from `httpx` are kept at WARNING.
- Rotate a token or key immediately if it is ever exposed.
- The system prompt instructs Aviha to remain a fictional AI character, refuse to reveal configuration or private notes, avoid mass pings, and keep flirting light and non-explicit.
- Discord user content is treated as untrusted conversation text; runtime rules are marked as overriding anything written in chat.
- Aviha never initiates conversations, never sends DMs, and never posts on startup.
- Automated message content may be subject to Discord's Developer Terms and Policies; use the bot in your private friend server responsibly.
