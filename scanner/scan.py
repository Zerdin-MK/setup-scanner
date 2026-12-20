# -*- coding: utf-8 -*-
"""
매일 스캔 (운영 기준 v1.9): python -m scanner.scan --market us|kr

백테스트 엔진(engine/backtest.py 의 compute)을 그대로 써서 마지막 완료 일봉 하루의
신호 종목을 찾고, docs/data/cards.json 에서 해당 시장 부분만 바꿔 쓴다.

백테스트와 다른 점:
  - 백테스트는 '다음 날 체결'을 시뮬레이션하려고 마지막 날을 신호일에서 빼지만, 여기서는 마지막 날이 신호일이다
    (다음 정규장용 조건부 주문 계획, §7.4).
  - 금요일이 아닌 날에는 진행 중인 주봉 대신 직전 완료 주봉으로 30주선(T6·T7)을 판정한다(§3.3).
  - 시장환경 하나만 미달인 종목은 '관찰(불리장)' 카드로 남긴다(§6).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

from . import membership, store
from .config import CARDS, ENGINE_DIR, HISTORY, LISTING, SETTINGS, STORE

sys.path.insert(0, str(ENGINE_DIR))
import backtest as BT                      # noqa: E402  (사용자 백테스트 엔진, PC 도구와 같은 파일)
from common import RULE_SPEC, ema_spans_needed, load_settings  # noqa: E402

SCRIPT_VERSION = "scan-0.2 (engine = screening_backtest v1.9)"
REG_LABEL = {1.0: "우호", 0.0: "혼조", -1.0: "불리"}


# ---------------------------------------------------------------------------
# 만기일 (선물·옵션) — 거래량 왜곡 경고용
# ---------------------------------------------------------------------------
def nth_weekday(year, month, weekday, n):
    d = dt.date(year, month, 1)
    d += dt.timedelta(days=(weekday - d.weekday()) % 7)
    return d + dt.timedelta(weeks=n - 1)


def expiry_label(day: dt.date, market: str):
    """미국: 매월 셋째 금요일(옵션 만기), 3·6·9·12월은 쿼드러플 위칭 + S&P 분기 리밸런싱.
    한국: 매월 둘째 목요일(옵션 만기), 3·6·9·12월은 선물·옵션 동시만기."""
    if market == "US":
        if day == nth_weekday(day.year, day.month, 4, 3):
            return "쿼드러플 위칭" if day.month in (3, 6, 9, 12) else "옵션 만기"
    else:
        if day == nth_weekday(day.year, day.month, 3, 2):
            return "동시만기" if day.month in (3, 6, 9, 12) else "옵션 만기"
    return None


# ---------------------------------------------------------------------------
def tick_up(price: float, market: str) -> float:
    """피벗 + 1호가 (§7.4). 한국은 가격대별 호가 단위."""
    price = round(float(price), 4)          # float32 저장값(100.5999…) 보정
    if market == "US":
        return round(math.floor(price * 100 + 1e-6) / 100 + 0.01, 2)
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < lim:
            return math.floor(price / t + 1e-9) * t + t
    return math.floor(price / 1000 + 1e-9) * 1000 + 1000


def clean_us_name(s: str) -> str:
    s = re.split(r" - |, each representing", str(s))[0]
    s = re.sub(r"\s+(Class [A-Z]\s+)?(Common Stock|Ordinary Shares|American Depositary Shares).*$", "", s)
    return s.strip()


def add_bdays(day: dt.date, k: int) -> dt.date:
    """주말만 건너뛴 근사 거래일 (휴장일 미반영)."""
    d = day
    while k > 0:
        d += dt.timedelta(days=1)
        if d.weekday() < 5:
            k -= 1
    return d


def rs_panel(frames: dict, fx: float, min_dv: float):
    cols = {}
    for key, df in frames.items():
        if len(df) < BT.MIN_BARS:
            continue
        c = df["Close"]
        dv = c * df["Volume"] / fx
        cols[key] = BT.rs_score(c).where(dv.rolling(20, min_periods=20).mean() >= min_dv).astype("float32")
    panel = pd.DataFrame(cols)
    pct = panel.rank(axis=1, pct=True)
    return np.ceil(pct * 99).clip(1, 99).astype("float32"), panel.notna().sum(axis=1)



def market_frames(market: str) -> dict[str, pd.DataFrame]:
    frames, _ = store.load(market)
    out = {}
    for k, df in frames.items():
        df = df[df["Volume"] > 0]                 # 백테스트 read_price 와 같음(거래정지일 제외)
        if len(df):
            out[k] = df
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "kr"], required=True)
    ap.add_argument("--out", default=str(CARDS))
    args = ap.parse_args()
    m = args.market
    t0 = time.time()

    S = load_settings(SETTINGS)
    b, R = S["basic"], S["rules"]
    fx = float(b["원달러 환율"])

    idx = {}
    for name in ("SPY", "QQQ", "KS11", "KQ11"):
        d = store.load_index(name)
        if d is not None and len(d):
            idx[name] = d
    regime = BT.regime_series(idx, b)
    ctx = {"ema_spans": ema_spans_needed(S), "regime": regime,
           "idx_close": {k: idx[v]["Close"] for k, v in (("US", "SPY"), ("KOSPI", "KS11"), ("KOSDAQ", "KQ11"))
                         if v in idx},
           "start": pd.Timestamp("2000-01-01"), "rs": {}}
    ftd = BT.ftd_series(idx, regime, b) if (idx and b["FTD 사용"]) else {}
    ctx["ftd"] = ftd

    lst = pd.read_csv(LISTING / f"{m}.csv", dtype=str, encoding="utf-8-sig")
    if m == "us":
        names = {k: clean_us_name(v) for k, v in zip(lst["symbol"], lst["name"])}
        submkt = {}
        mem = membership.load()
    else:
        codes = lst["code"].str.zfill(6)
        names = dict(zip(codes, lst["name"]))
        submkt = dict(zip(codes, lst["market"]))
        mem = {}

    fr = market_frames(m)
    print(f"[{m}] 데이터 {len(fr):,}종목 ({time.time()-t0:.0f}초)")
    ctx["rs"][m], rs_n = rs_panel(fr, fx if m == "kr" else 1.0, b["RS 분모 최소 거래대금($)"])

    rule_ids = [r[0] for r in RULE_SPEC]
    on_ids = [r for r in rule_ids if R[r]["on"]] + (["REG"] if b["시장환경 사용"] else [])
    t_ids = [r for r in on_ids if r.startswith("T")]

    stats = defaultdict(Counter)
    marginal = defaultdict(Counter)
    cards = []
    last_day = max(df.index[-1] for df in fr.values())
    for key, df in fr.items():
        sub = "US" if m == "us" else submkt.get(key, "KOSPI")
        stats[sub]["전체"] += 1
        if df.index[-1] != last_day or len(df) < BT.MIN_BARS + 5:
            stats[sub]["이력 부족·최신 일봉 없음"] += 1
            continue
        u = {"mkt": m, "key": key, "name": names.get(key, ""), "sub": sub}
        try:
            mm, _, a = BT.compute(df, u, S, ctx)
        except Exception:
            stats[sub]["계산 오류"] += 1
            continue
        d = a["n"] - 1
        if df.index[d].weekday() != 4:          # 진행 중인 주봉 대신 직전 완료 주로 30주선 판정
            ws = week_state(df, int(R["T7"]["val"] or 4), d)
            mm["T6"][d] = bool(ws and ws["body"])
            mm["T7"][d] = bool(ws and ws["slope"])
        hist_ok = (df.index[-1] - df.index[0]) >= pd.Timedelta(days=364)
        piv, s_plan = a["piv_incl"][d], a["s_plan"][d]
        if not (hist_ok and np.isfinite(piv) and np.isfinite(s_plan) and piv * 1.001 > s_plan):
            stats[sub]["판정 불가"] += 1
            continue
        stats[sub]["판정"] += 1
        fails = [r for r in on_ids if not bool(mm[r][d])]
        if all(bool(mm[r][d]) for r in t_ids):
            stats[sub]["추세 자격 통과"] += 1
        if len(fails) == 1:
            marginal[sub][fails[0]] += 1
        if fails and fails != ["REG"]:
            continue
        card = make_card(df, u, a, mm, S, fx, d)
        card["rules"] = rule_detail(df, u, a, mm, S, d, card)
        card["status"] = "신호" if not fails else "관찰(불리장)"
        card["idx"] = membership.badges(key, mem) if m == "us" else []
        stats[sub][card["status"]] += 1
        cards.append(card)
    print(f"[{m}] 판정 완료 ({time.time()-t0:.0f}초), 카드 {len(cards)}개")

    subs = ("US",) if m == "us" else ("KOSPI", "KOSDAQ")
    reg_now = {}
    for sub in subs:
        ser = regime.get(sub)
        if ser is None:
            continue
        v = ser.reindex([last_day]).iloc[0]
        lab = REG_LABEL.get(float(v), "미확인") if pd.notna(v) else "미확인"
        ratio = {"우호": b["시장환경 비율 - 우호(%)"], "혼조": b["시장환경 비율 - 혼조(%)"],
                 "불리": b["시장환경 비율 - 불리(%)"], "미확인": b["시장환경 비율 - 미확인(%)"]}[lab]
        reg_now[sub] = {"label": lab, "ratio": ratio}
        fs = ftd.get(sub)
        if fs is not None and b["시장환경 사용"]:
            fs = fs.loc[:last_day]
            days = fs.index[fs["ftd"].to_numpy(dtype=bool)]
            act = bool(len(fs) and fs["active"].iloc[-1] and lab != "우호")
            reg_now[sub]["ftd_last"] = str(days[-1].date()) if len(days) else None
            reg_now[sub]["ftd_active"] = act
            if act:
                reg_now[sub]["ratio"] = max(ratio, b["FTD 후 비율(%)"])

    try:
        upd = json.loads((STORE / f"_update_{m}.json").read_text(encoding="utf-8"))
    except Exception:
        upd = {}

    # ---- 기존 cards.json 에서 이 시장 부분만 교체
    out_p = Path(args.out)
    try:
        old = json.loads(out_p.read_text(encoding="utf-8"))
    except Exception:
        old = {}
    MK = "US" if m == "us" else "KR"
    keep = [c for c in old.get("cards", []) if c.get("market") != MK]
    allc = keep + cards
    topN = int(b["하루 상위 N개"])
    scope_mkt = b["상위 N 순위 범위"] == "시장별"
    sort_by = b["상위 N 정렬 기준"]                 # 백테스트 rank_key 와 같은 순서

    def card_key(c):
        rs, vc, tg = -(c["rs"] or 0), -((c.get("vcp") or {}).get("score") or 0), -len(c["bonus"])
        k = (vc, rs, tg) if sort_by == "VCP→RS" else (rs, vc, tg) if sort_by == "RS→VCP" else (rs, tg)
        return (c["status"] != "신호", *k, c["code"])

    allc.sort(key=card_key)
    cnt = Counter()
    for c in allc:
        c["rank"] = None
        if c["status"] != "신호":
            continue
        g = c["mkt"] if scope_mkt else "all"
        cnt[g] += 1
        if cnt[g] <= topN:
            c["rank"] = cnt[g]

    def keep_other(dct):
        return {k: v for k, v in (dct or {}).items() if k not in subs}

    out = {
        "version": SCRIPT_VERSION,
        "rules_version": "운영 기준 v1.9 (settings.xlsx)",
        "generated": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "asof": {**(old.get("asof") or {}), MK: str(last_day.date())},
        "settings": {"risk_won": b["거래당 위험 한도(원)"], "cap_won": b["투입 상한(원)"], "fx": fx,
                     "pivot_days": b["피벗 기간(거래일)"], "stop_days": b["손절 기준 기간(거래일)"],
                     "valid_days": b["주문 유효 기간(거래일)"], "chase_pct": b["추격 한도(%)"],
                     "half_day": b["부분 매도 일수"], "be_R": b["본전 이동(R)"], "ema_exit": b["추세 이탈 EMA"],
                     "max_hold": b["최대 보유(거래일)"], "topN": topN},
        "regime": {**keep_other(old.get("regime")), **reg_now},
        "stats": {**keep_other(old.get("stats")), **{k: dict(v) for k, v in stats.items()}},
        "rs_denominator": {**(old.get("rs_denominator") or {}), MK: int(rs_n.iloc[-1])},
        "marginal": {**keep_other(old.get("marginal")),
                     **{k: {r: v[r] for r in on_ids if v[r]} for k, v in marginal.items()}},
        "rule_names": {r[0]: r[2] for r in RULE_SPEC} | {"REG": "시장환경(불리면 신규 0%)"},
        "data_sources": {**(old.get("data_sources") or {}), MK: upd},
        "cards": allc,
    }
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text(json.dumps(out, ensure_ascii=False, default=_json), encoding="utf-8")

    # ---- 기록(§9): 날짜별 간단 원장
    HISTORY.mkdir(parents=True, exist_ok=True)
    hist = [{"code": c["code"], "mkt": c["mkt"], "status": c["status"], "rank": c["rank"], "rs": c["rs"],
             "entry": c["entry"], "stop": c["stop"], "stop_pct": c["stop_pct"], "presets": c["presets"]}
            for c in allc if c["market"] == MK]
    (HISTORY / f"{last_day.date()}_{m}.json").write_text(
        json.dumps({"asof": str(last_day.date()), "market": MK, "regime": reg_now, "cards": hist},
                   ensure_ascii=False, default=_json), encoding="utf-8")
    print(f"[{m}] 저장: {out_p} ({time.time()-t0:.0f}초)")
    return 0


def _json(o):
    if isinstance(o, (np.floating,)):
        return None if not np.isfinite(o) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (dt.date, pd.Timestamp)):
        return str(o)[:10]
    raise TypeError(type(o))


def _f(x, nd=4):
    x = float(x)
    return round(x, nd) if np.isfinite(x) else None


def make_card(df, u, a, mm, S, fx_rate, d):
    b, P = S["basic"], S["presets"]
    sub = u["sub"]
    market = "US" if sub == "US" else "KR"
    fx = fx_rate if market == "KR" else 1.0
    C = a["C"][d]
    day = df.index[d].date()
    piv = float(a["piv_incl"][d])
    E = tick_up(piv, market)                                    # 매수 스톱 = 피벗 + 1호가
    S_ = float(a["s_plan"][d])                                  # 손절 S = 최근 10거래일 최저가
    Rv = E - S_
    stop_frac = Rv / E
    chase = piv * (1 + b["추격 한도(%)"] / 100)
    hi52 = float(df["High"].rolling("364D").max().iloc[d])
    e_bt = piv * 1.001                                           # 백테스트 X1 판정과 같은 기준
    room = (hi52 - e_bt) / (e_bt - S_) if hi52 > e_bt else None  # None = 신고가 영역(위 저항 없음)
    mult = float(a["mult"][d])
    risk_won = b["거래당 위험 한도(원)"]
    invest = min(b["투입 상한(원)"], risk_won * mult / stop_frac) if stop_frac > 0 else 0.0
    invest_full = min(b["투입 상한(원)"], risk_won / stop_frac) if stop_frac > 0 else 0.0   # 우호장(100%) 기준 참고값
    px_won = E * (fx_rate if market == "US" else 1.0)
    qty = int(invest // px_won) if px_won > 0 else 0
    plan_loss = qty * Rv * (fx_rate if market == "US" else 1.0)

    # 백테스트 compute 는 프리셋별 결과를 따로 돌려주지 않으므로 같은 식으로 다시 판정 (표시용)
    presets, preset_detail = preset_hits(df, u, S, a, d, fx)
    assert bool(presets) == bool(mm["P0"][d]), (u["key"], presets)

    ema10 = float(df["Close"].ewm(span=int(b["추세 이탈 EMA"]), adjust=False).mean().iloc[d])
    tags_bits = bonus_tags(df, a, d)
    warn = []
    if stop_frac * 100 > 10:
        warn.append("손절 과대(측정)")
    exp = expiry_label(day, "US" if market == "US" else "KR")
    if exp:
        warn.append(f"만기일 거래량({exp})")
    if mult < 1:
        warn.append(f"시장환경 {REG_LABEL.get(float(a['reg'][d]), '미확인') if np.isfinite(a['reg'][d]) else '미확인'}"
                    f"{'+FTD' if a['ftd'][d] else ''} · 비중 {mult*100:.0f}%")
    warn.append("이벤트 미확인")                                   # 실적 5거래일 확인 전(§6)

    H, L, Cl, V = (df[k].to_numpy("float64") for k in ("High", "Low", "Close", "Volume"))
    vol50 = df["Volume"].rolling(50, min_periods=50).mean().to_numpy()
    ev = BT.vcp_eval(H, L, Cl, V, vol50, d, b)
    if ev is not None:                                             # 엔진 점수와 같은지 확인
        assert ev["score"] == int(a["vcp"][d]), (u["key"], ev["score"], a["vcp"][d])

    fill1 = add_bdays(day, 1)
    return {
        "mkt": sub, "market": market, "code": u["key"], "name": u["name"], "date": str(day),
        "close": _f(C), "pivot": _f(piv), "entry": _f(E), "chase": _f(chase), "stop": _f(S_),
        "stop_pct": _f(stop_frac * 100, 2), "risk_R": _f(Rv), "to_pivot_pct": _f((E / C - 1) * 100, 2),
        "hi52": _f(hi52), "room_R": _f(room, 2) if room is not None else None,
        "rs": _f(a["rs"][d], 0), "adr": _f(a["adr"][d], 2), "mans": _f(a["mans"][d], 3),
        "presets": presets, "preset_detail": preset_detail, "bonus": tags_bits, "warn": warn,
        "vcp": ev,
        "invest_won": round(invest), "qty": qty, "plan_loss_won": round(plan_loss), "mult": mult,
        "invest_full_won": round(invest_full),
        "qty_full": int(invest_full // px_won) if px_won > 0 else 0,
        "sell": {"half_check": str(add_bdays(fill1, int(b["부분 매도 일수"]) - 1)),
                 "be_price": _f(E + b["본전 이동(R)"] * Rv), "ema10": _f(ema10),
                 "max_hold_until": str(add_bdays(fill1, int(b["최대 보유(거래일)"]) - 1))},
        "valid_until": str(add_bdays(day, int(b["주문 유효 기간(거래일)"]))),
    }


def bonus_tags(df, a, d):
    c = df["Close"]
    sma200 = c.rolling(200, min_periods=200).mean()
    hi52 = df["High"].rolling("364D").max()
    lo52 = df["Low"].rolling("364D").min()
    h, l = df["High"], df["Low"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr10, atr50 = tr.rolling(10).mean(), tr.rolling(50).mean()
    v = df["Volume"]
    out = []
    if sma200.iloc[d] > sma200.iloc[d - 84]:
        out.append("200일선 장기 상승")
    if c.iloc[d] >= lo52.iloc[d] * 1.30:
        out.append("원전 30%")
    if c.iloc[d] >= hi52.iloc[d] * 0.85:
        out.append("고점 근접")
    if atr10.iloc[d] / atr50.iloc[d] < 1 and v.rolling(5).mean().iloc[d] / v.rolling(20).mean().iloc[d] < 1:
        out.append("수축")
    if np.isfinite(a["mans"][d]) and a["mans"][d] > 0:
        out.append("시장 대비 강세")
    # 백테스트 가점 수와 일치하는지 확인
    assert len(out) == int(a["tags"][d]), (len(out), int(a["tags"][d]))
    return out


def week_state(df, nW, d):
    """§3.3 판정 주 = 가장 최근 '완료' 주봉. 금요일이 아닌 날 데이터로 돌리면 진행 중인 주는 뺀다.
    (백테스트는 과거 날짜만 보므로 자연히 완료 주만 쓰지만, 매일 스캔은 마지막 주가 진행 중일 수 있음.
     금요일 휴장 주(예: 성금요일)는 아직 반영 안 함.)"""
    idx = df.index[: d + 1]
    sub = df.iloc[: d + 1]
    wk = idx.to_period("W-FRI")
    g = sub.groupby(wk)
    wo, wc = g["Open"].first().to_numpy(), g["Close"].last().to_numpy()
    wsma = pd.Series(wc).rolling(30, min_periods=30).mean().to_numpy()
    wi = len(wc) - 1
    if idx[-1].weekday() != 4:
        wi -= 1
    if wi < nW or not np.isfinite(wsma[wi]) or not np.isfinite(wsma[wi - nW]):
        return None
    return {"open": wo[wi], "close": wc[wi], "sma": wsma[wi], "sma_prev": wsma[wi - nW],
            "body": bool(min(wo[wi], wc[wi]) > wsma[wi]), "slope": bool(wsma[wi] >= wsma[wi - nW])}


def fp(v, market, nd=None):
    """가격 표시: 한국 정수, 미국 소수 2자리."""
    if v is None or not np.isfinite(v):
        return "—"
    if market == "KR":
        return f"{v:,.0f}"
    return f"{v:,.{nd if nd is not None else (4 if v < 1 else 2)}f}"


def preset_hits(df, u, S, a, d, fx):
    """프리셋별 통과 여부와 항목별 실제 값. 반환 (통과 이름 목록, 상세)."""
    P = S["presets"]
    market = "US" if u["mkt"] == "us" else "KR"
    c, h, l, o, v = df["Close"], df["High"], df["Low"], df["Open"], df["Volume"]
    ema = {s_: c.ewm(span=s_, adjust=False).mean() for s_ in (5, 10, 20, 50, 150, 200)}
    bbu = c.rolling(20).mean() + 2 * c.rolling(20).std(ddof=0)
    hl = (h / l - 1) * 100
    adr, mvol = hl.rolling(14).mean(), hl.rolling(21).mean()
    dv = c * v / fx
    dates = df.index.to_numpy()

    def cal(days):
        tgt = dates[d] - np.timedelta64(days, "D")
        j = int(np.searchsorted(dates, tgt, side="left"))
        return (c.iloc[d] / o.iloc[j] - 1) * 100

    m1, w1 = cal(30), cal(7)
    usd = lambda x: f"${x/1e6:,.0f}M" if x >= 1e6 else f"${x:,.0f}"   # noqa: E731
    hits, detail = [], []
    for name, label in (("M1", "M1 셋업 형성"), ("M2", "M2 밴드 돌파"), ("M3", "M3 고변동")):
        p = P[name]
        if not p["사용"]:
            continue
        items = []

        def add(cond, ok, actual):
            items.append({"cond": cond, "ok": bool(ok), "actual": actual})

        if p["최소 종가($)"] is not None:
            add(f"종가 > ${p['최소 종가($)']:g}", c.iloc[d] / fx > p["최소 종가($)"], f"${c.iloc[d]/fx:,.2f}")
        if p["1개월 성과 하한(%)"] is not None:
            add(f"1개월 성과 > {p['1개월 성과 하한(%)']:g}%", m1 > p["1개월 성과 하한(%)"], f"{m1:+.1f}%")
        if p["1주 성과 하한(%)"] is not None:
            add(f"1주 성과 > {p['1주 성과 하한(%)']:g}%", w1 > p["1주 성과 하한(%)"], f"{w1:+.1f}%")
        if p["EMA 정배열"]:
            sp = p["EMA 정배열"]
            ok = all(ema[x].iloc[d] > ema[y].iloc[d] for x, y in zip(sp, sp[1:]))
            add("EMA " + ">".join(map(str, sp)), ok, " > ".join(fp(ema[x].iloc[d], market) for x in sp))
        if p["종가 > EMA50"]:
            add("종가 > EMA50", c.iloc[d] > ema[50].iloc[d], f"{fp(c.iloc[d], market)} vs {fp(ema[50].iloc[d], market)}")
        if p["종가 < BB20 상단"]:
            add("종가 < 볼린저 상단", c.iloc[d] < bbu.iloc[d], f"{fp(c.iloc[d], market)} vs {fp(bbu.iloc[d], market)}")
        if p["종가 > BB20 상단"]:
            add("종가 > 볼린저 상단", c.iloc[d] > bbu.iloc[d], f"{fp(c.iloc[d], market)} vs {fp(bbu.iloc[d], market)}")
        if u["mkt"] == "us" and p["미국 60일 평균 거래량 하한(주)"] is not None:
            v60 = v.rolling(60).mean().iloc[d]
            add(f"60일 평균 거래량 > {p['미국 60일 평균 거래량 하한(주)']/1e4:,.0f}만 주", v60 > p["미국 60일 평균 거래량 하한(주)"],
                f"{v60/1e4:,.1f}만 주" if v60 < 1e6 else f"{v60/1e4:,.0f}만 주")
        if p["ADR14 하한(%)"] is not None:
            add(f"ADR14 > {p['ADR14 하한(%)']:g}%", adr.iloc[d] > p["ADR14 하한(%)"], f"{adr.iloc[d]:.2f}%")
        if p["5일 거래대금 합 하한($)"] is not None:
            x = dv.rolling(5).sum().iloc[d]
            add(f"5일 거래대금 합 > {usd(p['5일 거래대금 합 하한($)'])}", x > p["5일 거래대금 합 하한($)"], usd(x))
        if p["1일 거래대금 하한($)"] is not None:
            x = dv.iloc[d]
            add(f"하루 거래대금 > {usd(p['1일 거래대금 하한($)'])}", x > p["1일 거래대금 하한($)"], usd(x))
        if p["월간 변동성 하한(%)"] is not None:
            add(f"월간 변동성 > {p['월간 변동성 하한(%)']:g}%", mvol.iloc[d] > p["월간 변동성 하한(%)"], f"{mvol.iloc[d]:.2f}%")
        ok = all(i["ok"] for i in items)
        if ok:
            hits.append(label)
        detail.append({"id": name, "label": label, "ok": ok, "items": items})
    return hits, detail


def rule_detail(df, u, a, mm, S, d, card):
    """규칙 시트(T·P·S·X)와 시장환경의 켜짐 여부·통과 여부·실제 값."""
    R, b = S["rules"], S["basic"]
    market = card["market"]
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    sma = {w: c.rolling(w, min_periods=w).mean() for w in (50, 150, 200)}
    C = c.iloc[d]
    hi52 = h.rolling("364D").max().iloc[d]
    lo52 = l.rolling("364D").min().iloc[d]
    nW = int(R["T7"]["val"] or 4)
    ws = week_state(df, nW, d)
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    atr_r = tr.rolling(10).mean().iloc[d] / tr.rolling(50).mean().iloc[d]
    vol_r = v.rolling(5).mean().iloc[d] / v.rolling(20).mean().iloc[d]
    stop_pct = card["stop_pct"]
    adr = card["adr"]

    def val(rid):
        x = R[rid]["val"]
        return x
    actual = {
        "T1": f"종가 {fp(C, market)} · 50일 {fp(sma[50].iloc[d], market)} · 150일 {fp(sma[150].iloc[d], market)} · 200일 {fp(sma[200].iloc[d], market)}",
        "T2": f"200일선 {fp(sma[200].iloc[d], market)} vs {int(val('T2'))}일 전 {fp(sma[200].iloc[d - int(val('T2'))], market)}",
        "T3": f"200일선 {fp(sma[200].iloc[d], market)} vs {int(val('T3'))}일 전 {fp(sma[200].iloc[d - int(val('T3'))], market)}",
        "T4": f"52주 저가의 {C / lo52:.2f}배 (기준 {val('T4'):g}배 이상)",
        "T5": f"52주 고가의 {C / hi52 * 100:.0f}% (기준 {val('T5') * 100:g}% 이상)",
        "T6": (f"완료 주봉 몸통 하단 {fp(min(ws['open'], ws['close']), market)} vs 30주선 {fp(ws['sma'], market)}"
               if ws else "주봉 자료 부족"),
        "T7": f"30주선 {fp(ws['sma'], market)} vs {nW}주 전 {fp(ws['sma_prev'], market)}" if ws else "주봉 자료 부족",
        "T8": f"RS 대리 {card['rs']:.0f} (기준 {val('T8'):g} 이상)" if card["rs"] is not None else "RS 미산출",
        "T9": f"Mansfield {card['mans']:+.3f} (기준 {val('T9'):g} 초과)" if card["mans"] is not None else "미산출",
        "P0": "통과: " + (", ".join(card["presets"]) if card["presets"] else "없음"),
        "S1": f"ATR10 ÷ ATR50 = {atr_r:.2f} (기준 {val('S1'):g} 미만)",
        "S2": f"5일 ÷ 20일 거래량 = {vol_r:.2f} (기준 {val('S2'):g} 미만)",
        "S3": f"50일선 대비 {(C / sma[50].iloc[d] - 1) * 100:+.1f}% (기준 {val('S3'):g}% 이하)",
        "X1": ("52주 고가가 진입가 아래·근처 → 위 저항 없음(신고가 영역)" if card["room_R"] is None
               else f"52주 고가까지 {card['room_R']:.1f}R (기준 {val('X1'):g}R 이상)"),
        "X2": f"손절 거리 ÷ ADR14 = {stop_pct / adr:.2f}배 (기준 {val('X2'):g}배 이상)",
        "X3": f"손절 거리 {stop_pct:.1f}% (기준 {val('X3'):g}% 이하)",
        "X4": f"ADR14 {adr:.2f}% (기준 {val('X4'):g}% 이하)",
        "V1": vcp_text(card.get("vcp"), val("V1")),
    }
    out = []
    for rid, stage, name, *_ in RULE_SPEC:
        x = R[rid]["val"]
        if x is not None:      # 규칙 이름의 '값'·'N'을 실제 설정값으로
            xs = f"{x:g}"
            name = (name.replace("N거래일", f"{int(x)}거래일").replace("N주", f"{int(x)}주")
                    .replace("값%", f"{xs}%").replace("값", xs))
        out.append({"id": rid, "stage": stage, "name": name, "on": bool(R[rid]["on"]),
                    "ok": bool(mm[rid][d]), "actual": actual.get(rid, "")})
    if b["시장환경 사용"]:
        rv = a["reg"][d]
        lab = REG_LABEL.get(float(rv), "미확인") if np.isfinite(rv) else "미확인"
        if a["ftd"][d]:
            lab += "+FTD"
        out.append({"id": "REG", "stage": "실행", "name": "시장환경: 신규 위험 비율 0%면 진입 안 함", "on": True,
                    "ok": bool(mm["REG"][d]), "actual": f"{'미국 SPY·QQQ' if market == 'US' else u['sub']} {lab} → 비율 {a['mult'][d] * 100:.0f}%"})
    return out


def vcp_text(ev, need):
    if ev is None:
        return "베이스 자료 부족"
    marks = "".join(n if ok else "·" for n, ok in zip("①②③④⑤", ev["points"]))
    dep = " → ".join(f"{x:g}%" for x in ev["depths"]) if ev["depths"] else "수축 없음"
    return (f"{ev['score']}점 {marks} · 수축 {dep} · 베이스 {ev['base_days']}일, 최대 조정 {ev['max_dd']:g}% "
            f"(기준 {need:g}점 이상)")


if __name__ == "__main__":
    sys.exit(main())
