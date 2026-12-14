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
        self.assertEqual(adapter.read_body("/chrome", {"session": "bati-bofa"}).session, "bati-bofa")
        with self.assertRaises(ValueError):
            adapter.read_body("/open-bank", {"session": "bati-bofa", "said": "yes"})

    def test_allow_needs_the_persons_words(self) -> None:
        body = adapter.read_body("/allow-chrome", {"session": "bati-bofa", "said": " Yes, allow it "})
        self.assertEqual(body.said, "Yes, allow it")
        for said in ("", "   ", "x" * 201, "yes\nand more", 1):
            with self.assertRaises(ValueError):
                adapter.read_body("/allow-chrome", {"session": "bati-bofa", "said": said})
        with self.assertRaises(ValueError):
            adapter.read_body("/allow-chrome", {"session": "bati-bofa"})

    def test_bad_session_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            adapter.read_body("/chrome", {"session": "../x"})

    def test_every_step_has_a_request_model(self) -> None:
        for path in (*adapter.STEPS, adapter.CHROME_STEP, adapter.ALLOW_STEP, adapter.WATCH_STEP, adapter.LOOK_STEP):
            self.assertIn(path, adapter.REQUESTS)

    def test_a_statement_names_its_month(self) -> None:
        for period in ("September 2026", "Sept 2026", "2026-09", " March 2026 "):
            body = adapter.read_body("/get-statement", {"session": "bati-bofa", "period": period})
            self.assertEqual((body.account, body.again), ("", False))
        for period in ("", "last month", "9/2026", "September", "2026-9", "September 2026; rm -rf ~", 202609):
            with self.assertRaises(ValueError):
                adapter.read_body("/get-statement", {"session": "bati-bofa", "period": period})
        with self.assertRaises(ValueError):
            adapter.read_body("/get-statement", {"session": "bati-bofa"})

    def test_a_statement_account_is_only_the_last_four_digits(self) -> None:
        for account in ("", "6285", "•6285", "x6285"):
            adapter.read_body("/get-statement", {"session": "s", "period": "2026-09", "account": account})
        for account in ("123456789012", "62", "abcd", "6285 6285"):
            with self.assertRaises(ValueError):
                adapter.read_body("/get-statement", {"session": "s", "period": "2026-09", "account": account})

    def test_again_must_be_a_real_boolean(self) -> None:
        self.assertTrue(adapter.read_body("/get-statement", {"session": "s", "period": "2026-09", "again": True}).again)
        with self.assertRaises(ValueError):
            adapter.read_body("/get-statement", {"session": "s", "period": "2026-09", "again": "yes"})

    def test_a_choice_is_a_small_whole_number(self) -> None:
        self.assertEqual(adapter.read_body("/choose-statement", {"session": "s", "number": 2}).number, 2)
        for number in (0, -1, 51, "2", 1.5, True, None):
            with self.assertRaises(ValueError):
                adapter.read_body("/choose-statement", {"session": "s", "number": number})

    def test_the_error_names_the_field_and_never_echoes_the_value(self) -> None:
        with self.assertRaises(ValueError) as caught:
            adapter.read_body("/get-statement", {"session": "s", "period": "hunter2 secret"})
        self.assertIn("period", str(caught.exception))
        self.assertNotIn("hunter2", str(caught.exception))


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


class FakeTab:
    """A bank tab whose page events arrive at set times on a fake clock."""

    def __init__(self, page: "FakePage", tab_id: str) -> None:
        self.page = page
        self.tab_id = tab_id
        self.enabled = False
        self.closed = False

    def call(self, method: str) -> dict:
        self.enabled = method == "Page.enable"
        return {}

    def next_event(self, seconds: float) -> dict | None:
        events = self.page.events.get(self.tab_id, [])
        if events and events[0][0] <= self.page.now + seconds:
            at, event = events.pop(0)
            if event == "gone":
                raise adapter.TabGone("the tab closed")
            self.page.now = max(self.page.now, at)
            return event
        self.page.now += seconds
        return None

    def close(self) -> None:
        self.closed = True


