"""Expose Cashy's Bank of America steps to n8n on the machine whose Chrome Cashy drives: signing in, then
downloading one month's statement.

Each request runs one of Cashy's own ADWs (`adws/adw_cashy_<op>.py`), so every step gets its usual
ADW id and run record. The adapter adds no browser logic of its own:

    POST /chrome        (the relay itself)       can Cashy reach Chrome? Asking starts the relay's one
                                                 connection, so Chrome shows its Allow box; this waits
                                                 up to 30s for someone to click it
    POST /allow-chrome  adw_r46_chrome_allow.py  press that Allow box, because the person just said yes
    POST /open-bank     adw_cashy_open_bank.py   open the sign-in page; Cashy presses Log In only on a
                                                 form Chrome's password manager already filled
    POST /click-login   adw_cashy_click_login.py press Log In again, or hand the sign-in to the person
    POST /wait-signed-in (Chrome's own events)   listen to the bank tab's page events over its DevTools
                                                 websocket and answer the moment Cashy's page reader sees
                                                 the person signed in (up to 10 minutes); n8n then asks
                                                 /logged-in, so Cashy confirms and records it as usual
    POST /logged-in     adw_cashy_logged_in.py   the person says they are in; Cashy checks the page
    POST /still-signed-in (Chrome's own page)    read the bank tab once with Cashy's page reader: a sign-out
                                                 link is signed_in, a sign-in form is signed_out, anything
                                                 else (a post-login offers page) is unclear. Banks sign
                                                 people out when idle
    POST /get-statement adw_cashy_get_statement.py  download one month's statement as a PDF (Cashy's
                                                 learned route first, else she explores to the statements
                                                 page); a month that matches several links comes back as a
                                                 question
    POST /choose-statement adw_cashy_click_number.py  answer that question with an option number; Cashy
                                                 then finishes the download
    POST /status        adw_cashy_status.py      where the session rests

Every body is a small JSON object whose keys are listed in the request models below (`session` always;
`said` for /allow-chrome; `period`, `account`, `again` for /get-statement; `number` for /choose-statement).
Extra keys are refused. /allow-chrome's `said` is the words the person chose or spoke. Their yes is the
approval; pressing the box is only their hand, for people who can't use a mouse or keyboard (EG's
hands-free rule). The bank, the DevTools port and the actor come from this process's own flags, never from
the caller. The actor is never "user", so nothing sent through n8n can approve a payment or transfer, and a
statement is only downloaded, never imported into any books. Nobody types, reads or stores a password or
code here.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

MAX_BODY_BYTES = 4 * 1024
STEP_SECONDS = 150
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
# "September 2026", "Sept 2026" or "2026-09": what Cashy's period parser reads without guessing.
PERIOD = re.compile(r"(?:[A-Za-z]{3,9}\.? \d{4}|\d{4}-\d{2})")
ACCOUNT = re.compile(r"[•*xX]?\d{4}")       # the last four digits, masked or bare; never a full number
ACTOR = "n8n"
# Steps that run one Cashy ADW: the script each one runs. Their request models are in REQUESTS.
STEPS = {
    "/open-bank": "adw_cashy_open_bank.py",
    "/click-login": "adw_cashy_click_login.py",
    "/logged-in": "adw_cashy_logged_in.py",
    "/status": "adw_cashy_status.py",
    "/get-statement": "adw_cashy_get_statement.py",
    "/choose-statement": "adw_cashy_click_number.py",
}
BANK_STEPS = {"/open-bank", "/get-statement"}    # told which bank by this process, not by the caller
LAUNCH_STEPS = {"/open-bank"}                    # may start the debug Chrome when --launch-chrome is set
CHROME_STEP = "/chrome"
ALLOW_STEP = "/allow-chrome"
WATCH_STEP = "/wait-signed-in"
LOOK_STEP = "/still-signed-in"
# Presses Chrome's "Allow remote debugging?" box through the Windows desktop. Despite the name it
# serves any machine whose relay listens on 127.0.0.1:9223, as BATI's and R46's do.
ALLOW_ADW = "adw_r46_chrome_allow.py"
APPROVER = "the person, through the n8n form"
MAX_SAID = 200
CHROME_WAIT_SECONDS = 30
# The one `private` key a sign-in step sets: a status word, never a value from the page.
PASSED_PRIVATE = ("sign_in",)


class StepRequest(BaseModel):
    """A request body: the session, and nothing else unless a subclass names it."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    session: str

    @field_validator("session")
    @classmethod
    def _session(cls, value: str) -> str:
        if not SESSION.fullmatch(value):
            raise ValueError("session is letters, digits, . _ - (at most 64)")
        return value

    def flags(self) -> list[str]:
        """The ADW's own flags this request adds to the usual ones."""
        return []


