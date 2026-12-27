# -*- coding: utf-8 -*-
"""§9 모의 원장: docs/data/ledger.json

- 등록: 조건 미달 사유가 없는 수치 후보의 §7.4 조건부 주문. 등록 때 값(T·상한·S·태그)은 고정하고 다시 쓰지 않는다.
- 같은 종목이 대기 중이거나 모의 보유 중이면 새 건으로 세지 않는다(§9.3). 끝난 뒤 다시 나오면 재진입 차수를 붙인다.
- 매일 최신 일봉으로 체결과 네 모델(Q·A·B·L)의 청산을 다시 계산한다. 같은 날 매수와 손절의 선후를 모르면 손절로 본다.
- P-L2(§7.6)는 반응봉이 나온 날 같은 신호의 §7.4 계획과 짝지어 따로 기록한다. 청산은 모델 Q.
- 시장별 첫 관측일은 v2.1 적용 뒤 첫 새 완료장(OBS_START)이다. 그 전 날짜는 등록하지 않는다.
실제 주문이나 실제 체결 기록이 아니다.
"""
from __future__ import annotations

import datetime as dt
import json
from statistics import median

import numpy as np

from . import cal
from .config import DOCS

LEDGER = DOCS / "data" / "ledger.json"
OBS_START = {"us": "2026-12-28", "kr": "2026-12-28"}
VALID = 3
MODELS = ("Q", "A", "B", "L")
TAG_KEYS = ("X", "zone", "contr", "def", "qual", "flow", "lead", "D", "stopx", "gapx", "conf", "react", "depth", "touch", "weekly")


def load() -> dict:
    try:
        return json.loads(LEDGER.read_text(encoding="utf-8"))
    except Exception:
        return {"version": "v2.1", "start": OBS_START, "rows": []}


