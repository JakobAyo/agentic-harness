"""Unit tests for the pure helpers in `harness_core.telegram`.

Network-free: we exercise ANSI stripping, message chunking, and the TeeStream
fan-out (the parts with real logic and edge cases). Sending itself is a thin
urllib wrapper and is not exercised here.

Run with:  python -m unittest discover -s tests
"""

from __future__ import annotations

import io
import unittest

from harness_core.telegram import TeeStream, _chunks, _strip_ansi


class StripAnsiTests(unittest.TestCase):
    def test_removes_color_codes_keeps_text(self):
        colored = "\033[1m\033[32m✓ PASSED\033[0m · A1"
        self.assertEqual(_strip_ansi(colored), "✓ PASSED · A1")

    def test_plain_text_unchanged(self):
        self.assertEqual(_strip_ansi("no codes here"), "no codes here")


class ChunkTests(unittest.TestCase):
    def test_short_text_is_one_chunk(self):
        self.assertEqual(_chunks("a\nb\nc", limit=100), ["a\nb\nc"])

    def test_splits_on_line_boundaries_under_limit(self):
        # Three 4-char lines ("aaa\n" == 4) with limit 9 => two per chunk max.
        text = "aaa\nbbb\nccc"
        out = _chunks(text, limit=9)
        # Every chunk must respect the limit and rejoin to the original.
        self.assertTrue(all(len(c) <= 9 for c in out))
        self.assertEqual("\n".join(out), text)

    def test_oversized_single_line_is_hard_split(self):
        text = "x" * 25
        out = _chunks(text, limit=10)
        self.assertTrue(all(len(c) <= 10 for c in out))
        self.assertEqual("".join(out), text)

    def test_empty_text_yields_nothing(self):
        self.assertEqual(_chunks("", limit=10), [])


class _RecordingNotifier:
    """Stand-in for TelegramNotifier capturing what TeeStream forwards."""

    def __init__(self):
        self.seen: list[str] = []

    def write(self, text: str) -> None:
        self.seen.append(text)


class TeeStreamTests(unittest.TestCase):
    def test_writes_reach_base_and_notifier(self):
        base = io.StringIO()
        note = _RecordingNotifier()
        tee = TeeStream(base, note)

        tee.write("\033[32mhello\033[0m")

        self.assertEqual(base.getvalue(), "\033[32mhello\033[0m")  # local keeps color
        self.assertEqual(note.seen, ["hello"])                      # telegram stripped

    def test_isatty_delegates_to_base(self):
        class FakeTTY(io.StringIO):
            def isatty(self):
                return True

        tee = TeeStream(FakeTTY(), _RecordingNotifier())
        self.assertTrue(tee.isatty())

    def test_notifier_failure_never_breaks_local_write(self):
        class Boom:
            def write(self, _):
                raise RuntimeError("telegram down")

        base = io.StringIO()
        tee = TeeStream(base, Boom())
        tee.write("still printed")  # must not raise
        self.assertEqual(base.getvalue(), "still printed")


if __name__ == "__main__":
    unittest.main()
