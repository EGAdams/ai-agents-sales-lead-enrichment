"""Expose the receipt ADW's text-based phases to the local n8n instance."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys

MAX_BODY_BYTES = 64 * 1024


def serve(adw_root: Path):
    sys.path.insert(0, str(adw_root.resolve()))
    from adw_modules.data_types import AddressExtraction
    from adw_modules.receipt_address import extract_address, finalize

    class ReceiptHandler(BaseHTTPRequestHandler):
        def reply(self, status, payload):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            if self.path not in ("/extract-address", "/finalize"):
                self.reply(404, {"error": "Unknown phase"})
                return

            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= MAX_BODY_BYTES:
                    raise ValueError("Send a JSON object of up to 64 KiB")
                payload = json.loads(self.rfile.read(size))
                if not isinstance(payload, dict):
                    raise ValueError("Send a JSON object")
                if self.path == "/extract-address":
                    if not isinstance(payload.get("text"), str):
                        raise ValueError("text must be a string")
                    result = extract_address(payload["text"])
                else:
                    extraction = AddressExtraction.model_validate(payload)
                    result = finalize(extraction, resolved=None, resolver="")
            except ValueError as error:
                self.reply(400, {"error": str(error)})
                return

            self.reply(200, result.model_dump())

    ThreadingHTTPServer(("127.0.0.1", 5681), ReceiptHandler).serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adw-root", type=Path, required=True)
    serve(parser.parse_args().adw_root)
