"""Teste de ponta a ponta sem câmera: o ffmpeg gera um vídeo de teste em tempo real."""

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from gravo_edge.clipper import Clipper
from gravo_edge.config import CameraConfig, ClipConfig, Config, UploadConfig
from gravo_edge import recorder as recorder_mod
from gravo_edge.recorder import Recorder, list_segments
from gravo_edge.uploader import Uploader

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg ausente")


def fake_camera_command(cfg):
    """Substitui a câmera por um vídeo de teste gerado em tempo real (-re)."""
    from gravo_edge.recorder import SEGMENT_PREFIX, SEGMENT_SUFFIX, SEGMENT_TIME_FORMAT

    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-re",
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-keyint_min", "25",
        "-f", "segment", "-segment_time", str(cfg.camera.segment_seconds),
        "-segment_format", "mpegts", "-strftime", "1",
        str(cfg.buffer_dir / f"{SEGMENT_PREFIX}{SEGMENT_TIME_FORMAT}{SEGMENT_SUFFIX}"),
    ]


def test_button_press_produces_clip(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(recorder_mod, "build_ffmpeg_command", fake_camera_command)
    cfg = Config(
        court_id="teste",
        camera=CameraConfig(rtsp_url="fake", segment_seconds=1, buffer_seconds=60),
        clip=ClipConfig(pre_seconds=4, post_seconds=1, cooldown_seconds=10),
        upload=UploadConfig(mode="local"),
        buffer_dir=tmp_path / "buffer",
        data_dir=tmp_path / "data",
    )
    rec = Recorder(cfg)
    rec.start()
    up = Uploader(cfg)
    up.start()
    try:
        time.sleep(7)
        assert len(list_segments(cfg.buffer_dir)) >= 5

        clipper = Clipper(cfg)
        assert clipper.trigger("teste") is True
        assert clipper.trigger("teste") is False  # intervalo de espera

        deadline = time.time() + 20
        done = []
        while time.time() < deadline and not done:
            done = list(cfg.done_dir.glob("*.mp4"))
            time.sleep(0.5)

        assert done, "clipe não chegou em done/"
        meta = json.loads(done[0].with_suffix(".json").read_text())
        assert meta["court_id"] == "teste"

        dur = float(
            subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(done[0])]
            )
        )
        assert 4 <= dur <= 8, dur
    finally:
        rec.stop()
        up.stop()
