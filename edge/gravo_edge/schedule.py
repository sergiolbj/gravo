"""Horário de funcionamento: quando a quadra grava.

Cada dia da semana tem um intervalo "HH:MM-HH:MM" ou "" (fechado).
Um intervalo cujo fim é menor que o início atravessa a meia-noite:
"18:00-02:00" na sexta grava de sexta 18h até sábado 2h.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_NAMES_PT = ("seg", "ter", "qua", "qui", "sex", "sáb", "dom")
_RANGE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*$")


def parse_range(text: str) -> tuple[int, int] | None:
    """'06:00-23:00' -> (360, 1380) em minutos. '' -> None (fechado)."""
    if not text or not text.strip():
        return None
    m = _RANGE.match(text)
    if not m:
        raise ValueError(f"horário inválido: {text!r} (use HH:MM-HH:MM)")
    h1, m1, h2, m2 = map(int, m.groups())
    if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 24 and 0 <= m2 <= 59) or (h2 == 24 and m2):
        raise ValueError(f"horário inválido: {text!r}")
    start, end = h1 * 60 + m1, h2 * 60 + m2
    if start == end:
        raise ValueError(f"início e fim iguais: {text!r}")
    return start, end


def get_zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"fuso horário desconhecido: {name!r}") from None


def is_open(ranges: dict[str, tuple[int, int] | None], local: datetime) -> bool:
    """`local` já no fuso da quadra."""
    t = local.hour * 60 + local.minute
    today = DAYS[local.weekday()]
    yesterday = DAYS[(local.weekday() - 1) % 7]

    r = ranges.get(today)
    if r:
        start, end = r
        if start < end and start <= t < end:
            return True
        if start > end and t >= start:  # começa hoje e vira a meia-noite
            return True
    r = ranges.get(yesterday)
    if r:
        start, end = r
        if start > end and t < end:  # parte de ontem que passou da meia-noite
            return True
    return False


@dataclass
class ScheduleState:
    active: bool
    reason: str          # "horário", "fora do horário", "forçado", "sempre"
    next_change: datetime | None


class Scheduler:
    """Decide se o agente deve gravar agora. Lê a configuração a cada chamada."""

    def __init__(self, cfg, clock=None):
        self.cfg = cfg
        self._clock = clock or (lambda: datetime.now().astimezone())
        self._force_until: datetime | None = None
        self._lock = threading.Lock()

    # --- forçar gravação fora do horário ---
    def force(self, minutes: int) -> datetime | None:
        with self._lock:
            if minutes <= 0:
                self._force_until = None
            else:
                self._force_until = self._clock() + timedelta(minutes=minutes)
            return self._force_until

    @property
    def force_until(self) -> datetime | None:
        with self._lock:
            if self._force_until and self._clock() >= self._force_until:
                self._force_until = None
            return self._force_until

    # --- estado ---
    def _ranges(self):
        sch = self.cfg.schedule
        return {d: parse_range(getattr(sch, d)) for d in DAYS}

    def state(self) -> ScheduleState:
        sch = self.cfg.schedule
        now = self._clock()
        if not sch.enabled:
            return ScheduleState(True, "sempre", None)
        zone = get_zone(sch.timezone)
        local = now.astimezone(zone)
        ranges = self._ranges()
        open_now = is_open(ranges, local)
        forced = self.force_until
        nxt = self._next_change(ranges, local, open_now)
        if open_now:
            return ScheduleState(True, "horário", nxt)
        if forced:
            return ScheduleState(True, "forçado", forced.astimezone(zone))
        return ScheduleState(False, "fora do horário", nxt)

    def active(self) -> bool:
        try:
            return self.state().active
        except ValueError:
            return True  # configuração quebrada não deve parar a quadra

    @staticmethod
    def _next_change(ranges, local: datetime, open_now: bool) -> datetime | None:
        """Próxima abertura ou fechamento, olhando até 8 dias à frente."""
        t = local.replace(second=0, microsecond=0)
        for _ in range(8 * 24 * 60 // 5):
            t += timedelta(minutes=5)
            if is_open(ranges, t) != open_now:
                # Ajuste fino minuto a minuto dentro da janela de 5 min.
                back = t - timedelta(minutes=5)
                for _ in range(5):
                    back += timedelta(minutes=1)
                    if is_open(ranges, back) != open_now:
                        return back
                return t
        return None


def describe(dt: datetime | None, now: datetime) -> str:
    """'hoje 23:00', 'amanhã 06:00' ou 'sex 18:00'."""
    if dt is None:
        return ""
    days = (dt.date() - now.astimezone(dt.tzinfo).date()).days
    hhmm = dt.strftime("%H:%M")
    if days == 0:
        return f"hoje {hhmm}"
    if days == 1:
        return f"amanhã {hhmm}"
    return f"{DAY_NAMES_PT[dt.weekday()]} {hhmm}"
