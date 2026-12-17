from datetime import datetime, timedelta
from pathlib import Path

from gravo_edge.clipper import select_segments
from gravo_edge.recorder import segment_start


def make_segments(start: datetime, count: int, step: int = 2):
    return [(start + timedelta(seconds=i * step), Path(f"s{i}.ts")) for i in range(count)]


def test_segment_start_parses_name():
    assert segment_start(Path("seg_20261217-154501.ts")) == datetime(2026, 12, 17, 15, 45, 1)
    assert segment_start(Path("outro.ts")) is None


def test_selects_window_and_skips_open_segment():
    t0 = datetime(2026, 12, 17, 15, 0, 0)
    segs = make_segments(t0, 60)  # 2 minutos
    trigger = t0 + timedelta(seconds=60)
    chosen = select_segments(segs, trigger, pre_seconds=30, post_seconds=5, segment_seconds=2)
    # janela [30s, 65s) -> segmentos que começam em 30..64 => índices 15..32
    assert chosen[0] == Path("s15.ts")
    assert chosen[-1] == Path("s32.ts")
    assert len(chosen) == 18


def test_partial_buffer_returns_what_exists():
    t0 = datetime(2026, 12, 17, 15, 0, 0)
    segs = make_segments(t0, 5)
    chosen = select_segments(segs, t0 + timedelta(seconds=6), 30, 5, 2)
    # o último segmento (aberto) fica de fora
    assert chosen == [Path("s0.ts"), Path("s1.ts"), Path("s2.ts"), Path("s3.ts")]


def test_empty_or_single_segment():
    assert select_segments([], datetime.now(), 30, 5, 2) == []
    one = make_segments(datetime.now(), 1)
    assert select_segments(one, datetime.now(), 30, 5, 2) == []