class AllowRequest(StepRequest):
    said: str

    @field_validator("said")
    @classmethod
    def _said(cls, value: str) -> str:
        said = value.strip()
        if not said or len(said) > MAX_SAID or not said.isprintable():
            raise ValueError(f"said is the person's words: one line of up to {MAX_SAID} characters")
        return said


class StatementRequest(StepRequest):
    """One month's statement. `account` is optional: the last four digits, to tell two accounts apart."""

    period: str
    account: str = ""
    again: bool = False

    @field_validator("period")
    @classmethod
    def _period(cls, value: str) -> str:
        period = value.strip()
        if not PERIOD.fullmatch(period):
            raise ValueError('period is a month and year, like "September 2026" or "2026-09"')
        return period

    @field_validator("account")
    @classmethod
    def _account(cls, value: str) -> str:
        account = value.strip()
        if account and not ACCOUNT.fullmatch(account):
            raise ValueError("account is the last four digits only, like 6285")
        return account

    def flags(self) -> list[str]:
        return ["--period", self.period, *(["--account", self.account] if self.account else []),
                *(["--again"] if self.again else [])]


class ChoiceRequest(StepRequest):
    number: int = Field(ge=1, le=50)

    def flags(self) -> list[str]:
        return ["--number", str(self.number)]


# What each path takes. A step that isn't listed here is not a step.
REQUESTS: dict[str, type[StepRequest]] = {
    **{path: StepRequest for path in (*STEPS, CHROME_STEP, WATCH_STEP, LOOK_STEP)},
    "/get-statement": StatementRequest,
    "/choose-statement": ChoiceRequest,
    ALLOW_STEP: AllowRequest,
}


def read_body(path: str, payload: Any) -> StepRequest:
    """The request body a step takes, checked; ValueError says what to send instead."""
    try:
        return REQUESTS[path].model_validate(payload)
    except ValidationError as error:
        raise ValueError("; ".join(f"{'.'.join(map(str, e['loc'])) or 'body'}: {e['msg']}"
                                   for e in error.errors())) from None


class ChromeRelay:
    """Cashy's way into Chrome: the relay on --chrome-port, which holds one DevTools connection.

    Asking for Chrome's tabs starts that connection, and Chrome then shows its Allow box until a
    person answers it. This only asks and watches; it never answers the box.
    """

    def __init__(self, port: int, wait_seconds: float = CHROME_WAIT_SECONDS,
                 pause: Callable[[float], None] = time.sleep,
                 clock: Callable[[], float] = time.monotonic,
                 fetch: Callable[[str, float], bytes] | None = None) -> None:
        self.base = f"http://127.0.0.1:{port}"
        self.wait_seconds = wait_seconds
        self.pause = pause
        self.clock = clock
        self.fetch = fetch or self._fetch

    def check(self) -> tuple[str, str]:
        """("connected" | "needs_allow" | "failed", what to tell the person)."""
        try:
            if self.connected():
                return "connected", "Cashy can reach Chrome."
        except (OSError, ValueError) as error:
            return "failed", (f"Cashy's Chrome relay is not answering at {self.base} "
                              f"({type(error).__name__}); check everyday-chrome-relay.service")
        deadline = self.clock() + self.wait_seconds
        reason = "Chrome did not answer"
        while True:
            reason = self.ask() or reason
            if "isn't open" in reason:
                return "failed", f"Cashy can't reach Chrome: {reason}"
            try:
                if self.connected():
                    return "connected", "Cashy can reach Chrome."
            except (OSError, ValueError):
                pass
            if self.clock() >= deadline:
                return "needs_allow", (f"Chrome has not let Cashy in yet ({reason}). Say yes and "
                                       "Cashy presses Allow for you, or click Allow in Chrome yourself.")
            self.pause(2)

    def connected(self) -> bool:
        version = json.loads(self.fetch(self.base + "/json/version", 5))
        # A relay says whether its connection is up; a debug Chrome answering here is up already.
        return bool(version.get("Relay-Connected", True))

    def ask(self) -> str:
        """Ask for the tabs: "" when Chrome answered, else why not (the relay's 503 reason)."""
        try:
            self.fetch(self.base + "/json/list", 15)
            return ""
        except urllib.error.HTTPError as error:
            return str(error.reason or f"HTTP {error.code}")
        except (OSError, ValueError) as error:
            return f"the relay did not answer ({type(error).__name__})"

    @staticmethod
    def _fetch(url: str, timeout: float) -> bytes:
        with urllib.request.urlopen(url, timeout=timeout) as reply:
            return reply.read()


