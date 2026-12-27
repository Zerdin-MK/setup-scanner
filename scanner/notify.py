# -*- coding: utf-8 -*-
"""텔레그램 요약 알림: python -m scanner.notify --market us|kr
저장소 Secrets 에 TELEGRAM_TOKEN·TELEGRAM_CHAT_ID 가 없거나 새 완료장이 없으면 아무것도 하지 않는다."""
from __future__ import annotations

import argparse
import json
import os
import sys

import requests

from .config import CARDS, PAGES_URL, STORE


def _px(v, m):
    return f"{v:,.0f}" if m == "kr" else f"{v:,.2f}" if v >= 1 else f"{v:,.4f}"


def message(d: dict, m: str) -> str:
    MK = "US" if m == "us" else "KR"
    subs = ("US",) if m == "us" else ("KOSPI", "KOSDAQ")
    name = {"US": "미국", "KOSPI": "코스피", "KOSDAQ": "코스닥"}
    cards = [c for c in d["cards"] if c["market"] == MK]
    wait = [c for c in cards if c["status"] == "대기"]
    reg = " · ".join(f"{name[s]} {d['regime'][s]['label']}({d['regime'][s]['ratio']:g}%)" for s in subs if s in d["regime"])
    lines = [f"[셋업 스캐너 v2.1] {'미국' if m == 'us' else '한국'} {d['asof'].get(MK, '')} 종가",
             f"시장환경: {reg}", f"확인 대기 {len(wait)} · 보류 {len(cards) - len(wait)}"]
    for c in [c for c in wait if c["rank"]][:6]:
        lines.append(f"{'공동 ' if c.get('tie', 1) > 1 else ''}{c['rank']}위 {c['code']} {c['name'][:14]} · 매수 기준 {_px(c['trigger'], m)} · "
                     f"상한 {_px(c['cap'], m)} · 손절 {_px(c['stop'], m)} (−{c['d']:.1f}%)")
    pull = [c["code"] for c in cards if c["obs"].get("zone") == "0~1" and c["obs"].get("contr")]
    if pull:
        lines.append("눌림 우선 관찰: " + ", ".join(pull[:8]))
    if wait:
        lines.append("RS·실적·구조를 확인해야 매수 검토로 올라갑니다.")
    lines.append(PAGES_URL)
    return "\n".join(lines)[:4000]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--market", choices=["us", "kr"], required=True)
    m = ap.parse_args().market
    token, chat = os.environ.get("TELEGRAM_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat:
        print("텔레그램 설정 없음 → 건너뜀")
        return 0
    try:
        if not json.loads((STORE / f"_scan_{m}.json").read_text(encoding="utf-8"))["new"]:
            print("새 완료장 없음 → 알림 건너뜀")
            return 0
    except Exception:
        pass
    text = message(json.loads(CARDS.read_text(encoding="utf-8")), m)
    try:
        r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", data={"chat_id": chat, "text": text}, timeout=20)
        print("텔레그램:", r.status_code)
    except Exception as e:
        print("텔레그램 실패:", type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
