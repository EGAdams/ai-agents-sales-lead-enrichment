"""Expose Cashy's Bank of America sign-in steps to n8n on the machine whose Chrome Cashy drives.

Each request runs one of Cashy's own ADWs (`adws/adw_cashy_<op>.py`), so every step gets its usual
ADW id and run record. The adapter adds no browser logic of its own:

    POST /open-bank     adw_cashy_open_bank.py   open the sign-in page; Cashy presses Log In only on a
                                                 form Chrome's password manager already filled
    POST /click-login   adw_cashy_click_login.py press Log In again, or hand the sign-in to the person
    POST /logged-in     adw_cashy_logged_in.py   the person says they are in; Cashy checks the page
    POST /status        adw_cashy_status.py      where the session rests

Every body is `{"session": "<name>"}`. The bank, the DevTools port and the actor come from this
process's own flags, never from the caller. The actor is never "user", so nothing sent through
n8n can approve a payment or transfer. Nobody types, reads or stores a password or code here.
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
from typing import Any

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
# The one `private` key a sign-in step sets: a status word, never a value from the page.
PASSED_PRIVATE = ("sign_in",)


class CashySteps:
    """Run one Cashy ADW at a time: there is one Chrome and one session tab."""

    def __init__(self, agent_blocks: Path, python: Path, bank: str, chrome_port: int,
                 launch_chrome: bool) -> None:
        self.adws = agent_blocks.resolve() / "adws"
        self.python = python
        self.bank = bank
        self.chrome_port = chrome_port
        self.launch_chrome = launch_chrome
        self.lock = threading.Lock()

    def argv(self, path: str, session: str, json_out: Path) -> list[str]:
        argv = [str(self.python), str(self.adws / STEPS[path]), "--session", session,
                "--actor", ACTOR, "--port", str(self.chrome_port), "--json-out", str(json_out)]
        if path == "/open-bank":
            argv += ["--bank", self.bank]
            if self.launch_chrome:
                argv.append("--launch-chrome")
        return argv

    def run(self, path: str, session: str) -> dict[str, Any]:
        operation = path.strip("/").replace("-", "_")
        with self.lock, tempfile.TemporaryDirectory(prefix="cashy-n8n-") as folder:
            json_out = Path(folder) / "outcome.json"
            try:
                done = subprocess.run(self.argv(path, session, json_out), cwd=self.adws.parent,
                                      capture_output=True, text=True, timeout=STEP_SECONDS)
            except subprocess.TimeoutExpired:
                return no_outcome(operation, session, f"Cashy did not finish within {STEP_SECONDS}s")
            if not json_out.exists():
                print(f"{operation}: exit {done.returncode}, no outcome. stderr tail:\n"
                      f"{done.stderr[-1500:]}", file=sys.stderr, flush=True)
                return no_outcome(operation, session, f"Cashy gave no outcome (exit {done.returncode})")
            outcome = json.loads(json_out.read_text())
        return shape(operation, session, outcome)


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
    return {"operation": operation, "ok": False, "state": "failed", "message": message,
            "session": session, "bank": "", "url": "", "question": "", "adw_id": "", "events": []}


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
            if self.path not in STEPS:
                self.reply(404, {"error": "Unknown step"})
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY_BYTES:
                    raise ValueError("Send a JSON object of up to 4 KiB")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict) or set(payload) != {"session"}:
                    raise ValueError('Send exactly {"session": "<name>"}')
                session = payload["session"]
                if not isinstance(session, str) or not SESSION.fullmatch(session):
                    raise ValueError("session is letters, digits, . _ - (at most 64)")
            except ValueError as error:
                self.reply(400, {"error": str(error)})
                return
            self.reply(200, steps.run(self.path, session))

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
