# -*- coding: utf-8 -*-
"""S&P500 · 나스닥100 · 러셀2000 소속 종목 (카드 배지·필터용, 주 1회 갱신).

스캔 대상은 백테스트·RS 분모(§3.2)와 같은 미국 전 종목이고, 이 목록은 표시와 거르기에만 쓴다.
받다 실패하면 예전 목록을 그대로 둔다.
"""
from __future__ import annotations

import datetime as dt
import io
import json

import pandas as pd
import requests

from .config import MEMBERSHIP
from .sources import UA, log

WIKI = "https://en.wikipedia.org/wiki/"
IWM = ("https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/1467271812596.ajax"
       "?fileType=csv&fileName=IWM_holdings&dataType=fund")


def _norm(s):
    return str(s).strip().upper().replace(".", "-").replace("/", "-")


def _wiki(page, cols):
    html = requests.get(WIKI + page, headers=UA, timeout=30).text
    for t in pd.read_html(io.StringIO(html)):
        for c in cols:
            if c in t.columns and len(t) > 50:
                return sorted({_norm(x) for x in t[c].dropna()})
    raise RuntimeError(f"{page}: 표를 찾지 못함")


def _iwm():
    txt = requests.get(IWM, headers=UA, timeout=30).text
    lines = txt.splitlines()
    start = next(i for i, l in enumerate(lines) if l.startswith("Ticker,"))
    df = pd.read_csv(io.StringIO("\n".join(lines[start:])), dtype=str)
    if "Asset Class" in df.columns:
        df = df[df["Asset Class"] == "Equity"]
    out = sorted({_norm(x) for x in df["Ticker"].dropna() if str(x).strip() not in ("", "-")})
    if len(out) < 1000:
        raise RuntimeError(f"IWM 보유 종목이 {len(out)}개뿐")
    return out


def load() -> dict:
    try:
        return json.loads(MEMBERSHIP.read_text(encoding="utf-8"))
    except Exception:
        return {}


def refresh(max_age_days=7) -> dict:
    cur = load()
    upd = cur.get("updated", "2000-01-01")
    if (dt.date.today() - dt.date.fromisoformat(upd)).days < max_age_days:
        return cur
    out = dict(cur)
    for key, fn in (("SP500", lambda: _wiki("List_of_S%26P_500_companies", ["Symbol"])),
                    ("NDX100", lambda: _wiki("Nasdaq-100", ["Ticker", "Symbol"])),
                    ("R2000", _iwm)):
        try:
            out[key] = fn()
            log(f"  소속 목록 {key}: {len(out[key])}종목")
        except Exception as e:
            log(f"  소속 목록 {key} 갱신 실패(예전 목록 유지): {e}")
    out["updated"] = dt.date.today().isoformat()
    MEMBERSHIP.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def badges(symbol: str, mem: dict) -> list[str]:
    names = {"SP500": "S&P500", "NDX100": "나스닥100", "R2000": "러셀2000"}
    return [names[k] for k in ("SP500", "NDX100", "R2000") if symbol in set(mem.get(k, []))]
