"""Standalone loopback HTTP server & safe local proxy for HealOps AI dev-console.

Uses Python standard library only. Serves static dev-console files and proxies
/_proxy/* requests to the configured loopback HealOps backend so operators do not
need permissive CORS rules on the main FastAPI backend during local testing.
"""

from __future__ import annotations

import argparse
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent
ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE"}


def _allowed_target(origin: str, default_backend: str) -> str | None:
    parsed = urllib.parse.urlsplit(origin.strip().rstrip("/"))
    default_parsed = urllib.parse.urlsplit(default_backend.strip().rstrip("/"))
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return None
    # Restrict proxy forwarding strictly to loopback hosts or explicit CLI backend.
    if parsed.hostname not in {"127.0.0.1", "localhost", "::1"} and origin.rstrip("/") != default_backend.rstrip("/"):
        return None
    if parsed.scheme != default_parsed.scheme and parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


class DevConsoleHandler(SimpleHTTPRequestHandler):
    default_backend = "http://127.0.0.1:8000"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, fmt: str, *args) -> None:  # pragma: no cover - quiet console output
        return

    def do_GET(self) -> None:
        if self.path == "/_console/info":
            self._write_json(
                HTTPStatus.OK,
                {"proxy_available": True, "default_backend": self.default_backend},
            )
            return
        if self.path.startswith("/_proxy/"):
            self._handle_proxy("GET")
            return
        super().do_GET()

    def do_POST(self) -> None:
        if self.path.startswith("/_proxy/"):
            self._handle_proxy("POST")
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_PUT(self) -> None:
        if self.path.startswith("/_proxy/"):
            self._handle_proxy("PUT")
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def do_DELETE(self) -> None:
        if self.path.startswith("/_proxy/"):
            self._handle_proxy("DELETE")
            return
        self.send_error(HTTPStatus.NOT_FOUND)

    def _write_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_proxy(self, method: str) -> None:
        if method not in ALLOWED_METHODS:
            self.send_error(HTTPStatus.METHOD_NOT_ALLOWED)
            return
        requested = self.headers.get("X-HealOps-Target") or self.default_backend
        target_origin = _allowed_target(requested, self.default_backend)
        if target_origin is None:
            self._write_json(
                HTTPStatus.BAD_REQUEST,
                {"error": {"code": "INVALID_PROXY_TARGET", "message": "Proxy forwards only to loopback backends."}},
            )
            return

        rel_path = self.path[len("/_proxy"):]
        if not rel_path.startswith("/"):
            rel_path = "/" + rel_path
        url = target_origin + rel_path

        length_hdr = self.headers.get("Content-Length")
        body: bytes | None = None
        if length_hdr is not None and length_hdr.isdigit():
            length = min(int(length_hdr), 2 * 1024 * 1024)
            body = self.rfile.read(length) if length > 0 else b""

        fwd_headers = {}
        for name in ("Authorization", "Content-Type", "Accept"):
            value = self.headers.get(name)
            if value:
                fwd_headers[name] = value

        req = urllib.request.Request(url, data=body, headers=fwd_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                resp_body = resp.read()
                self.send_response(resp.status)
                for h in ("Content-Type", "Content-Disposition", "Cache-Control"):
                    val = resp.headers.get(h)
                    if val:
                        self.send_header(h, val)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)
        except urllib.error.HTTPError as err:
            resp_body = err.read()
            self.send_response(err.code)
            for h in ("Content-Type", "Cache-Control"):
                val = err.headers.get(h)
                if val:
                    self.send_header(h, val)
            self.send_header("Content-Length", str(len(resp_body)))
            self.end_headers()
            self.wfile.write(resp_body)
        except urllib.error.URLError:
            self._write_json(
                HTTPStatus.BAD_GATEWAY,
                {"error": {"code": "BACKEND_UNREACHABLE", "message": f"Cannot reach backend at {target_origin}"}},
            )


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve HealOps AI developer testing console.")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8085, help="Port to listen on (default: 8085)")
    parser.add_argument("--backend", default="http://127.0.0.1:8000", help="Default FastAPI backend origin")
    args = parser.parse_args()

    DevConsoleHandler.default_backend = args.backend.rstrip("/")
    server = ThreadingHTTPServer((args.host, args.port), DevConsoleHandler)
    print(f"HealOps Dev Console serving on http://{args.host}:{args.port} -> backend {DevConsoleHandler.default_backend}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
