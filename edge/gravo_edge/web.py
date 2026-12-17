"""Painel web de configuração e status (sem dependências além da stdlib).

Rotas:
  GET  /                     painel (HTML)
  GET  /health               saúde (sem senha, para monitoramento)
  GET  /api/status           status de câmera, botão, buffer, fila e últimos lances
  GET  /api/config           configuração (segredos mascarados)
  POST /api/config           salva e aplica a configuração
  POST /api/camera/test      testa uma URL RTSP com ffprobe
  POST /api/schedule/force   grava fora do horário por N minutos (0 cancela)
  GET  /api/snapshot.jpg     imagem atual da câmera (do buffer)
  POST /api/trigger          marca um lance (o mesmo que apertar o botão)
  POST /trigger              idem (compatível com a primeira versão)
  GET  /api/clips            clipes gravados
  GET  /clips/<id>.mp4       baixa/assiste um clipe
  GET  /api/logs             últimas linhas de log
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
import re
import socket
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import recorder as rec
from .agent import Agent
from .config import _SECTIONS, ConfigError, from_dict
from .schedule import describe

log = logging.getLogger(__name__)

CLIP_NAME = re.compile(r"^[0-9a-f]{32}\.mp4$")
SECRET_FIELDS = (("upload", "device_token"), ("web", "password"))


def _local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def public_config(agent: Agent) -> dict:
    d = agent.cfg.to_dict()
    for section, key in SECRET_FIELDS:
        d[section][f"has_{key}"] = bool(d[section][key])
        d[section][key] = ""
    return d


def merge_config(agent: Agent, incoming: dict) -> dict:
    """Junta o que veio do painel com a configuração atual.

    Segredos vazios ou ausentes mantêm o valor atual (o painel nunca os recebe).
    Caminhos (buffer_dir, data_dir) não são editáveis pelo painel.
    """
    current = agent.cfg.to_dict()
    merged = json.loads(json.dumps(current))
    if "court_id" in incoming:
        merged["court_id"] = incoming["court_id"]
    for section in _SECTIONS:
        for key, value in (incoming.get(section) or {}).items():
            if key.startswith("has_") or key not in merged[section]:
                continue
            if (section, key) in SECRET_FIELDS and (value is None or value == ""):
                continue
            merged[section][key] = value
    for section, key in SECRET_FIELDS:
        if (incoming.get(section) or {}).get(f"clear_{key}"):
            merged[section][key] = ""
    return merged


def list_clips(agent: Agent, limit: int = 50) -> list[dict]:
    out = []
    for folder, state in ((agent.cfg.queue_dir, "na fila"), (agent.cfg.done_dir, "pronto")):
        if not folder.exists():
            continue
        for mp4 in folder.glob("*.mp4"):
            meta_path = mp4.with_suffix(".json")
            try:
                meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
                st = mp4.stat()
            except (OSError, ValueError):
                continue
            out.append({
                "id": mp4.stem,
                "state": state,
                "triggered_at": meta.get("triggered_at")
                or datetime.fromtimestamp(st.st_mtime).astimezone().isoformat(timespec="seconds"),
                "source": meta.get("source", ""),
                "duration": meta.get("approx_duration_seconds"),
                "size_mb": round(st.st_size / 1_000_000, 1),
                "url": f"/clips/{mp4.name}" if state == "pronto" else None,
            })
    out.sort(key=lambda c: c["triggered_at"], reverse=True)
    return out[:limit]


def schedule_status(agent: Agent) -> dict:
    now = datetime.now().astimezone()
    try:
        st = agent.scheduler.state()
    except ValueError as e:
        return {"enabled": agent.cfg.schedule.enabled, "active": True, "reason": "erro", "error": str(e)}
    forced = agent.scheduler.force_until
    return {
        "enabled": agent.cfg.schedule.enabled,
        "active": st.active,
        "reason": st.reason,
        "next_change": st.next_change.isoformat(timespec="minutes") if st.next_change else None,
        "next_change_text": describe(st.next_change, now),
        "forced_until": forced.isoformat(timespec="minutes") if forced else None,
        "local_time": now.astimezone(agent.scheduler_zone()).strftime("%H:%M") if agent.cfg.schedule.enabled else now.strftime("%H:%M"),
    }


def make_handler(agent: Agent):
    index_html = resources.files("gravo_edge").joinpath("static/index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        server_version = "Gravo"

        # ---------- utilidades ----------
        def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, code: int, obj) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 100_000:
                raise ValueError("corpo grande demais")
            raw = self.rfile.read(n) if n else b"{}"
            return json.loads(raw or b"{}")

        def _authorized(self) -> bool:
            password = agent.cfg.web.password
            if not password:
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                try:
                    user, _, pw = base64.b64decode(header[6:]).decode().partition(":")
                except (ValueError, UnicodeDecodeError):
                    return False
                return user == "admin" and hmac.compare_digest(pw, password)
            return False

        def _require_auth(self) -> bool:
            if self._authorized():
                return True
            self._send(401, b"senha necessaria", "text/plain", {"WWW-Authenticate": 'Basic realm="Gravo"'})
            return False

        def log_message(self, fmt, *args):
            log.debug("http %s: " + fmt, self.address_string(), *args)

        # ---------- GET ----------
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/health":
                return self._json(200, {"ok": True, "court_id": agent.cfg.court_id,
                                        "recording": agent.recorder.status()["healthy"]})
            if not self._require_auth():
                return
            if path in ("/", "/index.html"):
                return self._send(200, index_html, "text/html; charset=utf-8")
            if path == "/api/status":
                return self._json(200, {
                    "court_id": agent.cfg.court_id,
                    "address": f"http://{_local_ip()}:{agent.cfg.web.port}",
                    "now": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "recorder": agent.recorder.status(),
                    "button": agent.button.state,
                    "schedule": schedule_status(agent),
                    "uploader": agent.uploader.status(),
                    "events": agent.clipper.events[:10],
                    "password_set": bool(agent.cfg.web.password),
                })
            if path == "/api/config":
                return self._json(200, public_config(agent))
            if path == "/api/snapshot.jpg":
                jpg = rec.snapshot_jpeg(agent.cfg)
                if jpg is None:
                    return self._json(503, {"error": "sem imagem ainda: a câmera está gravando?"})
                return self._send(200, jpg, "image/jpeg")
            if path == "/api/clips":
                return self._json(200, list_clips(agent))
            if path == "/api/logs":
                return self._json(200, list(agent.logs.lines)[-150:])
            if path.startswith("/clips/"):
                return self._serve_clip(path[len("/clips/"):])
            self._json(404, {"error": "não encontrado"})

        def _serve_clip(self, name: str) -> None:
            if not CLIP_NAME.match(name):
                return self._json(404, {"error": "não encontrado"})
            f = agent.cfg.done_dir / name
            if not f.is_file():
                return self._json(404, {"error": "não encontrado"})
            size = f.stat().st_size
            start, end = 0, size - 1
            status = 200
            rng = self.headers.get("Range", "")
            m = re.match(r"bytes=(\d*)-(\d*)$", rng)
            if m and (m.group(1) or m.group(2)):
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                else:
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
                if start > end:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                status = 206
            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if "download" in self.path:
                self.send_header("Content-Disposition", f'attachment; filename="lance-{name}"')
            self.end_headers()
            if self.command == "HEAD":
                return
            with open(f, "rb") as fh:
                fh.seek(start)
                remaining = length
                while remaining > 0:
                    chunk = fh.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    try:
                        self.wfile.write(chunk)
                    except (BrokenPipeError, ConnectionResetError):
                        return
                    remaining -= len(chunk)

        # ---------- POST ----------
        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path in ("/trigger", "/api/trigger"):
                # Gatilho fica sem senha só se o painel também estiver sem senha.
                if not self._require_auth():
                    return
                result = agent.clipper.trigger("painel" if path == "/api/trigger" else "http")
                code = {"ok": 202, "cooldown": 429, "closed": 409}[result]
                return self._json(code, {
                    "accepted": result == "ok",
                    "result": result,
                    "ready_in_seconds": agent.cfg.clip.post_seconds + agent.cfg.camera.segment_seconds + 2,
                })
            if not self._require_auth():
                return
            try:
                body = self._body()
            except ValueError as e:
                return self._json(400, {"error": f"JSON inválido: {e}"})

            if path == "/api/config":
                try:
                    new = from_dict(merge_config(agent, body))
                except ConfigError as e:
                    return self._json(400, {"error": str(e)})
                try:
                    result = agent.update_config(new)
                except OSError as e:
                    return self._json(500, {"error": f"não consegui salvar: {e}"})
                return self._json(200, {"ok": True, **result, "config": public_config(agent)})

            if path == "/api/schedule/force":
                try:
                    minutes = int(body.get("minutes", 0))
                except (TypeError, ValueError):
                    return self._json(400, {"error": "minutos inválidos"})
                if not 0 <= minutes <= 24 * 60:
                    return self._json(400, {"error": "use de 0 a 1440 minutos"})
                agent.force_recording(minutes)
                return self._json(200, schedule_status(agent))

            if path == "/api/camera/test":
                url = (body.get("rtsp_url") or agent.cfg.camera.rtsp_url or "").strip()
                if not url:
                    return self._json(400, {"ok": False, "error": "informe a URL da câmera"})
                return self._json(200, rec.probe_camera(url))

            self._json(404, {"error": "não encontrado"})

    return Handler


def start_web(agent: Agent) -> ThreadingHTTPServer:
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((agent.cfg.web.host, agent.cfg.web.port), make_handler(agent))
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name="web", daemon=True).start()
    log.info("painel em http://%s:%d", _local_ip(), server.server_address[1])
    return server
