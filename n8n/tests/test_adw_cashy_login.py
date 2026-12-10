"""Offline checks for the Cashy n8n adapter: no relay, no Chrome, no ADW runs.

    python3 -m unittest discover -s n8n/tests
"""

import io
import json
from pathlib import Path
import sys
import unittest
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import adw_cashy_login as adapter  # noqa: E402

ALLOW_REASON = ("everyday Chrome: Chrome is asking whether to allow remote debugging: click Allow "
                "in Chrome on this computer, then ask again")


def http_error(url: str, code: int, reason: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, reason, {}, io.BytesIO(b""))


class FakeRelay:
    """The relay as Cashy's adapter sees it, with a clock that moves only when paused."""

    def __init__(self, connected: bool = False, allowed_after_asks: int | None = None,
                 list_error: Exception | None = None, version_error: Exception | None = None) -> None:
        self.up = connected
        self.allowed_after_asks = allowed_after_asks
        self.list_error = list_error
        self.version_error = version_error
        self.asks = 0
        self.now = 0.0

    def fetch(self, url: str, timeout: float) -> bytes:
        if url.endswith("/json/version"):
            if self.version_error:
                raise self.version_error
            return json.dumps({"Browser": "everyday Chrome (relay)", "Relay-Connected": self.up}).encode()
        self.asks += 1
        if self.allowed_after_asks is not None and self.asks >= self.allowed_after_asks:
            self.up = True
        if self.up:
            return b"[]"
        raise self.list_error or http_error(url, 503, ALLOW_REASON)

    def relay(self, wait_seconds: float = 6) -> adapter.ChromeRelay:
        def pause(seconds: float) -> None:
            self.now += seconds
        return adapter.ChromeRelay(9223, wait_seconds=wait_seconds, pause=pause,
                                   clock=lambda: self.now, fetch=self.fetch)


class ChromeRelayTests(unittest.TestCase):
    def test_connected_relay_is_not_asked(self) -> None:
        fake = FakeRelay(connected=True)
        self.assertEqual(fake.relay().check()[0], "connected")
        self.assertEqual(fake.asks, 0)

    def test_allow_clicked_while_waiting_connects(self) -> None:
        fake = FakeRelay(allowed_after_asks=2)
        self.assertEqual(fake.relay().check()[0], "connected")

    def test_unanswered_allow_box_needs_allow_with_the_relays_reason(self) -> None:
        fake = FakeRelay()
        state, message = fake.relay(wait_seconds=6).check()
        self.assertEqual(state, "needs_allow")
        self.assertIn("allow remote debugging", message)
        self.assertGreater(fake.asks, 1)

    def test_slow_first_answer_keeps_asking(self) -> None:
        fake = FakeRelay(list_error=TimeoutError("timed out"))
        state, message = fake.relay().check()
        self.assertEqual(state, "needs_allow")
        self.assertIn("TimeoutError", message)

    def test_relay_down_fails(self) -> None:
        fake = FakeRelay(version_error=urllib.error.URLError("refused"))
        state, message = fake.relay().check()
        self.assertEqual(state, "failed")
        self.assertIn("everyday-chrome-relay.service", message)

    def test_chrome_closed_fails_rather_than_offering_allow(self) -> None:
        reason = "everyday Chrome: Chrome isn't open with remote debugging on (open Chrome)"
        fake = FakeRelay(list_error=http_error("u", 503, reason))
        self.assertEqual(fake.relay().check()[0], "failed")

    def test_a_debug_chrome_without_the_relay_flag_counts_as_connected(self) -> None:
        relay = adapter.ChromeRelay(9222, fetch=lambda url, timeout: b'{"Browser": "Chrome/150"}')
        self.assertEqual(relay.check()[0], "connected")


class ReadBodyTests(unittest.TestCase):
    def test_steps_take_only_a_session(self) -> None:
        self.assertEqual(adapter.read_body("/chrome", {"session": "bati-bofa"}), {"session": "bati-bofa"})
        with self.assertRaises(ValueError):
            adapter.read_body("/open-bank", {"session": "bati-bofa", "said": "yes"})

    def test_allow_needs_the_persons_words(self) -> None:
        body = adapter.read_body("/allow-chrome", {"session": "bati-bofa", "said": " Yes, allow it "})
        self.assertEqual(body["said"], "Yes, allow it")
        for said in ("", "   ", "x" * 201, "yes\nand more", 1):
            with self.assertRaises(ValueError):
                adapter.read_body("/allow-chrome", {"session": "bati-bofa", "said": said})
        with self.assertRaises(ValueError):
            adapter.read_body("/allow-chrome", {"session": "bati-bofa"})

    def test_bad_session_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            adapter.read_body("/chrome", {"session": "../x"})


class ShapeAllowTests(unittest.TestCase):
    def test_pressed(self) -> None:
        reply = adapter.shape_allow("bati-bofa", {"ok": True, "pressed": True, "adw_id": "ab12cd34"})
        self.assertEqual((reply["ok"], reply["state"], reply["pressed"], reply["adw_id"]),
                         (True, "connected", True, "ab12cd34"))

    def test_already_connected(self) -> None:
        reply = adapter.shape_allow("bati-bofa", {"ok": True, "pressed": False})
        self.assertIn("nothing was pressed", reply["message"])

    def test_refused(self) -> None:
        reply = adapter.shape_allow("bati-bofa", {"ok": False, "error": "expected one fresh Allow box, saw 0"})
        self.assertEqual((reply["ok"], reply["state"]), (False, "failed"))
        self.assertIn("saw 0", reply["message"])


class AllowArgvTests(unittest.TestCase):
    def test_words_travel_as_one_argument_with_no_shell(self) -> None:
        steps = adapter.CashySteps(Path("/srv/agent_blocks"), Path("/usr/bin/python3"), "bank_of_america",
                                   9223, False)
        argv = steps.allow_argv("Yes; rm -rf ~", Path("/tmp/out.json"))
        self.assertEqual(argv[argv.index("--words") + 1], "Yes; rm -rf ~")
        self.assertEqual(argv[argv.index("--approved-by") + 1], adapter.APPROVER)
        self.assertTrue(argv[1].endswith("adws/adw_r46_chrome_allow.py"))


if __name__ == "__main__":
    unittest.main()
