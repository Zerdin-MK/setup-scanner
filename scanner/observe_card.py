# -*- coding: utf-8 -*-
"""§5.2 눌림 우선 관찰, §5.3 관찰 7종, §5.4 눌림 품질 3종을 종목 하나에 대해 계산해 화면용 값으로 바꾼다.

전부 관찰·모의용이다. 순위·주문·손절·수량을 바꾸지 않는다(§0).
"""
from __future__ import annotations

from fractions import Fraction

import numpy as np
import pandas as pd

from . import cal
from .obs import observe, pullback

N_BARS = 160


def _num(x, nd=4):
    if x is None or isinstance(x, (str, bool)):
        return x
    if isinstance(x, (Fraction, float, np.floating)):
        x = float(x)
        return round(x, nd) if np.isfinite(x) else None
    return x


def _bars(df, sess):
    """거래소 거래일에 맞춘 행. 거래가 없던 날은 None (임의 보간 금지, §2)."""
    g = df.reindex(pd.DatetimeIndex(sess))
    a = g[["Open", "High", "Low", "Close", "Volume"]].to_numpy("float64")
    out = []
    for day, r in zip(sess, a):
        v = [None if not np.isfinite(x) else round(float(x), 4) for x in r[:4]]
        v.append(None if not np.isfinite(r[4]) or r[4] <= 0 else float(round(r[4])))
        out.append([str(day)[:10], *v])
    return out


def weekly_frame(df, market, d):
    """완료 주봉만. 열 Open High Low Close."""
    sub = df.iloc[: d + 1]
    g = sub.groupby(sub.index.to_period("W-FRI"))
    w = pd.DataFrame({"Open": g["Open"].first(), "High": g["High"].max(), "Low": g["Low"].min(), "Close": g["Close"].last()})
    if not cal.week_complete(market, sub.index[-1]):
        w = w.iloc[:-1]
    return w


def compute(df, bench: pd.Series, market: str, earnings=None, cost_pct=0.25) -> dict:
    """market: us|kr. bench: 기준지수 종가. earnings: 공식 확인된 실적 첫 반영일(YYYY-MM-DD) / None 미확인."""
    d = len(df) - 1
    last = df.index[-1]
    bench = bench[bench.index <= last]
    sess = list(bench.index[-N_BARS:])
    if not sess or sess[-1] != last:
        return {}
    bars = _bars(df, sess)
    bd = {str(k)[:10]: round(float(v), 4) for k, v in bench.iloc[-N_BARS:].items()}
    c = df["Close"]
    ema = {}
    for k in (9, 21, 50):
        e = c.ewm(span=k, adjust=False).mean().reindex(pd.DatetimeIndex(sess)).to_numpy("float64")
        ema[k] = [None if not np.isfinite(x) else round(float(x), 6) for x in e]
    w = weekly_frame(df, market, d)
    week = None
    if len(w) >= 21:
        w9, w21 = (w["Close"].ewm(span=k, adjust=False).mean().iloc[-1] for k in (9, 21))
        week = tuple(round(float(x), 6) for x in (w["High"].iloc[-1], w["Low"].iloc[-1], w["Close"].iloc[-1], w9, w21))

    g = earnings if earnings and earnings in bd else None
    o = observe(bars, bd, g=g, setup=None)
    p = pullback(bars, ema, week, g)

    # §5.2 : X, 두 수축비
    hl = df["High"] / df["Low"] - 1
    adr = float(hl.iloc[-14:].mean())
    X = (float(c.iloc[-1]) / float(c.ewm(span=21, adjust=False).mean().iloc[-1]) - 1) / adr
    v = df["Volume"]
    vr = float(hl.iloc[-5:].mean() / hl.iloc[-15:-5].mean())
    qr = float(v.iloc[-5:].mean() / v.iloc[-25:-5].mean())
    zone = "X<0" if X < 0 else "0~1" if X <= 1 else ">1"
    out = {"X": _num(X, 2), "zone": zone, "vr": _num(vr, 2), "qr": _num(qr, 2), "contr": bool(vr < 1 and qr < 1)}

    df_ = o.get("defense")
    if df_:
        out["def"] = [df_[0], df_[1], _num(df_[2], 3)]
    out["green"] = _num(o.get("green"), 3)
    q = o.get("quality")
    if q:
        out["qual"] = [_num(q[0], 3), _num(q[1], 3), q[2]]
    gp = o.get("gap")
    out["gap8"] = ([bool(gp[0]), _num(gp[2], 3), _num(gp[3], 1), _num(gp[4], 2), bool(gp[5]), bool(gp[6]), g]
                   if isinstance(gp, tuple) else (gp if isinstance(gp, str) and g else None))
    out["flow"] = _num(o.get("flow"), 2)
    out["heavy"] = _num(o.get("heavy"), 1)
    ld = o.get("lead")
    if ld:
        out["lead"] = [bool(ld[0]), bool(ld[2])]
    out["D"] = _num(o.get("distance"), 2)

    st = p.get("stop")
    out["stopx"] = _num(st[1], 2) if st else None
    if p.get("gap") is not None and st and st[0] > 0:
        out["gapx"] = _num(max(0.0, -float(p["gap"])) / float(st[0]), 2)
        out["costx"] = _num(cost_pct / 100 / float(st[0]), 3)
    out["weekly"] = p.get("weekly")
    out["state"] = p.get("state")
    out["touch"] = p.get("touches")
    if p.get("state") == "눌림":
        cf = p.get("confluence")
        if cf:
            seen = []
            for fam, name, _ in cf[1]:
                lab = name if fam in ("이평",) else f"{fam}({name})"
                if lab not in seen:
                    seen.append(lab)
            out["conf"] = [cf[0], seen[:6]]
        r = p.get("react")
        if r:
            out["react"] = [r[0], r[1], bars[r[2]][0] if r[2] is not None else None]
        dp = p.get("depth")
        if dp:
            out["depth"] = [_num(dp[0], 1), dp[1]]
        out["low"] = [bars[p["low"]][0], bars[p["low"]][3]]
        out["peak"] = [bars[p["peak"]][0], bars[p["peak"]][2]]
        pl = p.get("plan")
        aligned = all(ema[k][-1] for k in (9, 21, 50)) and ema[9][-1] > ema[21][-1] > ema[50][-1]
        touched9 = any(b[3] is not None and e is not None and b[3] <= e
                       for b, e in zip(bars[p["peak"] + 1:], ema[9][p["peak"] + 1:]))
        if isinstance(pl, tuple) and aligned and touched9:          # §7.6 대상: 상승 정렬에서 EMA9 이하로 내려온 눌림
            age = len(bars) - 1 - r[2]                               # 반응봉 뒤 지난 거래일 수
            out["pl2"] = {"E": _num(pl[0]), "S": _num(pl[1]), "d": _num(pl[2], 4), "x": _num(pl[3], 2),
                          "room": _num(pl[4], 1), "age": age,
                          "state": "만료" if age >= 3 else ("1% 미만" if pl[2] < Fraction(1, 100) else "유효")}
        elif pl == "반응 대기" and aligned and touched9:
            out["pl2"] = {"state": "반응 대기"}
    return out


def index_x(df) -> float | None:
    """§6.1 지수 이격: §5.2 X 식을 지수에 적용."""
    if df is None or len(df) < 60:
        return None
    c = df["Close"]
    adr = float((df["High"] / df["Low"] - 1).iloc[-14:].mean())
    return round((float(c.iloc[-1]) / float(c.ewm(span=21, adjust=False).mean().iloc[-1]) - 1) / adr, 2) if adr > 0 else None
