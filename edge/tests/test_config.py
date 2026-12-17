import pytest

from gravo_edge.config import Config, ConfigError, from_dict, load_config, save_config


def test_missing_file_gives_defaults(tmp_path):
    cfg = load_config(tmp_path / "nao-existe.toml")
    assert cfg.camera.rtsp_url == ""
    assert cfg.clip.pre_seconds == 30


def test_roundtrip(tmp_path):
    cfg = Config()
    cfg.court_id = 'tenis "central"'
    cfg.camera.rtsp_url = "rtsp://u:p@10.0.0.2:554/s1"
    cfg.clip.pre_seconds = 25
    cfg.upload.device_token = "abc"
    path = tmp_path / "c.toml"
    save_config(cfg, path)
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    back = load_config(path)
    assert back.to_dict() == cfg.to_dict()


def test_legacy_http_trigger_section(tmp_path):
    path = tmp_path / "old.toml"
    path.write_text('court_id = "q1"\n[camera]\nrtsp_url = "rtsp://x/y"\n[http_trigger]\nenabled = true\nport = 9090\n')
    cfg = load_config(path)
    assert cfg.web.port == 9090


@pytest.mark.parametrize("raw, msg", [
    ({"clip": {"pre_seconds": 0}}, "antes"),
    ({"clip": {"pre_seconds": 100}, "camera": {"buffer_seconds": 60}}, "buffer"),
    ({"upload": {"mode": "api"}}, "URL da API"),
    ({"camera": {"rtsp_url": "192.168.0.1"}}, "rtsp://"),
    ({"clip": {"pre_seconds": "abc"}}, "inválido"),
    ({"camera": {"foo": 1}}, "desconhecido"),
])
def test_validation(raw, msg):
    with pytest.raises(ConfigError, match=msg):
        from_dict(raw)
