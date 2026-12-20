# -*- coding: utf-8 -*-
"""가격 저장소: 시장별 parquet 하나(Date, Open, High, Low, Close, Volume, key).

- 캐시(data/store)가 있으면 그것을, 없으면 저장소에 커밋된 시드(data/seed)를 읽는다.
- 새로 받은 최근 일봉을 붙일 때 겹치는 날의 종가를 비교해, 데이터 제공처가 과거 가격을
  수정(배당·액면분할)했으면 예전 가격도 같은 비율로 맞춘다.
"""
from __future__ import annotations

import datetime as dt

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from .config import KEEP_DAYS, SEED, STORE

COLS = ["Open", "High", "Low", "Close", "Volume"]


def clean(df: pd.DataFrame | None) -> pd.DataFrame:
    """열 이름 통일, 날짜 인덱스, 이상한 값 제거 (백테스트 download_data.clean 과 같은 규칙)."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=COLS)
    df = df.rename(columns={c: str(c).strip().title() for c in df.columns})
    if not all(c in df.columns for c in COLS):
        return pd.DataFrame(columns=COLS)
    df = df[COLS].copy()
    idx = pd.to_datetime(df.index)
    if getattr(idx, "tz", None) is not None:
        idx = idx.tz_localize(None)
    df.index = pd.DatetimeIndex(idx).normalize().as_unit("ns")
    df.index.name = "Date"
    df = df.apply(pd.to_numeric, errors="coerce").dropna(subset=["Open", "High", "Low", "Close"])
    df["Volume"] = df["Volume"].fillna(0)
    df = df[(df["Close"] > 0) & (df["High"] >= df["Low"])]
    df = df[~df.index.duplicated(keep="last")].sort_index()
    return df.astype("float64")


def _read(paths) -> dict[str, pd.DataFrame]:
    frames = []
    for p in paths:
        frames.append(pd.read_parquet(p))
    if not frames:
        return {}
    big = pd.concat(frames, ignore_index=True)
    big["Date"] = pd.to_datetime(big["Date"])
    out = {}
    for key, g in big.groupby("key", observed=True, sort=True):
        g = g.drop(columns="key").set_index("Date")
        out[str(key)] = clean(g)
    return out


def load(market: str) -> tuple[dict[str, pd.DataFrame], str]:
    p = STORE / f"{market}.parquet"
    if p.exists():
        return _read([p]), "cache"
    seeds = sorted(SEED.glob(f"{market}*.parquet"))
    return _read(seeds), "seed"


def save(market: str, frames: dict[str, pd.DataFrame]):
    STORE.mkdir(parents=True, exist_ok=True)
    cut = pd.Timestamp(dt.date.today() - dt.timedelta(days=KEEP_DAYS))
    parts = []
    for key, df in frames.items():
        df = df[df.index >= cut]
        if len(df):
            d = df.reset_index()
            d["key"] = key
            parts.append(d)
    big = pd.concat(parts, ignore_index=True)
    for c in COLS:
        big[c] = big[c].astype("float32")
    t = pa.Table.from_pandas(big[["Date"] + COLS + ["key"]], preserve_index=False)
    t = t.set_column(0, "Date", t.column("Date").cast(pa.date32()))
    tmp = STORE / f"{market}.parquet.tmp"
    pq.write_table(t, tmp, compression="zstd", use_dictionary=["key"])
    tmp.replace(STORE / f"{market}.parquet")


def merge(old: pd.DataFrame | None, new: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    """old 뒤에 new 를 붙인다. 반환 (합친 표, 메모). 메모: '' / 'adjusted' / 'split' / 'gap' / 'new'."""
    new = clean(new)
    if old is None or len(old) == 0:
        return new, "new"
    if len(new) == 0:
        return old, ""
    note = ""
    common = old.index.intersection(new.index)
    if len(common):
        d0 = common[0]
        r = float(new.at[d0, "Close"]) / float(old.at[d0, "Close"])
        if np.isfinite(r) and abs(r - 1) > 0.002:            # 제공처가 과거 가격을 수정함 → 예전 가격도 맞춤
            old = old.copy()
            for c in ("Open", "High", "Low", "Close"):
                old[c] = old[c] * r
            if abs(r - 1) > 0.2:                              # 액면분할·병합이면 거래량도 반대로
                old["Volume"] = old["Volume"] / r
                note = "split"
            else:
                note = "adjusted"
    elif new.index[0] > old.index[-1]:
        note = "gap"                                          # 겹치는 날이 없어 수정 여부를 확인 못 함
    out = pd.concat([old[old.index < new.index[0]], new])
    return out[~out.index.duplicated(keep="last")].sort_index(), note


def load_index(name: str) -> pd.DataFrame | None:
    for p in (STORE / "index" / f"{name}.parquet", SEED / "index" / f"{name}.parquet"):
        if p.exists():
            d = pd.read_parquet(p)
            return clean(d)
    return None


def save_index(name: str, df: pd.DataFrame):
    (STORE / "index").mkdir(parents=True, exist_ok=True)
    clean(df).to_parquet(STORE / "index" / f"{name}.parquet")
