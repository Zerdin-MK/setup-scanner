# -*- coding: utf-8 -*-
"""
3단계: 백테스트

settings.xlsx 의 규칙으로 과거 매일 '신호일'을 찾고, 문서 v1.8 의 주문·매도 규칙(청산 모델 A)으로
가상 매매를 한 뒤 결과를 results 폴더에 엑셀로 저장한다.

  그룹 1) 상위 N  : 매일 신호 종목을 RS 대리값 순으로 정렬해 상위 N개만 주문 (실전 관찰 순위 대응)
  그룹 2) 전체    : 신호가 난 모든 종목 (같은 종목은 보유 중이면 다시 사지 않음)
  그룹 3) 기준선  : 추세 자격(T 규칙)만 통과한 전체 종목 (§9.1)
"""
from __future__ import annotations

import datetime as dt
import math
import os
import sys
import time
import traceback
from collections import defaultdict

import numpy as np
import pandas as pd

from common import (DATA_DIR, RESULT_DIR, RULE_SPEC, SettingsError, ema_spans_needed,
                    load_settings)

MIN_BARS = 252
INF = float("inf")
BIG = 2 ** 62
MIN_STOP_FRAC = 0.01
BASE_COLS = ["그룹", "시장", "종목", "신호일", "진입일", "손절거리%", "시장환경", "A_청산일", "A_사유", "A_보유일",
             "A_결과R", "A_수익률%", "A_손익(원)", "A_완료", "B_결과R", "B_수익률%", "B_손익(원)", "B_완료",
             "고정_결과R", "고정_수익률%", "고정_손익(원)", "고정_완료"]
GROUP_NAMES = {"TOPN": "상위 N", "ALL": "전체 통과", "BASE": "기준선"}
MODEL_NAMES = {"A": "모델 A (기본 매도)", "B": "모델 B (3R 절반)", "F": "고정 −10%/+20%"}


# ===========================================================================
# 데이터 읽기
# ===========================================================================
def load_universe(markets):
    uni = []
    for m in markets:
        folder = DATA_DIR / m
        if not folder.exists():
            continue
        lst_path = folder / "_listing.csv"
        names, submkt = {}, {}
        if lst_path.exists():
            lst = pd.read_csv(lst_path, dtype=str, encoding="utf-8-sig")
            if m == "us":
                names = dict(zip(lst["symbol"], lst["name"]))
            else:
                names = dict(zip(lst["code"], lst["name"]))
                submkt = dict(zip(lst["code"], lst["market"]))
        for p in sorted(folder.glob("t_*.parquet")):
            key = p.stem[2:]
            sub = "US" if m == "us" else submkt.get(key, "KOSPI")
            uni.append({"mkt": m, "key": key, "path": p, "name": names.get(key, ""), "sub": sub})
    return uni


def read_price(path, end_date):
    df = pd.read_parquet(path)
    df.index = pd.DatetimeIndex(df.index).as_unit("ns")   # 날짜 단위 통일(야후·네이버 파일이 달라도 같은 날로 비교)
    df = df[df["Volume"] > 0]                    # 거래정지 등 거래량 0인 날 제외
    if end_date is not None:
        df = df.loc[: pd.Timestamp(end_date)]
    return df


def load_indexes():
    out = {}
    for name in ["SPY", "QQQ", "KS11", "KQ11"]:
        p = DATA_DIR / "index" / f"{name}.parquet"
        if p.exists():
            out[name] = pd.read_parquet(p)
    return out


def regime_series(idx, b):
    """§6 시장 환경: 1 우호, 0 혼조, -1 불리, NaN 미확인."""
    ma, cmp = b["시장환경 이동평균(일)"], b["시장환경 기울기 비교(거래일)"]

    def one(df):
        c = df["Close"]
        sma = c.rolling(ma, min_periods=ma).mean()
        prev = sma.shift(cmp)
        st = pd.Series(0.0, index=c.index)
        st[(c > sma) & (sma > prev)] = 1.0
        st[(c < sma) & (sma < prev)] = -1.0
        st[sma.isna() | prev.isna()] = np.nan
        return st

    out = {}
    us = [one(idx[k]) for k in ("SPY", "QQQ") if k in idx]
    if len(us) == 2:
        a, c = us[0].align(us[1], join="outer")
        both = pd.Series(0.0, index=a.index)
        both[(a == 1) & (c == 1)] = 1.0
        both[(a == -1) & (c == -1)] = -1.0
        both[a.isna() | c.isna()] = np.nan
        out["US"] = both
    elif len(us) == 1:
        out["US"] = us[0]
    if "KS11" in idx:
        out["KOSPI"] = one(idx["KS11"])
    if "KQ11" in idx:
        out["KOSDAQ"] = one(idx["KQ11"])
    return out


def ftd_one(df, reg, b):
    """지수 하나의 FTD(Follow-Through Day) 판정. 반환 DataFrame(ftd: 그날이 FTD, active: FTD 효과가 살아 있음).

    - 시장환경이 '불리(-1)'가 되면 조정 구간으로 보고, 우호(1)가 될 때까지 랠리 저점을 추적한다.
    - 새 저점(장중 저가 기준)이 나오면 랠리 일수를 다시 센다. 그날 종가가 전날보다 높으면 그날이 1일째,
      아니면 다음 상승 마감일이 1일째.
    - 랠리 'FTD 최소 랠리 일수' 이상인 날, 종가 상승률 ≥ 하한이고 거래량이 전날보다 많으면 FTD.
    - FTD 효과는 우호 전환, 랠리 저점 이탈(실패), 유효 기간 경과 중 먼저 오는 때에 끝난다.
    """
    thr = b["FTD 상승률 하한(%)"] / 100
    mind = max(1, int(b["FTD 최소 랠리 일수"]))
    valid = max(1, int(b["FTD 유효 기간(거래일)"]))
    C = df["Close"].to_numpy("float64")
    L = df["Low"].to_numpy("float64")
    V = df["Volume"].to_numpy("float64")
    rg = reg.reindex(df.index).ffill(limit=3).to_numpy() if reg is not None else np.full(len(df), np.nan)
    n = len(df)
    ftd = np.zeros(n, dtype=bool)
    active = np.zeros(n, dtype=bool)
    in_corr, lowref, count, until = False, INF, 0, -1
    for i in range(1, n):
        r = rg[i]
        if r == 1.0:
            in_corr, lowref, count, until = False, INF, 0, -1
            continue
        if r == -1.0:
            in_corr = True
        if not in_corr:
            continue
        up = C[i] > C[i - 1]
        if L[i] < lowref:                       # 새 저점: 랠리 다시 세기, 살아 있던 FTD 는 실패
            lowref = L[i]
            count = 1 if up else 0
            until = -1
        elif count >= 1:
            count += 1
        elif up:
            count = 1
        if (until < i and count >= mind and C[i - 1] > 0 and C[i] / C[i - 1] - 1 >= thr
                and V[i] > V[i - 1] > 0):
            ftd[i] = True
            until = i + valid
        active[i] = i <= until
    return pd.DataFrame({"ftd": ftd, "active": active}, index=df.index)


def ftd_series(idx, regime, b):
    """시장별 FTD 상태. 미국은 SPY·QQQ 중 하나라도 FTD 면 인정(오닐: 주요 지수 중 하나)."""
    out = {}
    us = [ftd_one(idx[k], regime.get("US"), b) for k in ("SPY", "QQQ") if k in idx]
    if us:
        f = us[0]
        for g in us[1:]:
            f, g = f.align(g, join="outer", fill_value=False)
            f = (f.astype(bool) | g.astype(bool))
        out["US"] = f
    if "KS11" in idx:
        out["KOSPI"] = ftd_one(idx["KS11"], regime.get("KOSPI"), b)
    if "KQ11" in idx:
        out["KOSDAQ"] = ftd_one(idx["KQ11"], regime.get("KOSDAQ"), b)
    return out