class TabGone(Exception):
    """The bank tab closed, or its DevTools websocket dropped."""


class BankTab:
    """One bank tab over its own DevTools websocket, through the relay.

    Chrome pushes this tab's page events down the socket the moment they happen; `next_event`
    hands them over one at a time. `current_url`, `title` and `interactive_elements` are the three
    things Cashy's page reader reads, so Cashy's own reader judges the page.
    """

    def __init__(self, socket_: Any, interactive_js: str, summary: Any) -> None:
        self.ws = socket_
        self.interactive_js = interactive_js
        self.summary = summary
        self.sent = 0
        self.queued: list[dict[str, Any]] = []

    def call(self, method: str, params: dict[str, Any] | None = None, seconds: float = 10.0) -> dict[str, Any]:
        self.sent += 1
        wanted = self.sent
        self.ws.send_text(json.dumps({"id": wanted, "method": method, "params": params or {}}))
        deadline = time.monotonic() + seconds
        while True:
            message = self._receive(deadline - time.monotonic())
            if message is None:
                raise TabGone(f"Chrome did not answer {method} within {round(seconds)}s")
            if message.get("id") == wanted:
                if "error" in message:
                    raise ValueError(f"{method}: {message['error'].get('message', message['error'])}")
                return message.get("result", {})
            if "method" in message:
                self.queued.append(message)

    def next_event(self, seconds: float) -> dict[str, Any] | None:
        """The next page event Chrome pushed, waiting up to `seconds`; None when the tab was quiet."""
        if self.queued:
            return self.queued.pop(0)
        while True:
            message = self._receive(seconds)
            if message is None or "method" in message:
                return message

    def evaluate(self, expression: str) -> Any:
        result = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True})
        if "exceptionDetails" in result:
            raise ValueError("the page's script failed")
        return result.get("result", {}).get("value")

    @property
    def current_url(self) -> str:
        return str(self.evaluate("location.href") or "")

    @property
    def title(self) -> str:
        return str(self.evaluate("document.title") or "")

    def interactive_elements(self, limit: int = 60) -> list[Any]:
        rows = self.evaluate(f"(function () {{ {self.interactive_js} }})({int(limit)})") or []
        return [self.summary.model_validate(row) for row in rows]

    def close(self) -> None:
        self.ws.close()

    def _receive(self, seconds: float) -> dict[str, Any] | None:
        # Wait for the socket to have something before reading, so a read never stops halfway
        # through a frame (the websocket keeps what it has already read in its own buffer).
        if not self.ws._buffer:
            ready, _, _ = select.select([self.ws._sock], [], [], max(0.0, seconds))
            if not ready:
                return None
        self.ws.settimeout(10)
        try:
            text = self.ws.recv_text()
        except Exception as error:  # OSError, or the websocket's own error when the relay closes the tab's socket
            raise TabGone(str(error) or type(error).__name__) from None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return {}


class CashyPage:
    """Cashy's own pieces the sign-in watch borrows from agent_blocks: her page reader, the bank's
    profile, her rule for "on the bank's own site", and the stdlib DevTools websocket."""

    def __init__(self, adws: Path, bank: str, port: int) -> None:
        if str(adws) not in sys.path:
            sys.path.insert(0, str(adws))
        from browser_workflows.models import ElementSummary
        from browser_workflows.playback.selenium_browser import INTERACTIVE_JS
        from cashy.actions.bank_actions import on_hosts
        from cashy.banks.profiles import ALL_BANKS
        from cashy.page.reader import DomPageReader
        from cdp_browser.websocket import StdlibWebSocket
        self.profile = next(profile for profile in ALL_BANKS if profile.key == bank)
        self.hosts = list(self.profile.hosts)
        self.reader = DomPageReader()
        self.on_hosts = on_hosts
        self.base = f"127.0.0.1:{port}"
        self._socket = StdlibWebSocket
        self._js = INTERACTIVE_JS
        self._summary = ElementSummary

    def bank_tabs(self) -> list[str]:
        """Ids of the open tabs on the bank's own site, as the relay lists them."""
        with urllib.request.urlopen(f"http://{self.base}/json/list", timeout=15) as reply:
            listed = json.loads(reply.read())
        return [tab["id"] for tab in listed
                if tab.get("type") == "page" and self.on_hosts(str(tab.get("url", "")), self.hosts)]

    def open(self, target_id: str) -> BankTab:
        return BankTab(self._socket(f"ws://{self.base}/devtools/page/{target_id}", 10.0), self._js, self._summary)

    def judge(self, tab: BankTab) -> tuple[bool | None, str]:
        """Cashy's verdict on the page now: True only when it shows a way to sign out."""
        page = self.reader.snapshot(tab, self.profile)
        return (page.signed_in if self.on_hosts(page.url, self.hosts) else None), page.url


