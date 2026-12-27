# -*- coding: utf-8 -*-
"""§7.1·§7.4 가격 계산: T, 실제 상한, 호가, 손절 거리. 금액은 총자금 대비 비율로만 다룬다."""
from __future__ import annotations

import math

# §7.2 사용자 확정 한도를 비율로 적은 것. 총자금 금액은 공개 저장소에 두지 않고 화면(브라우저)에서만 입력한다.
LIMITS = {"risk_pct": 1.0, "cap_pct": 10.0, "open_risk_pct": 10.0, "theme_risk_pct": 5.0, "max_positions": 10}
KR_TICKS = ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500))


def tick(price: float, market: str) -> float:
    if market == "US":
        return 0.01 if price >= 1 else 0.0001
    for lim, t in KR_TICKS:
        if price < lim:
            return t
    return 1000


def _nd(t):
    return 0 if t >= 1 else (2 if t == 0.01 else 4)


def tick_ceil(price: float, market: str) -> float:
    """price 이상인 첫 유효 호가."""
    t = tick(price, market)
    v = round(math.ceil(round(price / t, 6)) * t, _nd(t))
    t2 = tick(v, market)                         # 올림으로 가격대가 바뀌면 그 가격대 호가로 다시 맞춤
    return v if t2 == t else round(math.ceil(round(v / t2, 6)) * t2, _nd(t2))


def tick_floor(price: float, market: str) -> float:
    t = tick(price, market)
    return round(math.floor(round(price / t, 6)) * t, _nd(t))


def order_plan(pivot: float, stop: float, hi52: float, market: str) -> dict:
    """T = 20일 최고가 × 1.001. 실제 상한 = min(T×1.05, (H+2S)/3) 호가 내림, 신고가면 T×1.05 만."""
    pivot, stop, hi52 = (round(float(x), 4) for x in (pivot, stop, hi52))
    T = pivot * 1.001
    trig = tick_ceil(T, market)
    chase = T * 1.05
    new_high = hi52 <= T                          # 위 저항 없음(52주 신고가 영역)
    rcap = None if new_high else (hi52 + 2 * stop) / 3
    cap = tick_floor(chase if new_high else min(chase, rcap), market)
    d = (T - stop) / T
    return {"T": T, "trigger": trig, "chase": chase, "H": None if new_high else hi52, "S": stop, "rcap": rcap,
            "cap": cap, "d": d, "R": T - stop, "room": None if new_high else (hi52 - T) / (T - stop) if T > stop else None,
            "new_high": new_high, "be": T + 2 * (T - stop)}


def stop_band(d: float) -> str:
    p = d * 100
    return "2.5% 이내" if p <= 2.5 else "2.5~3%" if p <= 3 else "3~10%" if p <= 10 else "10% 초과"


def invest_pct(d: float, mult: float) -> float:
    """총자금 대비 투입 비율(%) = min(10%, 1% × 시장환경 비율 ÷ d)."""
    return min(LIMITS["cap_pct"], LIMITS["risk_pct"] * mult / d) if d > 0 else 0.0