# ===========================================================================
# VCP 점수 (규칙 V1)
# ===========================================================================
def vcp_eval(H, L, C, V, vol50, d, b):
    """신호일 d 의 VCP 점수(0~5)와 근거. H·L·C·V·vol50 은 list 또는 1차원 배열.

    베이스 = 최근 'VCP 베이스 최대 기간' 안의 최고가(오늘이 최고가면 어제까지의 최고가)부터 판정일까지.
    그 안을 '수축 인식 폭' 이상 되돌림 기준 지그재그로 나눠 고점→저점 조정 폭(수축)을 차례로 잰다.
      ① 수축 2번 이상, 첫 수축이 가장 깊고 마지막 수축이 가장 얕음(직전보다도 얕음)   ② 마지막 수축 ≤ 상한
      ③ 마지막 수축 동안 평균 거래량 < 50일 평균   ④ 종가가 베이스 고점에서 '고점 근접' % 이내
      ⑤ 베이스 15거래일 이상, 고점 대비 최대 조정 ≤ 상한
    """
    W = max(5, int(b["VCP 베이스 최대 기간(거래일)"]))
    theta = b["VCP 수축 인식 폭(%)"] / 100
    lo0 = max(0, d - W + 1)
    if d - lo0 < 2:
        return None
    seg = H[lo0:d + 1]
    j = lo0 + int(np.argmax(seg))
    e = d
    if j == d:                                   # 오늘이 베이스 최고가 → 어제까지의 베이스를 본다
        e = d - 1
        j = lo0 + int(np.argmax(H[lo0:d]))
    base_hi = H[j]
    if not (base_hi > 0):
        return None
    depths, starts = [], []
    hi_v, hi_i, lo_v, down = base_hi, j, INF, True
    for i in range(j + 1, e + 1):
        if down:
            if L[i] < lo_v:
                lo_v = L[i]
            elif H[i] >= lo_v * (1 + theta):     # 저점에서 θ 이상 반등 → 수축 하나 끝
                depths.append((hi_v - lo_v) / hi_v)
                starts.append(hi_i)
                down, hi_v, hi_i = False, H[i], i
        else:
            if H[i] > hi_v:
                hi_v, hi_i = H[i], i
            elif L[i] <= hi_v * (1 - theta):     # 고점에서 θ 이상 하락 → 새 수축 시작
                down, lo_v = True, L[i]
    if down and lo_v < INF:                      # 진행 중인 수축
        depths.append((hi_v - lo_v) / hi_v)
        starts.append(hi_i)
    elif not down and e - hi_i >= 3:             # 반등 뒤 3일 이상 좁게 쉬는 중 → 마지막 (작은) 수축
        m_ = min(L[hi_i + 1:e + 1])
        depths.append((hi_v - m_) / hi_v)
        starts.append(hi_i)

    max_dd = (base_hi - min(L[j:e + 1])) / base_hi
    p1 = (len(depths) >= 2 and depths[-1] < depths[-2]            # 첫 수축이 가장 깊고, 마지막이 가장 얕고
          and depths[0] >= max(depths) and depths[-1] <= min(depths))  # 직전보다도 얕음(중간 흔들림은 허용)
    p2 = bool(depths) and depths[-1] * 100 <= b["VCP 마지막 수축 상한(%)"]
    p3 = False
    if starts and e > starts[-1] and np.isfinite(vol50[e]) and vol50[e] > 0:
        p3 = float(np.mean(V[starts[-1] + 1:e + 1])) < vol50[e]
    p4 = C[d] >= base_hi * (1 - b["VCP 고점 근접(%)"] / 100)
    p5 = (e - j) >= 15 and max_dd * 100 <= b["VCP 최대 조정 상한(%)"]
    pts = [bool(p1), bool(p2), bool(p3), bool(p4), bool(p5)]
    return {"score": sum(pts), "points": pts, "depths": [round(float(x) * 100, 1) for x in depths],
            "base_days": e - j, "max_dd": round(float(max_dd) * 100, 1), "base_hi": float(base_hi)}


# ===========================================================================
# 1차: RS 대리값 백분위 (§3.2)
# ===========================================================================
def rs_score(c: pd.Series):
    return (0.4 * (c / c.shift(63) - 1) + 0.2 * (c / c.shift(126) - 1)
            + 0.2 * (c / c.shift(189) - 1) + 0.2 * (c / c.shift(252) - 1))


def build_rs_panels(uni, b, end_date):
    from tqdm import tqdm

    fx = b["원달러 환율"]
    min_dv = b["RS 분모 최소 거래대금($)"]
    cols = defaultdict(dict)
    for u in tqdm(uni, desc="1/3 RS 계산", unit="종목", ncols=90):
        try:
            df = read_price(u["path"], end_date)
        except Exception:
            continue
        if len(df) < MIN_BARS:
            continue
        c = df["Close"]
        dv = c * df["Volume"] / (fx if u["mkt"] == "kr" else 1.0)
        sc = rs_score(c).where(dv.rolling(20, min_periods=20).mean() >= min_dv)
        cols[u["mkt"]][u["key"]] = sc.astype("float32")
    panels = {}
    for m, d in cols.items():
        if not d:
            continue
        panel = pd.DataFrame(d)
        pct = panel.rank(axis=1, pct=True)
        panels[m] = np.ceil(pct * 99).clip(1, 99).astype("float32")
        panels[m + "_n"] = panel.notna().sum(axis=1)
    return panels


# ===========================================================================
# 지표 + 규칙 판정 (종목 하나)
# ===========================================================================
def shift(a, k):
    if k <= 0:
        return a
    out = np.full_like(a, np.nan, dtype="float64")
    out[k:] = a[:-k]
    return out


