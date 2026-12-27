# -*- coding: utf-8 -*-
"""거래소 거래일 달력 (미국 XNYS, 한국 XKRX).

지난 날짜는 실제 지수 일봉이 있는 날을 쓰고, 앞으로의 날짜만 exchange_calendars 를 쓴다.
라이브러리가 모르는 공휴일은 EXTRA_HOLIDAYS 에 적어 둔다.
"""
from __future__ import annotations

import datetime as dt
from functools import lru_cache

import pandas as pd

NAMES = {"us": "XNYS", "kr": "XKRX"}
# exchange_calendars 4.13 이 모르는 휴장일. 2026-07-17(제헌절)은 실제 지수 일봉이 없는 날로 확인. 새로 생기면 여기에 추가
EXTRA_HOLIDAYS = {"us": set(), "kr": {dt.date(2026, 7, 17)}}


@lru_cache(maxsize=None)
def _cal(market: str):
    import exchange_calendars as xc
    return xc.get_calendar(NAMES[market])


def _d(x) -> dt.date:
    return x.date() if hasattr(x, "date") and callable(getattr(x, "date")) else x


def sessions(market: str, start: dt.date, end: dt.date) -> list[dt.date]:
    c = _cal(market)
    lo = max(pd.Timestamp(start), c.first_session)
    hi = min(pd.Timestamp(end), c.last_session)
    if lo > hi:
        return []
    return [x.date() for x in c.sessions_in_range(lo, hi) if x.date() not in EXTRA_HOLIDAYS[market]]


def next_sessions(market: str, day, n: int) -> list[dt.date]:
    """day 다음 거래일부터 n개. 달력 범위를 넘으면 있는 만큼만."""
    day = _d(day)
    out = sessions(market, day + dt.timedelta(days=1), day + dt.timedelta(days=int(n * 1.7) + 20))
    return out[:n]


def nth_after(market: str, day, n: int):
    """day 다음 n번째 거래일. 달력 범위 밖이면 None."""
    s = next_sessions(market, day, n)
    return s[n - 1] if len(s) >= n else None


def week_complete(market: str, day) -> bool:
    """day 로 그 주(월~금) 정규장이 끝났나. 휴장이 낀 짧은 주도 마지막 거래일이면 완료 주다(§3.3)."""
    day = _d(day)
    friday = day + dt.timedelta(days=(4 - day.weekday()) % 7)
    return not sessions(market, day + dt.timedelta(days=1), friday) if day < friday else True
