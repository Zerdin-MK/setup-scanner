import datetime as dt, time, re, collections, requests, logging
import yfinance as yf
yf.config.debug.hide_exceptions=False
def rng(a,b):
    out={}; off=0
    while off<3000:
        x=yf.Calendars(start=str(a),end=str(b)).get_earnings_calendar(filter_most_active=False,limit=100,offset=off)
        if x is None or not len(x): break
        for k,r in x.iterrows(): out.setdefault(k,[]).append((str(r["Event Start Date"])[:16],r["Timing"],r["Event Name"]))
        if len(x)<100: break
        off+=100
    return out,off
t0=dt.date(2026,12,27); al={}; n=0; T=time.time()
for w in range(0,13):
    a=t0+dt.timedelta(7*w); o,off=rng(a,a+dt.timedelta(7)); n+=off//100+1
    for k,v in o.items(): al.setdefault(k,[]).extend(v)
    print(a,len(o),off,sum(1 for v in o.values() for e in v if not (str(a)<=e[0][:10]<=str(a+dt.timedelta(7)))),flush=True)
print("## future",len(al),"req",n,round(time.time()-T,1)); S="MRNA TLS AMC ATEX BB CDNA ETON NTSK RCEL REPL RPD AMPL AAPL PAYS RNG ECO IOVA HUM RVTY STGW BRK-B BRK.B".split()
print({s:al.get(s) for s in S})
past={}; T=time.time()
for w in range(1,14):
    a=t0-dt.timedelta(7*w); o,off=rng(a,a+dt.timedelta(7))
    for k,v in o.items(): past.setdefault(k,[]).extend(v)
print("## past",len(past),round(time.time()-T,1)); print({s:past.get(s) for s in S})
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
r=requests.get("https://www.ishares.com/us/products/239710/ishares-russell-2000-etf",headers=UA,timeout=40); h=r.text
print("## ish",r.url,[m for m in dict.fromkeys(re.findall(r'[^"\'\s]*(?:fileType|\.ajax|holdings-?data|get-holdings|download)[^"\'\s]*',h))][:25])
