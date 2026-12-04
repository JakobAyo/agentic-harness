# Telegram mirror

For long, unattended runs you can mirror the harness's terminal output to a
Telegram chat and watch progress from your phone. Everything the reporter prints
— the run header, per-spec attempts, gate and review results, commits, and the
final summary — is teed to the chat (ANSI color stripped) and batched into
`<pre>` messages, flushed when the buffer fills, the output goes idle for a few
seconds, or the run ends.

It is **optional and best-effort**: local terminal output is unchanged (colors
and all), sending never blocks real work, and a send failure just prints one
warning and continues. Like the rest of the harness it is **stdlib-only**
(`urllib`) — no extra dependency.

The mirror activates **only when it is enabled *and* both credentials are set**
(`HARNESS_TELEGRAM=1`, the default, plus a bot token and a chat id). `--list`
never mirrors. Turn it off for a run with `--no-telegram` (or globally with
`HARNESS_TELEGRAM=0`).

Note that the mirror sends run output — spec titles, gate output excerpts and
reviewer findings — to Telegram's servers. Leave it off for code that must not
leave your machine.

## Setup

1. Message [@BotFather](https://t.me/BotFather), send `/newbot`, and copy the
   **bot token**.
2. Send your new bot any message, then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` and read your **chat id**
   from `result[].message.chat.id`.
3. Put both in `.env` (or pass `--telegram-token` / `--telegram-chat-id`):
   ```bash
   HARNESS_TELEGRAM_TOKEN=123456:ABC-DEF...
   HARNESS_TELEGRAM_CHAT_ID=987654321
   ```

A normal run then also streams to your phone:

```bash
harness                 # mirrors when creds are present
harness --no-telegram   # this run only: local output, no mirror
```

The bot token and chat id are never written to [telemetry](telemetry.md).
See [Configuration](configuration.md) for all related settings.
