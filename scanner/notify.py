# -*- coding: utf-8 -*-
"""텔레그램 요약 알림: python -m scanner.notify --market us|kr
저장소 Secrets 에 TELEGRAM_TOKEN·TELEGRAM_CHAT_ID 가 없으면 아무것도 하지 않는다."""
from __future__ import annotations

import argparse
import json
import os
import sys

import requests

from .config import CARDS, PAGES_URL


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "kr"], required=True)
    m = ap.parse_args().market
    token, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("텔레그램 설정 없음 → 건너뜀")
        return 0
    d = json.loads(CARDS.read_text(encoding="utf-8"))
    MK = "US" if m == "us" else "KR"
    subs = ("US",) if m == "us" else ("KOSPI", "KOSDAQ")
    name = {"US": "미국", "KOSPI": "코스피", "KOSDAQ": "코스닥"}
    cards = [c for c in d["cards"] if c["market"] == MK]
    sig = [c for c in cards if c["status"] == "신호"]
    obs = [c for c in cards if c["status"] != "신호"]
    reg = " · ".join(f"{name[s]} {d['regime'][s]['label']}({d['regime'][s]['ratio']:g}%)" for s in subs if s in d["regime"])
    lines = [f"[셋업 스캐너] {'미국' if m == 'us' else '한국'} {d['asof'].get(MK, '')} 종가",
             f"시장환경: {reg}", f"신호 {len(sig)} · 관찰 {len(obs)}"]
    for c in sig[:5]:
        lines.append(f"{c['rank'] or '-'}위 {c['code']} {c['name'][:14]} 진입 {c['entry']:,} 손절 {c['stop']:,} (−{c['stop_pct']}%) RS {c['rs']:.0f}")
    if not sig and obs:
        lines.append("관찰 상위: " + ", ".join(c["code"] for c in obs[:6]))
    lines.append(PAGES_URL)
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          data={"chat_id": chat, "text": "\n".join(lines)[:4000]}, timeout=20)
        print("텔레그램:", r.status_code)
    except Exception as e:
        print("텔레그램 실패:", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
