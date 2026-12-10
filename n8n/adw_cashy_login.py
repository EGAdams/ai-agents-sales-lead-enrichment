"""Expose Cashy's Bank of America sign-in steps to n8n on the machine whose Chrome Cashy drives.

Each request runs one of Cashy's own ADWs (`adws/adw_cashy_<op>.py`), so every step gets its usual
ADW id and run record. The adapter adds no browser logic of its own:

    POST /chrome        (the relay itself)       can Cashy reach Chrome? Asking starts the relay's one
                                                 connection, so Chrome shows its Allow box; this waits
                                                 up to 30s for someone to click it
    POST /allow-chrome  adw_r46_chrome_allow.py  press that Allow box, because the person just said yes
    POST /open-bank     adw_cashy_open_bank.py   open the sign-in page; Cashy presses Log In only on a
                                                 form Chrome's password manager already filled
    POST /click-login   adw_cashy_click_login.py press Log In again, or hand the sign-in to the person
    POST /logged-in     adw_cashy_logged_in.py   the person says they are in; Cashy checks the page
    POST /status        adw_cashy_status.py      where the session rests

Every body is `{"session": "<name>"}`, except /allow-chrome, which also carries `"said"`: the
words the person chose or spoke. Their yes is the approval; pressing the box is only their hand,
for people who can't use a mouse or keyboard (EG's hands-free rule). The bank, the DevTools port
and the actor come from this process's own flags, never from the caller. The actor is never
"user", so nothing sent through n8n can approve a payment or transfer. Nobody types, reads or
stores a password or code here.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

MAX_BODY_BYTES = 4 * 1024
STEP_SECONDS = 150
SESSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
ACTOR = "n8n"
STEPS = {
    "/open-bank": "adw_cashy_open_bank.py",
    "/click-login": "adw_cashy_click_login.py",
    "/logged-in": "adw_cashy_logged_in.py",
    "/status": "adw_cashy_status.py",
}
CHROME_STEP = "/chrome"
ALLOW_STEP = "/allow-chrome"
# Presses Chrome's "Allow remote debugging?" box through the Windows desktop. Despite the name it
# serves any machine whose relay listens on 127.0.0.1:9223, as BATI's and R46's do.
ALLOW_ADW = "adw_r46_chrome_allow.py"
APPROVER = "the person, through the n8n form"
BODY_KEYS = {**{path: {"session"} for path in STEPS}, CHROME_STEP: {"session"},
             ALLOW_STEP: {"session", "said"}}
MAX_SAID = 200
CHROME_WAIT_SECONDS = 30
# The one `private` key a sign-in step sets: a status word, never a value from the page.
PASSED_PRIVATE = ("sign_in",)


def read_body(path: str, payload: Any) -> dict[str, str]:
    """The request body a step takes, checked; ValueError says what to send instead."""
    keys = BODY_KEYS[path]
    if not isinstance(payload, dict) or set(payload) != keys:
        raise ValueError("Send exactly " + json.dumps({key: f"<{key}>" for key in sorted(keys)}))
    session = payload["session"]
    if not isinstance(session, str) or not SESSION.fullmatch(session):
        raise ValueError("session is letters, digits, . _ - (at most 64)")
    if "said" in keys:
        said = payload["said"]
        if not isinstance(said, str) or not said.strip() or len(said) > MAX_SAID or not said.isprintable():
            raise ValueError(f"said is the person's words: one line of up to {MAX_SAID} characters")
        return {"session": session, "said": said.strip()}
    return {"session": session}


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
    """Run one Cashy ADW at a time: there is one Chrome and one session tab."""

    def __init__(self, agent_blocks: Path, python: Path, bank: str, chrome_port: int,
                 launch_chrome: bool) -> None:
        self.adws = agent_blocks.resolve() / "adws"
        self.python = python
        self.bank = bank
        self.chrome_port = chrome_port
        self.launch_chrome = launch_chrome
        self.relay = ChromeRelay(chrome_port)
        self.lock = threading.Lock()

    def argv(self, path: str, session: str, json_out: Path) -> list[str]:
        argv = [str(self.python), str(self.adws / STEPS[path]), "--session", session,
                "--actor", ACTOR, "--port", str(self.chrome_port), "--json-out", str(json_out)]
        if path == "/open-bank":
            argv += ["--bank", self.bank]
            if self.launch_chrome:
                argv.append("--launch-chrome")
        return argv

    def allow_argv(self, said: str, json_out: Path) -> list[str]:
        return [str(self.python), str(self.adws / ALLOW_ADW), "--approved-by", APPROVER,
                "--words", said, "--json-out", str(json_out)]

    def run(self, path: str, body: dict[str, str]) -> dict[str, Any]:
        operation = path.strip("/").replace("-", "_")
        session = body["session"]
        with self.lock:
            if path == CHROME_STEP:
                state, message = self.relay.check()
                return step_reply("chrome", session, state != "failed", state, message)
            try:
                if path == ALLOW_STEP:
                    print(f"allow_chrome: {APPROVER} said {body['said']!r}", file=sys.stderr, flush=True)
                    return shape_allow(session, self.adw(lambda out: self.allow_argv(body["said"], out)))
                return shape(operation, session, self.adw(lambda out: self.argv(path, session, out)))
            except NoOutcome as error:
                return no_outcome(operation, session, str(error))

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
            if self.path not in BODY_KEYS:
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