def compute(df, u, S, ctx):
    b, R, P = S["basic"], S["rules"], S["presets"]
    fx = b["원달러 환율"] if u["mkt"] == "kr" else 1.0
    n = len(df)
    idx = df.index
    O, H, L, C, V = (df[c].to_numpy("float64") for c in ["Open", "High", "Low", "Close", "Volume"])
    cs, hs, ls, vs = df["Close"], df["High"], df["Low"], df["Volume"]

    sma = {w: cs.rolling(w, min_periods=w).mean().to_numpy() for w in (20, 50, 150, 200)}
    ema = {s: cs.ewm(span=s, adjust=False).mean().to_numpy() for s in ctx["ema_spans"]}
    std20 = cs.rolling(20, min_periods=20).std(ddof=0).to_numpy()
    bbu = sma[20] + 2 * std20
    hl = (hs / ls - 1) * 100
    adr = hl.rolling(14, min_periods=14).mean().to_numpy()
    mvol = hl.rolling(21, min_periods=21).mean().to_numpy()
    prev_c = cs.shift(1)
    tr = pd.concat([hs - ls, (hs - prev_c).abs(), (ls - prev_c).abs()], axis=1).max(axis=1)
    atr10 = tr.rolling(10, min_periods=10).mean().to_numpy()
    atr50 = tr.rolling(50, min_periods=50).mean().to_numpy()
    vol5 = vs.rolling(5, min_periods=5).mean().to_numpy()
    vol20 = vs.rolling(20, min_periods=20).mean().to_numpy()
    vol60 = vs.rolling(60, min_periods=60).mean().to_numpy()
    vol50_prev = shift(vs.rolling(50, min_periods=50).mean().to_numpy(), 1)
    dv = cs * vs / fx
    dv1 = dv.to_numpy()
    dv5 = dv.rolling(5, min_periods=5).sum().to_numpy()

    # 52주 고저: 기준일을 끝으로 364일 장중 고저, 이력 364일 미만이면 무효
    hi52 = hs.rolling("364D").max().to_numpy(dtype="float64", copy=True)
    lo52 = ls.rolling("364D").min().to_numpy(dtype="float64", copy=True)
    enough = (idx - idx[0]) >= pd.Timedelta(days=364)
    hist_ok = np.asarray(enough) & (np.arange(n) >= MIN_BARS - 1)
    hi52[~hist_ok] = np.nan
    lo52[~hist_ok] = np.nan

    # 달력 기준 1개월·1주 성과 (§4)
    dates = idx.to_numpy()

    def cal_perf(days):
        tgt = dates - np.timedelta64(days, "D")
        j = np.searchsorted(dates, tgt, side="left")
        base = O[np.clip(j, 0, n - 1)]
        out = C / base - 1
        out[tgt < dates[0]] = np.nan
        return out

    perf1m, perf1w = cal_perf(30), cal_perf(7)

    # 30주선: 완료 주봉 (§3.3)
    wk = idx.to_period("W-FRI")
    g = df.groupby(wk)
    wo = g["Open"].first().to_numpy()
    wc = g["Close"].last().to_numpy()
    wlast = pd.Series(idx, index=idx).groupby(wk).last().to_numpy()
    wsma = pd.Series(wc).rolling(30, min_periods=30).mean().to_numpy()
    nW = int(R["T7"]["val"] or 4)
    body = np.where(np.isnan(wsma), np.nan, (np.minimum(wo, wc) > wsma).astype(float))
    slope = np.where(np.isnan(wsma) | np.isnan(shift(wsma, nW)), np.nan,
                     (wsma >= shift(wsma, nW)).astype(float))
    wdf = pd.DataFrame({"body": body, "slope": slope}, index=pd.DatetimeIndex(wlast))
    wdf = wdf.reindex(idx).ffill()
    body_d = wdf["body"].to_numpy() > 0.5
    slope_d = wdf["slope"].to_numpy() > 0.5

    # RS 대리값, Mansfield
    panel = ctx["rs"].get(u["mkt"])
    if panel is not None and u["key"] in panel.columns:
        rs = panel[u["key"]].reindex(idx).to_numpy("float64")
    else:
        rs = np.full(n, np.nan)
    idx_close = ctx["idx_close"].get(u["sub"])
    if idx_close is not None:
        ic = idx_close.reindex(idx).ffill(limit=3)
        ratio = cs / ic
        mans = (ratio / ratio.rolling(252, min_periods=252).mean() - 1).to_numpy()
    else:
        mans = np.full(n, np.nan)

    # 시장 환경
    reg = ctx["regime"].get(u["sub"])
    reg_v = reg.reindex(idx).ffill(limit=3).to_numpy() if reg is not None else np.full(n, np.nan)

    # 피벗·손절·계획 진입가
    Pn, K = b["피벗 기간(거래일)"], b["손절 기준 기간(거래일)"]
    piv_incl = hs.rolling(Pn, min_periods=Pn).max().to_numpy()
    piv_prev = shift(piv_incl, 1)
    lowK = ls.rolling(K, min_periods=K).min().to_numpy()
    low10 = ls.rolling(10, min_periods=10).min().to_numpy()
    mode = b["진입 방식"]
    if mode == "피벗 돌파":
        e_plan = piv_incl * 1.001
    elif mode == "전일 고가 돌파":
        e_plan = H * 1.001
    else:
        e_plan = C.copy()
    s_plan = lowK
    risk = e_plan - s_plan
    with np.errstate(divide="ignore", invalid="ignore"):
        stop_pct = risk / e_plan * 100
        room = np.where(hi52 > e_plan, (hi52 - e_plan) / risk, INF)

    # ---- 규칙별 통과 여부
    with np.errstate(invalid="ignore"):
        m = {}
        m["T1"] = (C > sma[50]) & (sma[50] > sma[150]) & (sma[150] > sma[200])
        m["T2"] = sma[200] > shift(sma[200], int(R["T2"]["val"]))
        m["T3"] = sma[200] > shift(sma[200], int(R["T3"]["val"]))
        m["T4"] = C >= lo52 * R["T4"]["val"]
        m["T5"] = C >= hi52 * R["T5"]["val"]
        m["T6"] = body_d
        m["T7"] = slope_d
        m["T8"] = rs >= R["T8"]["val"]
        m["T9"] = mans > R["T9"]["val"]
        # 프리셋
        price_usd = C / fx
        pres_any = np.zeros(n, dtype=bool)
        pres_detail = {}
        for name in ("M1", "M2", "M3"):
            p = P[name]
            if not p["사용"]:
                continue
            k = np.ones(n, dtype=bool)
            if p["최소 종가($)"] is not None:
                k &= price_usd > p["최소 종가($)"]
            if p["1개월 성과 하한(%)"] is not None:
                k &= perf1m * 100 > p["1개월 성과 하한(%)"]
            if p["1주 성과 하한(%)"] is not None:
                k &= perf1w * 100 > p["1주 성과 하한(%)"]
            if p["EMA 정배열"]:
                sp = p["EMA 정배열"]
                for a1, a2 in zip(sp, sp[1:]):
                    k &= ema[a1] > ema[a2]
            if p["종가 > EMA50"]:
                k &= C > ema[50]
            if p["종가 < BB20 상단"]:
                k &= C < bbu
            if p["종가 > BB20 상단"]:
                k &= C > bbu
            if u["mkt"] == "us" and p["미국 60일 평균 거래량 하한(주)"] is not None:
                k &= vol60 > p["미국 60일 평균 거래량 하한(주)"]
            if p["ADR14 하한(%)"] is not None:
                k &= adr > p["ADR14 하한(%)"]
            if p["5일 거래대금 합 하한($)"] is not None:
                k &= dv5 > p["5일 거래대금 합 하한($)"]
            if p["1일 거래대금 하한($)"] is not None:
                k &= dv1 > p["1일 거래대금 하한($)"]
            if p["월간 변동성 하한(%)"] is not None:
                k &= mvol > p["월간 변동성 하한(%)"]
            pres_detail[name] = k
            pres_any |= k
        m["P0"] = pres_any
        m["S1"] = atr10 / atr50 < R["S1"]["val"]
        m["S2"] = vol5 / vol20 < R["S2"]["val"]
        m["S3"] = (C / sma[50] - 1) * 100 <= R["S3"]["val"]
        m["X1"] = room >= R["X1"]["val"]
        m["X2"] = stop_pct >= R["X2"]["val"] * adr
        m["X3"] = stop_pct <= R["X3"]["val"]
        m["X4"] = adr <= R["X4"]["val"]
        if mode == "종가 돌파 확인":
            chase = 1 + b["추격 한도(%)"] / 100
            m["B0"] = (C > piv_prev) & (V >= b["종가 돌파 거래량 배수"] * vol50_prev) & (C <= piv_prev * chase)

        # 시장 환경 비율
        ratio_map = {1.0: b["시장환경 비율 - 우호(%)"], 0.0: b["시장환경 비율 - 혼조(%)"],
                     -1.0: b["시장환경 비율 - 불리(%)"]}
        ftd_boost = np.zeros(n, dtype=bool)
        if b["시장환경 사용"]:
            mult = np.full(n, b["시장환경 비율 - 미확인(%)"], dtype="float64")
            for code, val in ratio_map.items():
                mult[reg_v == code] = val
            mult /= 100.0
            fs = ctx.get("ftd", {}).get(u["sub"]) if b["FTD 사용"] else None
            if fs is not None:                   # FTD 가 살아 있으면 불리·혼조·미확인 비율을 올림
                act = fs["active"].reindex(idx).ffill(limit=3).fillna(False).to_numpy(dtype=bool)
                ftd_boost = act & (reg_v != 1.0)
                mult = np.where(ftd_boost, np.maximum(mult, b["FTD 후 비율(%)"] / 100.0), mult)
            m["REG"] = mult > 0
        else:
            mult = np.ones(n)

        # 항상 필요한 조건: 이력·계획 손절이 진입가 아래·다음 날 존재·백테스트 기간
        win = (dates >= np.datetime64(ctx["start"])) & (np.arange(n) < n - 1)
        base_ok = hist_ok & win & (risk > 0) & np.isfinite(risk)

        # VCP 점수(V1): 계산이 무거워서 필요한 날만 잰다.
        #  V1 켜짐 → 다른 켜진 규칙이 1개 이하로 미달인 날(규칙 기여도 분석까지 정확).
        #  V1 꺼짐 → 다른 켜진 규칙을 모두 통과한 날(결과 표·순위용). 마지막 날은 항상(매일 스캔용).
        other = [r for r in R if R[r]["on"] and r != "V1" and r in m]
        if mode == "종가 돌파 확인":
            other.append("B0")
        if b["시장환경 사용"]:
            other.append("REG")
        fo = np.zeros(n, dtype=np.int16)
        for r in other:
            fo += ~m[r]
        need = hist_ok & (fo <= (1 if R["V1"]["on"] else 0))
        need[n - 1] = True
        vcp = np.full(n, np.nan)
        Hl, Ll, Cl, Vl = H.tolist(), L.tolist(), C.tolist(), V.tolist()
        vol50 = vs.rolling(50, min_periods=50).mean().to_numpy()
        for d in np.flatnonzero(need):
            ev = vcp_eval(Hl, Ll, Cl, Vl, vol50, int(d), b)
            if ev is not None:
                vcp[d] = ev["score"]
        m["V1"] = vcp >= R["V1"]["val"]

        tags = ((sma[200] > shift(sma[200], 84)).astype(int) + (C >= lo52 * 1.30).astype(int)
                + (C >= hi52 * 0.85).astype(int) + ((atr10 / atr50 < 1) & (vol5 / vol20 < 1)).astype(int)
                + (mans > 0).astype(int))

    arr = dict(O=O.tolist(), H=H.tolist(), L=L.tolist(), C=C.tolist(),
               EM=ema[int(b["추세 이탈 EMA"])].tolist(), piv_incl=piv_incl, piv_prev=piv_prev,
               s_plan=s_plan, low10=low10, adr=adr, rs=rs, reg=reg_v, mult=mult, tags=tags,
               dates=idx, n=n, mans=mans, vcp=vcp, ftd=ftd_boost)
    return m, base_ok, arr