# The page events that mean "the tab may show something new": a load, or a page change inside one.
PAGE_EVENTS = {"Page.loadEventFired", "Page.domContentEventFired", "Page.navigatedWithinDocument",
               "Page.frameNavigated"}
WATCH_SECONDS = 600
QUIET_RECHECK_SECONDS = 5.0     # a quiet tab is read again this often, in case Chrome sent nothing
AFTER_EVENT_RECHECK_SECONDS = 1.0   # a page that changed is read again a moment later, as it fills in
MAX_RECONNECTS = 3


def pick_bank_tab(page: Any, target_id: str) -> str:
    """Cashy's own tab if it is still open, else the first tab on the bank's site, else ""."""
    tabs = page.bank_tabs()
    if target_id in tabs:
        return target_id
    return tabs[0] if tabs else ""


class SignInLook:
    """Read the bank tab once and say what Cashy's page reader sees. It reads; it never types, clicks
    or navigates. A bank signs people out when they sit idle, so this runs before a statement is asked for."""

    VERDICTS = {True: "signed_in", False: "signed_out", None: "unclear"}

    def __init__(self, page: Any) -> None:
        self.page = page

    def look(self, target_id: str) -> dict[str, Any]:
        try:
            tab_id = pick_bank_tab(self.page, target_id)
            if not tab_id:
                return self.result("failed", "No bank tab is open in Chrome.")
            tab = self.page.open(tab_id)
        except Exception as error:
            return self.result("failed", f"Cashy could not look at the bank tab ({type(error).__name__}).")
        try:
            signed_in, url = self.page.judge(tab)
        except (ValueError, TabGone):       # between documents, or the tab closed under her
            return self.result("unclear", "The bank page was changing; Cashy could not read it.")
        finally:
            tab.close()
        state = self.VERDICTS[signed_in]
        said = {"signed_in": "The bank page shows Cashy a way to sign out: still signed in.",
                "signed_out": "The bank page shows a sign-in form: the bank signed you out.",
                "unclear": "Cashy can't tell from this page whether you are signed in (an offer or notice page has no sign-out link)."}
        return self.result(state, said[state], url)

    @staticmethod
    def result(state: str, message: str, url: str = "") -> dict[str, Any]:
        return {"state": state, "message": message, "url": url.split("?")[0]}


