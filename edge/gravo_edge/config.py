"""Carrega a configuração do agente a partir de um arquivo TOML."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class CameraConfig:
    rtsp_url: str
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
class HttpTriggerConfig:
    enabled: bool = True
    host: str = "0.0.0.0"
    port: int = 8080


@dataclass
class UploadConfig:
    # "local": só move o clipe para done_dir (teste de bancada).
    # "api": pede URL assinada à API e envia o arquivo.
    mode: str = "local"
    api_url: str = ""
    device_token: str = ""
    retry_max_seconds: int = 300


@dataclass
class Config:
    court_id: str
    camera: CameraConfig
    clip: ClipConfig = field(default_factory=ClipConfig)
    button: ButtonConfig = field(default_factory=ButtonConfig)
    http_trigger: HttpTriggerConfig = field(default_factory=HttpTriggerConfig)
    upload: UploadConfig = field(default_factory=UploadConfig)
    buffer_dir: Path = Path("/mnt/gravo-buffer")
    data_dir: Path = Path("/var/lib/gravo")

    @property
    def queue_dir(self) -> Path:
        return self.data_dir / "queue"

    @property
    def done_dir(self) -> Path:
        return self.data_dir / "done"


def load_config(path: str | Path) -> Config:
    with open(path, "rb") as f:
        raw = tomllib.load(f)

    return Config(
        court_id=raw["court_id"],
        camera=CameraConfig(**raw["camera"]),
        clip=ClipConfig(**raw.get("clip", {})),
        button=ButtonConfig(**raw.get("button", {})),
        http_trigger=HttpTriggerConfig(**raw.get("http_trigger", {})),
        upload=UploadConfig(**raw.get("upload", {})),
        buffer_dir=Path(raw.get("buffer_dir", "/mnt/gravo-buffer")),
        data_dir=Path(raw.get("data_dir", "/var/lib/gravo")),
    )
