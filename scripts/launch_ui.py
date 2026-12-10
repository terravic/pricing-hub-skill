#!/usr/bin/env python3
"""Lightweight local runner for the Pricing Hub Interactive Dashboard UI."""

import functools
import http.server
import os
import socket
import sys
import urllib.parse
import webbrowser
from typing import Tuple

PORT = 8080
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVE_DIR = os.path.join(PROJECT_ROOT, "output")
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


def find_free_port(start_port: int, host: str = "127.0.0.1") -> int:
    """Finds an available TCP port by binding directly (avoids connect_ex false positives)."""
    for port in range(start_port, 65535):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise RuntimeError(f"No free port available starting from {start_port}")


def create_dashboard_server(
    serve_dir: str = SERVE_DIR,
    start_port: int = PORT,
    host: str = "127.0.0.1",
) -> Tuple[http.server.ThreadingHTTPServer, int]:
    """Binds a ThreadingHTTPServer directly onto the first available port without TOCTOU races."""
    handler = functools.partial(RestrictedDashboardHandler, directory=serve_dir)
    for port in range(start_port, 65535):
        try:
            server = http.server.ThreadingHTTPServer((host, port), handler)
            return server, port
        except OSError:
            continue
    raise RuntimeError(f"Unable to bind dashboard server starting from port {start_port}")


def main():
    dashboard_path = os.path.join(SERVE_DIR, "dashboard.html")
    if not os.path.exists(dashboard_path):
        from src.ui.dashboard_generator import generate_dashboard
        generate_dashboard(task_type="general")

    if not os.path.exists(dashboard_path):
        print(f"Error: Dashboard file not found at {dashboard_path}")
        sys.exit(1)

    httpd, port = create_dashboard_server(serve_dir=SERVE_DIR, start_port=PORT)
    url = f"http://127.0.0.1:{port}/dashboard.html"
    print("=" * 65)
    print("       PRICING HUB: INTERACTIVE DASHBOARD RUNNER       ")
    print("=" * 65)
    print(f"[*] Dashboard URL : {url}")
    print(f"[*] Served File   : {dashboard_path}")
    print("[*] Theme Support : Light / Dark Mode Toggle Enabled")
    print("[*] Press Ctrl+C to stop local server.\n")

    if "--open" in sys.argv:
        try:
            webbrowser.open(url)
        except Exception:
            pass

    with httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n[*] Server stopped.")


if __name__ == "__main__":
    main()