def save(led: dict):
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    LEDGER.write_text(json.dumps(led, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


# ---------------------------------------------------------------------------
# 체결과 청산 (일봉, 0-기준 위치)
# ---------------------------------------------------------------------------
def fill(a, d, trig, cap, stop=None, valid=VALID):
    """다음 거래일부터 valid 일. stop 을 주면 P-L 방식(체결 전 S 이탈·상한 초과 출발이면 종료).
    반환 (체결 위치, 체결가) / 'wait' / 'expired' / 'void'."""
    O, H, L, n = a["O"], a["H"], a["L"], len(a["C"])
    for f in range(d + 1, d + 1 + valid):
        if f >= n:
            return "wait"
        if O[f] > cap:
            if stop is not None:
                return "void"
            continue
        if stop is not None and O[f] <= stop:
            return "void"
        if H[f] >= trig:
            return f, max(O[f], trig)
        if stop is not None and L[f] <= stop:
            return "void"
    return "expired"


def run_exit(model, a, f, E, S, skip_first_stop=False):
    """(청산 위치 또는 None, 회수 금액(1주 기준), 사유, 최고가, 최저가)."""
    O, H, L, C, n = a["O"], a["H"], a["L"], a["C"], len(a["C"])
    EM = a["E10"] if model == "Q" else a["E21"] if model in "AB" else a["E9"]
    hold = 120 if model == "Q" else 60
    R = E - S
    stop, left, got, pend, half_wait = S, 1.0, 0.0, False, False
    t1, t2 = E + 3 * R, E + 5 * R
    s1 = s2 = halved = False
    hi = lo = E
    for j in range(f, n):
        if j > f:
            o = O[j]
            if half_wait:
                got += 0.5 * o; left = 0.5; half_wait = False; stop = max(stop, E)
            if pend:
                return j, got + left * o, "추세 이탈", hi, min(lo, o)
            if o <= stop:
                return j, got + left * o, "본전 손절" if stop >= E else "손절(갭)", hi, min(lo, o)
            if model == "B" and not halved and o >= t1:
                got += 0.5 * o; left = 0.5; halved = True
            if model == "L":
                if not s1 and o >= t1:
                    got += 0.15 * o; left -= 0.15; s1 = True
                if s1 and not s2 and o >= t2:
                    got += 0.15 * o; left -= 0.15; s2 = True
        if L[j] <= stop and not (j == f and skip_first_stop):
            return j, got + left * stop, "본전 손절" if stop >= E else "손절", max(hi, H[j]) if j > f else hi, min(lo, stop)
        if model == "B" and not halved and H[j] >= t1:
            got += 0.5 * t1; left = 0.5; halved = True
        if model == "L" and j > f:                       # 체결일의 목표 도달은 선후를 몰라 세지 않음
            if not s1 and H[j] >= t1:
                got += 0.15 * t1; left -= 0.15; s1 = True
            if s1 and not s2 and H[j] >= t2:
                got += 0.15 * t2; left -= 0.15; s2 = True
        hi, lo, c = max(hi, H[j]), min(lo, L[j]), C[j]
        if model == "Q" and j - f + 1 == 5 and c > E:
            half_wait = True
        if model in "QAB" and c >= E + 2 * R and stop < E:
            stop = E
        if c < EM[j]:
            pend = True
        if j - f + 1 >= hold:
            return j, got + left * c, "기간 만료", hi, lo
    return None, got + left * C[n - 1], "보유 중", hi, lo


# ---------------------------------------------------------------------------
def _arrays(df):
    c = df["Close"]
    return {"O": df["Open"].tolist(), "H": df["High"].tolist(), "L": df["Low"].tolist(), "C": c.tolist(),
            **{f"E{k}": c.ewm(span=k, adjust=False).mean().tolist() for k in (9, 10, 21)},
            "days": [str(x)[:10] for x in df.index]}


def register(led, cards, market: str, asof: str):
    """오늘 카드에서 새 모의 주문 등록. 반환: 새로 등록한 수."""
    if asof < OBS_START[market]:
        return 0
    rows = led["rows"]
    mine = [r for r in rows if r["m"] == market]
    busy = {r["code"] for r in mine if r["st"] in ("wait", "open") and r["d0"] < asof}
    have = {r["id"] for r in mine}
    plbusy = {r["code"] for r in mine if r.get("pl") and r["pl"]["st"] in ("wait", "open") and r["d0"] < asof}
    new = 0
    first = cal.next_sessions(market, dt.date.fromisoformat(asof), 1)
    first = str(first[0]) if first else asof
    for c in cards:
        if c["status"] == "보류":
            continue
        rid = f"{first}|{market}|{c['code']}"
        if rid in have:
            continue
        pl = c["obs"].get("pl2") or {}
        pl_new = pl.get("state") == "유효" and pl.get("age") == 0 and c["code"] not in plbusy
        if c["code"] in busy and not pl_new:
            continue
        nth = 1 + sum(1 for r in mine if r["code"] == c["code"] and r["st"] == "done" and r.get("why", "").startswith("손절"))
        r = {"id": rid, "m": market, "sub": c["mkt"], "code": c["code"], "d0": asof, "ref": c["close"], "rank": c["rank"],
             "route": c["route"], "env": c["env"], "mult": c["mult"], "adr": c["adr"], "rs": c["rs"], "nth": nth, "big": c["d"] > 10,
             "presets": [p[:2] for p in c["presets"]], "T": c["trigger"], "cap": c["cap"], "S": c["stop"], "st": "wait",
             "tag": {k: c["obs"].get(k) for k in TAG_KEYS if c["obs"].get(k) is not None}, "res": {}}
        if c["code"] in busy:
            r["st"] = "dup"                              # §7.4 쪽은 이미 진행 중인 건의 갱신 → 짝 비교용 값만 남김
        if pl_new:
            r["pl"] = {"E": pl["E"], "S": pl["S"], "x": pl["x"], "room": pl["room"], "st": "wait"}
        rows.append(r)
        new += 1
    return new


def update(led, frames, market: str, cost_pct: float):
    """진행 중인 건의 체결·청산을 최신 일봉으로 갱신."""
    cost = cost_pct / 100
    for r in led["rows"]:
        if r["m"] != market:
            continue
        live = r["st"] in ("wait", "open") or any(v.get("x") is None for v in r["res"].values()) or \
            (r.get("pl") or {}).get("st") in ("wait", "open") or len(r.get("ref_ret", [])) < 3
        df = frames.get(r["code"])
        if not live or df is None:
            continue
        a = _arrays(df)
        if r["d0"] not in a["days"]:
            continue
        d = a["days"].index(r["d0"])
        k = a["C"][d] / r["ref"] if r["ref"] else 1.0     # 배당·분할로 과거 가격이 바뀌었으면 고정값도 같은 비율로
        T, cap, S = r["T"] * k, r["cap"] * k, r["S"] * k
        n = len(a["C"])
        r["ref_ret"] = [round(a["C"][d + h] / a["C"][d] - 1, 4) for h in (3, 5, 10) if d + h < n]     # §9.2 무손절 추이
        if r["st"] != "dup":
            g = fill(a, d, T, cap)
            if isinstance(g, str):
                r["st"] = {"wait": "wait", "expired": "expired"}[g]
            else:
                f, E = g
                R = E - S
                r.update(f=a["days"][f], E=round(E / k, 4))
                if f + 4 < n:
                    r["up5"] = round(max(a["H"][f:f + 5]) / E - 1, 4)
                for m in MODELS:
                    j, px, why, hi, lo = run_exit(m, a, f, E, S)
                    r["res"][m] = {"R": round((px - E) / R - cost * E / R, 3), "x": a["days"][j] if j is not None else None,
                                   "why": why, "n": (j if j is not None else n - 1) - f + 1}
                    if m == "Q":
                        r["mfe"], r["mae"] = round((hi - E) / R, 2), round((lo - E) / R, 2)
                q = r["res"]["Q"]
                r["st"] = "open" if q["x"] is None else "done"
                r["why"] = q["why"]
        p = r.get("pl")
        if p and p["st"] in ("wait", "open"):
            pS, pT = p["S"] * k, p["E"] * k
            g = fill(a, d, pT, pT * 1.05, stop=pS)
            if isinstance(g, str):
                p["st"] = g
            else:
                f, E = g
                R = E - pS
                j, px, why, *_ = run_exit("Q", a, f, E, pS)
                p.update(f=a["days"][f], Ef=round(E / k, 4), R=round((px - E) / R - cost * E / R, 3), why=why,
                         x=a["days"][j] if j is not None else None, st="done" if j is not None else "open")
                if a["L"][f] <= pS:                       # 체결일 안의 선후를 모름 → 손절 아닌 경우도 함께
                    j2, px2, *_ = run_exit("Q", a, f, E, pS, skip_first_stop=True)
                    p["R_alt"] = round((px2 - E) / R - cost * E / R, 3)


def _agg(v):
    v = [x for x in v if x is not None]
    if not v:
        return {"n": 0}
    win = [x for x in v if x > 0]
    los = [x for x in v if x <= 0]
    return {"n": len(v), "avg": round(float(np.mean(v)), 3), "win": round(len(win) / len(v) * 100, 1),
            "aw": round(float(np.mean(win)), 2) if win else None, "al": round(float(np.mean(los)), 2) if los else None}


def summary(led) -> dict:
    out = {}
    for m in ("us", "kr"):
        rows = [r for r in led["rows"] if r["m"] == m]
        main = [r for r in rows if r["st"] != "dup"]
        fin = [r for r in main if r["st"] in ("open", "done", "expired")]
        filled = [r for r in main if r.get("f")]
        done = lambda k, rs: _agg([r["res"][k]["R"] for r in rs if r["res"].get(k, {}).get("x")])      # noqa: E731
        s = {"start": OBS_START[m], "reg": len(main), "wait": sum(r["st"] == "wait" for r in main),
             "open": sum(r["st"] == "open" for r in main), "done": sum(r["st"] == "done" for r in main),
             "expired": sum(r["st"] == "expired" for r in main),
             "fill": round(len(filled) / len(fin) * 100, 1) if fin else None,
             "models": {k: done(k, filled) for k in MODELS},
             "routes": {rt: done("Q", [r for r in filled if r["route"] == rt]) for rt in sorted({r["route"] for r in main})}}
        pl = [r for r in rows if r.get("pl")]
        s["pl2"] = {"reg": len(pl), "wait": sum(r["pl"]["st"] == "wait" for r in pl), "open": sum(r["pl"]["st"] == "open" for r in pl),
                    "void": sum(r["pl"]["st"] in ("void", "expired") for r in pl),
                    "res": _agg([r["pl"].get("R") for r in pl if r["pl"]["st"] == "done"]),
                    "pair": done("Q", [r for r in pl if r.get("f")])}
        # §6.1 후속 움직임: 최근 20거래일 체결 가운데 5거래일이 지난 건
        days = sorted({r["f"] for r in filled}, reverse=True)
        recent = [r["up5"] for r in filled if r.get("up5") is not None and days and r["f"] >= _back(m, 20)]
        s["follow"] = {"n": len(recent), "med": round(median(recent) * 100, 1) if len(recent) >= 5 else None}
        last10 = sorted([r for r in filled if r["st"] == "done"], key=lambda r: r["res"]["Q"]["x"])[-10:]
        a = _agg([r["res"]["Q"]["R"] for r in last10])
        s["recent"] = a if a["n"] >= 10 else {"n": a["n"]}
        out[m] = s
    return out


_ASOF = {}


def set_asof(market, day):
    _ASOF[market] = day


def _back(market, k):
    day = dt.date.fromisoformat(_ASOF.get(market) or str(dt.date.today()))
    s = cal.sessions(market, day - dt.timedelta(days=k * 2 + 15), day)
    return str(s[-k]) if len(s) >= k else str(s[0]) if s else str(day)
