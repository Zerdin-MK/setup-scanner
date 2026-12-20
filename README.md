# 셋업 스캐너

장 마감 후 미국·한국 주식을 **스크리닝 운영 기준 v1.9** 로 판정해, 매수 검토 후보와 관찰 종목을 카드로 보여주는 웹페이지입니다.
판정은 PC 백테스트 도구의 `backtest.py` 계산(`compute`)을 고치지 않고 그대로 씁니다. 그래서 앱에 뜨는 신호가 곧 백테스트한 규칙입니다.

- 결과 페이지: https://zerdin-mk.github.io/setup-scanner/
- 미국: 한국시간 화~토 07:37 / 한국: 평일 16:13 에 GitHub Actions 가 자동 실행

## 처음 한 번 설정

1. **Pages 켜기**: Settings → Pages → Build and deployment → Source `Deploy from a branch`, Branch `main` / 폴더 `/docs` → Save
2. **비밀값(선택)**: Settings → Secrets and variables → Actions → New repository secret
   - `KIS_APPKEY`, `KIS_APPSECRET`: 야후·네이버가 막힐 때 KIS 로 보충
   - `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`: 스캔이 끝나면 요약을 텔레그램으로 받음
3. **첫 실행**: Actions → daily-scan → Run workflow → `us`, 끝나면 한 번 더 `kr`

## 폴더

| 경로 | 내용 |
| --- | --- |
| `settings.xlsx` | 규칙 설정 (PC 백테스트 도구와 같은 파일). 바꾸면 다음 스캔부터 적용 |
| `engine/` | 백테스트 도구의 `backtest.py`, `common.py` 원본 (수정 금지) |
| `scanner/update.py` | 매일 가격 갱신 (저장 이력 약 4년) |
| `scanner/scan.py` | v1.9 판정 → `docs/data/cards.json`, 날짜별 기록 `docs/data/history/` |
| `scanner/notify.py` | 텔레그램 요약 |
| `docs/` | 웹페이지 (GitHub Pages) |
| `data/seed/` | 초기 가격(2023-01 ~ 2026-12-11, PC 백테스트 데이터). 캐시가 없을 때만 사용 |
| `data/listing/` | 종목 목록 (주 1회 갱신) |

## 데이터 출처

| 시장 | 기본 | 보충 |
| --- | --- | --- |
| 미국 주식 | 야후 (수정주가, 백테스트와 같음) | KIS 해외주식 일별시세 |
| 한국 주식 | 네이버 (백테스트와 같음) | FinanceDataReader → KIS 국내주식 일별시세 |
| 지수 | SPY·QQQ 야후, 코스피·코스닥 FinanceDataReader | KIS / 야후 ^KS11·^KQ11 |
| 3대 지수 소속 | 위키백과(S&P500·나스닥100), iShares IWM 보유 종목(러셀2000) | 실패하면 예전 목록 |

- 매일 마지막 저장일 12일 전부터 다시 받아 겹치는 날 종가를 비교합니다. 제공처가 배당·액면분할로 과거 가격을 고쳤으면 예전 가격도 같은 비율로 맞춥니다.
- 스캔 대상은 백테스트·RS 분모(§3.2)와 같은 **미국 전 종목·한국 전 종목**입니다. 3대 지수 소속은 배지와 필터로만 씁니다. 한국은 v1.9 프리셋의 거래대금 하한이 그대로 적용됩니다.

## 알려진 한계

- 실적 발표 일정(§6 5거래일 이벤트)은 아직 연결하지 않았습니다. 모든 카드가 '이벤트 미확인'입니다.
- 거래일 계산은 주말만 뺍니다(휴장일 미반영). 금요일이 휴장인 주의 30주선 판정은 한 주 늦게 반영됩니다.
- RS 는 대리값입니다(§3.2). 사용자 확인 RS 를 대신하지 않습니다.
- EMA 는 저장된 이력 시작점의 영향을 아주 조금 받습니다. 두 이동평균이 거의 같은 경계 종목은 PC 백테스트와 판정이 갈릴 수 있습니다.
- 규칙 판정 결과를 보여줄 뿐 주문은 하지 않습니다.
