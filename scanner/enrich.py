# -*- coding: utf-8 -*-
"""가격 밖의 참고 자료: 시가총액·업종(§4·§7.2), 실적 일정(§6), 공식 실적 발표일(§5.3 ③).

- 미국 시가총액·업종: 나스닥 스크리너를 매일 모아 두는 공개 저장소(rreichel3/US-Stock-Symbols). 수집 시점 참조값이라
  최신 종가 비율로 맞춰 쓴다.
- 한국 시가총액·업종: 종목 목록(data/listing/kr.csv, FinanceDataReader)에 함께 저장된 값.
- 다음 실적일: 야후 캘린더. 회사가 확정한 날짜가 아닐 수 있어 '예상'으로만 표시한다.
- 지난 실적 발표일: SEC 8-K 2.02 항목(공식 공시)의 접수 시각. 개장 전이면 당일, 마감 뒤면 다음 거래일이 첫 반영일.
  장중 접수나 해외 기업(6-K)은 미확인으로 둔다.
받지 못하면 비워 두고(미확인), 통과로 처리하지 않는다.
"""
from __future__ import annotations

import datetime as dt
import json
import time
from zoneinfo import ZoneInfo

import requests

from . import cal
from .config import STORE
from .sources import UA, log

RAW = "https://raw.githubusercontent.com/rreichel3/US-Stock-Symbols/main/{0}/{0}_full_tickers.json"
SEC_UA = {"User-Agent": "setup-scanner github.com/Zerdin-MK/setup-scanner 41898282+github-actions[bot]@users.noreply.github.com"}


def _norm(s):
    return str(s).strip().upper().replace(".", "-").replace("/", "-")


def _f(x):
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except ValueError:
        return None


def us_meta() -> dict:
    """{티커: {mc, last, sector, industry}}. 실패하면 지난번에 받은 것."""
    p = STORE / "us_meta.json"
    out = {}
    try:
        for ex in ("nasdaq", "nyse", "amex"):
            r = requests.get(RAW.format(ex), headers=UA, timeout=60)
            r.raise_for_status()
            for x in r.json():
                out[_norm(x["symbol"])] = {"mc": _f(x.get("marketCap")), "last": _f(x.get("lastsale")),
                                           "sector": x.get("sector") or "", "industry": x.get("industry") or ""}
        if len(out) < 4000:
            raise RuntimeError(f"{len(out)}종목뿐")
        STORE.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(out), encoding="utf-8")
    except Exception as e:
        log(f"  시가총액 목록 받기 실패(지난 목록 사용): {e}")
        try:
            out = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            out = {}
    return out


def next_earnings(symbols: list[str], asof: dt.date) -> dict:
    """{티커: 'YYYY-MM-DD'} 야후 예상 실적일(기준일 뒤 가장 가까운 날)."""
    out, bad = {}, 0
    try:
        import yfinance as yf
    except Exception:
        return out
    for s in symbols:
        if bad >= 6:                                   # 연달아 막히면 그만둔다
            log("  야후 실적 일정: 연속 실패로 중단")
            break
        try:
            c = yf.Ticker(s).calendar or {}
            ds = [x for x in (c.get("Earnings Date") or []) if isinstance(x, dt.date) and x > asof]
            if ds:
                out[s] = str(min(ds))
            bad = 0
        except Exception:
            bad += 1
        time.sleep(0.15)
    return out


class Sec:
    """SEC 공시로 최근 실적 발표의 첫 반영 거래일을 찾는다."""

    def __init__(self):
        self.cik, self.fail = {}, 0
        try:
            j = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA, timeout=30).json()
            self.cik = {_norm(v["ticker"]): int(v["cik_str"]) for v in j.values()}
        except Exception as e:
            log(f"  SEC 종목 목록 실패: {e}")

    def last_reaction(self, symbol: str, asof: dt.date) -> str | None:
        k = self.cik.get(symbol)
        if not k or self.fail >= 5:
            return None
        try:
            time.sleep(0.13)                           # SEC 권고: 초당 10건 이하
            r = requests.get(f"https://data.sec.gov/submissions/CIK{k:010d}.json", headers=SEC_UA, timeout=20)
            r.raise_for_status()
            f = r.json()["filings"]["recent"]
            self.fail = 0
        except Exception:
            self.fail += 1
            return None
        for form, items, acc in zip(f["form"], f["items"], f["acceptanceDateTime"]):
            if form == "8-K" and "2.02" in str(items).split(","):
                return reaction_day(acc, asof)
        return None


def reaction_day(acc: str, asof: dt.date) -> str | None:
    """접수 시각(UTC) → 첫 반영 정규장. 장중 접수는 귀속 불명확이라 None."""
    t = dt.datetime.fromisoformat(acc.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York"))
    day = t.date()
    is_sess = bool(cal.sessions("us", day, day))
    if is_sess and t.time() < dt.time(9, 30):
        g = day
    elif is_sess and t.time() < dt.time(16, 0):
        return None
    else:
        nx = cal.next_sessions("us", day, 1)
        g = nx[0] if nx else None
    return str(g) if g and g <= asof else None
