"""Configuração do agente: carregar, validar e salvar em TOML.

A configuração é editada pela interface web; o arquivo só precisa ser
tocado à mão em último caso.
"""

from __future__ import annotations

import os
import tempfile
import tomllib
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path


@dataclass
class CameraConfig:
    rtsp_url: str = ""
    segment_seconds: int = 2
    buffer_seconds: int = 120
    keep_audio: bool = False


@dataclass
class ClipConfig:
    pre_seconds: int = 30
    post_seconds: int = 5
    cooldown_seconds: int = 10


@dataclass
class ButtonConfig:
    enabled: bool = True
    gpio_pin: int = 17
    bounce_seconds: float = 0.2


@dataclass
class WebConfig:
    host: str = "0.0.0.0"
    port: int = 8080
    # Senha do painel (usuário "admin"). Vazio = painel aberto na rede local.
    password: str = ""


@dataclass
class ScheduleConfig:
    # Grava só no horário de funcionamento. Cada dia: "HH:MM-HH:MM" ou "" (fechado).
    # Fim menor que o início atravessa a meia-noite ("18:00-02:00").
    enabled: bool = True
    timezone: str = "America/Sao_Paulo"
    mon: str = "06:00-23:00"
    tue: str = "06:00-23:00"
    wed: str = "06:00-23:00"
    thu: str = "06:00-23:00"
    fri: str = "06:00-23:00"
    sat: str = "06:00-23:00"
    sun: str = "06:00-23:00"


@dataclass
class UploadConfig:
    # "local": só move o clipe para done_dir (teste de bancada).
    # "api": pede URL assinada à API e envia o arquivo.
    mode: str = "local"
    api_url: str = ""
    device_token: str = ""
    retry_max_seconds: int = 300
    # Quantos clipes manter em done_dir no modo local (os mais antigos saem).
    keep_local_clips: int = 200


@dataclass
class Config:
    court_id: str = "quadra-1"
    camera: CameraConfig = field(default_factory=CameraConfig)
    clip: ClipConfig = field(default_factory=ClipConfig)
    button: ButtonConfig = field(default_factory=ButtonConfig)
    web: WebConfig = field(default_factory=WebConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    upload: UploadConfig = field(default_factory=UploadConfig)
    buffer_dir: Path = Path("/mnt/gravo-buffer")
    data_dir: Path = Path("/var/lib/gravo")

    @property
    def queue_dir(self) -> Path:
        return self.data_dir / "queue"

    @property
    def done_dir(self) -> Path:
        return self.data_dir / "done"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["buffer_dir"] = str(self.buffer_dir)
        d["data_dir"] = str(self.data_dir)
        return d


_SECTIONS = {
    "camera": CameraConfig,
    "clip": ClipConfig,
    "button": ButtonConfig,
    "web": WebConfig,
    "schedule": ScheduleConfig,
    "upload": UploadConfig,
}


class ConfigError(ValueError):
    pass


def _build_section(cls, raw: dict):
    allowed = {f.name: f for f in fields(cls)}
    kwargs = {}
    for key, value in raw.items():
        if key not in allowed:
            raise ConfigError(f"campo desconhecido: {cls.__name__}.{key}")
        default = getattr(cls(), key)
        try:
            if isinstance(default, bool):
                if isinstance(value, str):
                    value = value.lower() in ("1", "true", "sim", "on")
                value = bool(value)
            elif isinstance(default, int):
                value = int(value)
            elif isinstance(default, float):
                value = float(value)
            else:
                value = str(value)
        except (TypeError, ValueError):
            raise ConfigError(f"valor inválido para {key}: {value!r}") from None
        kwargs[key] = value
    return cls(**kwargs)


def from_dict(raw: dict) -> Config:
    cfg = Config(
        court_id=str(raw.get("court_id", "quadra-1")).strip() or "quadra-1",
        buffer_dir=Path(raw.get("buffer_dir", "/mnt/gravo-buffer")),
        data_dir=Path(raw.get("data_dir", "/var/lib/gravo")),
    )
    for name, cls in _SECTIONS.items():
        setattr(cfg, name, _build_section(cls, raw.get(name, {}) or {}))
    validate(cfg)
    return cfg


def validate(cfg: Config) -> None:
    def need(cond: bool, msg: str):
        if not cond:
            raise ConfigError(msg)

    cam, clip = cfg.camera, cfg.clip
    need(cam.rtsp_url == "" or "://" in cam.rtsp_url, "URL da câmera deve começar com rtsp:// (ou outro protocolo)")
    need(1 <= cam.segment_seconds <= 10, "segmento deve ter entre 1 e 10 s")
    need(1 <= clip.pre_seconds <= 120, "tempo antes do botão deve ficar entre 1 e 120 s")
    need(0 <= clip.post_seconds <= 60, "tempo depois do botão deve ficar entre 0 e 60 s")
    need(0 <= clip.cooldown_seconds <= 120, "intervalo entre lances deve ficar entre 0 e 120 s")
    need(
        cam.buffer_seconds >= clip.pre_seconds + clip.post_seconds + 3 * cam.segment_seconds,
        "o buffer precisa ser maior que a janela do clipe (antes + depois + folga)",
    )
    need(cam.buffer_seconds <= 600, "buffer máximo de 600 s (a RAM do Pi é pequena)")
    need(0 <= cfg.button.gpio_pin <= 27, "pino GPIO deve ficar entre 0 e 27")
    need(1 <= cfg.web.port <= 65535, "porta inválida")
    from .schedule import DAYS, get_zone, parse_range

    try:
        get_zone(cfg.schedule.timezone)
        for day in DAYS:
            parse_range(getattr(cfg.schedule, day))
    except ValueError as e:
        raise ConfigError(str(e)) from None
    need(cfg.upload.mode in ("local", "api"), "modo de envio deve ser local ou api")
    if cfg.upload.mode == "api":
        need(cfg.upload.api_url.startswith(("http://", "https://")), "URL da API deve começar com http(s)://")
        need(bool(cfg.upload.device_token), "informe o token do dispositivo para o modo api")


def load_config(path: str | Path) -> Config:
    """Lê o TOML. Se o arquivo não existir, começa com os padrões."""
    path = Path(path)
    if not path.exists():
        return Config()
    with open(path, "rb") as f:
        raw = tomllib.load(f)
    # Compatibilidade com a primeira versão ([http_trigger]).
    if "http_trigger" in raw and "web" not in raw:
        old = raw.pop("http_trigger")
        raw["web"] = {k: v for k, v in old.items() if k in ("host", "port")}
    raw.pop("http_trigger", None)
    return from_dict(raw)


def _toml_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return repr(v)
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def dumps(cfg: Config) -> str:
    d = cfg.to_dict()
    lines = ["# Gerado pelo painel do Gravô?. Pode editar, mas prefira o painel.", ""]
    for key in ("court_id", "buffer_dir", "data_dir"):
        lines.append(f"{key} = {_toml_value(d[key])}")
    for section in _SECTIONS:
        lines += ["", f"[{section}]"]
        for k, v in d[section].items():
            lines.append(f"{k} = {_toml_value(v)}")
    return "\n".join(lines) + "\n"


def save_config(cfg: Config, path: str | Path) -> None:
    """Grava de forma atômica (arquivo temporário + rename), modo 600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config-", suffix=".toml")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(dumps(cfg))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