class FakePage:
    """Cashy's page pieces: bank tabs, and a verdict that turns true at `signed_in_at`."""

    def __init__(self, tabs: list[str], signed_in_at: float | None = None,
                 events: dict[str, list] | None = None, unreadable_at: set[float] | None = None) -> None:
        self.tabs = tabs
        self.signed_in_at = signed_in_at
        self.events = events or {}
        self.unreadable_at = unreadable_at or set()
        self.now = 0.0
        self.opened: list[str] = []
        self.reads: list[float] = []

    def bank_tabs(self) -> list[str]:
        return list(self.tabs)

    def open(self, tab_id: str) -> FakeTab:
        self.opened.append(tab_id)
        return FakeTab(self, tab_id)

    def judge(self, tab: FakeTab) -> tuple:
        self.reads.append(self.now)
        if self.now in self.unreadable_at:
            raise ValueError("between documents")
        if self.signed_in_at is not None and self.now >= self.signed_in_at:
            return True, "https://secure.bankofamerica.com/accounts-home/?token=x"
        return False, "https://secure.bankofamerica.com/auth/signon/"

    def watch(self, seconds: float = 600) -> adapter.SignInWatch:
        return adapter.SignInWatch(self, seconds=seconds, clock=lambda: self.now)


def load(at: float, parent: str = "") -> tuple:
    frame = {"id": "f", **({"parentId": parent} if parent else {})}
    return at, {"method": "Page.frameNavigated", "params": {"frame": frame}}


class SignInWatchTests(unittest.TestCase):
    def test_already_signed_in_answers_at_once(self) -> None:
        page = FakePage(["T1"], signed_in_at=0)
        found = page.watch().wait("T1")
        self.assertEqual(found["state"], "signed_in")
        self.assertEqual((found["waited_seconds"], found["page_changes"], found["noticed_in_ms"]), (0, 0, None))

    def test_a_page_event_is_read_the_moment_it_arrives(self) -> None:
        page = FakePage(["T1"], signed_in_at=3.2, events={"T1": [load(3.2)]})
        found = page.watch().wait("T1")
        self.assertEqual(found["state"], "signed_in")
        self.assertEqual(found["waited_seconds"], 3.2)          # not the next 5-second re-read
        self.assertEqual((found["page_changes"], found["noticed_in_ms"]), (1, 0))
        self.assertEqual(found["url"], "https://secure.bankofamerica.com/accounts-home/")   # no query string

    def test_a_page_that_fills_in_after_loading_is_read_again_a_second_later(self) -> None:
        page = FakePage(["T1"], signed_in_at=4.0, events={"T1": [load(3.0)]})
        found = page.watch().wait("T1")
        self.assertEqual(found["waited_seconds"], 4.0)
        self.assertEqual(page.reads, [0.0, 3.0, 4.0])

    def test_a_subframe_loading_is_not_a_page_change(self) -> None:
        page = FakePage(["T1"], signed_in_at=2.0, events={"T1": [load(2.0, parent="top")]})
        found = page.watch().wait("T1")
        self.assertEqual((found["page_changes"], found["waited_seconds"]), (0, 5.0))   # caught by the quiet re-read

    def test_a_page_between_documents_is_read_again(self) -> None:
        page = FakePage(["T1"], signed_in_at=2.0, events={"T1": [load(2.0)]}, unreadable_at={2.0})
        found = page.watch().wait("T1")
        self.assertEqual((found["state"], found["waited_seconds"]), ("signed_in", 3.0))

    def test_nobody_signs_in(self) -> None:
        page = FakePage(["T1"])
        found = page.watch(seconds=12).wait("T1")
        self.assertEqual((found["state"], found["waited_seconds"]), ("timed_out", 12.0))

    def test_a_closed_tab_moves_to_the_bank_tab_open_now(self) -> None:
        page = FakePage(["T1", "T2"], signed_in_at=2.0, events={"T1": [(1.0, "gone")]})
        watch = page.watch()
        original = page.bank_tabs
        page.bank_tabs = lambda: ["T2"] if page.opened else original()
        found = watch.wait("T1")
        self.assertEqual((found["state"], page.opened), ("signed_in", ["T1", "T2"]))

    def test_cashys_own_tab_is_preferred(self) -> None:
        page = FakePage(["T1", "T2"], signed_in_at=0)
        page.watch().wait("T2")
        self.assertEqual(page.opened, ["T2"])

    def test_no_bank_tab_fails(self) -> None:
        found = FakePage([]).watch().wait("T1")
        self.assertEqual(found["state"], "failed")
        self.assertIn("No bank tab", found["message"])

    def test_wait_takes_only_a_session(self) -> None:
        self.assertEqual(adapter.read_body("/wait-signed-in", {"session": "bati-bofa"}).session, "bati-bofa")
        with self.assertRaises(ValueError):
            adapter.read_body("/wait-signed-in", {"session": "bati-bofa", "said": "yes"})