# ===========================================================================
# 진입·청산 시뮬레이션
# ===========================================================================
def sim_entry(d, a, b, mode):
    """신호일 d 다음 날부터 주문. (체결일, 체결가) 또는 None."""
    n, O, H = a["n"], a["O"], a["H"]
    chase = 1 + b["추격 한도(%)"] / 100
    valid = max(1, int(b["주문 유효 기간(거래일)"]))
    if mode == "피벗 돌파":
        trig = a["piv_incl"][d] * 1.001
        lim = a["piv_incl"][d] * chase
        for f in range(d + 1, min(d + 1 + valid, n)):
            if O[f] > lim:
                continue
            if H[f] >= trig:
                return f, max(O[f], trig)
        return None
    if mode == "전일 고가 돌파":
        for f in range(d + 1, min(d + 1 + valid, n)):
            trig = H[f - 1] * 1.001
            if O[f] > trig * chase:
                continue
            if H[f] >= trig:
                return f, max(O[f], trig)
        return None
    f = d + 1
    if f >= n:
        return None
    if mode == "종가 돌파 확인" and O[f] > a["piv_prev"][d] * chase:
        return None
    return f, O[f]


def exit_A(f, E, S, a, beR, maxhold, confirm=1, tp=None, half_day=0, half_next=False):
    """§7.3 청산 모델 A. (청산 위치, 청산가, 사유, 최고가, 최저가, 완료 여부)
    confirm: 종가가 EMA 아래로 몇 거래일 연속 마감해야 매도할지. tp: 익절 비율(예 0.1 = +10%), None 이면 없음.
    half_day: N(>0)이면 진입 N거래일째 종가가 진입가보다 높을 때 절반 매도하고 손절선을 진입가로(쿨라매기식).
    half_next: True 면 N거래일째 종가로 판단하고 다음 날 시가에 절반 매도(실전용).
    절반을 판 경우 청산가는 두 번 판 가격의 평균."""
    O, H, L, C, EM, n = a["O"], a["H"], a["L"], a["C"], a["EM"], a["n"]
    stop, be, pend, hi, lo, below = S, E + beR * (E - S), False, E, E, 0
    tgt = E * (1 + tp) if tp else None
    half = None
    half_wait = False

    def px(p):
        return p if half is None else 0.5 * half + 0.5 * p

    j = f
    while j < n:
        if j > f:
            o = O[j]
            if half_wait:
                half, half_wait = o, False
                stop = max(stop, E)
            if pend:
                return j, px(o), "추세 이탈", hi, min(lo, o), True
            if o <= stop:
                return j, px(o), ("손절(갭)" if stop < E else "본전 손절"), hi, min(lo, o), True
            if tgt is not None and o >= tgt:
                return j, px(o), "익절", max(hi, o), lo, True
        if L[j] <= stop:
            return j, px(stop), ("손절" if stop < E else "본전 손절"), max(hi, H[j]), min(lo, stop), True
        if tgt is not None and H[j] >= tgt:
            return j, px(tgt), "익절", max(hi, tgt), min(lo, L[j]), True
        if H[j] > hi:
            hi = H[j]
        if L[j] < lo:
            lo = L[j]
        c = C[j]
        if half_day and half is None and j - f + 1 == half_day and c > E:
            if half_next and j + 1 < n:
                half_wait = True
            else:
                half = c
                stop = max(stop, E)
        if c >= be and stop < E:
            stop = E
        below = below + 1 if c < EM[j] else 0
        if below >= confirm:
            pend = True
        if j - f + 1 >= maxhold:
            return j, px(c), "기간 만료", hi, lo, True
        j += 1
    return n - 1, px(C[n - 1]), "미청산", hi, lo, False


def exit_B(f, E, S, a, beR, tR, maxhold, confirm=1):
    O, H, L, C, EM, n = a["O"], a["H"], a["L"], a["C"], a["EM"], a["n"]
    stop, be, tgt, pend, half, below = S, E + beR * (E - S), E + tR * (E - S), False, None, 0

    def fin(j, px, done=True):
        return j, (px if half is None else 0.5 * half + 0.5 * px), done

    j = f
    while j < n:
        if j > f:
            o = O[j]
            if pend or o <= stop:
                return fin(j, o)
            if half is None and o >= tgt:
                half = o
        if L[j] <= stop:
            return fin(j, stop)
        if half is None and H[j] >= tgt:
            half = tgt
        c = C[j]
        if c >= be and stop < E:
            stop = E
        below = below + 1 if c < EM[j] else 0
        if below >= confirm:
            pend = True
        if j - f + 1 >= maxhold:
            return fin(j, c)
        j += 1
    return fin(n - 1, C[n - 1], False)


