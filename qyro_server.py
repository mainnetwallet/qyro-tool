#!/usr/bin/env python3
"""Local backend for the unofficial Qyro registration tool. Standard library only.

Serves qyro-registration.html on 127.0.0.1 and forwards exactly two calls to
qyrolabs.space. The site rejects requests that lack its own Origin header, which
a browser page cannot set, so this process sets Origin and Referer.
"""
import json
import os
import re
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 8787
UPSTREAM = "https://qyrolabs.space"
SITE = "https://qyrolabs.space"
REGISTER_FN = "47ce1ab0de6bb548a0389b52ddf4f8f1745f0c9aa1d2861218248eb44ba77321"
RECEIPT_FN = "017a8c071de4a0d86c526575b62c36117ab84d1f7f16df0b280aee4a97bbc3b2"
PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "qyro-registration.html")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def envelope(data):
    """Same seroval envelope the original tool sends."""
    inner = {"t": 10, "i": 1, "p": {"k": list(data), "v": [{"t": 1, "s": v} for v in data.values()]}, "o": 0}
    return {"t": {"t": 10, "i": 0, "p": {"k": ["data"], "v": [inner]}, "o": 0}, "f": 127, "m": []}


def valid_uuid(value):
    try:
        return str(uuid.UUID(value)) == value.lower()
    except (ValueError, AttributeError, TypeError):
        return False


def clean_input(path, data):
    if not isinstance(data, dict) or not valid_uuid(data.get("receiptId")):
        return None
    if path == "/api/receipt":
        return RECEIPT_FN, {"receiptId": data["receiptId"]}
    address, username = data.get("address"), data.get("xUsername")
    if not isinstance(address, str) or not re.fullmatch(r"0x[0-9a-fA-F]{40}", address):
        return None
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
        return None
    return REGISTER_FN, {"address": address, "xUsername": username, "receiptId": data["receiptId"]}


class Handler(BaseHTTPRequestHandler):
    def reply(self, status, body, content_type="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def local_host(self):
        port = self.server.server_address[1]
        host = self.headers.get("Host", "")
        return host if host in (f"127.0.0.1:{port}", f"localhost:{port}") else None

    def do_GET(self):
        if not self.local_host():
            return self.reply(403, {"proxyError": "Forbidden host"})
        if self.path not in ("/", "/qyro-registration.html"):
            return self.reply(404, {"proxyError": "Not found"})
        with open(PAGE, "rb") as page:
            self.reply(200, page.read(), "text/html; charset=utf-8")

    def do_POST(self):
        host = self.local_host()
        # Only this page may use the backend, not other websites open in the browser.
        if (not host or self.headers.get("Origin") != f"http://{host}"
                or self.headers.get("Content-Type") != "application/json"):
            return self.reply(403, {"proxyError": "Forbidden request"})
        if self.path not in ("/api/register", "/api/receipt"):
            return self.reply(404, {"proxyError": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 2000:
                raise ValueError
            cleaned = clean_input(self.path, json.loads(self.rfile.read(length)))
        except ValueError:
            cleaned = None
        if not cleaned:
            return self.reply(400, {"proxyError": "Invalid input"})

        function_id, data = cleaned
        request = urllib.request.Request(
            f"{UPSTREAM}/_serverFn/{function_id}",
            data=json.dumps(envelope(data)).encode(),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "x-tsr-serverFn": "true",
                "Origin": SITE,
                "Referer": SITE + "/",
                "User-Agent": self.headers.get("User-Agent", "qyro-local-tool"),
            },
        )
        try:
            try:
                response = OPENER.open(request, timeout=30)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                self.reply(200, {
                    "upstreamStatus": response.getcode(),
                    "body": response.read(100_000).decode("utf-8", "replace"),
                })
        except Exception as error:  # DNS, TLS, timeout, connection reset
            self.reply(502, {"proxyError": f"{type(error).__name__}: {error}"})


if __name__ == "__main__":
    print(f"Open http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
