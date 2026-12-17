from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from gravo_edge.clipper import Clipper
from gravo_edge.config import Config, ConfigError, from_dict
from gravo_edge.schedule import Scheduler, describe, is_open, parse_range

SP = ZoneInfo("America/Sao_Paulo")


def sp(y, m, d, h, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=SP)


# 2026-12-18 é sexta-feira; 2026-12-19 sábado.
FRI = (2026, 12, 18)
SAT = (2026, 12, 19)


def test_parse_range():
    assert parse_range("06:00-23:00") == (360, 1380)
    assert parse_range("18:00-02:00") == (1080, 120)
    assert parse_range("08:00-24:00") == (480, 1440)
    assert parse_range("") is None
    for bad in ("6-23", "25:00-10:00", "10:00-10:00", "10:60-11:00", "24:30-10:00"):
        with pytest.raises(ValueError):
            parse_range(bad)


def test_is_open_same_day():
    r = {"fri": parse_range("06:00-23:00")}
    assert not is_open(r, sp(*FRI, 5, 59))
    assert is_open(r, sp(*FRI, 6, 0))
    assert is_open(r, sp(*FRI, 22, 59))
    assert not is_open(r, sp(*FRI, 23, 0))


def test_is_open_crossing_midnight():
    r = {"fri": parse_range("18:00-02:00"), "sat": None}
    assert not is_open(r, sp(*FRI, 17, 59))
    assert is_open(r, sp(*FRI, 23, 30))
    assert is_open(r, sp(*SAT, 1, 59))   # sábado de madrugada, herdado da sexta
    assert not is_open(r, sp(*SAT, 2, 0))
    assert not is_open(r, sp(*SAT, 18, 0))  # sábado fechado


def make_scheduler(now, **days):
    cfg = Config()
    for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
        setattr(cfg.schedule, d, days.get(d, ""))
    clock = {"now": now}
    return cfg, Scheduler(cfg, clock=lambda: clock["now"]), clock


def test_state_and_next_change():
    cfg, sch, clock = make_scheduler(sp(*FRI, 12), fri="06:00-23:00", sat="08:00-20:00")
    st = sch.state()
    assert st.active and st.reason == "horário"
    assert st.next_change == sp(*FRI, 23, 0)
    clock["now"] = sp(*FRI, 23, 30)
    st = sch.state()
    assert not st.active and st.next_change == sp(*SAT, 8, 0)
    assert describe(st.next_change, clock["now"]) == "amanhã 08:00"


def test_utc_clock_is_converted_to_local_zone():
    # 02:00 UTC de sábado = 23:00 de sexta em São Paulo (UTC-3).
    _, sch, _ = make_scheduler(datetime(2026, 12, 19, 2, 0, tzinfo=ZoneInfo("UTC")), fri="06:00-23:30")
    assert sch.active()


def test_force_and_expiry():
    _, sch, clock = make_scheduler(sp(*FRI, 3))
    assert not sch.active()
    sch.force(60)
    assert sch.state().reason == "forçado"
    clock["now"] += timedelta(minutes=61)
    assert not sch.active()
    sch.force(30)
    sch.force(0)
    assert not sch.active()


def test_disabled_always_active():
    cfg, sch, _ = make_scheduler(sp(*FRI, 3))
    cfg.schedule.enabled = False
    assert sch.state().reason == "sempre" and sch.active()


def test_clipper_refuses_when_closed(tmp_path: Path):
    cfg = Config(buffer_dir=tmp_path / "b", data_dir=tmp_path / "d")
    assert Clipper(cfg, active_fn=lambda: False).trigger("botão") == "closed"


def test_config_validation():
    with pytest.raises(ConfigError, match="fuso"):
        from_dict({"schedule": {"timezone": "Marte/Base"}})
    with pytest.raises(ConfigError, match="horário inválido"):
        from_dict({"schedule": {"mon": "abc"}})
    assert from_dict({"schedule": {"sun": ""}}).schedule.sun == ""
