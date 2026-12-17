import pytest

from gravo_edge import recorder as recorder_mod
from gravo_edge.recorder import SEGMENT_PREFIX, SEGMENT_SUFFIX, SEGMENT_TIME_FORMAT


def fake_camera_command(cfg):
    """Substitui a câmera por um vídeo de teste gerado em tempo real (-re)."""
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-re",
        "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "25", "-keyint_min", "25",
        "-f", "segment", "-segment_time", str(cfg.camera.segment_seconds),
        "-segment_format", "mpegts", "-strftime", "1",
        str(cfg.buffer_dir / f"{SEGMENT_PREFIX}{SEGMENT_TIME_FORMAT}{SEGMENT_SUFFIX}"),
    ]


@pytest.fixture
def fake_camera(monkeypatch):
    monkeypatch.setattr(recorder_mod, "build_ffmpeg_command", fake_camera_command)
