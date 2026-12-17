"""Agente da quadra: python -m gravo_edge /etc/gravo/config.toml"""

from __future__ import annotations

import argparse
import logging
import signal
import threading

from .clipper import Clipper
from .config import load_config
from .recorder import Recorder
from .triggers import start_button, start_http
from .uploader import Uploader


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente Gravô? da quadra")
    parser.add_argument("config", help="caminho do config.toml")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(threadName)s: %(message)s",
    )
    cfg = load_config(args.config)

    recorder = Recorder(cfg)
    clipper = Clipper(cfg)
    uploader = Uploader(cfg)

    recorder.start()
    uploader.start()
    button = start_button(cfg, clipper) if cfg.button.enabled else None
    http = start_http(cfg, clipper) if cfg.http_trigger.enabled else None

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()

    logging.info("encerrando")
    if http:
        http.shutdown()
    if button:
        button.close()
    uploader.stop()
    recorder.stop()


if __name__ == "__main__":
    main()
