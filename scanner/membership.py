# -*- coding: utf-8 -*-
"""S&P500 · 나스닥100 · 러셀2000 소속 종목 (카드 배지·필터용, 주 1회 갱신).

스캔 대상은 백테스트·RS 분모(§3.2)와 같은 미국 전 종목이고, 이 목록은 표시와 거르기에만 쓴다.
받다 실패하면 예전 목록을 그대로 둔다.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import json

import pandas as pd
import requests

from .config import MEMBERSHIP
from .sources import UA, log

WIKI = "https://en.wikipedia.org/wiki/"
PROSHARES = "https://accounts.profunds.com/etfdata/ByFund/{0}-psdlyhld.csv"
N100 = "https://raw.githubusercontent.com/jmccarrell/n100tickers/main/src/nasdaq_100_ticker_history/n100-ticker-changes-{0}.yaml"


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


def _ndx():
    """나스닥100: 편입·편출 이력을 관리하는 공개 저장소(jmccarrell/n100tickers) → 나스닥 API → 위키백과."""
    errs = []
    try:
        import yaml
        for year in (dt.date.today().year, dt.date.today().year - 1):
            r = requests.get(N100.format(year), headers=UA, timeout=30)
            if r.status_code != 200:
                continue
            y = yaml.safe_load(r.text)
            cur = set(y["tickers_on_Jan_1"])
            for day, ch in sorted((y.get("changes") or {}).items(), key=lambda kv: str(kv[0])):
                if str(day) <= dt.date.today().isoformat():
                    cur = (cur - set(ch.get("difference") or [])) | set(ch.get("union") or [])
            if len(cur) >= 95:
                return sorted(_norm(x) for x in cur)
        errs.append("n100tickers 없음")
    except Exception as e:
        errs.append(f"n100tickers {e}")
    try:
        j = requests.get("https://api.nasdaq.com/api/quote/list-type/nasdaq100", headers=UA, timeout=30).json()
        out = sorted({_norm(x["symbol"]) for x in j["data"]["data"]["rows"]})
        if len(out) >= 95:
            return out
    except Exception as e:
        errs.append(f"nasdaq {e}")
    try:
        return _wiki("Nasdaq-100", ["Ticker", "Symbol"])
    except Exception as e:
        errs.append(str(e))
    raise RuntimeError(" / ".join(errs)[:200])


def _r2000():
    """러셀2000: 지수 종목을 그대로 담는 프로셰어즈 ETF(UWM → URTY)의 공개 보유 종목. 스왑·국채 행은 티커가 없어 빠진다."""
    errs = []
    for f in ("UWM", "URTY"):
        try:
            r = requests.get(PROSHARES.format(f), headers=UA, timeout=60)
            r.raise_for_status()
            rows = list(csv.reader(io.StringIO(r.text)))
            at = next(i for i, x in enumerate(rows) if [c.strip() for c in x[:3]] == ["Fund Ticker", "Fund Name", "Security Ticker"])
            out = {_norm(x[2]) for x in rows[at + 1:] if len(x) > 4 and x[2].strip() and "ETF" not in x[4].upper()}
            if len(out) >= 1700:
                return sorted(out)
            errs.append(f"{f} {len(out)}종목")
        except Exception as e:
            errs.append(f"{f} {type(e).__name__} {str(e)[:60]}")
    raise RuntimeError(" / ".join(errs)[:200])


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
                    ("NDX100", _ndx),
                    ("R2000", _r2000)):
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
