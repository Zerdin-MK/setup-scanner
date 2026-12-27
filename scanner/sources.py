# -*- coding: utf-8 -*-
"""가격 데이터 출처.

미국: 야후(기본, 백테스트와 같은 수정주가) → 실패분 KIS 해외주식 일별시세
한국: 네이버(기본, 백테스트와 같음) → 실패분 FinanceDataReader → KIS 국내주식 일별시세
지수: SPY·QQQ 야후(→KIS), 코스피·코스닥 FinanceDataReader(→야후 ^KS11·^KQ11)

KIS 는 GitHub 저장소 Secrets 에 KIS_APPKEY·KIS_APPSECRET 이 있을 때만 쓴다.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import pandas as pd
import requests

from .store import clean

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/130.0 Safari/537.36"}
RATE_WORDS = ("rate limit", "rate limited", "too many requests", "429")


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------------------
# 야후
# ---------------------------------------------------------------------------
class _YFLog(logging.Handler):
    def __init__(self):
        super().__init__(logging.ERROR)
        self.msgs = []

    def emit(self, record):
        try:
            self.msgs.append(record.getMessage())
        except Exception:
            pass


_YL = _YFLog()
_lg = logging.getLogger("yfinance")
_lg.setLevel(logging.ERROR)
_lg.addHandler(_YL)
_lg.propagate = False


def _yf_batch(symbols, start):
    import yfinance as yf
    _YL.msgs.clear()
    data = yf.download(symbols, start=start, auto_adjust=True, group_by="ticker", threads=4,
                       progress=False, timeout=30, multi_level_index=True)
    out = {}
    if data is not None and len(data):
        for s in symbols:
            try:
                sub = clean(data[s])
            except KeyError:
                continue
            if len(sub):
                out[s] = sub
    return out, list(_YL.msgs)


def yahoo(symbols: list[str], start: str, batch=80, pause=1.0, waits=(2, 5, 10)) -> tuple[dict, list]:
    """반환 (받은 것 {심볼: 표}, 못 받은 심볼). 요청 제한이면 waits 분만큼 기다리며 같은 묶음을 다시 시도."""
    got, failed = {}, []
    todo = [symbols[i:i + batch] for i in range(0, len(symbols), batch)]
    i, n_wait = 0, 0
    while i < len(todo):
        b = todo[i]
        try:
            res, msgs = _yf_batch(b, start)
            exc = ""
        except Exception as e:      # 네트워크 오류
            res, msgs, exc = {}, [], str(e)
        got.update(res)
        limited = any(w in (" ".join(msgs) + exc).lower() for w in RATE_WORDS)
        if len(res) < len(b) * 0.5 and limited:
            if n_wait >= len(waits):
                log(f"  야후 요청 제한이 계속돼 {sum(len(x) for x in todo[i:])}종목은 다른 출처로 넘깁니다.")
                for x in todo[i:]:
                    failed += [s for s in x if s not in got]
                break
            log(f"  야후 요청 제한 → {waits[n_wait]}분 대기")
            time.sleep(waits[n_wait] * 60)
            n_wait += 1
            continue
        n_wait = 0
        failed += [s for s in b if s not in res]
        i += 1
        if i % 10 == 0:
            log(f"  야후 {min(i * batch, len(symbols)):,}/{len(symbols):,}")
        time.sleep(pause)
    return got, failed


# ---------------------------------------------------------------------------
# 네이버 (한국)
# ---------------------------------------------------------------------------
def naver(code: str, count: int) -> pd.DataFrame:
    url = f"https://fchart.stock.naver.com/sise.nhn?timeframe=day&count={count}&requestType=0&symbol={code}"
    r = requests.get(url, headers=UA, timeout=20)
    items = re.findall(r'<item data="(.*?)"\s*/>', r.text)
    if not items:
        return pd.DataFrame()
    df = pd.DataFrame([x.split("|")[:6] for x in items], columns=["Date", "Open", "High", "Low", "Close", "Volume"])
    df["Date"] = pd.to_datetime(df["Date"], format="%Y%m%d", errors="coerce")
    df = df.dropna(subset=["Date"]).set_index("Date").apply(pd.to_numeric, errors="coerce")
    for c in ("Open", "High", "Low"):       # 거래 없는 날 0 → 종가
        df[c] = df[c].where(df[c] > 0, df["Close"])
    return clean(df)


def naver_many(codes: list[str], count: int, threads=8) -> tuple[dict, list]:
    got, failed = {}, []

    def one(code):
        for k in range(3):
            try:
                d = naver(code, count)
                return code, d if len(d) else None
            except Exception:
                time.sleep(1 + 2 * k)
        return code, None

    with ThreadPoolExecutor(max_workers=threads) as ex:
        futs = [ex.submit(one, c) for c in codes]
        for n, f in enumerate(as_completed(futs), 1):
            code, d = f.result()
            if d is None:
                failed.append(code)
            else:
                got[code] = d
            if n % 500 == 0:
                log(f"  네이버 {n:,}/{len(codes):,}")
    return got, failed


def fdr_daily(code: str, start: str) -> pd.DataFrame:
    import FinanceDataReader as fdr
    return clean(fdr.DataReader(code, start))


# ---------------------------------------------------------------------------
# KIS Open API (보조)
# ---------------------------------------------------------------------------
class KIS:
    BASE = "https://openapi.koreainvestment.com:9443"
    EXCD = {"NASDAQ": "NAS", "NYSE": "NYS", "NYSE American": "AMS", "NYSE Arca": "AMS"}

    def __init__(self):
        self.key = os.environ.get("KIS_APPKEY", "").strip()
        self.secret = os.environ.get("KIS_APPSECRET", "").strip()
        self.token = None
        self.last = 0.0

    @property
    def ok(self):
        return bool(self.key and self.secret)

    def _auth(self):
        if self.token:
            return True
        try:
            r = requests.post(self.BASE + "/oauth2/tokenP", timeout=20,
                              json={"grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
            self.token = r.json().get("access_token")
        except Exception as e:
            log(f"  KIS 토큰 실패: {e}")
        return bool(self.token)

    def _get(self, path, tr_id, params):
        if not self._auth():
            return None
        wait = 0.07 - (time.time() - self.last)          # 초당 약 14건 이하
        if wait > 0:
            time.sleep(wait)
        self.last = time.time()
        h = {"authorization": f"Bearer {self.token}", "appkey": self.key, "appsecret": self.secret,
             "tr_id": tr_id, "custtype": "P", "content-type": "application/json; charset=utf-8"}
        try:
            r = requests.get(self.BASE + path, headers=h, params=params, timeout=20)
            j = r.json()
            return j if j.get("rt_cd") == "0" else None
        except Exception:
            return None

    def us_daily(self, symbol: str, exchange: str) -> pd.DataFrame:
        """해외주식 기간별시세(최근 100일, 수정주가)."""
        excd = self.EXCD.get(exchange)
        if not excd:
            return pd.DataFrame()
        j = self._get("/uapi/overseas-price/v1/quotations/dailyprice", "HHDFS76240000",
                      {"AUTH": "", "EXCD": excd, "SYMB": symbol.replace("-", "/"), "GUBN": "0", "BYMD": "", "MODP": "1"})
        rows = (j or {}).get("output2") or []
        df = pd.DataFrame([{"Date": x.get("xymd"), "Open": x.get("open"), "High": x.get("high"), "Low": x.get("low"),
                            "Close": x.get("clos"), "Volume": x.get("tvol")} for x in rows if x.get("xymd")])
        if not len(df):
            return df
        df["Date"] = pd.to_datetime(df["Date"], format="%Y%m%d", errors="coerce")
        return clean(df.dropna(subset=["Date"]).set_index("Date"))

    def kr_daily(self, code: str, start: dt.date) -> pd.DataFrame:
        """국내주식 기간별시세(일봉, 수정주가, 한 번에 최대 100일)."""
        j = self._get("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100",
                      {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
                       "FID_INPUT_DATE_1": start.strftime("%Y%m%d"), "FID_INPUT_DATE_2": dt.date.today().strftime("%Y%m%d"),
                       "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"})
        rows = (j or {}).get("output2") or []
        df = pd.DataFrame([{"Date": x.get("stck_bsop_date"), "Open": x.get("stck_oprc"), "High": x.get("stck_hgpr"),
                            "Low": x.get("stck_lwpr"), "Close": x.get("stck_clpr"), "Volume": x.get("acml_vol")}
                           for x in rows if x.get("stck_bsop_date")])
        if not len(df):
            return df
        df["Date"] = pd.to_datetime(df["Date"], format="%Y%m%d", errors="coerce")
        return clean(df.dropna(subset=["Date"]).set_index("Date"))


# ---------------------------------------------------------------------------
# 종목 목록 (백테스트 download_data.py 와 같은 규칙)
# ---------------------------------------------------------------------------
EXCLUDE = re.compile(r"\bwarrants?\b|\bunits?\b|\brights?\b|\bpreferred\b|\bpfd\b|\bnotes?\s+due\b|\bdebentures?\b"
                     r"|\bsubordinated\b|\d+(\.\d+)?\s*%|\bacquisition corp", re.IGNORECASE)


def us_listing() -> pd.DataFrame:
    import io
    rows = []
    base = "https://www.nasdaqtrader.com/dynamic/SymDir/"
    for name in ("nasdaqlisted.txt", "otherlisted.txt"):
        txt = requests.get(base + name, timeout=30, headers=UA).text
        df = pd.read_csv(io.StringIO(txt), sep="|", dtype=str)
        df = df[~df.iloc[:, 0].astype(str).str.startswith("File Creation Time")]
        sym = "Symbol" if "Symbol" in df.columns else "ACT Symbol"
        df = df[(df["ETF"] == "N") & (df["Test Issue"] == "N")]
        if name.startswith("nasdaq"):
            ex = ["NASDAQ"] * len(df)
        else:
            code = {"N": "NYSE", "A": "NYSE American", "P": "NYSE Arca", "Z": "Cboe BZX", "V": "IEX"}
            ex = [code.get(str(x), str(x)) for x in df["Exchange"]]
        rows += [(str(a).strip(), str(b), c) for a, b, c in zip(df[sym], df["Security Name"], ex)]
    out = [(s.replace(".", "-").replace("/", "-"), n, e) for s, n, e in rows
           if s and s != "nan" and "$" not in s and not EXCLUDE.search(n)]
    return pd.DataFrame(out, columns=["symbol", "name", "exchange"]).drop_duplicates("symbol").reset_index(drop=True)


def kr_listing() -> pd.DataFrame:
    import FinanceDataReader as fdr
    df = fdr.StockListing("KRX")

    def mkt(row):
        mid, m = str(row.get("MarketId", "")), str(row.get("Market", ""))
        if mid == "STK" or m.startswith("KOSPI"):
            return "KOSPI"
        if mid == "KSQ" or m.startswith("KOSDAQ"):
            return "KOSDAQ"
        return ""

    df = df.copy()
    df["market"] = df.apply(mkt, axis=1)
    df["code"] = df["Code"].astype(str).str.zfill(6)
    df["name"] = df["Name"].astype(str)
    df = df[df["market"].isin(["KOSPI", "KOSDAQ"])]
    df = df[df["code"].str.endswith("0") & df["code"].str.isdigit()]
    df = df[~df["name"].str.contains("스팩|SPAC", regex=True)]
    df["yf"] = df["code"] + df["market"].map({"KOSPI": ".KS", "KOSDAQ": ".KQ"})
    df["marcap"] = pd.to_numeric(df["Marcap"], errors="coerce") if "Marcap" in df.columns else None      # 원, 수집 시점 참조값
    df["industry"] = ""
    try:                                                # 업종(테마 집중 한도 §7.2 확인용). 실패해도 목록은 그대로 쓴다
        ds = fdr.StockListing("KRX-DESC")
        col = next((c for c in ("Industry", "Sector") if c in ds.columns), None)
        if col:
            ind = dict(zip(ds["Code"].astype(str).str.zfill(6), ds[col].fillna("").astype(str)))
            df["industry"] = df["code"].map(ind).fillna("")
    except Exception as e:
        log(f"  한국 업종 목록 실패: {e}")
    return df[["code", "name", "market", "yf", "marcap", "industry"]].drop_duplicates("code").reset_index(drop=True)
