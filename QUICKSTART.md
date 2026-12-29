# Quick start

This guide installs Prometeo from scratch and connects it to OpenClaw and Telegram. It covers a local machine or any Linux host that can run OpenClaw. Store tokens and API keys in OpenClaw config or environment variables, and keep them out of git.

Current release versions used by this repository:

| Component | Version |
|---|---|
| Prometeo | `0.1.0` |
| Python | `>=3.11` |
| `fsrs` | `6.3.2` |
| OpenClaw | `>=2026.12.17` |
| Node.js (OpenClaw) | `24.16.0+` on 24.x, or `26.1.0+` |

## 1. Requirements

- Git
- Python 3.11 or newer, with `venv`
- For the chat deploy: OpenClaw 2026.12.17 or newer, a model provider configured in OpenClaw, and a Telegram bot token from [@BotFather](https://t.me/BotFather)
- Optional: a PDF/EPUB/DOCX to Markdown converter
- Optional: a Gemini API key, for diagrams

## 2. Install the Python package

```bash
git clone https://github.com/alessandroferrari/prometeo.git
cd prometeo
python3 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/prometeo --version
```

Expected output: `prometeo 0.1.0`.

Run the offline tests:

```bash
.venv/bin/pip install pytest
.venv/bin/pytest
node --test openclaw/plugin/test/plugin.test.js
```

The CLI can ingest and scope a Markdown file without a model. Mapping, lessons, and quizzes need the OpenClaw backend in the next sections.

```bash
.venv/bin/prometeo ingest path/to/notes.md
.venv/bin/prometeo scope whole
```

By default the CLI writes `prometeo.sqlite` in the working directory. Set `PROMETEO_DB` to choose another file.

## 3. Install OpenClaw

Follow the current [OpenClaw install guide](https://docs.openclaw.ai/install). A typical Linux/macOS path:

```bash
curl -fsSL https://openclaw.ai/install.sh | bash
openclaw --version
```

Confirm the version is `2026.12.17` or newer. Then finish onboarding, connect a chat model, and start the gateway:

```bash
openclaw onboard --install-daemon
openclaw gateway status
openclaw doctor
```

Prometeo uses the model already configured in OpenClaw. Skill calls go through `openclaw infer model run --gateway`.

## 4. Connect Telegram

Create a bot with BotFather and keep the token private. Then:

```bash
openclaw channels add --channel telegram
```

Paste the token when asked. Pair your Telegram account, or approve the first DM:

```bash
openclaw pairing list telegram
openclaw pairing approve telegram <CODE>
```

Check the channel:

```bash
openclaw channels status --probe
```

If `/prometeo_*` commands are missing from the Telegram menu, Telegram's command list may be truncated. Set native skill commands off:

```bash
openclaw config set channels.telegram.commands.nativeSkills false --strict-json
```

For groups, disable BotFather privacy mode or make the bot a group admin so it can see replies. Details: [Telegram setup](https://docs.openclaw.ai/channels/telegram/setup).

## 5. Install the Prometeo plugin and skill

Point the commands below at the checkout from step 2. Use absolute paths.

```bash
PROMETEO_ROOT="$HOME/prometeo"   # change if you cloned elsewhere
PROMETEO_BIN="$PROMETEO_ROOT/.venv/bin/prometeo"
PROMETEO_HOME="${OPENCLAW_STATE_DIR:-$HOME/.openclaw}/prometeo"

mkdir -p "$PROMETEO_HOME/conversations"

openclaw plugins install --link "$PROMETEO_ROOT/openclaw/plugin" --force --accept-capabilities
openclaw plugins enable prometeo --accept-capabilities
```

`--force` confirms the local plugin source. Review the path before you run it.

Load the routing skill and allow the plugin tools. Check the current lists first, then write the combined values so existing entries stay in place:

```bash
openclaw config get skills.load.extraDirs
openclaw config get tools.alsoAllow
```

Example, when those lists are empty:

```bash
openclaw config set skills.load.extraDirs "[\"$PROMETEO_ROOT/openclaw/skills\"]" --strict-json
openclaw config set tools.alsoAllow '["prometeo","group:plugins"]' --strict-json
openclaw config set plugins.entries.prometeo.enabled true --strict-json
openclaw config set plugins.entries.prometeo.hooks.allowConversationAccess true --strict-json
```

If `tools.profile` is `full`, or no restricted profile is set, the plugin tools are usually already available. Restricted profiles such as `coding` need `tools.alsoAllow`.

Configure the plugin. Replace the paths with yours:

```bash
openclaw config set plugins.entries.prometeo.config '{
  "PROMETEO_BIN": "/absolute/path/to/prometeo/.venv/bin/prometeo",
  "PROMETEO_HOME": "/absolute/path/to/.openclaw/prometeo",
  "PROMETEO_BACKEND": "openclaw-infer",
  "PROMETEO_INFER_TRANSPORT": "gateway"
}' --strict-json --merge
```

Optional plugin settings, only when you use them:

| Key | Purpose |
|---|---|
| `PROMETEO_OPENCLAW_BIN` | Path to the `openclaw` binary if it is not on `PATH` |
| `PROMETEO_MODEL` | Override the OpenClaw model for skill calls |
| `PROMETEO_THINKING` | Pass a thinking level to `infer` |
| `PROMETEO_MODEL_TIMEOUT_S` | Skill-call timeout, default `300` |
| `PROMETEO_PDF2MD` | Converter command, see below |
| `PROMETEO_GEMINI_API_KEY` or `GEMINI_API_KEY` | Gemini key for diagrams |
| `PROMETEO_IMAGE_ENABLED` | Set to `0` to turn diagrams off |

Reload and check:

```bash
openclaw plugins reload prometeo
openclaw plugins inspect prometeo --runtime --json
openclaw gateway restart
openclaw health
```

The plugin should list commands such as `prometeo_today` and tools `prometeo_status`, `prometeo_event`, `prometeo_ingest`, and `prometeo_image`.

## 6. Optional: PDF, EPUB, and DOCX

Prometeo converts those files when `PROMETEO_PDF2MD` is a command template with `{in}` and `{out}` placeholders. Example with Pandoc:

```bash
openclaw config set plugins.entries.prometeo.config.PROMETEO_PDF2MD 'pandoc {in} -t markdown -o {out}'
```

Any converter that reads `{in}` and writes Markdown to `{out}` works. Without this setting, Markdown, text, JSON, and URLs still ingest.

## 7. Optional: diagrams

Export `PROMETEO_GEMINI_API_KEY` or `GEMINI_API_KEY` in the gateway environment, or set the same key in `plugins.entries.prometeo.config`. Prometeo also reads a key from the file named by `PROMETEO_GEMINI_KEY_FILE`, or from `~/gemini` if that file exists. Restart the gateway after changing the service environment.

The default image model is `gemini-nano-banana-3`. Override it with `PROMETEO_IMAGE_MODEL`.

## 8. Verify

From the host that runs the gateway:

```bash
"$PROMETEO_BIN" --version
PROMETEO_BACKEND=openclaw-infer PROMETEO_HOME="$PROMETEO_HOME" \
  "$PROMETEO_BIN" --conversation test:default:0 --json sessions
```

The second command should print JSON with `"ok": true`.

Smoke-test a model call:

```bash
openclaw infer model run --gateway --json --prompt 'Return {"ok": true} and nothing else.'
```

Then, in Telegram, send `/prometeo_sessions`. An empty list is a successful first reply.

## 9. First study session

In a Telegram DM with the bot:

1. Send `/prometeo_ingest` with a Markdown URL, or attach a file and say you want to study it.
2. Choose a focus (`whole`, a section, or a description), then confirm with `yes`.
3. Wait for mapping to finish. Ask how far along it is if you want progress.
4. Send `/prometeo_today` or say you want to start.
5. Ask questions in the chat. When the bite is clear, send `/prometeo_done`.
6. Answer the quiz with the buttons or with `A`–`D` / `True` / `False`.
7. Send `/prometeo_another` or `/prometeo_wrap`.

The same loop works in a group. That group keeps its own session, separate from any DM.

## 10. Update

```bash
cd "$PROMETEO_ROOT"
git pull
.venv/bin/pip install -e .
openclaw plugins reload prometeo
openclaw gateway restart
```

Keep OpenClaw at `2026.12.17` or newer. After an OpenClaw upgrade, run `openclaw doctor` and `openclaw plugins inspect prometeo --runtime --json`.

## 11. Troubleshooting

| Symptom | What to check |
|---|---|
| `No model backend is configured` | `PROMETEO_BACKEND=openclaw-infer` in the plugin config, and the gateway can run `openclaw infer` |
| `PROMETEO_BACKEND is set, so --conversation is required` | The plugin always passes `--conversation`. Direct CLI use with a backend must do the same |
| Plugin tools missing in chat | `plugins.entries.prometeo.enabled`, `hooks.allowConversationAccess`, and `tools.alsoAllow` |
| `/prometeo_*` missing in Telegram | `channels.telegram.commands.nativeSkills` |
| PDF ingest refused | `PROMETEO_PDF2MD` is set and the converter writes `{out}` |
| Diagrams unavailable | A Gemini key is visible to the gateway, and `PROMETEO_IMAGE_ENABLED` is not `0` |
| Mapping stops mid-way | Confirm the scope again with `yes`. Successful chunks are cached and mapping resumes |
| Morning reminder missing | The conversation has something due, local time is past `morning_hour` (default 8), and the gateway stayed up |

Plugin events are logged to `$PROMETEO_HOME/plugin.jsonl`. The log records routing metadata, with message text left out.
