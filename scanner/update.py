# -*- coding: utf-8 -*-
"""매일 데이터 갱신: python -m scanner.update --market us|kr

1) 가격 저장소(캐시, 없으면 시드)를 읽고
2) 마지막 저장일 12일 전부터 오늘까지를 모든 종목에 대해 다시 받아 붙인다(수정주가 확인 포함)
3) 처음 보는 종목·겹치는 날이 없던 종목은 이력을 길게 받는다
4) 지수, 종목 목록(주 1회), 미국 지수 소속(주 1회)도 갱신
결과 요약은 data/store/_update_<시장>.json 에 남겨 스캔 결과 페이지에 출처로 표시한다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from collections import Counter

import pandas as pd

from . import enrich, membership, sources, store
from .config import INDEXES, KR_ETFS, LISTING, NEW_TICKER_DAYS, RECENT_PAD_DAYS, STORE
from .sources import log


def now_in(tz: str) -> dt.datetime:
    from zoneinfo import ZoneInfo
    return dt.datetime.now(ZoneInfo(tz)).replace(tzinfo=None)


def drop_incomplete(df: pd.DataFrame, market: str) -> pd.DataFrame:
    """장중에 돌리면 아직 끝나지 않은 오늘 일봉을 뺀다(§2 완료 정규장)."""
    if df is None or not len(df):
        return df
    now = now_in("America/New_York") if market == "us" else now_in("Asia/Seoul")
    close_t = dt.time(16, 15) if market == "us" else dt.time(15, 40)
    if df.index[-1].date() == now.date() and now.time() < close_t:
        return df.iloc[:-1]
    if df.index[-1].date() > now.date():
        return df[df.index.date <= now.date()]
    return df


def listing(market: str) -> pd.DataFrame:
    """종목 목록은 주 1회 새로 받는다. 갱신일은 data/listing/_updated.json (git 체크아웃 시각과 무관하게)."""
    p = LISTING / f"{market}.csv"
    meta_p = LISTING / "_updated.json"
    try:
        meta = json.loads(meta_p.read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    age = (dt.date.today() - dt.date.fromisoformat(meta.get(market, "2000-01-01"))).days
    if market == "kr" and p.exists() and "marcap" not in p.open(encoding="utf-8-sig").readline():
        age = 999                                        # 시가총액·업종 열이 없던 예전 목록이면 바로 새로 받음
    if age >= 7:
        try:
            new = sources.us_listing() if market == "us" else sources.kr_listing()
            if len(new) > (3000 if market == "us" else 1500):
                new.to_csv(p, index=False, encoding="utf-8-sig")
                meta[market] = dt.date.today().isoformat()
                meta_p.write_text(json.dumps(meta), encoding="utf-8")
                log(f"종목 목록 갱신: {len(new):,}개")
        except Exception as e:
            log(f"종목 목록 갱신 실패(예전 목록 사용): {e}")
    return pd.read_csv(p, dtype=str, encoding="utf-8-sig")


def update_indexes(market: str, start: str, kis):
    for name in INDEXES[market]:
        old = store.load_index(name)
        new = pd.DataFrame()
        try:
            if market == "us":
                got, _ = sources.yahoo([name], start, batch=5, waits=(1,))
                new = got.get(name, pd.DataFrame())
                if not len(new) and kis.ok:
                    new = kis.us_daily(name, "NYSE Arca" if name == "SPY" else "NASDAQ")
            else:
                try:
                    new = sources.fdr_daily(name, start)
                except Exception:
                    new = pd.DataFrame()
                if not len(new):
                    got, _ = sources.yahoo(["^" + name], start, batch=5, waits=(1,))
                    new = got.get("^" + name, pd.DataFrame())
        except Exception as e:
            log(f"  지수 {name} 받기 실패: {e}")
        new = drop_incomplete(store.clean(new), market)
        merged, _ = store.merge(old, new)
        store.save_index(name, merged)
        log(f"  지수 {name}: 마지막 {merged.index[-1].date() if len(merged) else '없음'}")
    if market == "kr":                                   # §8 지정 ETF
        for code in KR_ETFS:
            try:
                d = sources.naver(code, 600)
                if not len(d):
                    d = sources.fdr_daily(code, start)
            except Exception:
                d = pd.DataFrame()
            d = drop_incomplete(store.clean(d), market)
            if len(d):
                store.save_index(code, d)
            log(f"  ETF {code}: {len(d)}일")
    else:                                                # 표시용 환율
        got, _ = sources.yahoo(["KRW=X"], start, batch=1, waits=(1,))
        d = got.get("KRW=X", pd.DataFrame())
        if len(d):
            store.save_index("USDKRW", d)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "kr"], required=True)
    args = ap.parse_args()
    m = args.market
    t0 = time.time()
    kis = sources.KIS()

    frames, origin = store.load(m)
    log(f"[{m}] 저장소 읽기: {len(frames):,}종목 ({origin})")
    lst = listing(m)
    keys = lst["symbol" if m == "us" else "code"].astype(str).tolist()
    if m == "kr":
        keys = [k.zfill(6) for k in keys]
    last = max((df.index[-1] for df in frames.values() if len(df)), default=pd.Timestamp("2000-01-01"))
    start_recent = (last - pd.Timedelta(days=RECENT_PAD_DAYS)).date()
    start_long = dt.date.today() - dt.timedelta(days=NEW_TICKER_DAYS)
    fresh = [k for k in keys if k in frames and len(frames[k])]
    new_keys = [k for k in keys if k not in fresh]
    log(f"  최근 받기 {len(fresh):,}종목 ({start_recent}~), 새 종목 {len(new_keys):,}")

    if m == "us":                                      # 가격을 대량으로 받기 전에(뒤에는 야후가 일정 조회를 막는다)
        enrich.fetch_calendar(dt.date.today())

    src = Counter()
    got_all: dict[str, pd.DataFrame] = {}

    def fetch(ks, start: dt.date):
        if not ks:
            return
        if m == "us":
            got, failed = sources.yahoo(ks, start.isoformat())
            src["야후"] += len(got)
            if failed and kis.ok:
                exch = dict(zip(lst["symbol"], lst["exchange"]))
                for k in failed:
                    d = kis.us_daily(k, exch.get(k, ""))
                    if len(d):
                        got[k] = d[d.index >= pd.Timestamp(start)]
                        src["KIS"] += 1
            src["실패"] += len([k for k in ks if k not in got])
        else:
            count = max(20, (dt.date.today() - start).days * 5 // 7 + 10)
            got, failed = sources.naver_many(ks, count)
            src["네이버"] += len(got)
            still = []
            for k in failed:
                try:
                    d = sources.fdr_daily(k, start.isoformat())
                except Exception:
                    d = pd.DataFrame()
                if len(d):
                    got[k] = d
                    src["FinanceDataReader"] += 1
                else:
                    still.append(k)
            if still and kis.ok:
                for k in still:
                    d = kis.kr_daily(k, max(start, dt.date.today() - dt.timedelta(days=140)))
                    if len(d):
                        got[k] = d
                        src["KIS"] += 1
            src["실패"] += len([k for k in ks if k not in got])
        got_all.update(got)

    fetch(fresh, start_recent)
    notes = Counter()
    gap = []
    for k, d in list(got_all.items()):
        d = drop_incomplete(d, m)
        merged, note = store.merge(frames.get(k), d)
        if note == "gap":
            gap.append(k)
        else:
            frames[k] = merged
        if note:
            notes[note] += 1
    got_all.clear()
    fetch(new_keys + gap, start_long)                  # 새 종목·이어 붙일 수 없는 종목은 길게 다시
    for k, d in got_all.items():
        frames[k] = drop_incomplete(store.clean(d), m)
    store.save(m, frames)

    update_indexes(m, (dt.date.today() - dt.timedelta(days=NEW_TICKER_DAYS)).isoformat(), kis)
    mem_info = {}
    if m == "us":
        mem = membership.refresh()
        mem_info = {k: len(mem.get(k, [])) for k in ("SP500", "NDX100", "R2000")} | {"errors": mem.get("errors", {})}

    last_new = max((df.index[-1] for df in frames.values() if len(df)), default=None)
    n_last = sum(1 for df in frames.values() if len(df) and df.index[-1] == last_new)
    rep = {"market": m, "finished": dt.datetime.utcnow().isoformat(timespec="seconds") + "Z", "origin": origin,
           "last_date": str(last_new.date()) if last_new is not None else None, "n_on_last_date": n_last,
           "n_total": len(frames), "sources": dict(src), "price_fixes": dict(notes),
           "kis": kis.ok, "membership": mem_info, "minutes": round((time.time() - t0) / 60, 1)}
    (STORE / f"_update_{m}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    log(json.dumps(rep, ensure_ascii=False))
    if n_last < len(keys) * 0.5:
        log("※ 최신 일봉을 받은 종목이 절반이 안 됩니다. 데이터 출처를 확인하세요.")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
