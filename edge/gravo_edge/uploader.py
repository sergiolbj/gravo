"""Envia os clipes da fila para a nuvem, com novas tentativas se a internet cair.

Modo "local": só move o clipe para done_dir (útil no teste de bancada).
Modo "api": fluxo de URL assinada.
  1. POST {api_url}/clips/upload-url  (JSON com os metadados) -> {"upload_url": ...}
  2. PUT  upload_url                  (corpo = arquivo MP4)
  3. POST {api_url}/clips/{clip_id}/complete
O arquivo local só é apagado depois do passo 3 dar certo.
"""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from pathlib import Path

from .config import Config

log = logging.getLogger(__name__)


class Uploader:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._stop = threading.Event()
        self._retry_at: dict[str, float] = {}
        self._backoff: dict[str, float] = {}
        self.sent = 0
        self.last_error = ""
        self.last_sent_at = ""

    def status(self) -> dict:
        q = self.cfg.queue_dir
        pending = len(list(q.glob("*.mp4"))) if q.exists() else 0
        return {
            "mode": self.cfg.upload.mode,
            "pending": pending,
            "sent": self.sent,
            "last_error": self.last_error,
            "last_sent_at": self.last_sent_at,
        }

    def start(self) -> None:
        self.cfg.queue_dir.mkdir(parents=True, exist_ok=True)
        self.cfg.done_dir.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._loop, name="uploader", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(2):
            self.cfg.queue_dir.mkdir(parents=True, exist_ok=True)
            self.cfg.done_dir.mkdir(parents=True, exist_ok=True)
            for mp4 in sorted(self.cfg.queue_dir.glob("*.mp4")):
                if self._stop.is_set():
                    return
                self._try(mp4)

    def _try(self, mp4: Path) -> None:
        clip_id = mp4.stem
        if time.monotonic() < self._retry_at.get(clip_id, 0):
            return
        meta_path = mp4.with_suffix(".json")
        meta = json.loads(meta_path.read_text()) if meta_path.exists() else {"clip_id": clip_id}
        try:
            if self.cfg.upload.mode == "api":
                self._upload_api(mp4, meta)
            else:
                shutil.move(str(mp4), self.cfg.done_dir / mp4.name)
                if meta_path.exists():
                    shutil.move(str(meta_path), self.cfg.done_dir / meta_path.name)
                log.info("clipe %s salvo em %s", clip_id, self.cfg.done_dir)
                self._mark_sent()
                self._prune_local()
                return
        except Exception as e:  # noqa: BLE001 - qualquer falha vira nova tentativa
            wait = min(self._backoff.get(clip_id, 5) * 2, self.cfg.upload.retry_max_seconds)
            self._backoff[clip_id] = wait
            self._retry_at[clip_id] = time.monotonic() + wait
            self.last_error = f"{type(e).__name__}: {e}"
            log.warning("upload de %s falhou (%s); nova tentativa em %ss", clip_id, e, wait)
            return

        mp4.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        self._retry_at.pop(clip_id, None)
        self._backoff.pop(clip_id, None)
        self._mark_sent()
        self.last_error = ""
        log.info("clipe %s enviado", clip_id)

    def _mark_sent(self) -> None:
        from datetime import datetime

        self.sent += 1
        self.last_sent_at = datetime.now().astimezone().isoformat(timespec="seconds")

    def _prune_local(self) -> None:
        keep = self.cfg.upload.keep_local_clips
        clips = sorted(self.cfg.done_dir.glob("*.mp4"), key=lambda p: p.stat().st_mtime)
        for old in clips[: max(0, len(clips) - keep)]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)

    def _upload_api(self, mp4: Path, meta: dict) -> None:
        import requests

        up = self.cfg.upload
        headers = {"Authorization": f"Bearer {up.device_token}"}
        base = up.api_url.rstrip("/")

        r = requests.post(f"{base}/clips/upload-url", json=meta, headers=headers, timeout=15)
        r.raise_for_status()
        upload_url = r.json()["upload_url"]

        with open(mp4, "rb") as f:
            r = requests.put(
                upload_url, data=f, headers={"Content-Type": "video/mp4"}, timeout=300
            )
        r.raise_for_status()

        r = requests.post(
            f"{base}/clips/{meta['clip_id']}/complete", headers=headers, timeout=15
        )
        r.raise_for_status()