def exit_F(f, E, a, sl, tp, maxhold):
    O, H, L, C, n = a["O"], a["H"], a["L"], a["C"], a["n"]
    stop, tgt = E * (1 - sl), E * (1 + tp)
    j = f
    while j < n:
        if j > f:
            o = O[j]
            if o <= stop or o >= tgt:
                return j, o, True
        if L[j] <= stop:
            return j, stop, True
        if H[j] >= tgt:
            return j, tgt, True
        if j - f + 1 >= maxhold:
            return j, C[j], True
        j += 1
    return n - 1, C[n - 1], False


def outcome(d, a, b, mode, baseline=False):
    """신호일 d 의 가상 거래 결과 dict (체결 안 되면 None)."""
    if baseline:
        f = d + 1
        if f >= a["n"]:
            return None
        E = a["O"][f]
        S = max(a["low10"][d], E * 0.9)          # §9.1 직전 10거래일 최저가, 최대 10%
    else:
        got = sim_entry(d, a, b, mode)
        if got is None:
            return None
        f, E = got
        S = a["s_plan"][d]
    if not np.isfinite(S) or not (E > S) or (E - S) / E < MIN_STOP_FRAC:
        return None                               # 손절이 진입가와 거의 붙어 있으면 R 계산이 왜곡되어 제외
    beR, maxhold = b["본전 이동(R)"], b["최대 보유(거래일)"]
    k = max(1, int(b["추세 이탈 확인 일수"]))
    tp = b["모델 A 익절(%)"] / 100 if b["모델 A 익절(%)"] else None
    ja, pa, why, hi, lo, da = exit_A(f, E, S, a, beR, maxhold, k, tp, int(b["부분 매도 일수"]),
                                     b["부분 매도 시점"] == "다음 날 시가")
    jb, pb, db = exit_B(f, E, S, a, beR, b["모델B 절반 매도(R)"], maxhold, k)
    jf, pf, dfx = exit_F(f, E, a, b["고정 손절(%)"] / 100, b["고정 익절(%)"] / 100, maxhold)
    Rv = E - S
    return dict(d=d, f=f, E=E, S=S, stop_pct=Rv / E * 100,
                A=(ja, pa, why, (hi - E) / Rv, (lo - E) / Rv, da),
                B=(jb, pb, db), F=(jf, pf, dfx))


REG_LABEL = {1.0: "우호", 0.0: "혼조", -1.0: "불리"}


def trade_row(group, u, a, o, b, use_mult=True):
    cost = b["왕복 비용(%)"] / 100
    risk_won, cap = b["거래당 위험 한도(원)"], b["투입 상한(원)"]
    d, f, E, S = o["d"], o["f"], o["E"], o["S"]
    dates = a["dates"]
    stop_frac = (E - S) / E
    regv = a["reg"][d]
    mult = a["mult"][d] if use_mult else 1.0
    inv = min(cap, risk_won * mult / stop_frac) if stop_frac > 0 else 0.0
    sl = b["고정 손절(%)"] / 100
    inv_f = min(cap, risk_won * mult / sl)
    ja, pa, why, mfe, mae, da = o["A"]
    jb, pb, db = o["B"]
    jf, pf, dfx = o["F"]
    pct_a, pct_b, pct_f = pa / E - 1 - cost, pb / E - 1 - cost, pf / E - 1 - cost
    adr = a["adr"][d]
    return {
        "그룹": GROUP_NAMES[group], "시장": "미국" if u["mkt"] == "us" else u["sub"], "종목": u["key"],
        "종목명": u["name"], "신호일": dates[d].date(), "진입일": dates[f].date(),
        "진입가": round(E, 4), "손절가": round(S, 4), "손절거리%": round(stop_frac * 100, 2),
        "ADR14%": round(adr, 2) if np.isfinite(adr) else None,
        "손절÷ADR": round(stop_frac * 100 / adr, 2) if np.isfinite(adr) and adr > 0 else None,
        "시장환경": (REG_LABEL.get(regv, "미확인") if np.isfinite(regv) else "미확인") + ("+FTD" if a["ftd"][d] else ""),
        "RS대리": a["rs"][d] if np.isfinite(a["rs"][d]) else None, "가점태그": int(a["tags"][d]),
        "VCP점수": int(a["vcp"][d]) if np.isfinite(a["vcp"][d]) else None,
        "투입금액(원)": round(inv), "A_청산일": dates[ja].date(), "A_청산가": round(pa, 4), "A_사유": why,
        "A_보유일": ja - f + 1, "A_결과R": round(pct_a / stop_frac, 3), "A_수익률%": round(pct_a * 100, 2),
        "A_손익(원)": round(inv * pct_a), "A_MFE_R": round(mfe, 2), "A_MAE_R": round(mae, 2),
        "A_완료": da,
        "B_결과R": round(pct_b / stop_frac, 3), "B_수익률%": round(pct_b * 100, 2), "B_손익(원)": round(inv * pct_b),
        "B_완료": db,
        "고정_결과R": round(pct_f / sl, 3), "고정_수익률%": round(pct_f * 100, 2),
        "고정_손익(원)": round(inv_f * pct_f), "고정_완료": dfx,
    }


# ===========================================================================
# 메인 루프
# ===========================================================================
class Agg:
    """규칙 기여도용 간단 집계 (모델 A, 완료 거래)."""
    __slots__ = ("n", "wins", "sumR", "pnl", "open")

    def __init__(self):
        self.n = self.wins = self.open = 0
        self.sumR = self.pnl = 0.0

    def add(self, row):
        if not row["A_완료"]:
            self.open += 1
            return
        self.n += 1
        self.sumR += row["A_결과R"]
        self.pnl += row["A_손익(원)"]
        if row["A_결과R"] > 0:
            self.wins += 1


def rank_key(a, d, sort_by):
    """상위 N 정렬 키(작을수록 앞). sort_by: 'RS' / 'RS→VCP' / 'VCP→RS' (기본설정 '상위 N 정렬 기준')."""
    rs = a["rs"][d]
    rs = -(float(rs) if np.isfinite(rs) else 0.0)
    vc = a["vcp"][d]
    vc = -(float(vc) if np.isfinite(vc) else 0.0)
    tg = -int(a["tags"][d])
    if sort_by == "VCP→RS":
        return (vc, rs, tg)
    if sort_by == "RS→VCP":
        return (rs, vc, tg)
    return (rs, tg)


def run_dedup(days, cache, getter):
    """같은 종목 보유 중이면 재진입하지 않는 순차 매매. 반환: 결과 목록."""
    res, last_exit = [], -1
    for d in days:
        if d <= last_exit:
            continue
        if d not in cache:
            cache[d] = getter(d)
        o = cache[d]
        if o is None:
            continue
        res.append(o)
        last_exit = o["A"][0] if o["A"][5] else 10 ** 9
    return res