class StatementArgvTests(unittest.TestCase):
    def steps(self, launch: bool = False) -> adapter.CashySteps:
        return adapter.CashySteps(Path("/srv/agent_blocks"), Path("/usr/bin/python3"), "bank_of_america", 9223, launch)

    def test_get_statement_runs_the_statement_adw_for_that_bank_only(self) -> None:
        request = adapter.read_body("/get-statement", {"session": "bati-bofa", "period": "September 2026",
                                                       "account": "6285", "again": True})
        argv = self.steps().argv("/get-statement", request, Path("/tmp/out.json"))
        self.assertTrue(argv[1].endswith("adws/adw_cashy_get_statement.py"))
        self.assertEqual(argv[argv.index("--period") + 1], "September 2026")
        self.assertEqual(argv[argv.index("--account") + 1], "6285")
        self.assertEqual(argv[argv.index("--bank") + 1], "bank_of_america")
        self.assertEqual(argv[argv.index("--actor") + 1], "n8n")
        self.assertIn("--again", argv)
        self.assertNotIn("--launch-chrome", argv)         # downloading never starts a Chrome

    def test_optional_flags_are_left_out(self) -> None:
        request = adapter.read_body("/get-statement", {"session": "s", "period": "2026-09"})
        argv = self.steps().argv("/get-statement", request, Path("/tmp/out.json"))
        self.assertNotIn("--account", argv)
        self.assertNotIn("--again", argv)

    def test_the_period_travels_as_one_argument_with_no_shell(self) -> None:
        argv = self.steps().argv("/get-statement", adapter.read_body("/get-statement", {"session": "s", "period": "May 2026"}),
                                 Path("/tmp/out.json"))
        self.assertEqual(argv[argv.index("--period") + 1], "May 2026")

    def test_choosing_presses_a_numbered_option(self) -> None:
        request = adapter.read_body("/choose-statement", {"session": "bati-bofa", "number": 3})
        argv = self.steps().argv("/choose-statement", request, Path("/tmp/out.json"))
        self.assertTrue(argv[1].endswith("adws/adw_cashy_click_number.py"))
        self.assertEqual(argv[argv.index("--number") + 1], "3")
        self.assertNotIn("--bank", argv)

    def test_only_open_bank_may_start_chrome_and_only_when_told_to(self) -> None:
        request = adapter.read_body("/open-bank", {"session": "s"})
        self.assertIn("--launch-chrome", self.steps(True).argv("/open-bank", request, Path("/tmp/o.json")))
        self.assertNotIn("--launch-chrome", self.steps(False).argv("/open-bank", request, Path("/tmp/o.json")))
        again = adapter.read_body("/get-statement", {"session": "s", "period": "2026-09"})
        self.assertNotIn("--launch-chrome", self.steps(True).argv("/get-statement", again, Path("/tmp/o.json")))


