#!/usr/bin/env python3
"""Dev server for the demo — same as `python3 -m http.server`, but with caching
off.

Python's http.server sends no Cache-Control, so browsers apply heuristic
caching and happily serve a stale demo.html or widget JS after an edit. That
failure is quietly misleading rather than loud: an unknown source id falls back
to `id.slice(0,4)`, so a stale widget renders "google-scholar" as a grey "goog"
badge while everything around it looks correct.

    python3 serve.py [port]        # default 8777
"""
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

class NoCache(SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Expires", "0")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass                      # quiet; this is a demo server

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8777
    print(f"serving {__file__.rsplit('/',1)[0]} on http://localhost:{port}/  (no-store)")
    print(f"  demo: http://localhost:{port}/widget/demo.html")
    ThreadingHTTPServer(("", port), NoCache).serve_forever()
