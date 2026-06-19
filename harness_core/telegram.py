"""Optional Telegram mirror for the harness terminal output.

When a bot token + chat id are configured, everything the `Reporter` prints is
teed to a Telegram chat, so a run can be watched from a phone while the laptop
is unattended. Stdlib only (`urllib`) -- no pip install, consistent with the
rest of the harness.

How it fits together:
- `TeeStream` wraps the real terminal stream and a `TelegramNotifier`. The
  `Reporter` writes through it, so local output is unchanged (colors and all)
  while an ANSI-stripped copy is buffered for Telegram.
- The notifier batches lines and flushes them as one `<pre>` message on three
  triggers: the buffer approaches Telegram's 4096-char message limit, the
  stream goes idle for a few seconds, or the run ends. The idle flush runs on a
  background daemon thread -- it matters because a single agent call blocks for
  minutes with nothing printed, and we still want the "attempt started" line to
  arrive promptly.
- Sending is best-effort: a failure prints one warning to stderr and the run
  continues. Notifications never block real work.
"""

from __future__ import annotations

import html
import re
import sys
import threading
import time
import urllib.parse
import urllib.request

# Telegram caps a message at 4096 chars; leave headroom for the <pre> wrapper
# and multi-byte glyphs (the limit is on UTF-16 code units, not bytes).
_MSG_LIMIT = 3500
_IDLE_FLUSH_SECS = 4.0   # flush a non-empty buffer after this much silence
_TICK_SECS = 1.0         # how often the idle thread wakes to check
_SEND_TIMEOUT = 10       # per HTTP request
_THROTTLE_SECS = 0.4     # between consecutive messages (Telegram ~1 msg/sec)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text: str) -> str:
    """Drop SGR color/style escape sequences; keep everything else."""
    return _ANSI_RE.sub("", text)


def _chunks(text: str, limit: int = _MSG_LIMIT) -> list[str]:
    """Split `text` into <=limit pieces, preferring line boundaries.

    A line longer than `limit` is hard-sliced. Joining the result with '\\n'
    reproduces the input when no hard-slicing was needed (see tests).
    """
    if not text:
        return []
    out: list[str] = []
    cur = ""
    for line in text.split("\n"):
        while len(line) > limit:  # a single overlong line: hard-slice it
            if cur:
                out.append(cur)
                cur = ""
            out.append(line[:limit])
            line = line[limit:]
        addition = line if not cur else "\n" + line
        if len(cur) + len(addition) > limit:
            out.append(cur)
            cur = line
        else:
            cur += addition
    if cur:
        out.append(cur)
    return out


def _default_warn(msg: str) -> None:
    print(f"[telegram] {msg} (continuing)", file=sys.stderr)


class TelegramNotifier:
    """Buffers text and flushes it to a Telegram chat in batched messages."""

    def __init__(self, token: str, chat_id: str, warn=_default_warn,
                 idle_flush: float = _IDLE_FLUSH_SECS):
        self._token = token
        self._chat_id = chat_id
        self._warn = warn
        self._idle_flush = idle_flush

        self._buf: list[str] = []
        self._last_write = time.monotonic()
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._idle_loop, name="telegram-flush", daemon=True)
        self._thread.start()

    # ----- public API -------------------------------------------------- #

    def write(self, text: str) -> None:
        """Enqueue text; flush eagerly if the buffer is getting large."""
        if not text:
            return
        with self._lock:
            self._buf.append(text)
            self._last_write = time.monotonic()
            over = sum(len(p) for p in self._buf) >= _MSG_LIMIT
        if over:
            self._drain()

    def close(self) -> None:
        """Stop the idle thread and flush whatever is left."""
        self._stop.set()
        self._thread.join(timeout=_TICK_SECS * 2)
        self._drain()

    # ----- internals --------------------------------------------------- #

    def _idle_loop(self) -> None:
        while not self._stop.wait(_TICK_SECS):
            with self._lock:
                idle = (self._buf
                        and time.monotonic() - self._last_write >= self._idle_flush)
            if idle:
                self._drain()

    def _drain(self) -> None:
        """Atomically take the buffer, then send it outside the lock."""
        with self._lock:
            if not self._buf:
                return
            text = "".join(self._buf)
            self._buf.clear()
        for i, chunk in enumerate(_chunks(text)):
            if i:
                time.sleep(_THROTTLE_SECS)
            self._send(chunk)

    def _send(self, text: str) -> None:
        payload = urllib.parse.urlencode({
            "chat_id": self._chat_id,
            "text": f"<pre>{html.escape(text)}</pre>",
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode()
        url = f"https://api.telegram.org/bot{self._token}/sendMessage"
        try:
            with urllib.request.urlopen(
                    urllib.request.Request(url, data=payload),
                    timeout=_SEND_TIMEOUT) as resp:
                resp.read()
        except Exception as e:  # best-effort: never break the run
            self._warn(f"send failed: {e}")


class TeeStream:
    """A write stream that fans out to a base stream and a TelegramNotifier.

    Local output is forwarded verbatim (colors intact); the Telegram copy is
    ANSI-stripped. `isatty` delegates to the base so the Reporter's color
    detection still reflects the real terminal.
    """

    def __init__(self, base, notifier: TelegramNotifier):
        self._base = base
        self._notifier = notifier

    def write(self, s: str) -> int:
        n = self._base.write(s)
        try:
            self._notifier.write(_strip_ansi(s))
        except Exception:
            pass  # mirroring must never break local printing
        return n

    def flush(self) -> None:
        self._base.flush()

    def isatty(self) -> bool:
        return hasattr(self._base, "isatty") and self._base.isatty()

    def __getattr__(self, name):  # delegate everything else (encoding, etc.)
        return getattr(self._base, name)