def statement_outcome(status: str, detail: str = "", state: str = "ready", ok: bool = True,
                      goal: str = "statement_download", question: str = "") -> dict:
    return {"ok": ok, "line": "Downloaded eStmt_2026-09-18.pdf (81,234 bytes)", "data": {
        "state": state, "adw_id": "ab12cd34", "events": [],
        "session": {"state": state, "bank": "bank_of_america", "url": "https://secure.bankofamerica.com/x",
                    "question": question,
                    "task": {"goal": goal, "status": status, "detail": detail, "period": {"year": 2026, "month": 9}}}}}


class ShapeStatementTests(unittest.TestCase):
    def test_a_downloaded_statement_names_its_file(self) -> None:
        path = "/mnt/c/Users/NewUser/Downloads/BrowserRecorder/eStmt_2026-09-18.pdf"
        reply = adapter.shape_statement("get_statement", "bati-bofa", statement_outcome("completed", path))
        self.assertEqual((reply["ok"], reply["task_status"], reply["file"], reply["path"], reply["period"]),
                         (True, "completed", "eStmt_2026-09-18.pdf", path, "2026-09"))
        self.assertEqual(reply["adw_id"], "ab12cd34")

    def test_a_windows_path_gives_the_same_file_name(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", statement_outcome(
            "completed", "C:\\Users\\NewUser\\Downloads\\BrowserRecorder\\eStmt_2026-09-18.pdf"))
        self.assertEqual(reply["file"], "eStmt_2026-09-18.pdf")

    def test_a_task_that_ended_without_a_file_has_no_path(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", statement_outcome("completed", "you said no"))
        self.assertEqual((reply["task_status"], reply["path"], reply["file"]), ("completed", "", ""))

    def test_a_failure_carries_no_path_even_if_its_reason_looks_like_one(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", statement_outcome(
            "failed", "no file arrived in /mnt/c/x", ok=False))
        self.assertEqual((reply["ok"], reply["task_status"], reply["path"]), (False, "failed", ""))

    def test_a_question_is_passed_on_for_the_person(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", statement_outcome(
            "waiting", state="awaiting_user_input", question="Several things mention September 2026:\n  1. A\n  2. B"))
        self.assertEqual((reply["state"], reply["task_status"]), ("awaiting_user_input", "waiting"))
        self.assertIn("1. A", reply["question"])

    def test_another_task_is_not_mistaken_for_a_statement(self) -> None:
        reply = adapter.shape_statement("choose_statement", "s", statement_outcome(
            "completed", "/mnt/c/x/y.pdf", goal="login"))
        self.assertEqual((reply["task_status"], reply["path"]), ("", ""))

    def test_a_missing_outcome_is_still_a_clean_reply(self) -> None:
        reply = adapter.shape_statement("get_statement", "s", {})
        self.assertEqual((reply["ok"], reply["task_status"], reply["file"], reply["period"]), (False, "", "", ""))


