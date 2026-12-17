"""Liga as peças do agente e aplica mudanças de configuração em funcionamento."""

from __future__ import annotations

import logging
import threading
from collections import deque
from pathlib import Path

from .clipper import Clipper
from .config import Config, save_config
from .recorder import Recorder
from .schedule import Scheduler
from .uploader import Uploader

log = logging.getLogger(__name__)


class MemoryLogHandler(logging.Handler):
    """Guarda as últimas linhas de log para mostrar no painel."""

    def __init__(self, size: int = 300):
        super().__init__()
        self.lines: deque[str] = deque(maxlen=size)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%d/%m %H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.append(self.format(record))
        except Exception:  # noqa: BLE001
            pass


class ButtonManager:
    """Botão físico no GPIO (botão entre o pino e o GND, pull-up interno)."""

    def __init__(self, agent: "Agent"):
        self.agent = agent
        self._button = None
        self._pin: int | None = None
        self.state = "desligado"

    def apply(self, cfg: Config) -> None:
        want = cfg.button.gpio_pin if cfg.button.enabled else None
        if want == self._pin and self._button is not None:
            self._button.bounce_time = cfg.button.bounce_seconds
            return
        self.close()
        if want is None:
            self.state = "desligado"
            return
        try:
            from gpiozero import Button
        except ImportError:
            self.state = "indisponível (gpiozero não instalado)"
            log.warning("gpiozero não instalado; botão físico desativado")
            return
        try:
            self._button = Button(want, pull_up=True, bounce_time=cfg.button.bounce_seconds)
        except Exception as e:  # noqa: BLE001 - sem GPIO (ex.: rodando no PC)
            self.state = f"erro: {e}"
            log.warning("não consegui ligar o botão no GPIO%d: %s", want, e)
            return
        self._button.when_pressed = lambda: self.agent.clipper.trigger("botão")  # recusa fora do horário
        self._pin = want
        self.state = f"ativo no GPIO{want}"
        log.info("botão ativo no GPIO%d", want)

    def close(self) -> None:
        if self._button is not None:
            self._button.close()
        self._button = None
        self._pin = None


class Agent:
    def __init__(self, cfg: Config, config_path: Path):
        self.cfg = cfg
        self.config_path = config_path
        self.scheduler = Scheduler(cfg)
        self.recorder = Recorder(cfg, self.scheduler.active)
        self.clipper = Clipper(cfg, self.scheduler.active)
        self.uploader = Uploader(cfg)
        self.button = ButtonManager(self)
        self.logs = MemoryLogHandler()
        self._lock = threading.Lock()

    def start(self) -> None:
        logging.getLogger().addHandler(self.logs)
        self.recorder.start()
        self.uploader.start()
        self.button.apply(self.cfg)

    def stop(self) -> None:
        self.button.close()
        self.uploader.stop()
        self.recorder.stop()

    def scheduler_zone(self):
        from .schedule import get_zone

        try:
            return get_zone(self.cfg.schedule.timezone)
        except ValueError:
            return None

    def force_recording(self, minutes: int):
        until = self.scheduler.force(minutes)
        if until:
            log.info("gravação forçada até %s", until.strftime("%H:%M"))
        else:
            log.info("gravação forçada cancelada")
        self.recorder._wake.set()
        return until

    def update_config(self, new: Config) -> dict:
        """Salva e aplica a nova configuração. Retorna o que precisou reiniciar."""
        with self._lock:
            old = self.cfg
            camera_changed = (
                new.camera.rtsp_url != old.camera.rtsp_url
                or new.camera.segment_seconds != old.camera.segment_seconds
                or new.camera.keep_audio != old.camera.keep_audio
            )
            web_changed = (new.web.host, new.web.port) != (old.web.host, old.web.port)

            save_config(new, self.config_path)

            # Atualiza o mesmo objeto, que todas as peças compartilham.
            old.court_id = new.court_id
            old.camera = new.camera
            old.clip = new.clip
            old.button = new.button
            old.web = new.web
            old.schedule = new.schedule
            old.upload = new.upload
            self.recorder._wake.set()  # reavalia o horário na hora

            if camera_changed:
                self.recorder.restart()
            self.button.apply(old)
            log.info("configuração salva")
            return {"camera_restarted": camera_changed, "needs_service_restart": web_changed}
