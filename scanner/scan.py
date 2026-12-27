# -*- coding: utf-8 -*-
"""
매일 스캔 (운영 기준 v2.1): python -m scanner.scan --market us|kr [--force]

백테스트 엔진(engine/backtest.py 의 compute)으로 마지막 완료 일봉의 추세·모멘텀 자격을 판정하고,
v2.1 의 주문 가격·관찰 지표·모의 원장을 더해 docs/data/cards.json 의 해당 시장 부분을 바꿔 쓴다.

판정 구분 (§1·§11)
  수치 후보 = 추세 자격(T1·T2·T4~T7) + 프리셋(P0) + ADR 상한(X4)
  보류     = 수치 후보지만 조건 미달이 있음(불리장, 2R 여유 부족, 손절 1% 미만, 상한이 트리거보다 낮음)
  대기     = 조건 미달은 없고 사람이 확인할 것이 남음(사용자 RS 90, 실적 일정, 피벗·지지 구조)
  매수 검토 = 화면에서 사용자가 세 가지를 확인했을 때만. 스캔은 매수 검토로 올리지 않는다.
RS 대리값은 정렬·주의 표시용이며 통과 조건이 아니다(§3.2).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import time
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from . import cal, enrich, ledger, membership, observe_card, store
from .config import CARDS, ENGINE_DIR, HISTORY, KR_ETFS, LISTING, QUOTES, SETTINGS, STORE, US_ETFS
from .plan import LIMITS, invest_pct, order_plan, stop_band

sys.path.insert(0, str(ENGINE_DIR))
import backtest as BT                      # noqa: E402  (사용자 백테스트 엔진, PC 도구와 같은 파일)
from common import RULE_SPEC, ema_spans_needed, load_settings  # noqa: E402

SCRIPT_VERSION = "scan-1.0 · V20-OBS-1.0 · V21-PB-1.0"
RULES_VERSION = "운영 기준 v2.1"
REG_LABEL = {1.0: "우호", 0.0: "혼조", -1.0: "불리"}
BONUS = ["200일선 장기 상승", "원전 30%", "고점 근접", "VCP 수치 충족", "시장 대비 강세"]
MC = {"M1": (3e8, None), "M2": (2.5e8, None), "M3": (2.5e8, 1.2e10)}      # §4 시가총액(달러)
GATE = ["T1", "T2", "T4", "T5", "T6", "T7"]                                # 추세 자격(§3). RS 대리(T8)는 게이트가 아님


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


def clean_us_name(s: str) -> str:
    s = re.split(r" - |, each representing", str(s))[0]
    s = re.sub(r"\s+(Class [A-Z]\s+)?(Common Stock|Ordinary Shares|American Depositary Shares).*$", "", s)
    return s.strip()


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



def fp(v, market, nd=None):
    """가격 표시: 한국 정수, 미국 소수 2자리."""
    if v is None or not np.isfinite(v):
        return "—"
    if market == "KR":
        return f"{v:,.0f}"
    return f"{v:,.{nd if nd is not None else (4 if v < 1 else 2)}f}"


def week_state(df, mkt, nW=4):
    """§3.3 완료 주봉 몸통·기울기. 휴장이 낀 짧은 주도 마지막 거래일이 지났으면 완료 주."""
    w = observe_card.weekly_frame(df, mkt, len(df) - 1)
    if len(w) < 30:
        return None
    sma = w["Close"].rolling(30, min_periods=30).mean()
    o, c, s = float(w["Open"].iloc[-1]), float(w["Close"].iloc[-1]), float(sma.iloc[-1])
    prev = float(sma.iloc[-1 - nW]) if len(w) >= 30 + nW else None
    prev1 = float(sma.iloc[-2]) if len(w) >= 31 else None
    body = min(o, c) > s
    slope = None if prev is None else s >= prev
    return {"open": o, "close": c, "sma": s, "sma_prev": prev, "body": body, "slope": slope, "week": str(w.index[-1].end_time.date()),
            "flat": bool(slope is False and prev1 is not None and s > prev1), "cross": bool(o <= s < c)}


def preset_eval(df, u, S, fx, mc):
    """프리셋별 (결과, 항목). 결과 True/False/None(미확인). 시가총액은 수집 시점 참조값, 유통주식은 검증된 자료가 없어 미확인."""
    P = S["presets"]
    market = "US" if u["mkt"] == "us" else "KR"
    c, h, l, o, v = df["Close"], df["High"], df["Low"], df["Open"], df["Volume"]
    d = len(df) - 1
    ema = {s_: float(c.ewm(span=s_, adjust=False).mean().iloc[-1]) for s_ in (5, 10, 20, 50, 150, 200)}
    bbu = float(c.iloc[-20:].mean() + 2 * c.iloc[-20:].std(ddof=0))
    hl = (h / l - 1) * 100
    adr, mvol = float(hl.iloc[-14:].mean()), float(hl.iloc[-21:].mean())
    dv = c * v / fx
    dates = df.index.to_numpy()
    C = float(c.iloc[-1])

    def perf(days):
        j = int(np.searchsorted(dates, dates[d] - np.timedelta64(days, "D"), side="left"))
        return (C / float(o.iloc[j]) - 1) * 100

    m1, w1 = perf(30), perf(7)
    usd = lambda x: f"${x/1e9:,.1f}B" if x >= 1e9 else f"${x/1e6:,.0f}M"   # noqa: E731
    out = {}
    for name in ("M1", "M2", "M3"):
        p = P[name]
        if not p["사용"]:
            continue
        it = []                                                             # [조건, 결과, 실제 값]
        if p["최소 종가($)"] is not None:
            it.append([f"종가 > ${p['최소 종가($)']:g}", C / fx > p["최소 종가($)"], f"${C/fx:,.2f}"])
        lo, hi = MC[name]
        it.append([f"시가총액 {'> ' + usd(lo) if hi is None else usd(lo) + '~' + usd(hi)}",
                   None if not mc else bool(mc > lo and (hi is None or mc < hi)), usd(mc) if mc else "자료 없음"])
        if p["1개월 성과 하한(%)"] is not None:
            it.append([f"1개월 > {p['1개월 성과 하한(%)']:g}%", m1 > p["1개월 성과 하한(%)"], f"{m1:+.1f}%"])
        if p["1주 성과 하한(%)"] is not None:
            it.append([f"1주 > {p['1주 성과 하한(%)']:g}%", w1 > p["1주 성과 하한(%)"], f"{w1:+.1f}%"])
        if p["EMA 정배열"]:
            sp = p["EMA 정배열"]
            it.append(["EMA " + ">".join(map(str, sp)), all(ema[x] > ema[y] for x, y in zip(sp, sp[1:])),
                       " > ".join(fp(ema[x], market) for x in sp)])
        if p["종가 > EMA50"]:
            it.append(["종가 > EMA50", C > ema[50], f"{fp(C, market)} vs {fp(ema[50], market)}"])
        if p["종가 < BB20 상단"]:
            it.append(["종가 < 볼린저 상단", C < bbu, f"{fp(C, market)} vs {fp(bbu, market)}"])
        if p["종가 > BB20 상단"]:
            it.append(["종가 > 볼린저 상단", C > bbu, f"{fp(C, market)} vs {fp(bbu, market)}"])
        if u["mkt"] == "us" and p["미국 60일 평균 거래량 하한(주)"] is not None:
            v60 = float(v.iloc[-60:].mean())
            it.append([f"60일 평균 거래량 > {p['미국 60일 평균 거래량 하한(주)']/1e4:,.0f}만 주", v60 > p["미국 60일 평균 거래량 하한(주)"],
                       f"{v60/1e4:,.1f}만 주"])
        if p["ADR14 하한(%)"] is not None:
            it.append([f"ADR14 > {p['ADR14 하한(%)']:g}%", adr > p["ADR14 하한(%)"], f"{adr:.2f}%"])
        if p["5일 거래대금 합 하한($)"] is not None:
            x = float(dv.iloc[-5:].sum())
            it.append([f"5일 거래대금 합 > {usd(p['5일 거래대금 합 하한($)'])}", x > p["5일 거래대금 합 하한($)"], usd(x)])
        if p["1일 거래대금 하한($)"] is not None:
            x = float(dv.iloc[-1])
            it.append([f"하루 거래대금 > {usd(p['1일 거래대금 하한($)'])}", x > p["1일 거래대금 하한($)"], usd(x)])
        if p["월간 변동성 하한(%)"] is not None:
            it.append([f"월간 변동성 > {p['월간 변동성 하한(%)']:g}%", mvol > p["월간 변동성 하한(%)"], f"{mvol:.2f}%"])
        if name == "M3":
            it.append(["유통주식 500만~3억 주", None, "검증된 자료 없음"])
        it = [[a, None if b is None else bool(b), z] for a, b, z in it]
        res = False if any(b is False for _, b, _ in it) else None if any(b is None for _, b, _ in it) else True
        out[name] = (res, it)
    return out, adr


def p0_of(pre):
    r = [x[0] for x in pre.values()]
    return True if True in r else None if None in r else False


def adr_only_miss(pre):
    """ADR14 하한 하나만 미달인 프리셋이 있나 (3%~4% 비교군, §4)."""
    for res, it in pre.values():
        bad = [a for a, b, _ in it if b is False]
        if len(bad) == 1 and bad[0].startswith("ADR14"):
            return True
    return False


def vcp_numeric(ev, m3: bool):
    """§5.1 VCP 수치 태그: 수축 2~6회, 매번 얕아짐, 마지막 ≤10%(M3 15%), 마지막 수축 구간 평균 거래량 < 50일 평균."""
    if not ev:
        return False
    dp = ev["depths"]
    return bool(2 <= len(dp) <= 6 and all(b < a for a, b in zip(dp, dp[1:])) and dp[-1] <= (15 if m3 else 10) and ev["points"][2])


def breakout_state(df, piv_prev):
    """§5.1 B 의 당일 기계 확인: 어제까지의 20일 최고가를 피벗으로 본다."""
    C, H = float(df["Close"].iloc[-1]), float(df["High"].iloc[-1])
    v50 = float(df["Volume"].iloc[-51:-1].mean())
    x = float(df["Volume"].iloc[-1]) / v50 if v50 > 0 else None
    if C > piv_prev:
        if C > piv_prev * 1.05:
            return "너무 올라 재수축 대기", x
        return ("오늘 종가 돌파(거래량 확인)" if x and x >= 1.4 else "종가 돌파·거래량 확인 부족"), x
    if H > piv_prev:
        return "돌파 실패 의심(장중 돌파 뒤 되밀림)", x
    return "돌파 확인 대기", x


def rule_rows(df, u, a, mm, S, ws, pre, pl, card):
    """규칙별 [ID, 통과(True/False/None), 실제 값]."""
    R = S["rules"]
    market = card["market"]
    c, h, l, v = df["Close"], df["High"], df["Low"], df["Volume"]
    sma = {w: c.rolling(w, min_periods=w).mean() for w in (50, 150, 200)}
    C = float(c.iloc[-1])
    hi52, lo52 = float(h.rolling("364D").max().iloc[-1]), float(l.rolling("364D").min().iloc[-1])
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    n2, n3 = int(R["T2"]["val"]), int(R["T3"]["val"])
    s200 = sma[200]
    ups = int((s200.diff().iloc[-21:] > 0).sum())
    d_pct = card["d"]
    val = lambda r: R[r]["val"]                                              # noqa: E731
    act = {
        "T1": f"종가 {fp(C, market)} · 50일 {fp(sma[50].iloc[-1], market)} · 150일 {fp(sma[150].iloc[-1], market)} · 200일 {fp(s200.iloc[-1], market)}",
        "T2": f"200일선 {fp(s200.iloc[-1], market)} vs {n2}일 전 {fp(s200.iloc[-1 - n2], market)} · 최근 21일 중 {ups}일 상승" + ("" if ups == 21 else " (중간 경로 확인 필요)"),
        "T3": f"200일선 {fp(s200.iloc[-1], market)} vs {n3}일 전 {fp(s200.iloc[-1 - n3], market)}",
        "T4": f"52주 저가의 {C / lo52:.2f}배 (기준 {val('T4'):g}배 이상)",
        "T5": f"52주 고가의 {C / hi52 * 100:.0f}% (기준 {val('T5') * 100:g}% 이상)",
        "T6": f"{ws['week'][5:].replace('-', '/')} 주봉 몸통 하단 {fp(min(ws['open'], ws['close']), market)} vs 30주선 {fp(ws['sma'], market)}",
        "T7": f"30주선 {fp(ws['sma'], market)} vs 4주 전 {fp(ws['sma_prev'], market)}",
        "T8": f"RS 대리 {card['rs']:.0f} · 정렬용. 사용자 확인 RS 90 이상이 필수" if card["rs"] is not None else "RS 대리 미산출",
        "T9": f"Mansfield {card['mans']:+.3f}" if card["mans"] is not None else "미산출",
        "P0": ", ".join({True: f"{k} 통과", None: f"{k} 미확인"}[r[0]] for k, r in pre.items() if r[0] is not False),
        "S1": f"ATR10 ÷ ATR50 = {tr.rolling(10).mean().iloc[-1] / tr.rolling(50).mean().iloc[-1]:.2f}",
        "S2": f"5일 ÷ 20일 거래량 = {v.iloc[-5:].mean() / v.iloc[-20:].mean():.2f}",
        "S3": f"50일선 대비 {(C / sma[50].iloc[-1] - 1) * 100:+.1f}%",
        "V1": vcp_text(card.get("vcp"), val("V1")),
        "X1": "52주 신고가 영역이라 위 저항 없음" if pl["new_high"] else f"52주 고가까지 {pl['room']:.1f}R (기준 {val('X1'):g}R 이상)",
        "X2": f"손절 거리 ÷ ADR14 = {d_pct / card['adr']:.2f}배",
        "X3": f"손절 거리 {d_pct:.1f}% · {card['band']}",
        "X4": f"ADR14 {card['adr']:.2f}% (기준 {val('X4'):g}% 이하)",
    }
    ok = {r[0]: bool(mm[r[0]][-1]) for r in RULE_SPEC}
    ok.update(T6=ws["body"], T7=ws["slope"], P0=p0_of(pre), X1=pl["new_high"] or pl["room"] >= val("X1"))
    out = [[r[0], ok[r[0]], act.get(r[0], "")] for r in RULE_SPEC]
    out.append(["REG", card["mult"] > 0, f"{'미국 SPY·QQQ' if market == 'US' else u['sub']} {card['env']} → 신규 위험 {card['mult'] * 100:.0f}%"])
    return out


def etf_row(code, name, df, mkt, regime_lab):
    """§8 지정 ETF. 주식용 시총·ADR·RS 기준은 적용하지 않는다."""
    if df is None or len(df) < 25:
        return {"code": code, "name": name, "market": mkt.upper(), "note": "자료 미확인"}
    df = df[df["Volume"] > 0]
    c = df["Close"]
    C = float(c.iloc[-1])
    market = "US" if mkt == "us" else "KR"
    s50 = float(c.iloc[-50:].mean()) if len(c) >= 50 else None
    s150 = float(c.iloc[-150:].mean()) if len(c) >= 150 else None
    s200 = float(c.iloc[-200:].mean()) if len(c) >= 200 else None
    ws = week_state(df, mkt)
    pl = order_plan(df["High"].iloc[-20:].max(), df["Low"].iloc[-10:].min(), df["High"].rolling("364D").max().iloc[-1], market)
    e10 = float(c.ewm(span=10, adjust=False).mean().iloc[-1])
    adr = float((df["High"] / df["Low"] - 1).iloc[-14:].mean() * 100)
    bbu = float(c.iloc[-20:].mean() + 2 * c.iloc[-20:].std(ddof=0))
    return {"code": code, "name": name, "market": market, "date": str(df.index[-1].date()), "close": _f(C), "env": regime_lab,
            "trend": None if s200 is None else bool(C > s50 > s150 > s200),
            "body": None if not ws else ws["body"], "slope": None if not ws else ws["slope"],
            "x": observe_card.index_x(df), "adr": _f(adr, 2), "ema10": _f(e10), "band": "상단 위" if C > bbu else "상단 아래",
            "trigger": pl["trigger"], "stop": _f(pl["S"]), "d": _f(pl["d"] * 100, 1), "days": len(df)}


def korea_exception(df, a, ws, pre, adr):
    """§3.4 한국 상승전환 예외의 기계 예비 점검. 구조(높아진 저점·재지지) 확인 전이라 '상승전환 확인 대기'로만 남긴다."""
    c, v, h = df["Close"], df["Volume"], df["High"]
    e20 = c.ewm(span=20, adjust=False).mean()
    if not (c.iloc[-1] > e20.iloc[-1] > e20.iloc[-2] and ws and ws["body"] and ws["slope"] and p0_of(pre) is not False and 4 < adr <= 10):
        return False
    m = a["mans"]
    if not (np.isfinite(m[-1]) and (m[-1] > 0 or (np.isfinite(m[-21]) and m[-1] > m[-21]))):
        return False
    box = h.rolling(30).max().shift(1)                                       # 6주(30거래일) 횡보 상단
    v50 = v.rolling(50).mean().shift(1)
    brk = (c > box) & (v >= 1.5 * v50)
    return bool(brk.iloc[-10:].any())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "kr"], required=True)
    ap.add_argument("--force", action="store_true", help="새 완료장이 없어도 다시 계산")
    ap.add_argument("--offline", action="store_true", help="실적·공시 조회 생략(시험용)")
    args = ap.parse_args()
    m = args.market
    MK = "US" if m == "us" else "KR"
    t0 = time.time()

    S = load_settings(SETTINGS)
    b, R = S["basic"], S["rules"]
    fx = float(b["원달러 환율"])                                              # 거래대금 환산용 고정 환율(백테스트와 같음)
    cost = float(b["왕복 비용(%)"])
    try:
        old = json.loads(CARDS.read_text(encoding="utf-8"))
        if not str(old.get("version", "")).startswith("scan-1"):
            old = {}
    except Exception:
        old = {}

    idx = {}
    for name in ("SPY", "QQQ", "IWM", "SOXX", "KS11", "KQ11", "USDKRW", *KR_ETFS):
        d = store.load_index(name)
        if d is not None and len(d):
            idx[name] = d
    core = {k: idx[k] for k in ("SPY", "QQQ", "KS11", "KQ11") if k in idx}
    regime = BT.regime_series(core, b)
    ctx = {"ema_spans": ema_spans_needed(S), "regime": regime,
           "idx_close": {k: idx[v]["Close"] for k, v in (("US", "SPY"), ("KOSPI", "KS11"), ("KOSDAQ", "KQ11")) if v in idx},
           "start": pd.Timestamp("2000-01-01"), "rs": {},
           "ftd": BT.ftd_series(core, regime, b) if (core and b["FTD 사용"]) else {}}
    bench = {"US": idx["SPY"]["Close"] if "SPY" in idx else None, "KOSPI": idx.get("KS11", {}).get("Close"),
             "KOSDAQ": idx.get("KQ11", {}).get("Close")}

    lst = pd.read_csv(LISTING / f"{m}.csv", dtype=str, encoding="utf-8-sig")
    meta = {}
    if m == "us":
        names = {k: clean_us_name(v) for k, v in zip(lst["symbol"], lst["name"])}
        submkt, mem = {}, membership.load()
        meta = enrich.us_meta()
    else:
        lst["code"] = lst["code"].str.zfill(6)
        names = dict(zip(lst["code"], lst["name"]))
        submkt, mem = dict(zip(lst["code"], lst["market"])), {}
        if "marcap" in lst.columns:
            meta = {k: {"mc": enrich._f(x), "sector": "", "industry": i if isinstance(i, str) else ""}
                    for k, x, i in zip(lst["code"], lst["marcap"], lst.get("industry", pd.Series([""] * len(lst))))}

    raw, _ = store.load(m)
    fr = {k: x for k, x in ((k, df[df["Volume"] > 0]) for k, df in raw.items()) if len(x)}   # 거래정지일 제외(백테스트와 같음)
    last_day = max(df.index[-1] for df in fr.values())
    asof = str(last_day.date())
    is_new = asof != (old.get("asof") or {}).get(MK)
    flag = STORE / f"_scan_{m}.json"
    STORE.mkdir(parents=True, exist_ok=True)
    flag.write_text(json.dumps({"new": is_new, "asof": asof}), encoding="utf-8")
    if not is_new and not args.force:
        print(f"[{m}] 새 완료장 없음({asof}) → 기존 기록 유지 (§2)")
        return 0
    print(f"[{m}] {asof} · {len(fr):,}종목 ({time.time()-t0:.0f}초)")
    ctx["rs"][m], rs_n = rs_panel(fr, fx if m == "kr" else 1.0, b["RS 분모 최소 거래대금($)"])

    stats, marginal = defaultdict(Counter), defaultdict(Counter)
    cards, watch, quotes, inds = [], [], {}, {}
    sess60 = cal.sessions(m, last_day.date() - dt.timedelta(days=95), last_day.date())[-60:]
    for key, df in fr.items():
        sub = "US" if m == "us" else submkt.get(key)
        if sub is None:                                                      # 목록에서 빠진 종목(상장폐지 등)
            continue
        st = stats[sub]
        st["조사"] += 1
        if df.index[-1] == last_day and len(df) >= 10:
            c = df["Close"]
            halt = len(sess60) - int(df.index.isin(pd.DatetimeIndex(sess60)).sum()) if len(df) >= 60 else 0
            ind = (meta.get(key) or {}).get("industry") or ""
            quotes[key] = [_f(c.iloc[-1]), _f(c.ewm(span=10, adjust=False).mean().iloc[-1]), _f(df["Low"].iloc[-10:].min()), halt,
                           inds.setdefault(ind, len(inds)) if ind else -1]
        if df.index[-1] != last_day or len(df) < BT.MIN_BARS + 5 or df.index[-1] - df.index[0] < pd.Timedelta(days=364):
            st["결측·이력 부족"] += 1
            continue
        u = {"mkt": m, "key": key, "name": names.get(key, ""), "sub": sub}
        try:
            mm, _, a = BT.compute(df, u, S, ctx)
            ws = week_state(df, m, int(R["T7"]["val"] or 4))
        except Exception as e:
            st["결측·이력 부족"] += 1
            print(f"  계산 오류 {key}: {e}")
            continue
        if ws is None or ws["slope"] is None or not np.isfinite(a["piv_incl"][-1]):
            st["결측·이력 부족"] += 1
            continue
        st["유효"] += 1
        T = {r: bool(mm[r][-1]) for r in GATE}
        T["T6"], T["T7"] = ws["body"], ws["slope"]
        tpl, wkok = all(T[r] for r in ("T1", "T2", "T4", "T5")), T["T6"] and T["T7"]
        st["일반 추세"] += tpl
        st["주봉 30주선"] += wkok
        st["추세 교집합"] += tpl and wkok
        nbad = sum(not x for x in T.values())
        if nbad > 1 and not (m == "kr" and not T["T1"] and wkok):
            continue
        mt = meta.get(key) or {}
        mc = mt.get("mc")
        if m == "us" and mc and mt.get("last"):
            mc = mc * float(df["Close"].iloc[-1]) / mt["last"]
        elif mc:
            mc = mc / fx
        pre, adr = preset_eval(df, u, S, fx if m == "kr" else 1.0, mc)
        p0 = p0_of(pre)
        if m == "kr" and not T["T1"] and T["T4"] and T["T5"] and korea_exception(df, a, ws, pre, adr):
            watch.append(watch_row(u, df, a, adr, "상승전환 확인 대기(한국 예외)"))
            st["한국 예외 대기"] += 1
        if nbad == 1:
            bad = next(r for r in GATE if not T[r])
            if p0 is not False and adr <= 10:
                marginal[sub][bad] += 1
                if bad == "T7" and ws["flat"]:
                    watch.append(watch_row(u, df, a, adr, "30주선 평탄화"))
                elif bad == "T6" and ws["cross"]:
                    watch.append(watch_row(u, df, a, adr, "30주선 돌파 주"))
            continue
        if nbad:
            continue
        # ----- 추세 자격 통과
        if p0 is False:
            if adr_only_miss(pre):
                marginal[sub]["ADR4"] += 1
                if adr > 3:
                    st["ADR 3~4%"] += 1
                    watch.append(watch_row(u, df, a, adr, "ADR 4% 미달"))
            else:
                marginal[sub]["P0"] += 1
            continue
        st["ADR >4%"] += 1
        if adr > R["X4"]["val"]:
            marginal[sub]["X4"] += 1
            watch.append(watch_row(u, df, a, adr, "ADR 10% 초과"))
            continue
        st["수치 후보"] += 1
        for k, r in pre.items():
            if r[0] is True:
                st[k] += 1
        st["프리셋 2개 이상"] += sum(r[0] is True for r in pre.values()) >= 2
        cards.append(make_card(df, u, a, mm, S, ws, pre, mt, mc, m, cost))
    print(f"[{m}] 수치 후보 {len(cards)}개 ({time.time()-t0:.0f}초)")

    # ----- 가격 밖 자료: 실적 일정(예상), 공식 발표일
    ev, rx, yl, ecal = {}, {}, {}, {}
    if m == "us" and not args.offline:
        codes = [c["code"] for c in cards]
        ecal = enrich.load_calendar()
        ev = {k: d for k in codes if (d := ecal.get("next", {}).get(k)) and d > asof}
        yl = {k: enrich.yahoo_last(t) for k in codes if (t := ecal.get("last", {}).get(k))}
        sec = enrich.Sec()
        rx = {k: g for k in codes if (g := sec.last_reaction(k, last_day.date()))}
        print(f"[{m}] 실적 예상일 {len(ev)} · 야후 지난 발표 {len(yl)} · 공식 발표일 {len(rx)} / {len(codes)} ({time.time()-t0:.0f}초)")
    n5 = [str(x) for x in cal.next_sessions(m, last_day, 5)]
    prev = previous_history(m, asof)
    started = asof >= ledger.OBS_START[m]
    for c in cards:
        df = fr[c["code"]]
        c["obs"] = observe_card.compute(df, bench[c["mkt"]], m, rx.get(c["code"]), cost)
        o = c["obs"]
        c["earn"] = {"next": ev.get(c["code"]), "near": bool(ev.get(c["code"]) and n5 and ev[c["code"]] <= n5[-1]), "last": rx.get(c["code"]),
                     "ylast": yl.get(c["code"])}
        c["route"] = "P" if o.get("pl2") else "B"
        o["chg"] = change_tag(o, prev.get(c["code"]), bool(prev)) if started else "적용 전"
        # 보류(조건 미달) 는 make_card 에서, 대기(확인 부족) 는 여기서
        w = ["사용자 RS 확인"]
        w.append("실적 임박(예상 " + c["earn"]["next"][5:].replace("-", "/") + ")" if c["earn"]["near"] else "실적·이벤트 일정 확인")
        w.append("P 지지·피벗 구조 확인" if c["route"] == "P" else "피벗 구조 확인")
        if p0_card(c) is None:
            w.append("M3 유통주식 미확인" if c["presets"][-1][1] is None and not any(x[1] is None and x[0] != "M3" for x in c["presets"]) else "시가총액 미확인")
        c["wait"] = w
        c["status"] = "보류" if c["hold"] else "대기"
        c["idx"] = membership.badges(c["code"], mem) if m == "us" else []
        stats[c["mkt"]][c["status"]] += 1
        for h in c["hold"]:
            marginal[c["mkt"]][h[0]] += len(c["hold"]) == 1

    subs = ("US",) if m == "us" else ("KOSPI", "KOSDAQ")
    reg_now = {s: regime_now(s, regime, ctx["ftd"], last_day, b) for s in subs if s in regime}

    # ----- 순위: 관찰 순위(대기만). RS 대리 → 가점 수. 값이 같으면 공동 순위(§11: 억지로 채우지 않음)
    def keep_other(dct):
        return {k: v for k, v in (dct or {}).items() if k not in subs}

    allc = [c for c in old.get("cards", []) if c.get("market") != MK] + cards
    topN = int(b["하루 상위 N개"])
    allc.sort(key=lambda c: (c["status"] != "대기", -(c["rs"] or 0), -len(c["bonus"]), c["code"]))
    ks = [((c["rs"] or 0), len(c["bonus"])) for c in allc if c["status"] == "대기"]
    for c in allc:
        c["rank"] = None
        if c["status"] == "대기":
            k = ((c["rs"] or 0), len(c["bonus"]))
            r = 1 + sum(x > k for x in ks)
            if r <= topN:
                c["rank"], c["tie"] = r, ks.count(k)

    # ----- 모의 원장(§9)과 시장 후속력(§6.1)
    led = ledger.load()
    ledger.set_asof(m, asof)
    n_new = ledger.register(led, [c for c in allc if c["market"] == MK], m, asof)
    ledger.update(led, fr, m, cost)
    ledger.save(led)
    summ = {**(old.get("ledger") or {}), m: ledger.summary(led)[m]}

    above = sum(1 for c in cards if c["obs"].get("X") is not None and c["obs"]["X"] > 0)
    prev_b = prev.get("_breadth")
    ret20 = lambda k: _f((idx[k]["Close"].iloc[-1] / idx[k]["Close"].iloc[-21] - 1) * 100, 1) if k in idx and len(idx[k]) > 21 else None   # noqa: E731
    ii = ("SPY", "QQQ", "IWM") if m == "us" else ("KS11", "KQ11")
    big, small = ("SPY", "IWM") if m == "us" else ("KS11", "KQ11")
    rb, rs_ = ret20(big), ret20(small)
    pulse = {"x": {k: observe_card.index_x(idx.get(k)) for k in ii}, "small": _f(rs_ - rb, 1) if None not in (rb, rs_) else None,
             "follow": summ[m]["follow"], "recent": summ[m]["recent"],
             "breadth": [above, len(cards)], "breadth_prev": prev_b}

    try:
        upd = json.loads((STORE / f"_update_{m}.json").read_text(encoding="utf-8"))
    except Exception:
        upd = {}
    etf = [e for e in old.get("etf", []) if e["market"] != MK]
    lab = lambda s: reg_now.get(s, {}).get("label", "미확인")                  # noqa: E731
    for code, nm in (US_ETFS if m == "us" else KR_ETFS).items():
        etf.append(etf_row(code, nm, idx.get(code), m, lab("US" if m == "us" else "KOSDAQ")))
    for k in (*US_ETFS, "SPY", "IWM") if m == "us" else KR_ETFS:              # 보유 점검용 시세에 ETF 도 넣음
        d = idx.get(k)
        if d is not None and len(d) >= 10:
            quotes[k] = [_f(d["Close"].iloc[-1]), _f(d["Close"].ewm(span=10, adjust=False).mean().iloc[-1]), _f(d["Low"].iloc[-10:].min()), 0, -1]

    fxd = idx.get("USDKRW")
    rule_defs = []
    for rid, stage, name, *_ in RULE_SPEC:
        x = R[rid]["val"]
        if x is not None:
            xs = f"{x:g}"
            name = name.replace("N거래일", f"{int(x)}거래일").replace("N주", f"{int(x)}주").replace("값%", f"{xs}%").replace("값", xs)
        on = bool(R[rid]["on"]) and rid != "T8"
        rule_defs.append([rid, stage, "RS 대리 백분위 90 이상 (정렬·주의용)" if rid == "T8" else name, on])
    rule_defs.append(["REG", "실행", "시장환경: 신규 위험 0%면 진입 안 함", True])

    out = {
        "version": SCRIPT_VERSION, "rules_version": RULES_VERSION,
        "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "asof": {**(old.get("asof") or {}), MK: asof}, "start": ledger.OBS_START,
        "limits": LIMITS, "cost_pct": cost, "fx_volume": fx,
        "fx": {"rate": _f(fxd["Close"].iloc[-1], 1), "date": str(fxd.index[-1].date())} if fxd is not None and len(fxd) else {"rate": fx, "date": None},
        "topN": topN, "regime": {**keep_other(old.get("regime")), **reg_now},
        "stats": {**keep_other(old.get("stats")), **{k: dict(v) for k, v in stats.items()}},
        "rs_denominator": {**(old.get("rs_denominator") or {}), MK: int(rs_n.iloc[-1])},
        "marginal": {**keep_other(old.get("marginal")), **{k: {r: n for r, n in v.items() if n} for k, v in marginal.items()}},
        "rule_defs": rule_defs, "data_sources": {**(old.get("data_sources") or {}), MK: upd},
        "earn_cal": {"fetched": ecal.get("fetched"), "to": ecal.get("to")} if m == "us" else old.get("earn_cal"),
        "pulse": {**(old.get("pulse") or {}), MK: pulse}, "ledger": summ,
        "sessions": {**(old.get("sessions") or {}), MK: [str(x) for x in cal.sessions(m, last_day.date() - dt.timedelta(days=200), last_day.date() + dt.timedelta(days=200))]},
        "etf": etf, "watch": [w for w in old.get("watch", []) if w["market"] != MK] + sorted(watch, key=lambda w: (w["why"], -(w["rs"] or 0))),
        "cards": allc,
    }
    CARDS.parent.mkdir(parents=True, exist_ok=True)
    CARDS.write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":"), default=_json), encoding="utf-8")
    (QUOTES / f"quotes_{m}.json").write_text(json.dumps({"asof": asof, "ind": list(inds), "q": quotes}, separators=(",", ":"), default=_json), encoding="utf-8")

    # ----- 날짜별 기록(§9): 지난 날짜 파일은 건드리지 않는다
    HISTORY.mkdir(parents=True, exist_ok=True)
    hist = [{**{k: c[k] for k in ("code", "mkt", "status", "rank", "rs", "adr", "trigger", "cap", "stop", "d", "route", "close")},
             "hold": [h[0] for h in c["hold"]], "presets": [p[:2] for p in c["presets"]],
             "obs": {k: c["obs"].get(k) for k in ledger.TAG_KEYS if c["obs"].get(k) is not None}} for c in allc if c["market"] == MK]
    hp = HISTORY / f"{asof}_{m}.json"
    if started and not hp.exists():                                          # v2.1 첫 새 완료장부터. 이미 있는 날짜는 최초 기록을 보존
        hp.write_text(json.dumps({"asof": asof, "market": MK, "rules": "v2.1", "regime": reg_now, "breadth": [above, len(cards)], "cards": hist},
                                 ensure_ascii=False, separators=(",", ":"), default=_json), encoding="utf-8")
    print(f"[{m}] 저장 · 대기 {sum(c['status'] == '대기' for c in cards)} 보류 {sum(c['status'] == '보류' for c in cards)} · 새 모의 {n_new} ({time.time()-t0:.0f}초)")
    return 0


def regime_now(sub, regime, ftd, last_day, b):
    v = regime[sub].reindex([last_day]).iloc[0]
    lab = REG_LABEL.get(float(v), "미확인") if pd.notna(v) else "미확인"
    out = {"label": lab, "ratio": b[f"시장환경 비율 - {lab}(%)"]}
    fs = ftd.get(sub)
    if fs is not None:
        fs = fs.loc[:last_day]
        days = fs.index[fs["ftd"].to_numpy(dtype=bool)]
        act = bool(len(fs) and fs["active"].iloc[-1] and lab != "우호")
        out.update(ftd_last=str(days[-1].date()) if len(days) else None, ftd_active=act)
        if act:
            out["ratio"] = max(out["ratio"], b["FTD 후 비율(%)"])
    return out


def previous_history(m, asof) -> dict:
    """직전 완료장의 v2.1 관찰값 {코드: obs}. v2.1 적용 전 기록은 비교 기준으로 쓰지 않는다."""
    fs = sorted(p for p in HISTORY.glob(f"*_{m}.json") if p.name[:10] < asof)
    if not fs:
        return {}
    h = json.loads(fs[-1].read_text(encoding="utf-8"))
    if h.get("rules") != "v2.1":
        return {}
    return {**{c["code"]: c["obs"] for c in h["cards"]}, "_breadth": h.get("breadth")}


def change_tag(o, p, has_prev):
    """§5.2 전회 대비: 첫 관측 / 1배 초과에서 진입 / 수축 신규 / 유지 / 이탈."""
    if p is None:
        return "새로 후보" if has_prev else "첫 관측"
    now, was = o.get("zone") == "0~1" and o.get("contr"), p.get("zone") == "0~1" and p.get("contr")
    if now and not was:
        return "1배 초과에서 진입" if p.get("zone") == ">1" else "수축 신규 충족"
    if was and not now:
        return "이탈"
    return "유지"


def p0_card(c):
    r = [x[1] for x in c["presets"]]
    return True if True in r else None if None in r else False


def watch_row(u, df, a, adr, why):
    rs = a["rs"][-1]
    return {"market": "US" if u["mkt"] == "us" else "KR", "mkt": u["sub"], "code": u["key"], "name": u["name"],
            "close": _f(df["Close"].iloc[-1]), "adr": round(adr, 2), "rs": _f(rs, 0), "why": why}


def make_card(df, u, a, mm, S, ws, pre, mt, mc, m, cost):
    sub = u["sub"]
    market = "US" if m == "us" else "KR"
    day = df.index[-1].date()
    C = float(df["Close"].iloc[-1])
    pl = order_plan(a["piv_incl"][-1], a["s_plan"][-1], df["High"].rolling("364D").max().iloc[-1], market)
    mult = float(a["mult"][-1])
    rv = a["reg"][-1]
    env = (REG_LABEL.get(float(rv), "미확인") if np.isfinite(rv) else "미확인") + ("+FTD" if a["ftd"][-1] else "")
    d_pct = pl["d"] * 100
    x1 = float(S["rules"]["X1"]["val"])

    hold = []                                                               # [규칙, 사유]
    if mult <= 0:
        hold.append(["REG", f"시장환경 {env}: 신규 0%"])
    if d_pct < 1:
        hold.append(["D1", "손절 거리 1% 미만"])
    if not pl["new_high"] and pl["room"] < x1:
        hold.append(["X1", f"2R 여유 부족({max(pl['room'], 0):.1f}R)"])
    elif pl["cap"] < pl["trigger"]:
        hold.append(["CAP", "상한이 매수 기준보다 낮음"])

    H, L, Cl, V = (df[k].to_numpy("float64") for k in ("High", "Low", "Close", "Volume"))
    vol50 = df["Volume"].rolling(50, min_periods=50).mean().to_numpy()
    ev = BT.vcp_eval(H, L, Cl, V, vol50, len(df) - 1, S["basic"])
    c = df["Close"]
    s200 = c.rolling(200).mean()
    hi52, lo52 = float(df["High"].rolling("364D").max().iloc[-1]), float(df["Low"].rolling("364D").min().iloc[-1])
    mans = a["mans"][-1]
    bonus = [t for t, k in zip(BONUS, (s200.iloc[-1] > s200.iloc[-85], C >= lo52 * 1.30, C >= hi52 * 0.85,
                                       vcp_numeric(ev, pre.get("M3", (False,))[0] is not False), np.isfinite(mans) and mans > 0)) if k]
    rs = _f(a["rs"][-1], 0)
    warn = []
    if rs is None or rs < 90:
        warn.append("RS 약세 의심")
    if d_pct > 10:
        warn.append("손절 과대(측정)")
    exp = expiry_label(day, market)
    if exp:
        warn.append(f"만기일 거래량({exp})")
    trig, volx = breakout_state(df, float(a["piv_prev"][-1]))
    if trig == "너무 올라 재수축 대기":
        warn.append("너무 올라 재수축 대기")

    fut = cal.next_sessions(m, day, 125)
    nth = lambda k: str(fut[k - 1]) if len(fut) >= k else None               # noqa: E731
    p20 = df.iloc[-20:]
    card = {
        "mkt": sub, "market": market, "code": u["key"], "name": u["name"], "date": str(day), "close": _f(C),
        "T": _f(pl["T"]), "trigger": pl["trigger"], "chase": _f(pl["chase"]), "cap": pl["cap"], "H": _f(pl["H"]) if pl["H"] else None,
        "rcap": _f(pl["rcap"]) if pl["rcap"] else None, "stop": _f(pl["S"]), "R": _f(pl["R"]), "room": _f(pl["room"], 2) if pl["room"] is not None else None,
        "d": _f(d_pct, 2), "band": stop_band(pl["d"]), "to_T": _f((pl["trigger"] / C - 1) * 100, 2),
        "hi20d": str(p20["High"].idxmax().date()), "lo10d": str(df["Low"].iloc[-10:].idxmin().date()),
        "rs": rs, "adr": _f(a["adr"][-1], 2), "mans": _f(mans, 3) if np.isfinite(mans) else None, "env": env, "mult": mult,
        "inv": _f(invest_pct(pl["d"], mult), 2), "inv_full": _f(invest_pct(pl["d"], 1.0), 2),
        "presets": [[k, r[0], r[1]] for k, r in pre.items()], "bonus": bonus, "warn": warn, "hold": hold, "vcp": ev,
        "trig": trig, "volx": _f(volx, 2) if volx else None, "mc": round(mc) if mc else None,
        "ind": (mt.get("industry") or mt.get("sector") or "") if mt else "",
        "valid": [nth(1), nth(2), nth(3)], "day5": nth(5), "day6": nth(6), "day120": nth(120),
        "be": _f(pl["be"]), "ema10": _f(float(c.ewm(span=10, adjust=False).mean().iloc[-1])),
    }
    card["rules"] = rule_rows(df, u, a, mm, S, ws, pre, pl, card)
    return card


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


def vcp_text(ev, need):
    if ev is None:
        return "베이스 자료 부족"
    marks = "".join(n if ok else "·" for n, ok in zip("①②③④⑤", ev["points"]))
    dep = " → ".join(f"{x:g}%" for x in ev["depths"]) if ev["depths"] else "수축 없음"
    return (f"{ev['score']}점 {marks} · 수축 {dep} · 베이스 {ev['base_days']}일, 최대 조정 {ev['max_dd']:g}% "
            f"(기준 {need:g}점 이상)")


if __name__ == "__main__":
    sys.exit(main())
