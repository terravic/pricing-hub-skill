#!/usr/bin/env python3
"""Lightweight local runner for the Pricing Hub Interactive Dashboard UI."""

import errno
import functools
import http.server
import os
from pathlib import Path
import sys
import urllib.parse
import webbrowser
from typing import Tuple

PORT = 8080
PROJECT_ROOT = str(Path(__file__).resolve().parents[1])
SERVE_DIR = str(Path(PROJECT_ROOT) / "output")
ALLOWED_PATHS = {"/", "/dashboard.html"}

sys.path.insert(0, PROJECT_ROOT)


class RestrictedDashboardHandler(http.server.SimpleHTTPRequestHandler):
    """Serves only the generated dashboard.html from output/, blocking all other paths."""

    def _validate_path(self) -> bool:
        parsed = urllib.parse.urlsplit(self.path)
        clean_path = parsed.path
        if clean_path not in ALLOWED_PATHS:
            self.send_error(404, "Not Found")
            return False
        if clean_path == "/":
            self.path = "/dashboard.html" + (f"?{parsed.query}" if parsed.query else "")
        return True

    def do_GET(self):
        if self._validate_path():
            super().do_GET()

    def do_HEAD(self):
        if self._validate_path():
            super().do_HEAD()


_ADDR_IN_USE_ERRNOS = frozenset(
    code for code in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", None)) if code is not None
)


class _DashboardHTTPServer(http.server.ThreadingHTTPServer):
    """ThreadingHTTPServer that avoids Windows SO_REUSEADDR port hijacking."""

    allow_reuse_address = os.name != "nt"


def create_dashboard_server(
    serve_dir: str = SERVE_DIR,
    start_port: int = PORT,
    host: str = "127.0.0.1",
) -> Tuple[http.server.ThreadingHTTPServer, int]:
    """Binds a ThreadingHTTPServer directly onto the first available port without TOCTOU races."""
    if isinstance(start_port, bool) or not isinstance(start_port, int) or not (0 <= start_port <= 65535):
        raise ValueError(f"start_port must be an integer between 0 and 65535, got {start_port!r}.")
    handler = functools.partial(RestrictedDashboardHandler, directory=serve_dir)
    ports = [0] if start_port == 0 else range(start_port, 65536)
    for port in ports:
        try:
            server = _DashboardHTTPServer((host, port), handler)
            return server, int(server.server_address[1])
        except OSError as exc:
            if exc.errno not in _ADDR_IN_USE_ERRNOS:
                raise
    raise RuntimeError(f"Unable to bind dashboard server starting from port {start_port}")


def main():
    dashboard_path = Path(SERVE_DIR) / "dashboard.html"
    if not dashboard_path.exists():
        from src.ui.dashboard_generator import generate_dashboard
        generate_dashboard(task_type="general")

    httpd, port = create_dashboard_server(serve_dir=SERVE_DIR, start_port=PORT)
    url = f"http://127.0.0.1:{port}/dashboard.html"
    print("=" * 65)
    print("       PRICING HUB: INTERACTIVE DASHBOARD RUNNER       ")
    print("=" * 65)
    print(f"[*] Dashboard URL : {url}")
    print(f"[*] Served File   : {dashboard_path}")
    print("[*] Theme Support : Light / Dark / System Theme Selector Enabled")
    print("[*] Press Ctrl+C to stop local server.\n")

    if "--open" in sys.argv:
        try:
            webbrowser.open(url)
        except Exception:
            pass  # Non-fatal in headless environments without a browser.

    with httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[*] Server stopped.")


if __name__ == "__main__":
    main()
