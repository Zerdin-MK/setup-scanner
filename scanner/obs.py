# -*- coding: utf-8 -*-
"""운영 기준 v2.1 계산 부록의 참조 함수. 문서의 코드를 글자 그대로 옮긴 것이니 여기서 고치지 않는다.

- observe : V20-OBS-1.0 (§5.3 관찰 7종)
- pullback: V21-PB-1.0  (§5.4 눌림 품질 3종, §7.6 P-L2 가격)
주문 기능 없음. 앱에 맞춘 입력 준비와 결과 변환은 scanner/observe_card.py 에서 한다.
"""
from fractions import Fraction as F
from statistics import mean
from math import prod

def observe(bars, bench, g=None, setup=None):
    out = {}
    dates = [r[0] for r in bars]
    if not dates or dates != sorted(set(dates)):
        raise ValueError("날짜 정렬·중복 확인")
    def num(x):
        if x is None or F(str(x)) <= 0:
            raise ValueError("자료 미확인")
        return F(str(x))
    def v(i, j):
        return num(bars[i][j])
    n = len(bars)
    def ret(i):
        return v(i,4) / v(i-1,4) - 1
    def dr(i):
        return v(i,2) / v(i,3) - 1
    def volume(i):
        return v(i,5)
    def avg(fn, i, j):
        if i < 0 or j <= i or j > n:
            raise IndexError
        return mean(fn(k) for k in range(i,j))
    def idx(i):
        return num(bench[dates[i]])
    def calc(key, need, fn):
        try:
            out[key] = fn() if n >= need else None
        except (KeyError, IndexError, ValueError, TypeError, ZeroDivisionError):
            out[key] = None
    def defense():
        z = [(i,idx(i)/idx(i-1)-1) for i in range(n-20,n)]
        d = [(i,r) for i,r in z if r < 0]
        wins = sum(ret(i)>r for i,r in d)
        rate = F(wins,len(d)) if len(d)>=5 else None
        return wins, len(d), rate, [i for i,r in d]
    calc("defense",21,defense)
    def green():
        d = out["defense"][3]
        return F(sum(v(i,4)>v(i,1) for i in d),len(d))
    calc("green",21,green)
    def quality():
        pairs = sorted(((ret(i),dates[i]) for i in range(n-63,n)), reverse=True)
        return (v(n-1,4)/v(n-64,4)-1, prod(1+r for r,_ in pairs[3:])-1,
                [day for _,day in pairs[:3]])
    calc("quality",64,quality)
    def gap():
        if g is False:
            return "대상 아님"
        i = dates.index(g)
        if not 3 <= n-1-i <= 20:
            return "기간 밖"
        base = avg(volume,i-50,i)
        prev, op = v(i-1,4), v(i,1)
        pos = (v(i,4)-v(i,3))/(v(i,2)-v(i,3))
        line = (op+prev)/2
        ratio = volume(i)/base
        hold = min(v(j,4) for j in range(i,n)) >= line
        quiet = avg(volume,max(i+1,n-5),n) < volume(i)
        return (op/prev>=F("1.08") and ratio>=F("2.5") and pos>=F(".7")
                and hold and quiet, line, op/prev-1, ratio, pos, hold, quiet)
    calc("gap",1,gap)
    def flow():
        days = range(n-20,n)
        up = sum(volume(i) for i in days if ret(i)>0)
        dn = sum(volume(i) for i in days if ret(i)<0)
        return up/dn if dn else None
    calc("flow",21,flow)
    def heavy():
        return max((volume(i)/avg(volume,i-50,i) for i in range(n-5,n)
                    if ret(i)<0), default="해당 없음")
    calc("heavy",56,heavy)
    def lead():
        prior = range(n-64,n-1)
        ceiling = max(v(i,2) for i in prior)
        ahead = v(n-1,4)/idx(n-1)>max(v(i,4)/idx(i) for i in prior)
        return (ahead and ceiling*F(".9")<=v(n-1,4)<ceiling,
                ceiling,v(n-1,2)>ceiling and v(n-1,4)<ceiling)
    calc("lead",64,lead)
    def second():
        if setup is False:
            return "대상 아님"
        date, p, s, old = setup
        i = dates.index(date)
        p, s, old = map(num,(p,s,old))
        if v(i,4) <= p:
            return None
        f = next((j for j in range(i+1,min(n,i+6)) if v(j,4)<p),None)
        if f is None:
            if any(v(j,3)<=s for j in range(i+1,n)):
                return "구조 종료"
            return "대기" if n-1-i<5 else "대상 아님"
        k = next((j for j in range(f+1,n) if v(j,4)>p),None)
        end = min(n-1 if k is None else k, f+15)
        if any(v(j,3)<=s for j in range(i+1,end+1)):
            return "구조 종료"
        if k is None:
            return "대기" if n-1-f<15 else "기한 종료"
        m = k-f
        if not 3<=m<=15:
            return "기간 미달/초과"
        higher = min(v(j,3) for j in range(f,k))>old
        tight = avg(dr,f,k)<avg(dr,f-m,f) and avg(volume,f,k)<avg(volume,f-m,f)
        vol = volume(k)/avg(volume,k-50,k)
        return (higher and tight and vol>=F("1.4"),dates[f],dates[k],higher,tight,vol)
    calc("second",1,second)
    def distance():
        adr = avg(dr,n-14,n)
        t = max(v(i,2) for i in range(n-20,n))*F("1.001")
        d = (t/v(n-1,4)-1)/adr
        return d if adr>0 and d>=0 else None
    calc("distance",20,distance)
    return out