def main():
    from tqdm import tqdm

    t0 = time.time()
    try:
        S = load_settings()
    except SettingsError as e:
        print(f"\n[설정 오류] {e}")
        return 1
    for w in S["_warnings"]:
        print("※", w)
    b, R = S["basic"], S["rules"]
    markets = {"둘다": ["us", "kr"], "미국": ["us"], "한국": ["kr"]}[b["시장"]]
    end_date = b["종료일"]
    uni = load_universe(markets)
    if not uni:
        print("데이터가 없습니다. 먼저 2_download.bat 을 실행하세요.")
        return 1
    idx = load_indexes()
    if not idx:
        print("※ 지수 데이터가 없어 시장환경과 Mansfield RS 를 계산할 수 없습니다(미확인 처리).")
    ctx = {
        "ema_spans": ema_spans_needed(S),
        "regime": regime_series(idx, b) if idx else {},
        "idx_close": {k: idx[v]["Close"] for k, v in (("US", "SPY"), ("KOSPI", "KS11"), ("KOSDAQ", "KQ11"))
                      if v in idx},
        "start": pd.Timestamp(b["시작일"]),
    }
    ctx["ftd"] = ftd_series(idx, ctx["regime"], b) if (idx and b["FTD 사용"]) else {}
    sort_by = b["상위 N 정렬 기준"]
    mode = b["진입 방식"]
    print(f"종목 {len(uni):,}개, 진입 방식 '{mode}', 시작일 {b['시작일']}")

    ctx["rs"] = build_rs_panels(uni, b, end_date)

    # 켜진 규칙 / 꺼진 규칙
    rule_ids = [r[0] for r in RULE_SPEC]
    extra = (["B0"] if mode == "종가 돌파 확인" else []) + (["REG"] if b["시장환경 사용"] else [])
    on_ids = [r for r in rule_ids if R[r]["on"]] + extra
    off_ids = [r for r in rule_ids if not R[r]["on"]]
    t_ids = [r for r in on_ids if r.startswith("T")]
    do_abl = b["규칙 기여도 분석"]
    do_base = b["기준선 계산"]

    all_rows, base_rows, cands = [], [], []
    abl = defaultdict(Agg)
    marginal = defaultdict(int)
    signal_days = 0
    n_used = {"us": 0, "kr": 0}

    for ui, u in enumerate(tqdm(uni, desc="2/3 신호·매매", unit="종목", ncols=90)):
        try:
            df = read_price(u["path"], end_date)
        except Exception:
            continue
        if len(df) < MIN_BARS + 5:
            continue
        try:
            m, base_ok, a = compute(df, u, S, ctx)
        except Exception as e:
            tqdm.write(f"  {u['key']} 계산 오류(건너뜀): {e}")
            continue
        n_used[u["mkt"]] += 1

        fails = np.zeros(a["n"], dtype=np.int16)
        for r in on_ids:
            fails += ~m[r]
        full = base_ok & (fails == 0)
        full_days = np.flatnonzero(full)
        signal_days += len(full_days)

        cache = {}
        get = lambda d: outcome(d, a, b, mode)  # noqa: E731

        # 전체 통과
        for o in run_dedup(full_days, cache, get):
            all_rows.append(trade_row("ALL", u, a, o, b))

        # 상위 N 후보 (모든 신호일). 메모리를 아끼려고 정렬·보유 판단에 필요한 값만 저장
        ns = a["dates"].asi8
        for d in full_days:
            if d not in cache:
                cache[d] = get(d)
            o = cache[d]
            if o is None:
                ex = None
            else:
                ex = int(ns[o["A"][0]]) if o["A"][5] else BIG
            cands.append((int(ns[d]), u["mkt"], rank_key(a, d, sort_by), u["key"], ex, ui, int(d)))

        # 기준선
        if do_base and t_ids:
            tf = np.zeros(a["n"], dtype=np.int16)
            for r in t_ids:
                tf += ~m[r]
            bdays = np.flatnonzero(base_ok & (tf == 0))
            bcache = {}
            for o in run_dedup(bdays, bcache, lambda d: outcome(d, a, b, mode, baseline=True)):
                r = trade_row("BASE", u, a, o, b, use_mult=False)
                base_rows.append({k: r[k] for k in BASE_COLS})

        # 규칙 기여도
        if do_abl:
            for r in on_ids:
                miss = ~m[r]
                marginal[r] += int(np.count_nonzero(base_ok & (fails == 1) & miss))
                days = np.flatnonzero(base_ok & ((fails == 0) | ((fails == 1) & miss)))
                for o in run_dedup(days, cache, get):
                    abl[("off", r)].add(trade_row("ALL", u, a, o, b, use_mult=(r != "REG")))
            for r in off_ids:
                days = np.flatnonzero(full & m[r])
                for o in run_dedup(days, cache, get):
                    abl[("on", r)].add(trade_row("ALL", u, a, o, b))

    # ---- 상위 N 선택 (날짜별 순위)
    topN = int(b["하루 상위 N개"])
    scope_mkt = b["상위 N 순위 범위"] == "시장별"
    cands.sort(key=lambda x: (x[0], x[1] if scope_mkt else "", x[2], x[3]))
    held, picks, unfilled = {}, defaultdict(list), 0
    i = 0
    while i < len(cands):
        j = i
        key0 = (cands[i][0], cands[i][1] if scope_mkt else "")
        while j < len(cands) and (cands[j][0], cands[j][1] if scope_mkt else "") == key0:
            j += 1
        picked = 0
        for date, mk, _, key, ex, ui, d in cands[i:j]:
            if picked >= topN:
                break
            hk = (mk, key)
            if held.get(hk, -BIG) >= date:
                continue
            picked += 1
            if ex is None:
                unfilled += 1
                continue
            picks[ui].append(d)
            held[hk] = ex
        i = j
    del cands

    # ---- 상위 N 거래 정리 (선택된 종목만 다시 계산)
    top_rows = []
    for ui in tqdm(sorted(picks), desc="3/3 상위 N 정리", unit="종목", ncols=90):
        u = uni[ui]
        df = read_price(u["path"], end_date)
        _, _, a = compute(df, u, S, ctx)
        for d in sorted(picks[ui]):
            o = outcome(d, a, b, mode)
            if o is not None:
                top_rows.append(trade_row("TOPN", u, a, o, b))
    top_rows.sort(key=lambda r: (r["진입일"], r["시장"], r["종목"]))
    print("결과 엑셀 만드는 중...")

    path = write_excel(S, top_rows, all_rows, base_rows, abl, marginal, on_ids, off_ids,
                       unfilled, signal_days, n_used, time.time() - t0)
    print(f"\n완료! ({(time.time() - t0) / 60:.1f}분)  결과 파일: {path}")
    if os.name == "nt":
        try:
            os.startfile(path)  # 윈도우에서 결과 엑셀 자동으로 열기
        except Exception:
            pass
    return 0


