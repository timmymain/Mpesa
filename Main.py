"""Runs the web page and the bot in one service."""
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import mpesa_bot

BOT_ID = os.environ["BOT_TOKEN"].split(":")[0]  # only the public number
PAGE = (Path(__file__).parent / "index.html").read_text(encoding="utf-8") \
    .replace("PUT_BOT_ID_HERE", BOT_ID).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # serves this one page only, never other files
        if self.path.split("?")[0] not in ("/", "/index.html"):
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", 8080))), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    mpesa_bot.main()
