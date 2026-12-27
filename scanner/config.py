# -*- coding: utf-8 -*-
"""경로와 공통 상수."""
from __future__ import annotations

import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE_DIR = ROOT / "engine"
SETTINGS = ROOT / "settings.xlsx"

DATA = ROOT / "data"
SEED = DATA / "seed"                 # 저장소에 들어 있는 초기 가격(2023-01~). 캐시가 없을 때만 씀
STORE = DATA / "store"               # 매일 갱신되는 가격 저장소 (GitHub Actions 캐시에 보관, git 에는 안 올림)
LISTING = DATA / "listing"           # 종목 목록 CSV (주 1회 갱신해 커밋)
MEMBERSHIP = DATA / "membership.json"  # S&P500·나스닥100·러셀2000 소속 (주 1회 갱신)

DOCS = ROOT / "docs"                 # GitHub Pages 루트
CARDS = DOCS / "data" / "cards.json"
QUOTES = DOCS / "data"                # quotes_us.json, quotes_kr.json (보유 점검용 종가·EMA10)
HISTORY = DOCS / "data" / "history"

KEEP_DAYS = 1500                     # 저장소에 남길 이력(달력 일). EMA200 초깃값 영향이 사라지도록 약 4년
RECENT_PAD_DAYS = 12                 # 매일 받을 때 마지막 저장일보다 이만큼 앞부터 다시 받음(수정주가 확인용)
NEW_TICKER_DAYS = 800                # 새로 생긴 종목은 이만큼 이력을 받음

MARKETS = ("us", "kr")
INDEXES = {"us": ["SPY", "QQQ", "IWM", "SOXX"], "kr": ["KS11", "KQ11"]}
KR_ETFS = {"0162Y0": "TIME 코스닥액티브", "0163Y0": "KoAct 코스닥액티브", "0166N0": "PLUS 코스닥150액티브"}   # §8
US_ETFS = {"QQQ": "Invesco QQQ", "SOXX": "iShares Semiconductor ETF"}
PAGES_URL = "https://zerdin-mk.github.io/setup-scanner/"


def today_kst() -> dt.date:
    return (dt.datetime.utcnow() + dt.timedelta(hours=9)).date()