# ===========================================================================
# 집계·엑셀
# ===========================================================================
def stats(df, model="A"):
    col_r, col_p, col_done, col_pct = {"A": ("A_결과R", "A_손익(원)", "A_완료", "A_수익률%"),
                                       "B": ("B_결과R", "B_손익(원)", "B_완료", "B_수익률%"),
                                       "F": ("고정_결과R", "고정_손익(원)", "고정_완료", "고정_수익률%")}[model]
    empty = dict(거래수=0, 미청산=0, 승률=None, 평균수익률=None, 중앙수익률=None, 평균이익R=None, 평균손실R=None,
                 기대값R=None, 손익비=None, 총손익원=0, 평균보유일=None, 최대연속손실=None)
    if df is None or len(df) == 0:
        return empty
    done = df[df[col_done]]
    n_open = int((~df[col_done]).sum())
    if len(done) == 0:
        return {**empty, "미청산": n_open}
    r = done[col_r]
    win, loss = r[r > 0], r[r <= 0]
    pf = (win.sum() / -loss.sum()) if loss.sum() < 0 else None
    seq = done.sort_values("A_청산일")[col_r].to_numpy() <= 0
    mx = cur = 0
    for x in seq:
        cur = cur + 1 if x else 0
        mx = max(mx, cur)
    pct = done[col_pct] / 100 if col_pct in done else pd.Series(dtype=float)
    return dict(거래수=len(done), 미청산=n_open, 승률=len(win) / len(done),
                평균수익률=pct.mean() if len(pct) else None, 중앙수익률=pct.median() if len(pct) else None,
                평균이익R=win.mean() if len(win) else 0.0, 평균손실R=-loss.mean() if len(loss) else 0.0,
                기대값R=r.mean(), 손익비=pf, 총손익원=float(done[col_p].sum()),
                평균보유일=done["A_보유일"].mean(), 최대연속손실=mx)


def bucket_table(frames, col, edges, labels, title):
    rows = []
    for gname, df in frames:
        if df is None or len(df) == 0 or col not in df:
            continue
        cut = pd.cut(df[col], bins=edges, labels=labels, right=False)
        for lab in labels:
            sub = df[cut == lab]
            st = stats(sub)
            rows.append({"구분": title, "구간": lab, "그룹": gname, **_fmt(st)})
    return rows


def cat_table(frames, col, title, order=None):
    rows = []
    for gname, df in frames:
        if df is None or len(df) == 0:
            continue
        cats = order or sorted(df[col].dropna().unique().tolist())
        for c in cats:
            st = stats(df[df[col] == c])
            rows.append({"구분": title, "구간": c, "그룹": gname, **_fmt(st)})
    return rows


def _fmt(st):
    return {"거래 수": st["거래수"], "미청산": st["미청산"], "승률": st["승률"],
            "평균 수익률": st["평균수익률"], "중앙 수익률": st["중앙수익률"],
            "평균 이익 R": st["평균이익R"], "평균 손실 R": st["평균손실R"], "기대값 R": st["기대값R"],
            "손익비": st["손익비"], "총손익(원)": st["총손익원"], "평균 보유일": st["평균보유일"],
            "최대 연속 손실": st["최대연속손실"]}


