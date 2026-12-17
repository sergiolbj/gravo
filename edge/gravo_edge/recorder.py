"""Grava a câmera continuamente em segmentos curtos (buffer circular).

O ffmpeg apenas copia o vídeo H.264 da câmera (-c copy), sem recodificar,
para caber no processador do Raspberry Pi 3B. Cada segmento recebe no nome
o horário em que começou, o que permite achar o trecho de um lance depois.
"""

from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from collections import deque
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


def probe_camera(url: str, timeout: float = 12) -> dict:
    """Testa a conexão com a câmera e devolve codec, resolução e fps."""
    cmd = ["ffprobe", "-v", "error"]
    if url.startswith("rtsp://"):
        cmd += ["-rtsp_transport", "tcp"]
    cmd += [
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name,width,height,avg_frame_rate",
        "-of", "json", url,
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "a câmera não respondeu (tempo esgotado)"}
    except FileNotFoundError:
        return {"ok": False, "error": "ffprobe não instalado"}
    if out.returncode != 0:
        err = (out.stderr.strip().splitlines() or ["falha desconhecida"])[-1]
        return {"ok": False, "error": err}
    streams = json.loads(out.stdout or "{}").get("streams", [])
    if not streams:
        return {"ok": False, "error": "nenhum vídeo encontrado nesse endereço"}
    s = streams[0]
    fps = s.get("avg_frame_rate", "0/1")
    try:
        num, den = fps.split("/")
        fps_val = round(int(num) / int(den), 1) if int(den) else 0
    except ValueError:
        fps_val = 0
    codec = s.get("codec_name", "?")
    warnings = []
    if codec != "h264":
        warnings.append(f"o vídeo está em {codec}; configure a câmera em H.264 para tocar em todos os navegadores")
    if fps_val and fps_val < 25:
        warnings.append("menos de 25 fps: no tênis a bola pode sair cortada")
    return {
        "ok": True,
        "codec": codec,
        "width": s.get("width"),
        "height": s.get("height"),
        "fps": fps_val,
        "warnings": warnings,
    }


def snapshot_jpeg(cfg: Config, width: int = 640) -> bytes | None:
    """Uma imagem do segmento fechado mais recente (prévia no painel)."""
    segs = list_segments(cfg.buffer_dir)
    if len(segs) < 2:
        return None
    seg = segs[-2][1]
    try:
        out = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin",
                "-i", str(seg), "-frames:v", "1", "-vf", f"scale={width}:-2",
                "-f", "image2pipe", "-vcodec", "mjpeg", "-",
            ],
            capture_output=True,
            timeout=15,
        )
    except subprocess.TimeoutExpired:
        return None
    return out.stdout if out.returncode == 0 and out.stdout else None


class Recorder:
    """Mantém o ffmpeg rodando e apaga segmentos mais velhos que o buffer."""

    def __init__(self, cfg: Config, active_fn=lambda: True):
        self.cfg = cfg
        self.active_fn = active_fn  # horário de funcionamento
        self._paused = False
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._restart_requested = False
        self.state = "parado"
        self.last_error = ""
        self.restarts = 0
        self.started_at: float | None = None

    def start(self) -> None:
        threading.Thread(target=self._supervise, name="recorder", daemon=True).start()
        threading.Thread(target=self._janitor, name="janitor", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._kill()

    def restart(self) -> None:
        """Reinicia o ffmpeg com a configuração atual (ex.: nova URL)."""
        self._restart_requested = True
        self._wake.set()
        self._kill()

    def _kill(self) -> None:
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()

    def status(self) -> dict:
        segs = list_segments(self.cfg.buffer_dir) if self.cfg.buffer_dir.exists() else []
        buffered = 0
        last_age = None
        if segs:
            buffered = (segs[-1][0] - segs[0][0]).total_seconds()
            last_age = round(time.time() - segs[-1][1].stat().st_mtime, 1)
        healthy = self.state == "gravando" and last_age is not None and last_age < 3 * self.cfg.camera.segment_seconds + 5
        return {
            "state": self.state,
            "healthy": healthy,
            "last_error": self.last_error,
            "restarts": self.restarts,
            "segments": len(segs),
            "buffered_seconds": int(buffered),
            "last_segment_age_seconds": last_age,
            "uptime_seconds": int(time.monotonic() - self.started_at) if self.started_at else 0,
        }

    def _supervise(self) -> None:
        backoff = 1
        while not self._stop.is_set():
            if not self.active_fn():
                if self.state != "fora do horário":
                    log.info("fora do horário: gravação parada e buffer limpo")
                self.clear_buffer()
                self.state = "fora do horário"
                self._wake.wait(10)
                self._wake.clear()
                continue
            if not self.cfg.camera.rtsp_url:
                self.state = "aguardando configuração da câmera"
                self._wake.wait(5)
                self._wake.clear()
                continue
            try:
                self.cfg.buffer_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                self.state = "erro"
                self.last_error = f"não consegui criar o buffer: {e}"
                self._stop.wait(10)
                continue

            cmd = build_ffmpeg_command(self.cfg)
            log.info("iniciando gravação da câmera")
            self.state = "gravando"
            self.started_at = time.monotonic()
            self._restart_requested = False
            self._proc = subprocess.Popen(
                cmd, stderr=subprocess.PIPE, text=True, errors="replace"
            )
            tail: deque[str] = deque(maxlen=5)
            for line in self._proc.stderr:  # lê aos poucos para não acumular na RAM
                line = line.strip()
                if line:
                    tail.append(line)
                    log.debug("ffmpeg: %s", line)
            code = self._proc.wait()
            if self._stop.is_set():
                self.state = "parado"
                return
            if self._paused:
                self._paused = False
                backoff = 1
                continue
            if self._restart_requested:
                log.info("gravação reiniciada com a nova configuração")
                backoff = 1
                continue
            self.restarts += 1
            self.last_error = tail[-1] if tail else f"ffmpeg saiu com código {code}"
            self.state = "reconectando"
            if time.monotonic() - self.started_at > 60:
                backoff = 1
            log.warning("gravação parou (%s); tentando de novo em %ss", self.last_error, backoff)
            self._wake.wait(backoff)
            self._wake.clear()
            backoff = min(backoff * 2, 30)

    def clear_buffer(self) -> None:
        if self.cfg.buffer_dir.exists():
            for _, path in list_segments(self.cfg.buffer_dir):
                path.unlink(missing_ok=True)

    def _janitor(self) -> None:
        while not self._stop.wait(5):
            # Fechou o horário com o ffmpeg rodando: para a gravação.
            proc = self._proc
            if proc and proc.poll() is None and not self.active_fn():
                self._paused = True
                self._kill()
                self._wake.set()
            elif self.state == "fora do horário" and self.active_fn():
                self._wake.set()  # abriu: volta a gravar sem esperar
            if not self.cfg.buffer_dir.exists():
                continue
            keep = self.cfg.camera.buffer_seconds
            segs = list_segments(self.cfg.buffer_dir)
            if not segs:
                continue
            newest = segs[-1][0]
            for start, path in segs:
                if (newest - start).total_seconds() > keep:
                    path.unlink(missing_ok=True)
