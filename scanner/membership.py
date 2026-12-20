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
IWM = ["https://www.ishares.com/us/products/239710/ishares-russell-2000-etf/1467271812596.ajax"
       "?fileType=csv&fileName=IWM_holdings&dataType=fund",
       "https://www.ishares.com/us/products/239710/fund/1467271812596.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund"]


def _norm(s):
    return str(s).strip().upper().replace(".", "-").replace("/", "-")


def _wiki(page, cols):
    r = requests.get(WIKI + page, headers=UA, timeout=30)
    r.raise_for_status()
    try:
        tables = pd.read_html(io.StringIO(r.text), flavor="lxml")
    except Exception:
        tables = pd.read_html(io.StringIO(r.text), flavor="bs4")
    for t in tables:
        if isinstance(t.columns, pd.MultiIndex):
            t.columns = [c[-1] for c in t.columns]
        for c in cols:
            if c in t.columns and len(t) > 50:
                return sorted({_norm(x) for x in t[c].dropna()})
    raise RuntimeError(f"{page}: 표를 찾지 못함")


def _iwm():
    last = None
    for url in IWM:
        r = None
        try:
            r = requests.get(url, headers={**UA, "Referer": "https://www.ishares.com/us/products/239710/"}, timeout=30)
            r.raise_for_status()
            lines = r.text.lstrip("\ufeff").splitlines()
            start = next(i for i, l in enumerate(lines) if l.replace('"', "").startswith("Ticker,"))
            break
        except Exception as e:
            last = f"{type(e).__name__}: {str(e)[:120]} (HTTP {getattr(r, 'status_code', '?')})"
    else:
        raise RuntimeError(last)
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
    errors = {}
    for key, fn in (("SP500", lambda: _wiki("List_of_S%26P_500_companies", ["Symbol"])),
                    ("NDX100", lambda: _wiki("Nasdaq-100", ["Ticker", "Symbol"])),
                    ("R2000", _iwm)):
        try:
            out[key] = fn()
            log(f"  소속 목록 {key}: {len(out[key])}종목")
        except Exception as e:
            errors[key] = f"{type(e).__name__}: {str(e)[:200]}"
            log(f"  소속 목록 {key} 갱신 실패(예전 목록 유지): {e}")
    # 세 목록이 다 있어야 일주일 동안 다시 받지 않음(하나라도 없으면 다음 실행 때 다시 시도)
    if all(out.get(k) for k in ("SP500", "NDX100", "R2000")):
        out["updated"] = dt.date.today().isoformat()
    out["errors"] = errors
    MEMBERSHIP.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


def badges(symbol: str, mem: dict) -> list[str]:
    names = {"SP500": "S&P500", "NDX100": "나스닥100", "R2000": "러셀2000"}
    return [names[k] for k in ("SP500", "NDX100", "R2000") if symbol in set(mem.get(k, []))]
