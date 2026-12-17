"""Fontes de gatilho: botão físico no GPIO e endpoint HTTP local."""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .clipper import Clipper
from .config import Config

log = logging.getLogger(__name__)


def start_button(cfg: Config, clipper: Clipper):
    """Liga o botão (GPIO -> botão -> GND, com pull-up interno)."""
    try:
        from gpiozero import Button
    except ImportError:
        log.warning("gpiozero não instalado; botão físico desativado")
        return None
    button = Button(
        cfg.button.gpio_pin, pull_up=True, bounce_time=cfg.button.bounce_seconds
    )
    button.when_pressed = lambda: clipper.trigger("botao")
    log.info("botão ativo no GPIO%d", cfg.button.gpio_pin)
    return button


def start_http(cfg: Config, clipper: Clipper) -> ThreadingHTTPServer:
    """POST /trigger marca um lance; GET /health responde ok."""

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                self._send(200, {"ok": True, "court_id": cfg.court_id})
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path == "/trigger":
                accepted = clipper.trigger("http")
                self._send(202 if accepted else 429, {"accepted": accepted})
            else:
                self._send(404, {"error": "not found"})

        def log_message(self, fmt, *args):
            log.debug("http: " + fmt, *args)

    server = ThreadingHTTPServer((cfg.http_trigger.host, cfg.http_trigger.port), Handler)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    log.info("gatilho HTTP em %s:%d", cfg.http_trigger.host, cfg.http_trigger.port)
    return server