class SignInLookTests(unittest.TestCase):
    def look(self, verdict: tuple | Exception, tabs: list[str] | None = None) -> tuple[dict, FakePage]:
        page = FakePage(["T1"] if tabs is None else tabs)
        if isinstance(verdict, Exception):
            def judge(tab: FakeTab) -> tuple:
                raise verdict
            page.judge = judge        # type: ignore[method-assign]
        else:
            page.judge = lambda tab: verdict    # type: ignore[method-assign]
        return adapter.SignInLook(page).look("T1"), page

    def test_a_sign_out_link_means_signed_in(self) -> None:
        found, page = self.look((True, "https://secure.bankofamerica.com/accounts-home/?token=x"))
        self.assertEqual((found["state"], found["url"]), ("signed_in", "https://secure.bankofamerica.com/accounts-home/"))
        self.assertEqual(page.opened, ["T1"])

    def test_a_sign_in_form_means_signed_out(self) -> None:
        self.assertEqual(self.look((False, "https://secure.bankofamerica.com/login/"))[0]["state"], "signed_out")

    def test_a_page_with_no_sign_either_way_is_unclear(self) -> None:
        self.assertEqual(self.look((None, "https://example.com/"))[0]["state"], "unclear")

    def test_a_page_between_documents_is_unclear_not_an_error(self) -> None:
        self.assertEqual(self.look(ValueError("between documents"))[0]["state"], "unclear")

    def test_no_bank_tab_fails(self) -> None:
        found, page = self.look((True, ""), tabs=[])
        self.assertEqual(found["state"], "failed")
        self.assertEqual(page.opened, [])

    def test_the_tab_is_always_let_go(self) -> None:
        page = FakePage(["T1"])
        opened: list[FakeTab] = []
        original = page.open
        page.open = lambda tab_id: opened.append(original(tab_id)) or opened[-1]    # type: ignore[method-assign]
        page.judge = lambda tab: (_ for _ in ()).throw(ValueError("x"))             # type: ignore[method-assign]
        adapter.SignInLook(page).look("T1")
        self.assertTrue(opened[0].closed)

    def test_it_looks_at_cashys_own_tab_first(self) -> None:
        _, page = self.look((True, ""), tabs=["T0", "T1"])
        self.assertEqual(page.opened, ["T1"])


class FakeSteps(adapter.CashySteps):
    """CashySteps whose ADW runs are answered from a script instead of a subprocess."""

    def __init__(self, outcomes: list) -> None:
        super().__init__(Path("/srv/agent_blocks"), Path("/usr/bin/python3"), "bank_of_america", 9223, False)
        self.outcomes = outcomes
        self.ran: list[list[str]] = []

    def adw(self, argv):       # type: ignore[override]
        self.ran.append(argv(Path("/tmp/out.json")))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class RunTests(unittest.TestCase):
    def run_step(self, steps: FakeSteps, path: str, body: dict) -> dict:
        return steps.run(path, adapter.read_body(path, body))

    def test_a_statement_step_runs_its_adw_and_is_shaped_as_a_statement(self) -> None:
        steps = FakeSteps([statement_outcome("completed", "/mnt/c/x/eStmt.pdf")])
        reply = self.run_step(steps, "/get-statement", {"session": "bati-bofa", "period": "September 2026"})
        self.assertEqual((reply["operation"], reply["file"]), ("get_statement", "eStmt.pdf"))
        self.assertEqual(len(steps.ran), 1)

    def test_a_sign_in_step_keeps_its_old_shape(self) -> None:
        steps = FakeSteps([statement_outcome("completed", goal="login")])
        reply = self.run_step(steps, "/logged-in", {"session": "bati-bofa"})
        self.assertNotIn("task_status", reply)

    def test_an_adw_with_no_outcome_is_a_failed_reply_not_a_crash(self) -> None:
        steps = FakeSteps([adapter.NoOutcome("Cashy gave no outcome (exit 1)")])
        reply = self.run_step(steps, "/get-statement", {"session": "s", "period": "2026-09"})
        self.assertEqual((reply["ok"], reply["state"]), (False, "failed"))
        self.assertIn("no outcome", reply["message"])

    def test_still_signed_in_reads_the_page_after_asking_where_cashys_tab_is(self) -> None:
        steps = FakeSteps([{"ok": True, "data": {"session": {"target_id": "T2"}}}])
        page = FakePage(["T1", "T2"])
        page.judge = lambda tab: (False, "https://secure.bankofamerica.com/login/")     # type: ignore[method-assign]
        steps.page = page                 # type: ignore[assignment]
        reply = self.run_step(steps, "/still-signed-in", {"session": "bati-bofa"})
        self.assertEqual((reply["ok"], reply["state"], reply["operation"]), (True, "signed_out", "still_signed_in"))
        self.assertEqual(page.opened, ["T2"])
        self.assertIn("adw_cashy_status.py", steps.ran[0][1])


if __name__ == "__main__":
    unittest.main()
