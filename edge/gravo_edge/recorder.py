"""Grava a câmera continuamente em segmentos curtos (buffer circular).

O ffmpeg apenas copia o vídeo H.264 da câmera (-c copy), sem recodificar,
para caber no processador do Raspberry Pi 3B. Cada segmento recebe no nome
o horário em que começou, o que permite achar o trecho de um lance depois.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

from .config import Config

log = logging.getLogger(__name__)

SEGMENT_PREFIX = "seg_"
SEGMENT_SUFFIX = ".ts"
SEGMENT_TIME_FORMAT = "%Y%m%d-%H%M%S"


def build_ffmpeg_command(cfg: Config) -> list[str]:
    cam = cfg.camera
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "warning", "-nostdin"]
    if cam.rtsp_url.startswith("rtsp://"):
        cmd += ["-rtsp_transport", "tcp"]
    cmd += ["-i", cam.rtsp_url, "-map", "0:v:0"]
    if cam.keep_audio:
        cmd += ["-map", "0:a:0?", "-c:a", "aac"]
    else:
        cmd += ["-an"]
    cmd += [
        "-c:v", "copy",
        "-f", "segment",
        "-segment_time", str(cam.segment_seconds),
        "-segment_format", "mpegts",
        "-strftime", "1",
        str(cfg.buffer_dir / f"{SEGMENT_PREFIX}{SEGMENT_TIME_FORMAT}{SEGMENT_SUFFIX}"),
    ]
    return cmd


def segment_start(path: Path) -> datetime | None:
    """Horário de início de um segmento, lido do nome do arquivo."""
    name = path.name
    if not (name.startswith(SEGMENT_PREFIX) and name.endswith(SEGMENT_SUFFIX)):
        return None
    stamp = name[len(SEGMENT_PREFIX):-len(SEGMENT_SUFFIX)]
    try:
        return datetime.strptime(stamp, SEGMENT_TIME_FORMAT)
    except ValueError:
        return None


def list_segments(buffer_dir: Path) -> list[tuple[datetime, Path]]:
    segs = []
    for p in buffer_dir.glob(f"{SEGMENT_PREFIX}*{SEGMENT_SUFFIX}"):
        start = segment_start(p)
        if start is not None:
            segs.append((start, p))
    segs.sort()
    return segs


class Recorder:
    """Mantém o ffmpeg rodando e apaga segmentos mais velhos que o buffer."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._stop = threading.Event()
        self._proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.cfg.buffer_dir.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._supervise, name="recorder", daemon=True).start()
        threading.Thread(target=self._janitor, name="janitor", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def _supervise(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            cmd = build_ffmpeg_command(self.cfg)
            log.info("iniciando ffmpeg")
            started = time.monotonic()
            self._proc = subprocess.Popen(cmd)
            code = self._proc.wait()
            if self._stop.is_set():
                return
            # Se rodou bem por um tempo, zera o backoff.
            if time.monotonic() - started > 60:
                backoff = 1
            log.warning("ffmpeg saiu com código %s; reiniciando em %ss", code, backoff)
            self._stop.wait(backoff)
            backoff = min(backoff * 2, 30)

    def _janitor(self) -> None:
        keep = self.cfg.camera.buffer_seconds
        while not self._stop.wait(5):
            segs = list_segments(self.cfg.buffer_dir)
            if not segs:
                continue
            newest = segs[-1][0]
            for start, path in segs:
                if (newest - start).total_seconds() > keep:
                    path.unlink(missing_ok=True)
