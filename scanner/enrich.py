# -*- coding: utf-8 -*-
"""가격 밖의 참고 자료: 시가총액·업종(§4·§7.2), 실적 일정(§6), 공식 실적 발표일(§5.3 ③).

- 미국 시가총액·업종: 나스닥 스크리너를 매일 모아 두는 공개 저장소(rreichel3/US-Stock-Symbols). 수집 시점 참조값이라
  최신 종가 비율로 맞춰 쓴다.
- 한국 시가총액·업종: 종목 목록(data/listing/kr.csv, FinanceDataReader)에 함께 저장된 값.
- 다음 실적일·지난 발표 시각: 야후 시장 전체 일정표. 회사가 확정한 자료가 아니라 '예상'·'비공식'으로만 표시하고,
  §5.3 ③ 과 AVWAP 앵커에는 쓰지 않는다.
- 공식 실적 발표일: SEC 8-K 2.02 항목(공식 공시)의 접수 시각. 개장 전이면 당일, 마감 뒤면 다음 거래일이 첫 반영일.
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
SEC_UA = {"User-Agent": "setup-scanner (personal research; https://github.com/Zerdin-MK/setup-scanner)"}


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


EARN = STORE / "earn_us.json"


def fetch_calendar(today: dt.date, ahead=13, back=14) -> dict:
    """야후 시장 전체 실적 일정표를 주 단위로 받아 저장한다. 가격을 대량으로 받은 뒤에는 야후가 인증을 제한하므로 그 전에 부른다.
    {"fetched": 받은 날, "from"/"to": 빠짐없이 받은 범위, "next": {티커: 예상일}, "last": {티커: 발표 시각(UTC)}}"""
    import yfinance as yf
    nxt, last, lo, hi = {}, {}, today, today

    def week(a, b):
        rows, off = [], 0
        while off < 3000:
            x = yf.Calendars(start=str(a), end=str(b)).get_earnings_calendar(filter_most_active=False, limit=100, offset=off)
            if x is None or not len(x):
                break
            rows += [(_norm(k), t) for k, t in zip(x.index, x["Event Start Date"])]
            if len(x) < 100:
                break
            off += 100
            time.sleep(0.1)
        return rows

    old = load_calendar()
    try:
        for w in range(ahead):
            a = today + dt.timedelta(7 * w)
            for k, t in week(a, a + dt.timedelta(7)):
                d = str(t)[:10]
                if d >= str(today):
                    nxt[k] = min(nxt.get(k, d), d)
            hi = a + dt.timedelta(6)
        for w in range(1, back + 1):
            a = today - dt.timedelta(7 * w)
            for k, t in week(a, a + dt.timedelta(7)):
                t = str(t)[:16]
                if t[:10] <= str(today):
                    last[k] = max(last.get(k, t), t)
            lo = a
    except Exception as e:
        log(f"  야후 실적 일정표: {type(e).__name__} {str(e)[:100]} ({lo}~{hi} 까지만 받음)")
    if hi == today or len(nxt) < 200:                  # 거의 못 받았으면 지난 일정표를 그대로 쓴다
        log("  야후 실적 일정표 갱신 실패: 지난 일정표 유지")
        return old
    out = {"fetched": str(today), "from": str(lo), "to": str(hi), "next": nxt, "last": last or old.get("last", {})}
    EARN.write_text(json.dumps(out), encoding="utf-8")
    log(f"  야후 실적 일정표: 예정 {len(nxt):,} · 지난 발표 {len(last):,} ({lo}~{hi})")
    return out


def load_calendar() -> dict:
    try:
        return json.loads(EARN.read_text(encoding="utf-8"))
    except Exception:
        return {}


def yahoo_last(t: str) -> list:
    """야후 발표 시각(UTC 'YYYY-MM-DD HH:MM') → [현지 날짜, 장전|장중|장후]."""
    x = dt.datetime.fromisoformat(t).replace(tzinfo=dt.timezone.utc).astimezone(ZoneInfo("America/New_York"))
    return [str(x.date()), "장전" if x.time() < dt.time(9, 30) else "장중" if x.time() < dt.time(16, 0) else "장후"]


class Sec:
    """SEC 공시로 최근 실적 발표의 첫 반영 거래일을 찾는다."""

    def __init__(self):
        self.cik, self.fail = {}, 0
        try:
            r = requests.get("https://www.sec.gov/files/company_tickers.json", headers=SEC_UA, timeout=30)
            if r.status_code != 200:                   # GitHub 서버 접속은 SEC 가 막는 때가 많다. 우회하지 않고 미확인으로 둔다
                raise RuntimeError(f"SEC 접속 제한(HTTP {r.status_code})")
            j = r.json()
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
