#!/usr/bin/env python3
"""Serve the library on 127.0.0.1: Python's own http.server plus a check of the Host header.

    library_server.py http.server PORT --bind 127.0.0.1 --directory DIR

A web page can point its own host name at 127.0.0.1 (DNS rebinding); the browser then takes this
server for that page's site and lets it read every report. Such a request still names the page's
host, so anything but localhost or 127.0.0.1 gets a 403 (#52).

serve_report.sh starts it. The literal `http.server` and the order of the arguments keep its
command line in the shape of `python3 -m http.server`, by which serve_report.sh (also that of
video-lens 5.6 and older) recognises a server it may take over. Stdlib only.
"""
from __future__ import annotations

import argparse
import functools
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ADDRESS = "127.0.0.1"
HOSTS = ("localhost", ADDRESS)   # no [::1]: the server does not listen on IPv6


class LibraryHandler(SimpleHTTPRequestHandler):
    def parse_request(self) -> bool:
        """Every request passes here before its method is looked up."""
        if not super().parse_request():
            return False
        port = self.server.server_address[1]
        hosts = self.headers.get_all("Host") or []
        if len(hosts) == 1 and hosts[0].strip().lower() in {h for name in HOSTS for h in (name, f"{name}:{port}")}:
            return True
        self.close_connection = True
        self.send_error(403, "Host not allowed")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve the video-lens library on this machine only.")
    parser.add_argument("kind", choices=["http.server"])
    parser.add_argument("port", type=int)
    parser.add_argument("--bind", choices=[ADDRESS], default=ADDRESS)
    parser.add_argument("--directory", required=True)
    args = parser.parse_args()
    handler = functools.partial(LibraryHandler, directory=args.directory)
    with ThreadingHTTPServer((ADDRESS, args.port), handler) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
