"""Monta o clipe de um lance a partir dos segmentos do buffer."""

from __future__ import annotations

import json
import logging
import subprocess
import tempfile
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from .config import Config
from .recorder import list_segments

log = logging.getLogger(__name__)


def select_segments(
    segments: list[tuple[datetime, Path]],
    trigger_at: datetime,
    pre_seconds: int,
    post_seconds: int,
    segment_seconds: int,
) -> list[Path]:
    """Escolhe os segmentos que cobrem [trigger - pre, trigger + post].

    O segmento mais novo é ignorado porque o ffmpeg ainda está escrevendo nele.
    """
    if len(segments) < 2:
        return []
    closed = segments[:-1]
    window_start = trigger_at - timedelta(seconds=pre_seconds)
    window_end = trigger_at + timedelta(seconds=post_seconds)
    seg_len = timedelta(seconds=segment_seconds)
    return [
        path
        for start, path in closed
        if start + seg_len > window_start and start < window_end
    ]


class Clipper:
    """Recebe gatilhos e gera clipes MP4 na fila de upload."""

    def __init__(self, cfg: Config, active_fn=lambda: True):
        self.cfg = cfg
        self.active_fn = active_fn
        self._lock = threading.Lock()
        self._last_trigger = 0.0
        self.events: list[dict] = []  # últimos gatilhos, para o painel

    def _event(self, **kw) -> None:
        kw.setdefault("at", datetime.now().astimezone().isoformat(timespec="seconds"))
        self.events.insert(0, kw)
        del self.events[20:]

    def trigger(self, source: str) -> str:
        """Registra um lance.

        Retorna "ok", "cooldown" (intervalo de espera) ou "closed" (fora do horário).
        """
        if not self.active_fn():
            log.info("gatilho (%s) ignorado: fora do horário", source)
            self._event(source=source, result="ignorado (fora do horário)")
            return "closed"
        now = time.monotonic()
        with self._lock:
            if now - self._last_trigger < self.cfg.clip.cooldown_seconds:
                log.info("gatilho (%s) ignorado: intervalo de espera", source)
                self._event(source=source, result="ignorado (intervalo de espera)")
                return "cooldown"
            self._last_trigger = now
        trigger_at = datetime.now()
        log.info("lance marcado (%s) às %s", source, trigger_at.isoformat(timespec="seconds"))
        threading.Thread(
            target=self._build_clip, args=(trigger_at, source), name="clip", daemon=True
        ).start()
        return "ok"

    def _build_clip(self, trigger_at: datetime, source: str) -> None:
        clip = self.cfg.clip
        seg_s = self.cfg.camera.segment_seconds
        # Espera o fim da janela e o fechamento do segmento que a contém.
        time.sleep(clip.post_seconds + seg_s + 1)

        segs = select_segments(
            list_segments(self.cfg.buffer_dir),
            trigger_at,
            clip.pre_seconds,
            clip.post_seconds,
            seg_s,
        )
        if not segs:
            log.error("nenhum segmento no buffer para o lance de %s", trigger_at)
            self._event(source=source, result="falhou: buffer vazio (a câmera está gravando?)")
            return

        clip_id = uuid.uuid4().hex
        queue = self.cfg.queue_dir
        queue.mkdir(parents=True, exist_ok=True)
        tmp_out = queue / f"{clip_id}.mp4.part"
        out = queue / f"{clip_id}.mp4"

        try:
            concat_segments(segs, tmp_out)
        except subprocess.CalledProcessError as e:
            log.error("ffmpeg falhou ao montar o clipe: %s", e)
            tmp_out.unlink(missing_ok=True)
            self._event(source=source, result="falhou ao montar o clipe")
            return

        meta = {
            "clip_id": clip_id,
            "court_id": self.cfg.court_id,
            "triggered_at": trigger_at.astimezone().isoformat(),
            "source": source,
            "segments": len(segs),
            "approx_duration_seconds": len(segs) * seg_s,
        }
        (queue / f"{clip_id}.json").write_text(json.dumps(meta, ensure_ascii=False))
        # Renomeia por último: o uploader só pega arquivos .mp4 completos.
        tmp_out.rename(out)
        log.info("clipe %s pronto (%d segmentos)", clip_id, len(segs))
        self._event(source=source, result="clipe pronto", clip_id=clip_id)


def concat_segments(segments: list[Path], output: Path) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        for p in segments:
            f.write(f"file '{p.resolve()}'\n")
        list_file = f.name
    try:
        subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-f", "concat", "-safe", "0", "-i", list_file,
                "-c", "copy", "-movflags", "+faststart",
                "-f", "mp4", str(output),
            ],
            check=True,
        )
    finally:
        Path(list_file).unlink(missing_ok=True)
