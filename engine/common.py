# -*- coding: utf-8 -*-
"""
공통 모듈: 설정 엑셀(settings.xlsx) 정의·읽기·생성, 폴더 경로.

설정 항목을 추가/수정하려면 아래 BASIC_SPEC, RULE_SPEC, PRESET_SPEC 만 고치면 된다.
(엑셀 기본값과 읽기 로직이 모두 이 목록을 기준으로 동작)
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA_DIR = BASE / "data"
RESULT_DIR = BASE / "results"
SETTINGS_PATH = BASE / "settings.xlsx"

# ---------------------------------------------------------------------------
# 1) 기본설정 시트: (항목, 기본값, 종류, 선택지, 설명)
#    종류: date / num / int / ox / choice
# ---------------------------------------------------------------------------
BASIC_SPEC = [
    ("시작일", dt.date(2018, 1, 1), "date", None,
     "백테스트 시작일. 데이터는 이보다 약 14개월 앞부터 자동으로 받는다."),
    ("종료일", None, "date", None,
     "비워 두면 받은 데이터의 마지막 날까지."),
    ("시장", "둘다", "choice", ["둘다", "미국", "한국"],
     "백테스트할 시장."),
    ("원달러 환율", 1400, "num", None,
     "한국 종목 거래대금을 달러로 바꿀 때 쓰는 고정 환율(문서 §4: 명시한 환율로 환산)."),
    ("거래당 위험 한도(원)", 250000, "num", None,
     "§7.2. 손절 시 잃는 금액. 투입 금액 = min(투입 상한, 이 값 × 시장환경 비율 ÷ 손절 거리)."),
    ("투입 상한(원)", 10000000, "num", None,
     "§7.2. 한 종목 최대 투입 금액."),
    ("왕복 비용(%)", 0.25, "num", None,
     "매수+매도 수수료·세금·슬리피지 합. 모든 거래 수익률에서 뺀다."),
    ("진입 방식", "피벗 돌파", "choice", ["피벗 돌파", "전일 고가 돌파", "다음날 시가", "종가 돌파 확인"],
     "피벗 돌파: 신호일 다음 날부터 N일 최고가 위 매수 스톱(§7.4 B). "
     "전일 고가 돌파: 직전 일봉 고가 위 매수 스톱(§5 P 일봉형). "
     "다음날 시가: 신호 다음 날 시가 매수(지난번 백테스트 방식). "
     "종가 돌파 확인: 신호일 종가가 피벗 돌파 + 거래량 확인된 경우만 다음 날 시가 매수."),
    ("피벗 기간(거래일)", 20, "int", None,
     "최근 N거래일 최고가를 피벗(돌파 기준선)으로 본다. 원래는 LLM이 베이스를 보고 정하던 값의 기계식 대용."),
    ("주문 유효 기간(거래일)", 3, "int", None,
     "§7.4 유효 기간 1~3거래일. 그 안에 트리거에 닿지 않으면 주문 취소."),
    ("추격 한도(%)", 5, "num", None,
     "§5·§7.4. 체결가가 트리거(피벗)보다 이 % 넘게 높으면 매수하지 않음(너무 올라 재수축 대기)."),
    ("종가 돌파 거래량 배수", 1.4, "num", None,
     "§5 B. '종가 돌파 확인' 방식에서만 사용: 신호일 거래량 ≥ 50일 평균 × 이 값."),
    ("손절 기준 기간(거래일)", 10, "int", None,
     "구조적 손절 S의 기계식 대용: 신호일까지 최근 N거래일 최저가."),
    ("최대 보유(거래일)", 60, "int", None,
     "§7.3 ④. 진입일 포함 N거래일째 종가에 매도."),
    ("추세 이탈 확인 일수", 1, "int", None,
     "종가가 추세 이탈 EMA 아래로 이 일수만큼 연속 마감하면 다음 날 시가에 매도. 1 = v1.8 규칙(하루만 깨져도 매도)."),
    ("모델 A 익절(%)", None, "num", None,
     "비워 두면 익절 없음(v1.8). 숫자를 넣으면 진입가 대비 그만큼 오르면 전량 매도(승률은 오르지만 큰 수익이 잘림)."),
    ("부분 매도 일수", 0, "int", None,
     "0 = 사용 안 함(v1.8). 5 면 진입 5거래일째 종가가 진입가보다 높을 때 절반 매도하고 손절선을 진입가로 올림(쿨라매기식)."),
    ("부분 매도 시점", "다음 날 시가", "choice", ["다음 날 시가", "그날 종가"],
     "부분 매도 일수를 쓸 때: 그 날 종가로 판단하고 다음 날 시가에 팔지(실전용), 그 날 종가에 팔지."),
    ("본전 이동(R)", 2, "num", None,
     "§7.3 ②. 종가가 진입가 + 이 값×R 이상이면 다음 날부터 손절선을 진입가로."),
    ("추세 이탈 EMA", 21, "int", None,
     "§7.3 ③. 종가가 이 EMA 아래로 마감하면 다음 날 시가에 전량 매도."),
    ("모델B 절반 매도(R)", 3, "num", None,
     "§9.1 모델 B. 이 R에 닿으면 절반 매도, 나머지는 모델 A 규칙."),
    ("고정 손절(%)", 10, "num", None,
     "비교용 고정 모델: −10%/+20%."),
    ("고정 익절(%)", 20, "num", None,
     "비교용 고정 모델."),
    ("시장환경 사용", "O", "ox", None,
     "§6. X면 시장환경과 무관하게 항상 100% 비중으로 진입."),
    ("시장환경 비율 - 우호(%)", 100, "num", None, "§6 신규 위험 비율. 0이면 그 환경에서는 진입하지 않음."),
    ("시장환경 비율 - 혼조(%)", 50, "num", None, ""),
    ("시장환경 비율 - 불리(%)", 50, "num", None, "v1.8 시험 적용값 50%. v1.7은 0%."),
    ("시장환경 비율 - 미확인(%)", 50, "num", None, "지수 자료가 없는 날."),
    ("시장환경 이동평균(일)", 50, "int", None, "§6. 지수 종가 > SMA, SMA가 N일 전보다 높으면 우호."),
    ("시장환경 기울기 비교(거래일)", 10, "int", None, "§6. SMA를 몇 거래일 전과 비교할지."),
    ("FTD 사용", "X", "ox", None,
     "O면 시장환경이 '불리'로 바뀐 뒤 지수에 FTD(바닥 확인일)가 나왔을 때, 우호로 바뀌기 전까지 신규 위험 비율을 "
     "'FTD 후 비율' 이상으로 올린다. X면 지금과 똑같다."),
    ("FTD 후 비율(%)", 50, "num", None,
     "FTD가 살아 있는 동안 불리·혼조 구간에 쓰는 최소 신규 위험 비율."),
    ("FTD 상승률 하한(%)", 1.25, "num", None,
     "FTD 날 지수 종가가 전날보다 이 % 이상 올라야 한다(거래량도 전날보다 많아야 함)."),
    ("FTD 최소 랠리 일수", 4, "int", None,
     "저점 뒤 첫 상승 마감일을 1일째로 세어, 이 일수 이상인 날부터 FTD로 인정(오닐 기준 4일째)."),
    ("FTD 유효 기간(거래일)", 25, "int", None,
     "FTD 다음 이 기간 안에 우호로 바뀌지 않으면 효과를 끝낸다. 그 전에 지수가 랠리 저점을 깨면 바로 끝(실패한 FTD)."),
    ("하루 상위 N개", 5, "int", None,
     "매일 신호 종목을 '상위 N 정렬 기준' 순으로 정렬해 상위 N개만 주문(관찰 순위 1~5위 대응)."),
    ("상위 N 정렬 기준", "RS", "choice", ["RS", "RS→VCP", "VCP→RS"],
     "RS: RS 대리값, 동점이면 가점 태그 수(지금 방식). RS→VCP: RS 동점이면 VCP 점수. "
     "VCP→RS: VCP 점수가 높은 순, 같으면 RS."),
    ("상위 N 순위 범위", "통합", "choice", ["통합", "시장별"],
     "통합: 미국·한국을 같은 날짜끼리 한 줄로 순위. 시장별: 시장마다 상위 N개."),
    ("RS 분모 최소 거래대금($)", 1000000, "num", None,
     "§3.2 RS 대리값 분모(최소 유동성 통과 종목) 기준: 20일 평균 하루 거래대금."),
    ("기준선 계산", "O", "ox", None,
     "§9.1 기준선: 추세 자격(T 규칙)만 통과한 전체 종목, 다음 날 시가 진입, 직전 10일 최저가 손절(최대 10%)."),
    ("VCP 베이스 최대 기간(거래일)", 60, "int", None,
     "VCP 점수(규칙 V1): 최근 이 거래일 안의 최고가를 베이스 시작(고점)으로 본다."),
    ("VCP 수축 인식 폭(%)", 3, "num", None,
     "VCP 점수: 고점·저점에서 이 % 이상 되돌려야 새 수축(조정)으로 센다. 이보다 작은 흔들림은 무시."),
    ("VCP 마지막 수축 상한(%)", 10, "num", None,
     "VCP 점수 ②: 마지막 수축 깊이가 이 % 이하이면 1점."),
    ("VCP 최대 조정 상한(%)", 35, "num", None,
     "VCP 점수 ⑤: 베이스 고점에서 가장 깊게 빠진 폭이 이 % 이하이고 베이스가 15거래일(3주) 이상이면 1점."),
    ("VCP 고점 근접(%)", 10, "num", None,
     "VCP 점수 ④: 종가가 베이스 고점에서 이 % 이내이면 1점."),
    ("규칙 기여도 분석", "O", "ox", None,
     "규칙을 하나씩 끄거나(켜진 규칙) 켜서(꺼진 규칙) 결과가 어떻게 바뀌는지 계산. 시간이 더 걸림."),
    ("거래 목록 최대 행 수", 50000, "int", None,
     "결과 엑셀에 넣을 거래 목록 최대 행 수(전체는 CSV로 따로 저장)."),
]

# ---------------------------------------------------------------------------
# 2) 추세·셋업 규칙 시트: (ID, 단계, 규칙, 기본 사용, 기본 값, 설명)
#    값이 None 이면 숫자 없이 켜고 끄기만 하는 규칙
# ---------------------------------------------------------------------------
RULE_SPEC = [
    ("T1", "추세", "정배열: 종가 > SMA50 > SMA150 > SMA200", True, None,
     "§3.1 미너비니 원전."),
    ("T2", "추세", "200일선 상승: SMA200 > N거래일 전 SMA200", True, 21,
     "값 = N. 원전 최소 1개월(21거래일)."),
    ("T3", "추세", "200일선 장기 상승: SMA200 > N거래일 전 SMA200", False, 84,
     "v1.8에서는 가점 태그. O로 바꾸면 필수 조건이 된다."),
    ("T4", "추세", "52주 저점 대비: 종가 ≥ 52주 저가 × 값", True, 1.25,
     "사용자 값 1.25 (원전 1.30)."),
    ("T5", "추세", "52주 고점 대비: 종가 ≥ 52주 고가 × 값", True, 0.75,
     "원전."),
    ("T6", "추세", "30주선 몸통: min(완료 주봉 시가, 종가) > SMA30W", True, None,
     "§3.3. 선에 닿으면 미달."),
    ("T7", "추세", "30주선 기울기: SMA30W ≥ N주 전 SMA30W", True, 4,
     "§3.3. 값 = N."),
    ("T8", "추세", "RS 대리 백분위 ≥ 값", True, 70,
     "§3.2 식 0.4×ROC63 + 0.2×(ROC126+ROC189+ROC252), 시장별 1~99. "
     "실전에서는 사용자가 확인한 RS를 쓰지만 백테스트에서는 이 값으로 대신한다."),
    ("T9", "추세", "Mansfield RS > 값", False, 0,
     "§3.2 지수 대비 상대강도(미국 SPY, 한국 소속 지수). v1.8에서는 태그."),
    ("P0", "모멘텀", "모멘텀 프리셋 M1·M2·M3 중 하나 이상 충족", True, None,
     "§4. 세부 기준은 '모멘텀 프리셋' 시트에서 고친다."),
    ("S1", "셋업", "변동성 수축: ATR10 ÷ ATR50 < 값", False, 1.0,
     "VCP 근사(제안 규칙)."),
    ("S2", "셋업", "거래량 수축: 5일 평균 ÷ 20일 평균 거래량 < 값", False, 1.0,
     "§5 P 보조 기준과 같은 계산(제안 규칙)."),
    ("S3", "셋업", "과열 제외: 종가가 SMA50보다 값% 이하로만 위", False, 25,
     "50일선에서 너무 멀리 오른 종목 제외(제안 규칙)."),
    ("V1", "셋업", "VCP 점수 ≥ 값 (0~5점)", False, 4,
     "각 1점: ①수축 2번 이상, 첫 수축이 가장 깊고 마지막 수축이 가장 얕음 ②마지막 수축이 얕음 ③마지막 수축 동안 거래량이 50일 평균보다 적음 "
     "④종가가 베이스 고점 근처 ⑤베이스 3주 이상, 최대 조정이 너무 깊지 않음. 세부 값은 기본설정 'VCP' 항목."),
    ("X1", "실행", "2R 저항 여유: 52주 고가까지 ≥ 값 × R (신고가 영역이면 통과)", True, 2,
     "§6. 저항을 52주 고가로 근사."),
    ("X2", "실행", "최소 손절 거리: 손절 거리 ≥ ADR14 × 값", False, 1.5,
     "손절이 하루 변동폭 안에 있어 쉽게 털리는 거래 제외(제안 규칙)."),
    ("X3", "실행", "최대 손절 거리: 손절 거리 ≤ 값%", False, 10,
     "v1.7 규칙(10% 초과 진입 제외). v1.8은 X(끔)."),
    ("X4", "실행", "ADR14 상한: ADR14 ≤ 값%", False, 10,
     "하루 변동폭이 너무 큰 종목 제외(제안 규칙)."),
]

# ---------------------------------------------------------------------------
# 3) 모멘텀 프리셋 시트: (항목, M1, M2, M3, 설명). 빈칸 = 적용 안 함
# ---------------------------------------------------------------------------
PRESET_SPEC = [
    ("사용", "O", "O", "O", "X로 바꾸면 그 프리셋은 판정에서 뺀다."),
    ("최소 종가($)", 3, 3, 1, "한국 종목은 원달러 환율로 환산해서 비교."),
    ("1개월 성과 하한(%)", 0, 0, 10, "달력 30일 전 이후 첫 일봉 시가 대비 종가 수익률 > 값."),
    ("1주 성과 하한(%)", -15, None, -15, "달력 7일 전 이후 첫 일봉 시가 대비 > 값."),
    ("EMA 정배열", "10>20>50", "10>20>50", "5>10>20>50>150>200", "숫자를 > 로 이어 쓴다."),
    ("종가 > EMA50", "O", None, "O", ""),
    ("종가 < BB20 상단", "O", None, None, "BB20 상단 = 20일 종가 평균 + 2 × 모집단 표준편차."),
    ("종가 > BB20 상단", None, "O", None, ""),
    ("미국 60일 평균 거래량 하한(주)", 300000, 300000, 300000, "미국만 적용(§4)."),
    ("ADR14 하한(%)", 4, 4, 4, "v1.8 = 4 (v1.7 = 3). ADR14 = 최근 14일 (고가÷저가−1) 평균."),
    ("5일 거래대금 합 하한($)", 60000000, None, 50000000, "최근 5거래일 Σ(종가×거래량)."),
    ("1일 거래대금 하한($)", None, 60000000, None, "신호일 하루 종가×거래량."),
    ("월간 변동성 하한(%)", None, None, 3, "최근 21거래일 (고가÷저가−1) 평균."),
]
PRESET_NOTE = ("시가총액·유통주식 수 조건은 과거 시점 자료가 무료로 없어서 백테스트에서는 적용하지 않는다. "
               "대신 거래대금 조건이 비슷한 역할을 한다.")

TRUE_WORDS = {"o", "ㅇ", "○", "y", "yes", "true", "1", "예", "사용", "켜기", "on"}
FALSE_WORDS = {"x", "ㅌ", "×", "n", "no", "false", "0", "아니오", "끔", "끄기", "off", ""}


class SettingsError(Exception):
    pass


def parse_ox(v, where=""):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    s = str(v).strip().lower()
    if s in TRUE_WORDS:
        return True
    if s in FALSE_WORDS:
        return False
    raise SettingsError(f"{where}: '{v}' 는 O 또는 X 로 적어 주세요.")


def parse_num(v, where="", allow_blank=False):
    if v is None or (isinstance(v, str) and v.strip() == ""):
        if allow_blank:
            return None
        raise SettingsError(f"{where}: 값이 비어 있습니다.")
    if isinstance(v, bool):
        raise SettingsError(f"{where}: 숫자를 적어 주세요.")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("%", "").replace("$", "").replace("원", "")
    try:
        return float(s)
    except ValueError:
        raise SettingsError(f"{where}: '{v}' 는 숫자가 아닙니다.")


def parse_date(v, where=""):
    if v is None or (isinstance(v, str) and v.strip() == ""):
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    s = str(v).strip().replace(".", "-").replace("/", "-")
    try:
        return dt.date.fromisoformat(s)
    except ValueError:
        raise SettingsError(f"{where}: '{v}' 는 날짜(예: 2018-01-01)가 아닙니다.")


# ---------------------------------------------------------------------------
# 설정 읽기
# ---------------------------------------------------------------------------
def load_settings(path: Path = SETTINGS_PATH) -> dict:
    """settings.xlsx 를 읽어 dict 로 돌려준다. 없는 항목은 기본값을 쓰고 경고 목록에 남긴다."""
    import openpyxl

    if not path.exists():
        write_default_settings(path)
        print(f"※ settings.xlsx 가 없어서 기본값으로 새로 만들었습니다: {path}")

    try:
        wb = openpyxl.load_workbook(path, data_only=True)
    except PermissionError:
        raise SettingsError("settings.xlsx 를 열 수 없습니다. 엑셀에서 닫고 다시 실행해 주세요.")

    warnings: list[str] = []
    S: dict = {"_warnings": warnings}

    # --- 기본설정
    ws = _sheet(wb, "기본설정")
    found = {}
    for row in ws.iter_rows(min_row=1, values_only=False):
        key = row[0].value
        if isinstance(key, str) and key.strip():
            found[key.strip()] = (row[1].value if len(row) > 1 else None, row[1].coordinate if len(row) > 1 else "")
    basic = {}
    for key, default, kind, choices, _ in BASIC_SPEC:
        if key not in found:
            warnings.append(f"기본설정 '{key}' 항목이 없어 기본값({default})을 씁니다.")
            raw, where = default, f"기본설정!{key}"
        else:
            raw, cell = found[key]
            where = f"기본설정 시트 {cell} ('{key}')"
        if kind == "date":
            val = parse_date(raw, where)
        elif kind == "num":
            val = parse_num(raw, where, allow_blank=(default is None))
        elif kind == "int":
            val = int(round(parse_num(raw, where)))
        elif kind == "ox":
            val = parse_ox(raw, where)
        elif kind == "choice":
            val = (str(raw).strip() if raw is not None else "")
            if val not in choices:
                raise SettingsError(f"{where}: '{raw}' 대신 {', '.join(choices)} 중 하나를 골라 주세요.")
        else:
            val = raw
        basic[key] = val
    if basic["시작일"] is None:
        raise SettingsError("기본설정 '시작일' 이 비어 있습니다.")
    S["basic"] = basic

    # --- 규칙
    ws = _sheet(wb, "추세·셋업 규칙")
    rows = {}
    for row in ws.iter_rows(min_row=1, values_only=False):
        rid = row[0].value
        if isinstance(rid, str) and rid.strip():
            rows[rid.strip().upper()] = row
    rules = {}
    for rid, stage, name, d_on, d_val, _ in RULE_SPEC:
        if rid not in rows:
            warnings.append(f"규칙 {rid} 행이 없어 기본값을 씁니다.")
            on, val = d_on, d_val
        else:
            r = rows[rid]
            on = parse_ox(r[3].value, f"규칙 시트 {r[3].coordinate} ({rid} 사용)")
            val = None
            if d_val is not None:
                val = parse_num(r[4].value, f"규칙 시트 {r[4].coordinate} ({rid} 값)", allow_blank=True)
                if val is None:
                    if on:
                        raise SettingsError(f"규칙 시트 {r[4].coordinate}: {rid} 를 켰는데 값이 비어 있습니다.")
                    val = d_val
        rules[rid] = {"on": on, "val": val, "name": name, "stage": stage}
    S["rules"] = rules

    # --- 프리셋
    ws = _sheet(wb, "모멘텀 프리셋")
    prow = {}
    for row in ws.iter_rows(min_row=1, values_only=False):
        k = row[0].value
        if isinstance(k, str) and k.strip():
            prow[k.strip()] = row
    presets = {"M1": {}, "M2": {}, "M3": {}}
    for item, *defaults, _desc in PRESET_SPEC:
        for i, m in enumerate(["M1", "M2", "M3"]):
            if item not in prow:
                raw = defaults[i]
                where = f"프리셋 {item}/{m}"
            else:
                cell = prow[item][1 + i]
                raw = cell.value
                where = f"모멘텀 프리셋 시트 {cell.coordinate} ({m} {item})"
            if item == "사용":
                presets[m]["사용"] = parse_ox(raw, where)
            elif item == "EMA 정배열":
                if raw is None or str(raw).strip() == "":
                    presets[m][item] = None
                else:
                    try:
                        spans = [int(x) for x in str(raw).replace(" ", "").split(">") if x]
                    except ValueError:
                        raise SettingsError(f"{where}: '{raw}' 는 10>20>50 처럼 숫자를 > 로 이어 써 주세요.")
                    if len(spans) < 2:
                        raise SettingsError(f"{where}: EMA 를 2개 이상 적어 주세요.")
                    presets[m][item] = spans
            elif item in ("종가 > EMA50", "종가 < BB20 상단", "종가 > BB20 상단"):
                presets[m][item] = parse_ox(raw, where) if raw not in (None, "") else False
            else:
                presets[m][item] = parse_num(raw, where, allow_blank=True)
    S["presets"] = presets
    return S


def _sheet(wb, name):
    if name in wb.sheetnames:
        return wb[name]
    raise SettingsError(f"settings.xlsx 에 '{name}' 시트가 없습니다. settings_default.xlsx 를 복사해서 다시 고쳐 주세요.")


def ema_spans_needed(S) -> set[int]:
    spans = {5, 10, 20, 50, 150, 200, int(S["basic"]["추세 이탈 EMA"])}
    for m in ("M1", "M2", "M3"):
        sp = S["presets"][m].get("EMA 정배열")
        if sp:
            spans.update(sp)
    return spans


# ---------------------------------------------------------------------------
# 기본 설정 엑셀 만들기
# ---------------------------------------------------------------------------
def write_default_settings(path: Path = SETTINGS_PATH):
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    head_fill = PatternFill("solid", fgColor="1F3864")
    head_font = Font(bold=True, color="FFFFFF")
    edit_fill = PatternFill("solid", fgColor="FFF2CC")   # 사용자가 고치는 칸
    note_font = Font(color="595959", size=9)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    wrap = Alignment(wrap_text=True, vertical="center")
    center = Alignment(horizontal="center", vertical="center")

    def header(ws, row, titles):
        for c, t in enumerate(titles, start=1):
            cell = ws.cell(row=row, column=c, value=t)
            cell.fill, cell.font, cell.alignment, cell.border = head_fill, head_font, center, border

    # ---- 기본설정
    ws = wb.active
    ws.title = "기본설정"
    ws["A1"] = "노란 칸만 고치면 됩니다. 항목 이름(A열)은 바꾸지 마세요."
    ws["A1"].font = Font(bold=True, size=12)
    header(ws, 3, ["항목", "값", "설명"])
    r = 4
    for key, default, kind, choices, desc in BASIC_SPEC:
        ws.cell(row=r, column=1, value=key).border = border
        v = ws.cell(row=r, column=2, value=default)
        v.fill, v.border, v.alignment = edit_fill, border, center
        if kind == "date":
            v.number_format = "yyyy-mm-dd"
        elif kind in ("num", "int") and isinstance(default, (int, float)) and default >= 1000:
            v.number_format = "#,##0"
        d = ws.cell(row=r, column=3, value=desc)
        d.alignment, d.border, d.font = wrap, border, note_font
        if kind == "ox":
            dv = DataValidation(type="list", formula1='"O,X"', allow_blank=False)
            ws.add_data_validation(dv)
            dv.add(v)
        elif kind == "choice":
            dv = DataValidation(type="list", formula1='"' + ",".join(choices) + '"', allow_blank=False)
            ws.add_data_validation(dv)
            dv.add(v)
        r += 1
    ws.column_dimensions["A"].width = 30
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 95
    ws.freeze_panes = "A4"

    # ---- 규칙
    ws = wb.create_sheet("추세·셋업 규칙")
    ws["A1"] = "사용 칸에 O(켬)/X(끔), 값 칸에 숫자. ID(A열)는 바꾸지 마세요. 모든 켜진 규칙을 동시에 만족하는 날이 '신호일'입니다."
    ws["A1"].font = Font(bold=True, size=12)
    header(ws, 3, ["ID", "단계", "규칙", "사용(O/X)", "값", "설명"])
    dv = DataValidation(type="list", formula1='"O,X"', allow_blank=False)
    ws.add_data_validation(dv)
    r = 4
    for rid, stage, name, on, val, desc in RULE_SPEC:
        ws.cell(row=r, column=1, value=rid).alignment = center
        ws.cell(row=r, column=2, value=stage).alignment = center
        ws.cell(row=r, column=3, value=name).alignment = wrap
        u = ws.cell(row=r, column=4, value="O" if on else "X")
        u.fill, u.alignment = edit_fill, center
        dv.add(u)
        v = ws.cell(row=r, column=5, value=val if val is not None else "—")
        v.alignment = center
        if val is not None:
            v.fill = edit_fill
        d = ws.cell(row=r, column=6, value=desc)
        d.alignment, d.font = wrap, note_font
        for c in range(1, 7):
            ws.cell(row=r, column=c).border = border
        r += 1
    ws.cell(row=r + 1, column=1,
            value="※ 실적 발표 5거래일 이벤트, 한국 상승전환 예외(§3.4), 피벗·베이스 품질 같은 LLM 판단은 "
                  "과거 자료로 기계 판정이 어려워 이 백테스트에 넣지 않았습니다.").font = note_font
    for col, w in zip("ABCDEF", [6, 8, 58, 10, 8, 70]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "A4"

    # ---- 프리셋
    ws = wb.create_sheet("모멘텀 프리셋")
    ws["A1"] = "§4 모멘텀 프리셋. 빈칸 = 그 프리셋에는 적용 안 함. O/X 칸은 O면 조건 적용."
    ws["A1"].font = Font(bold=True, size=12)
    header(ws, 3, ["항목", "M1 셋업 형성", "M2 밴드 돌파", "M3 고변동 모멘텀", "설명"])
    r = 4
    for item, m1, m2, m3, desc in PRESET_SPEC:
        ws.cell(row=r, column=1, value=item).alignment = wrap
        for i, val in enumerate([m1, m2, m3]):
            c = ws.cell(row=r, column=2 + i, value=val)
            c.fill, c.alignment = edit_fill, center
            if isinstance(val, (int, float)) and abs(val) >= 1000:
                c.number_format = "#,##0"
            if item in ("사용", "종가 > EMA50", "종가 < BB20 상단", "종가 > BB20 상단"):
                dvp = DataValidation(type="list", formula1='"O,X"', allow_blank=True)
                ws.add_data_validation(dvp)
                dvp.add(c)
        d = ws.cell(row=r, column=5, value=desc)
        d.alignment, d.font = wrap, note_font
        for c in range(1, 6):
            ws.cell(row=r, column=c).border = border
        r += 1
    ws.cell(row=r + 1, column=1, value="※ " + PRESET_NOTE).font = note_font
    for col, w in zip("ABCDE", [30, 18, 18, 22, 60]):
        ws.column_dimensions[col].width = w
    ws.freeze_panes = "B4"

    wb.save(path)