def pullback(bars, ema, week=None, g=None):
    """V21-PB-1.0 눌림 품질 기록. 주문 기능 없음. 산출 불가는 None."""
    out, n = {}, len(bars)
    def num(x):
        if x is None or F(str(x)) <= 0:
            raise ValueError("자료 미확인")
        return F(str(x))
    def v(i, j):
        if not 0 <= i < n:
            raise IndexError
        return num(bars[i][j])
    def e(k, i):
        if not 0 <= i < n:
            raise IndexError
        return num(ema[k][i])
    def calc(key, fn):
        try:
            out[key] = fn()
        except (KeyError, IndexError, ValueError, TypeError, ZeroDivisionError):
            out[key] = None
    calc("adr", lambda: mean(v(i,2)/v(i,3)-1 for i in range(n-14,n)))
    adr = out["adr"]
    # 눌림 직전 고점 p, 눌림 저점일 q (같은 값이면 최근 날)
    def stop():                            # 현행 §7.4 산식의 손절 배수
        t = max(v(i,2) for i in range(n-20,n))*F("1.001")
        d = (t-min(v(i,3) for i in range(n-10,n)))/t
        return d, d/adr
    calc("stop", stop)
    calc("gap", lambda: min(v(i,1)/v(i-1,4)-1 for i in range(n-63,n)))
    def weekly():                          # (고가, 저가, 종가, EMA9W, EMA21W)
        _, wl, wc, w9, w21 = map(num,week)
        if wc > w9:
            return "9주선 회복" if wl < w9 else "9주선 위"
        return "21주선 위" if wc > w21 else "21주선 아래"
    calc("weekly", weekly)
    calc("peak", lambda: max(range(n-20,n), key=lambda i: (v(i,2),i)))
    p = out["peak"]
    if not adr or p is None or p == n-1:
        out["state"] = "눌림 아님" if p == n-1 else None
        return out
    calc("low", lambda: min(range(p+1,n), key=lambda i: (v(i,3),-i)))
    q = out["low"]
    if q is None:
        out["state"] = None
        return out
    low, top, out["state"] = v(q,3), v(p,2), "눌림"
    zone = low*adr/2                       # 겹침 허용폭 = ADR14의 절반
    start = max(0,p-126)
    def swing(i, j, sign):                 # 좌우 5봉으로 확정된 고점·저점
        return all(sign*v(i,j) >= sign*v(k,j) for k in range(i-5,i+6))
    def pivots(j, sign):
        return [i for i in range(start+5,p-9) if swing(i,j,sign)]
    def vwap(a):                           # 앵커일~눌림 저점일 근사 AVWAP
        days = range(a,q+1)
        return (sum((v(i,2)+v(i,3)+v(i,4))/3*v(i,5) for i in days)
                / sum(v(i,5) for i in days))
    def levels():
        if n < 60:
            raise IndexError
        hi, lo = pivots(2,1), pivots(3,-1)
        z = [("이평",f"EMA{k}",e(k,q)) for k in (9,21,50) if e(k,q) > e(k,q-5)]
        if hi:
            z.append(("AVWAP","스윙 고점",vwap(max(hi,key=lambda i:(v(i,2),i)))))
        if lo:
            z.append(("AVWAP","스윙 저점",vwap(min(lo,key=lambda i:(v(i,3),-i)))))
        if g:
            a = [r[0] for r in bars].index(g)
            if a < q:
                z.append(("AVWAP","실적 반영일",vwap(a)))
        z += [("이전 고점",bars[i][0],v(i,2)) for i in hi]
        z += [("미충전 갭",bars[i][0],v(i,3)) for i in range(start+1,p+1)
              if v(i,3) > v(i-1,2)
              and min(v(k,3) for k in range(i,q+1)) > v(i-1,2)]
        hit = [x for x in z if abs(x[2]-low) <= zone]
        return len({x[0] for x in hit}), hit
    calc("confluence", levels)
    def react():
        j = next((i for i in range(q,n) if v(i,4) > v(i-1,2)),None)
        days = (n-1 if j is None else j)-q
        tag = "지연" if days > 3 else "대기" if j is None else "빠름" if days < 2 else "보통"
        return tag, days, j
    calc("react", react)
    def depth():
        name = next((s for k,s in ((50,"깊음"),(21,"표준"),(9,"얕음"))
                     if low <= e(k,q)),"이평 미접촉")
        return (top/low-1)/adr, name
    calc("depth", depth)
    def touches():                         # 최근 63일 EMA21 접촉 묶음 수
        t = [v(i,3) <= e(21,i) for i in range(n-68,n)]
        return sum(t[i] and not any(t[i-5:i]) for i in range(5,68))
    calc("touches", touches)
    def plan():                            # P-L 일봉형(모의)
        j = out["react"][2]
        if j is None:
            return "반응 대기"
        t = v(j,2)*F("1.001")
        d = (t-low)/t
        return t, low, d, d/adr, (top-t)/(t-low)
    calc("plan", plan)
    return out
