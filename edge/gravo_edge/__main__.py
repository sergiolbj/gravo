"""Agente da quadra: python -m gravo_edge [/etc/gravo/config.toml]

Abre o painel web (porta 8080 por padrão). Se o arquivo de configuração
não existir, começa com os padrões e o cria no primeiro "Salvar" do painel.
"""

from __future__ import annotations

import argparse
import logging
import signal
import threading
from pathlib import Path

from .agent import Agent
from .config import ConfigError, load_config
from .web import start_web


def main() -> None:
    parser = argparse.ArgumentParser(description="Agente Gravô? da quadra")
    parser.add_argument("config", nargs="?", default="/etc/gravo/config.toml",
                        help="caminho do config.toml (padrão: /etc/gravo/config.toml)")
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--dev", action="store_true",
                        help="modo PC: buffer e clipes em ./.gravo-dev em vez de /mnt e /var/lib")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(threadName)s: %(message)s",
    )
    path = Path(args.config)
    try:
        cfg = load_config(path)
    except ConfigError as e:
        raise SystemExit(f"configuração inválida em {path}: {e}")

    if args.dev:
        cfg.buffer_dir = Path(".gravo-dev/buffer").resolve()
        cfg.data_dir = Path(".gravo-dev/data").resolve()

    agent = Agent(cfg, path)
    agent.start()
    web = start_web(agent)

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    stop.wait()

    logging.info("encerrando")
    web.shutdown()
    agent.stop()


if __name__ == "__main__":
    main()
