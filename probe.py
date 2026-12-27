import sys, datetime as dt, time, json, subprocess
if len(sys.argv)<2:
    from scanner import sources
    import yfinance as yf, pandas as pd
    ls=[l.split(',')[0] for l in open('data/listing/us.csv',encoding='utf-8-sig').read().splitlines()[1:]]; ls=[x for x in ls if x.isalpha()][:2400]
    t=time.time(); n=0
    for i in range(0,len(ls),200):
        d=yf.download(ls[i:i+200],start="2026-12-12",auto_adjust=True,group_by="ticker",threads=4,progress=False); n+=d.shape[1]
    print("## bulk",len(ls),n,round(time.time()-t),flush=True)
    subprocess.run([sys.executable,"probe.py","2"]); sys.exit()
import yfinance as yf, collections, logging
logging.getLogger("yfinance").setLevel(logging.CRITICAL)
yf.config.debug.hide_exceptions=False
S="MRNA TLS AMC ATEX BB CDNA ETON NTSK RCEL REPL RPD AMPL AAPL PAYS RNG ECO IOVA HUM RVTY STGW".split()
r=collections.Counter(); ex={}
t=time.time()
for s in S:
    try: c=yf.Ticker(s).calendar; r["ok" if c.get("Earnings Date") else "empty"]+=1; ex.setdefault("empty" if not c.get("Earnings Date") else "ok",(s,c))
    except Exception as e: r[type(e).__name__]+=1; ex.setdefault(type(e).__name__,(s,str(e)[:300]))
print("## calendar after bulk",dict(r),round(time.time()-t,1)); [print("   ",k,str(v)[:400]) for k,v in ex.items()]
for flt in (False,):
    out={}; off=0; t=time.time()
    try:
        while off<2000:
            x=yf.Calendars(start="2026-12-27",end="2027-01-11").get_earnings_calendar(filter_most_active=flt,limit=100,offset=off)
            for k,v in x["Event Start Date"].items(): out.setdefault(k,str(v))
            if off==0: print(x.head(4).to_string())
            if len(x)<100: break
            off+=100
        print("## Calendars all",len(out),off,round(time.time()-t,1),list(out.items())[:12])
    except Exception as e: print("## Calendars EXC",type(e).__name__,str(e)[:300])
r=collections.Counter(); t=time.time()
for s in S[:8]:
    try: x=yf.Ticker(s).get_earnings_dates(limit=6); r["ok"]+=1; print("   dates",s,[(str(i)[:16],row["Reported EPS"]) for i,row in x.iterrows()][:3])
    except Exception as e: r[type(e).__name__]+=1; print("   dates",s,type(e).__name__,str(e)[:120])
print("## dates",dict(r),round(time.time()-t,1))
