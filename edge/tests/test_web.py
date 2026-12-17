"""Painel web: configuração, senha, gatilho e clipes, com câmera simulada."""

import base64
import json
import shutil
import socket
import time
import urllib.error
import urllib.request

import pytest

from gravo_edge.agent import Agent
from gravo_edge.config import Config, load_config
from gravo_edge.web import start_web

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg ausente")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def call(base, path, data=None, method=None, auth=None, headers=None):
    req = urllib.request.Request(base + path, method=method or ("POST" if data is not None else "GET"))
    if data is not None:
        req.data = json.dumps(data).encode()
        req.add_header("Content-Type", "application/json")
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(f"admin:{auth}".encode()).decode())
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read()
            return r.status, body, dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)


@pytest.fixture
def running(tmp_path, fake_camera):
    cfg = Config(buffer_dir=tmp_path / "buffer", data_dir=tmp_path / "data")
    cfg.web.host, cfg.web.port = "127.0.0.1", free_port()
    cfg.button.enabled = False
    cfg.schedule.enabled = False  # o horário tem testes próprios
    cfg.camera.segment_seconds = 1
    cfg.camera.buffer_seconds = 60
    cfg.clip.pre_seconds, cfg.clip.post_seconds = 4, 1
    agent = Agent(cfg, tmp_path / "config.toml")
    agent.start()
    server = start_web(agent)
    yield agent, f"http://127.0.0.1:{cfg.web.port}", tmp_path
    server.shutdown()
    agent.stop()


def test_full_flow(running):
    agent, base, tmp = running

    code, body, _ = call(base, "/")
    assert code == 200 and b"Gravar lance de teste" in body

    # Sem câmera configurada, o agente espera.
    status = json.loads(call(base, "/api/status")[1])
    assert status["recorder"]["state"].startswith("aguardando")

    # Configuração inválida é recusada e nada é salvo.
    code, body, _ = call(base, "/api/config", {"clip": {"pre_seconds": 500}})
    assert code == 400
    assert not (tmp / "config.toml").exists()

    # Configura a câmera e um token pelo painel.
    code, body, _ = call(base, "/api/config", {
        "court_id": "tenis-1",
        "camera": {"rtsp_url": "rtsp://fake/cam"},
        "upload": {"device_token": "segredo"},
    })
    assert code == 200, body
    resp = json.loads(body)
    assert resp["camera_restarted"] is True
    assert resp["config"]["upload"]["device_token"] == ""      # nunca devolve o segredo
    assert resp["config"]["upload"]["has_device_token"] is True
    saved = load_config(tmp / "config.toml")
    assert saved.court_id == "tenis-1" and saved.upload.device_token == "segredo"

    # Salvar de novo com token vazio mantém o token.
    call(base, "/api/config", {"upload": {"device_token": ""}, "clip": {"pre_seconds": 5}})
    assert load_config(tmp / "config.toml").upload.device_token == "segredo"
    assert agent.cfg.clip.pre_seconds == 5  # aplicado sem reiniciar

    # Gravação começa e a prévia aparece.
    deadline = time.time() + 15
    while time.time() < deadline and not json.loads(call(base, "/api/status")[1])["recorder"]["healthy"]:
        time.sleep(0.5)
    time.sleep(6)
    code, body, headers = call(base, "/api/snapshot.jpg")
    assert code == 200 and body[:2] == b"\xff\xd8"

    # Gatilho pelo painel gera um clipe que dá para assistir com Range.
    code, body, _ = call(base, "/api/trigger", method="POST")
    assert code == 202
    assert call(base, "/api/trigger", method="POST")[0] == 429
    clips = []
    deadline = time.time() + 20
    while time.time() < deadline and not any(c["state"] == "pronto" for c in clips):
        time.sleep(0.5)
        clips = json.loads(call(base, "/api/clips")[1])
    ready = [c for c in clips if c["state"] == "pronto"]
    assert ready, clips
    code, body, headers = call(base, ready[0]["url"], headers={"Range": "bytes=0-99"})
    assert code == 206 and len(body) == 100
    assert headers["Content-Range"].startswith("bytes 0-99/")

    # Nome de arquivo malicioso não sai da pasta.
    assert call(base, "/clips/..%2Fconfig.toml")[0] == 404

    # Define senha: painel passa a exigir login, /health continua aberto.
    call(base, "/api/config", {"web": {"password": "tenis123"}})
    assert call(base, "/api/status")[0] == 401
    assert call(base, "/api/trigger", method="POST")[0] == 401
    assert call(base, "/api/status", auth="errada")[0] == 401
    assert call(base, "/api/status", auth="tenis123")[0] == 200
    assert call(base, "/health")[0] == 200
    cfg_pub = json.loads(call(base, "/api/config", auth="tenis123")[1])
    assert cfg_pub["web"]["password"] == "" and cfg_pub["web"]["has_password"] is True


def test_schedule_closed_and_force(running):
    agent, base, _ = running
    # Fecha todos os dias: botão recusa com 409 e o painel mostra fora do horário.
    closed = {d: "" for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
    code, body, _ = call(base, "/api/config", {"schedule": {"enabled": True, **closed}})
    assert code == 200, body
    code, body, _ = call(base, "/api/trigger", method="POST")
    assert code == 409 and json.loads(body)["result"] == "closed"
    st = json.loads(call(base, "/api/status")[1])
    assert st["schedule"]["active"] is False
    deadline = time.time() + 15
    while time.time() < deadline and st["recorder"]["state"] != "fora do horário":
        time.sleep(0.5)
        st = json.loads(call(base, "/api/status")[1])
    assert st["recorder"]["state"] == "fora do horário"
    assert st["recorder"]["segments"] == 0  # buffer apagado

    # Forçar gravação libera o botão; cancelar volta a fechar.
    code, body, _ = call(base, "/api/schedule/force", {"minutes": 60})
    assert code == 200 and json.loads(body)["reason"] == "forçado"
    assert call(base, "/api/trigger", method="POST")[0] == 202
    call(base, "/api/schedule/force", {"minutes": 0})
    assert json.loads(call(base, "/api/status")[1])["schedule"]["active"] is False

    # Horário inválido é recusado.
    code, body, _ = call(base, "/api/config", {"schedule": {"mon": "25:00-10:00"}})
    assert code == 400


def test_camera_test_reports_failure(running):
    _, base, _ = running
    code, body, _ = call(base, "/api/camera/test", {"rtsp_url": "rtsp://127.0.0.1:1/nada"})
    assert code == 200
    assert json.loads(body)["ok"] is False