def write_excel(S, top_rows, all_rows, base_rows, abl, marginal, on_ids, off_ids,
                unfilled, signal_days, n_used, elapsed):
    b, R = S["basic"], S["rules"]
    RESULT_DIR.mkdir(exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M")
    path = RESULT_DIR / f"backtest_{stamp}.xlsx"

    def to_df(rows):
        df = pd.DataFrame(rows)
        return df.drop(columns=["_exit_date"]) if "_exit_date" in df else df

    top, allt, base = to_df(top_rows), to_df(all_rows), to_df(base_rows)
    frames = [("상위 N", top), ("전체 통과", allt), ("기준선", base)]

    # ---- 요약표
    summ = []
    for gname, df in frames:
        for mk in ("A", "B", "F"):
            if gname == "기준선" and len(df) == 0:
                continue
            summ.append({"그룹": gname, "매도 모델": MODEL_NAMES[mk], **_fmt(stats(df, mk))})
    summ = pd.DataFrame(summ)

    # ---- 연도별
    yrows = []
    for gname, df in frames:
        if len(df) == 0:
            continue
        yr = pd.to_datetime(df["진입일"]).dt.year
        for y in sorted(yr.unique()):
            yrows.append({"연도": int(y), "그룹": gname, **_fmt(stats(df[yr == y]))})
    years = pd.DataFrame(yrows)

    # ---- 구간 분석 (상위 N, 전체 통과)
    fr2 = [("상위 N", top), ("전체 통과", allt)]
    brows = []
    brows += cat_table(fr2, "시장", "시장")
    reg_order = ["우호", "혼조", "불리", "미확인"]
    if b["FTD 사용"]:
        reg_order = ["우호", "혼조", "불리", "혼조+FTD", "불리+FTD", "미확인", "미확인+FTD"]
    brows += cat_table(fr2, "시장환경", "진입 시 시장환경", reg_order)
    brows += bucket_table(fr2, "손절거리%", [0, 5, 10, 15, 20, 1e9],
                          ["5% 미만", "5~10%", "10~15%", "15~20%", "20% 이상"], "손절 거리")
    brows += bucket_table(fr2, "손절÷ADR", [0, 1, 1.5, 2, 3, 4, 1e9],
                          ["1배 미만", "1~1.5배", "1.5~2배", "2~3배", "3~4배", "4배 이상"], "손절 거리 ÷ ADR14")
    brows += bucket_table(fr2, "ADR14%", [0, 3, 4, 6, 10, 1e9],
                          ["3% 미만", "3~4%", "4~6%", "6~10%", "10% 이상"], "ADR14")
    brows += bucket_table(fr2, "RS대리", [0, 70, 80, 90, 100], ["70 미만", "70~80", "80~90", "90 이상"], "RS 대리값")
    brows += bucket_table(fr2, "가점태그", [0, 1, 2, 3, 4, 9], ["0개", "1개", "2개", "3개", "4~5개"], "가점 태그 수")
    brows += bucket_table(fr2, "VCP점수", [0, 1, 2, 3, 4, 5, 9], ["0점", "1점", "2점", "3점", "4점", "5점"], "VCP 점수")
    buckets = pd.DataFrame(brows)

    # ---- 규칙 기여도
    full = stats(allt)
    name_of = {r[0]: r[2] for r in RULE_SPEC}
    name_of.update({"B0": "종가 돌파 확인 조건(진입 방식)",
                    "REG": "시장환경(비율 0%면 진입 안 함, 나머지는 비중 조절)"
                           + (" · FTD 보정 포함" if b["FTD 사용"] else "")})
    arows = []
    for kind, ids in (("off", on_ids), ("on", off_ids)):
        for r in ids:
            ag = abl.get((kind, r))
            if ag is None:
                continue
            exp = ag.sumR / ag.n if ag.n else None
            arows.append({
                "ID": r, "규칙": name_of.get(r, r), "현재": "켜짐" if kind == "off" else "꺼짐",
                "바꿔 보면": "끄면" if kind == "off" else "켜면",
                "거래 수": ag.n, "승률": ag.wins / ag.n if ag.n else None, "기대값 R": exp,
                "기대값 변화(R)": (exp - full["기대값R"]) if (exp is not None and full["기대값R"] is not None) else None,
                "총손익(원)": ag.pnl, "거래 수 변화": ag.n - full["거래수"],
                "한계 탈락 일수": marginal.get(r, 0) if kind == "off" else None,
            })
    abl_df = pd.DataFrame(arows)
    if len(abl_df):
        abl_df.insert(0, "기준(현재 설정) 기대값 R", full["기대값R"])

    # ---- 설정 기록
    srows = [("기본설정", k, str(v)) for k, v in b.items()]
    srows += [("규칙", f"{r} {R[r]['name']}", f"{'O' if R[r]['on'] else 'X'}  값={R[r]['val']}") for r in R]
    for mname, pp in S["presets"].items():
        for k, v in pp.items():
            srows.append(("프리셋 " + mname, k, str(v)))
    sett = pd.DataFrame(srows, columns=["구분", "항목", "값"])

    for name, df in (("상위N", top), ("전체", allt), ("기준선", base)):
        if len(df):
            df.to_csv(RESULT_DIR / f"trades_{name}_{stamp}.csv", index=False, encoding="utf-8-sig")

    maxrows = int(b["거래 목록 최대 행 수"])
    pct_cols = {"승률", "평균 수익률", "중앙 수익률"}
    r_cols = {"평균 이익 R", "평균 손실 R", "기대값 R", "손익비", "기대값 변화(R)", "평균 보유일",
              "기준(현재 설정) 기대값 R"}
    won_cols = {"총손익(원)", "투입금액(원)", "A_손익(원)", "B_손익(원)", "고정_손익(원)"}
    wide = {"규칙": 55, "구분": 18, "항목": 40, "값": 40, "종목명": 24, "바꿔 보면": 10}

    with pd.ExcelWriter(path, engine="xlsxwriter", date_format="yyyy-mm-dd",
                        datetime_format="yyyy-mm-dd") as xw:
        wb = xw.book
        F = {
            "hdr": wb.add_format({"bold": True, "font_color": "white", "bg_color": "#1F3864",
                                  "align": "center", "valign": "vcenter", "text_wrap": True, "border": 1}),
            "pct": wb.add_format({"num_format": "0.0%"}),
            "r": wb.add_format({"num_format": "0.00"}),
            "won": wb.add_format({"num_format": "#,##0"}),
            "title": wb.add_format({"bold": True, "font_size": 14}),
            "bold": wb.add_format({"bold": True}),
            "note": wb.add_format({"font_color": "#404040"}),
            "good": wb.add_format({"bg_color": "#E2EFDA"}),
            "bad": wb.add_format({"bg_color": "#FCE4D6"}),
        }

        def put(df, name, head_rows=None):
            if df is None or len(df) == 0:
                df = pd.DataFrame({"안내": ["해당 거래 없음"]})
            df.to_excel(xw, sheet_name=name, index=False)
            ws = xw.sheets[name]
            for ci, h in enumerate(df.columns):
                ws.write(0, ci, h, F["hdr"])
                fmt = F["pct"] if h in pct_cols else F["r"] if h in r_cols else F["won"] if h in won_cols else None
                width = wide.get(h, max(9, min(30, len(str(h)) * 2 + 2)))
                ws.set_column(ci, ci, width, fmt)
            ws.freeze_panes(1, 0)
            ws.set_row(0, 32)
            return ws

        # 요약 시트 (첫 번째)
        ws = wb.add_worksheet("요약")
        xw.sheets["요약"] = ws
        ws.write(0, 0, "스크리닝 백테스트 결과", F["title"])
        info = [
            ("실행 시각", dt.datetime.now().strftime("%Y-%m-%d %H:%M")),
            ("백테스트 기간", f"{b['시작일']} ~ {b['종료일'] or '데이터 끝'} (신호일 기준)"),
            ("사용 종목 수", f"미국 {n_used['us']:,} / 한국 {n_used['kr']:,}"),
            ("진입 방식", f"{b['진입 방식']} (피벗 {b['피벗 기간(거래일)']}일 최고가, "
                       f"손절 {b['손절 기준 기간(거래일)']}일 최저가, 주문 유효 {b['주문 유효 기간(거래일)']}일)"),
            ("켜진 규칙", ", ".join(on_ids)),
            ("신호일 수(종목×일)", f"{signal_days:,}"),
            ("상위 N 미체결 주문", f"{unfilled:,} (순위에는 들었지만 트리거에 닿지 않음)"),
            ("걸린 시간", f"{elapsed / 60:.1f}분"),
        ]
        for i, (k, v) in enumerate(info, start=2):
            ws.write(i, 0, k, F["bold"])
            ws.write(i, 1, v)
        r0 = 2 + len(info) + 1
        heads = list(summ.columns)
        for ci, h in enumerate(heads):
            ws.write(r0, ci, h, F["hdr"])
        ws.set_row(r0, 32)
        for ri, rec in enumerate(summ.itertuples(index=False), start=r0 + 1):
            for ci, v in enumerate(rec):
                h = heads[ci]
                if v is None or (isinstance(v, float) and not math.isfinite(v)):
                    ws.write_blank(ri, ci, None)
                    continue
                fmt = F["pct"] if h in pct_cols else F["r"] if h in r_cols else F["won"] if h in won_cols else None
                ws.write(ri, ci, v, fmt) if fmt else ws.write(ri, ci, v)
        exp_col = heads.index("기대값 R")
        ws.conditional_format(r0 + 1, exp_col, r0 + len(summ), exp_col,
                              {"type": "cell", "criteria": ">", "value": 0, "format": F["good"]})
        ws.conditional_format(r0 + 1, exp_col, r0 + len(summ), exp_col,
                              {"type": "cell", "criteria": "<=", "value": 0, "format": F["bad"]})
        notes = [
            "읽는 법",
            "· 기대값 R: 거래 1건당 평균 몇 R(계획 손실 1단위)을 벌었는지. 0보다 커야 돈을 버는 규칙이다.",
            "· 평균 수익률: 같은 금액을 넣었다고 칠 때 거래 1건 평균 수익률(비용 뺀 값). 승률보다 이 값과 기대값 R 을 먼저 본다.",
            "· 상위 N·전체 통과의 기대값이 기준선보다 높아야 프리셋·순위 단계가 가치 있다(§9.1).",
            "· 완료 거래 30건 미만인 칸은 결론을 내지 않는다(§9.1). 미청산 거래는 집계에서 뺐다.",
            "· 총손익(원): 거래당 위험 한도 × 시장환경 비율 ÷ 손절 거리로 투입 금액을 정해 계산(동시 보유 한도는 미적용).",
            "· '규칙 기여도' 시트: 규칙 하나를 끄거나 켰을 때 '전체 통과' 그룹 기대값이 어떻게 바뀌는지. "
            "끄면 기대값이 오르는 규칙은 도움이 안 되는 규칙일 수 있다.",
            "· '구간 분석' 시트: 손절 거리·ADR·시장환경 구간별 성과. v1.8 변경을 긴 기간으로 다시 확인할 수 있다.",
            "· 한계: 상장 폐지 종목이 빠져 있어(생존 편향) 실제보다 좋게 나온다. 시가총액·실적 이벤트·LLM 판단은 반영하지 않았다. "
            "같은 날 손절과 다른 조건이 함께 닿으면 손절을 먼저 적용했다(보수적).",
        ]
        rn = r0 + len(summ) + 2
        for i, t in enumerate(notes):
            ws.write(rn + i, 0, t, F["bold"] if i == 0 else F["note"])
        for i, w in enumerate(S["_warnings"]):
            ws.write(rn + len(notes) + 1 + i, 0, "※ " + w)
        ws.set_column(0, 0, 20)
        ws.set_column(1, 1, 22)
        ws.set_column(2, 12, 11)

        put(years, "연도별")
        put(buckets, "구간 분석")
        put(abl_df, "규칙 기여도")
        put(top.head(maxrows) if len(top) else top, "거래_상위N")
        put(allt.head(maxrows) if len(allt) else allt, "거래_전체")
        put(sett, "설정 기록")
    return path


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n중단했습니다.")
        sys.exit(1)
    except MemoryError:
        print("\n메모리가 부족합니다. settings.xlsx 에서 시장을 '미국' 또는 '한국' 하나로 나눠 돌리거나 "
              "'규칙 기여도 분석'을 X 로 바꿔 보세요.")
        sys.exit(1)
    except Exception:
        traceback.print_exc()
        print("\n오류가 났습니다. 위 메시지를 캡처해서 알려주세요.")
        sys.exit(1)