class SignInWatch:
    """Listen to the bank tab's page events over its DevTools websocket and answer the moment
    Cashy's page reader sees the person signed in. It reads; it never types, clicks or navigates."""

    def __init__(self, page: Any, seconds: float = WATCH_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.page = page
        self.seconds = seconds
        self.clock = clock

    def wait(self, target_id: str) -> dict[str, Any]:
        start = self.clock()
        deadline = start + self.seconds
        heard = 0
        drops = 0
        while True:
            try:
                tab_id = self.pick(target_id)
            except (OSError, ValueError) as error:
                return self.result("failed", f"Cashy's Chrome relay did not list the tabs ({type(error).__name__}).",
                                   start, heard)
            if not tab_id:
                return self.result("failed", "No bank tab is open in Chrome any more.", start, heard)
            try:
                tab = self.page.open(tab_id)
            except Exception as error:
                return self.result("failed", f"Cashy could not listen to the bank tab ({type(error).__name__}).",
                                   start, heard)
            try:
                tab.call("Page.enable")
                found = self.listen(tab, start, deadline)
                heard += found["page_changes"]
                return self.result(found["state"], found["message"], start, heard, found)
            except TabGone:
                drops += 1
                if drops > MAX_RECONNECTS or self.clock() >= deadline:
                    return self.result("failed", "The bank tab kept closing while Cashy listened.", start, heard)
                target_id = ""          # the tab went: take whichever bank tab is open now
            finally:
                tab.close()

    def listen(self, tab: Any, start: float, deadline: float) -> dict[str, Any]:
        heard = 0
        last_event: float | None = None
        just_changed = False
        check_at = self.clock()
        while True:
            now = self.clock()
            if now >= check_at:
                try:
                    signed_in, url = self.page.judge(tab)
                except ValueError:      # the page was between documents: read it again shortly
                    signed_in, url = None, ""
                    just_changed = True
                if signed_in is True:
                    noticed = None if last_event is None else round((self.clock() - last_event) * 1000)
                    return {"state": "signed_in", "url": url, "page_changes": heard, "noticed_in_ms": noticed,
                            "message": "Cashy sees the signed-in page. She will now confirm it."}
                # A page that just changed is read again a moment later, as it fills in.
                check_at = now + (AFTER_EVENT_RECHECK_SECONDS if just_changed else QUIET_RECHECK_SECONDS)
                just_changed = False
            if now >= deadline:
                return {"state": "timed_out", "url": "", "page_changes": heard, "noticed_in_ms": None,
                        "message": f"Nobody signed in within {round(self.seconds / 60)} minutes."}
            event = tab.next_event(max(0.0, min(check_at, deadline) - self.clock()))
            if (event and event.get("method") in PAGE_EVENTS
                    and not event.get("params", {}).get("frame", {}).get("parentId")):
                heard += 1
                last_event = check_at = self.clock()
                just_changed = True

    def pick(self, target_id: str) -> str:
        return pick_bank_tab(self.page, target_id)

    def result(self, state: str, message: str, start: float, heard: int,
               found: dict[str, Any] | None = None) -> dict[str, Any]:
        found = found or {}
        return {"state": state, "message": message, "url": str(found.get("url") or "").split("?")[0],
                "waited_seconds": round(self.clock() - start, 1), "page_changes": heard,
                "noticed_in_ms": found.get("noticed_in_ms")}


def shape_allow(session: str, outcome: dict[str, Any]) -> dict[str, Any]:
    """adw_r46_chrome_allow.py's outcome as n8n sees it."""
    ok = bool(outcome.get("ok"))
    if not ok:
        message = f"Chrome was not allowed: {outcome.get('error') or 'no reason given'}"
    elif outcome.get("pressed"):
        message = "Cashy pressed Allow in Chrome and can reach it now."
    else:
        message = "Chrome had already let Cashy in; nothing was pressed."
    return {**step_reply("allow_chrome", session, ok, "connected" if ok else "failed", message,
                         str(outcome.get("adw_id") or "")),
            "pressed": bool(outcome.get("pressed"))}


def step_reply(operation: str, session: str, ok: bool, state: str, message: str,
               adw_id: str = "") -> dict[str, Any]:
    return {"operation": operation, "ok": ok, "state": state, "message": message,
            "session": session, "bank": "", "url": "", "question": "", "adw_id": adw_id, "events": []}


class NoOutcome(Exception):
    """An ADW ran but left no outcome file; the message says why."""


class CashySteps:
    """Run one Cashy step at a time: there is one Chrome and one session tab.

    Each path is one Command in `handlers`; a path with no handler of its own runs the ADW in `STEPS`
    and has its outcome shaped by `SHAPERS`.
    """

    def __init__(self, agent_blocks: Path, python: Path, bank: str, chrome_port: int,
                 launch_chrome: bool) -> None:
        self.adws = agent_blocks.resolve() / "adws"
        self.python = python
        self.bank = bank
        self.chrome_port = chrome_port
        self.launch_chrome = launch_chrome
        self.relay = ChromeRelay(chrome_port)
        self.watch: SignInWatch | None = None     # built on first use: it imports Cashy's page reader
        self.look: SignInLook | None = None
        self.page: CashyPage | None = None
        self.lock = threading.Lock()
        self.handlers: dict[str, Callable[[StepRequest], dict[str, Any]]] = {
            CHROME_STEP: self.check_chrome, ALLOW_STEP: self.allow_chrome,
            WATCH_STEP: self.wait_signed_in, LOOK_STEP: self.still_signed_in,
        }

    def argv(self, path: str, request: StepRequest, json_out: Path) -> list[str]:
        argv = [str(self.python), str(self.adws / STEPS[path]), "--session", request.session,
                "--actor", ACTOR, "--port", str(self.chrome_port), "--json-out", str(json_out),
                *request.flags()]
        if path in BANK_STEPS:
            argv += ["--bank", self.bank]
        if path in LAUNCH_STEPS and self.launch_chrome:
            argv.append("--launch-chrome")
        return argv

    def allow_argv(self, said: str, json_out: Path) -> list[str]:
        return [str(self.python), str(self.adws / ALLOW_ADW), "--approved-by", APPROVER,
                "--words", said, "--json-out", str(json_out)]

    def run(self, path: str, request: StepRequest) -> dict[str, Any]:
        operation = path.strip("/").replace("-", "_")
        with self.lock:
            handler = self.handlers.get(path)
            if handler is not None:
                return handler(request)
            try:
                shaper = SHAPERS.get(path, shape)
                return shaper(operation, request.session, self.adw(lambda out: self.argv(path, request, out)))
            except NoOutcome as error:
                return no_outcome(operation, request.session, str(error))

    def check_chrome(self, request: StepRequest) -> dict[str, Any]:
        state, message = self.relay.check()
        return step_reply("chrome", request.session, state != "failed", state, message)

    def allow_chrome(self, request: StepRequest) -> dict[str, Any]:
        assert isinstance(request, AllowRequest)
        print(f"allow_chrome: {APPROVER} said {request.said!r}", file=sys.stderr, flush=True)
        try:
            return shape_allow(request.session, self.adw(lambda out: self.allow_argv(request.said, out)))
        except NoOutcome as error:
            return no_outcome("allow_chrome", request.session, str(error))

    def saved_target_id(self, request: StepRequest) -> str:
        """The tab Cashy last used in this session, or "" (then any bank tab will do)."""
        try:
            saved = self.adw(lambda out: self.argv("/status", request, out)).get("data", {}).get("session", {})
        except NoOutcome:
            return ""
        return str(saved.get("target_id") or "") if isinstance(saved, dict) else ""

    def cashy_page(self) -> CashyPage:
        if self.page is None:         # built on first use: it imports Cashy's page reader
            self.page = CashyPage(self.adws, self.bank, self.chrome_port)
        return self.page

    def still_signed_in(self, request: StepRequest) -> dict[str, Any]:
        """Read the bank tab once: does it still show a way to sign out?"""
        if self.look is None:
            self.look = SignInLook(self.cashy_page())
        found = self.look.look(self.saved_target_id(request))
        print(f"still_signed_in: {found['state']}", file=sys.stderr, flush=True)
        reply = step_reply("still_signed_in", request.session, found["state"] != "failed", found["state"],
                           found["message"])
        return {**reply, "url": found["url"]}

    def wait_signed_in(self, request: StepRequest) -> dict[str, Any]:
        """Hold the request until Cashy sees the person signed in, or 10 minutes pass. One request at a
        time holds the lock, so nothing else drives Chrome while the person signs in."""
        if self.watch is None:
            self.watch = SignInWatch(self.cashy_page())
        found = self.watch.wait(self.saved_target_id(request))
        print(f"wait_signed_in: {found['state']} after {found['waited_seconds']}s, "
              f"{found['page_changes']} page changes, noticed in {found['noticed_in_ms']} ms",
              file=sys.stderr, flush=True)
        reply = step_reply("wait_signed_in", request.session, found["state"] != "failed", found["state"],
                           found["message"])
        return {**reply, "url": found["url"], "waited_seconds": found["waited_seconds"],
                "page_changes": found["page_changes"], "noticed_in_ms": found["noticed_in_ms"]}

    def adw(self, argv: Callable[[Path], list[str]]) -> dict[str, Any]:
        """Run one ADW and return its JSON outcome; NoOutcome says why there is none."""
        with tempfile.TemporaryDirectory(prefix="cashy-n8n-") as folder:
            json_out = Path(folder) / "outcome.json"
            try:
                done = subprocess.run(argv(json_out), cwd=self.adws.parent,
                                      capture_output=True, text=True, timeout=STEP_SECONDS)
            except subprocess.TimeoutExpired:
                raise NoOutcome(f"Cashy did not finish within {STEP_SECONDS}s") from None
            if not json_out.exists():
                print(f"{argv(json_out)[1]}: exit {done.returncode}, no outcome. stderr tail:\n"
                      f"{done.stderr[-1500:]}", file=sys.stderr, flush=True)
                raise NoOutcome(f"Cashy gave no outcome (exit {done.returncode})")
            return json.loads(json_out.read_text())


def shape(operation: str, session: str, outcome: dict[str, Any]) -> dict[str, Any]:
    """Cashy's outcome as n8n sees it: already sanitized by Cashy, minus any private value."""
    data = outcome.get("data") if isinstance(outcome.get("data"), dict) else {}
    private = data.get("private") if isinstance(data.get("private"), dict) else {}
    saved = data.get("session") if isinstance(data.get("session"), dict) else {}
    return {
        "operation": operation,
        "ok": bool(outcome.get("ok")),
        "state": str(data.get("state") or saved.get("state") or "unknown"),
        "message": str(outcome.get("line") or ""),
        "session": session,
        "bank": str(saved.get("bank") or ""),
        "url": str(saved.get("url") or ""),
        "question": str(saved.get("question") or ""),
        "adw_id": str(data.get("adw_id") or ""),
        "events": data.get("events") if isinstance(data.get("events"), list) else [],
        **{key: str(private[key]) for key in PASSED_PRIVATE if key in private},
    }


def shape_statement(operation: str, session: str, outcome: dict[str, Any]) -> dict[str, Any]:
    """A statement step's outcome: the usual shape, plus what became of the download.

    `task_status` is Cashy's own word for the task ("completed", "waiting" for a question, "failed", ...),
    and is "" when the saved task is not a statement download. `path` and `file` are set only when the
    task completed with a file on disk. Nothing is read from the PDF.
    """
    reply = shape(operation, session, outcome)
    data = outcome.get("data") if isinstance(outcome.get("data"), dict) else {}
    saved = data.get("session") if isinstance(data.get("session"), dict) else {}
    task = saved.get("task") if isinstance(saved.get("task"), dict) else {}
    is_statement = task.get("goal") == "statement_download"
    status = str(task.get("status") or "") if is_statement else ""
    detail = str(task.get("detail") or "") if status == "completed" else ""
    path = detail if "/" in detail or "\\" in detail else ""
    period = task.get("period") if isinstance(task.get("period"), dict) else {}
    return {**reply, "task_status": status, "path": path, "file": re.split(r"[\\/]", path)[-1] if path else "",
            "period": f"{period['year']}-{int(period['month']):02d}" if period.get("year") and period.get("month") else ""}


# How each ADW step's outcome is shaped for n8n; a step that is not here uses `shape`.
SHAPERS: dict[str, Callable[[str, str, dict[str, Any]], dict[str, Any]]] = {
    "/get-statement": shape_statement,
    "/choose-statement": shape_statement,
}


def no_outcome(operation: str, session: str, message: str) -> dict[str, Any]:
    return step_reply(operation, session, False, "failed", message)


def serve(steps: CashySteps, listen_port: int) -> None:
    class CashyHandler(BaseHTTPRequestHandler):
        def reply(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            if self.path not in REQUESTS:
                self.reply(404, {"error": "Unknown step"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY_BYTES:
                    raise ValueError("Send a JSON object of up to 4 KiB")
                body = read_body(self.path, json.loads(self.rfile.read(size)))
            except ValueError as error:
                self.reply(400, {"error": str(error)})
                return
            self.reply(200, steps.run(self.path, body))

    ThreadingHTTPServer(("127.0.0.1", listen_port), CashyHandler).serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent-blocks", type=Path, required=True,
                        help="the agent_blocks checkout that holds adws/adw_cashy_*.py")
    parser.add_argument("--python", type=Path, required=True,
                        help="a Python with Cashy's dependencies (lancedb_memory/.venv/bin/python)")
    parser.add_argument("--bank", default="bank_of_america")
    parser.add_argument("--chrome-port", type=int, default=9222,
                        help="the DevTools port of the Chrome Cashy drives on this machine")
    parser.add_argument("--launch-chrome", action="store_true",
                        help="let open_bank start the debug Chrome when nothing answers on --chrome-port")
    parser.add_argument("--listen-port", type=int, default=5682)
    args = parser.parse_args()
    serve(CashySteps(args.agent_blocks, args.python, args.bank, args.chrome_port, args.launch_chrome),
          args.listen_port)
