import requests, datetime as dt, json, logging, time
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36","Accept":"application/json, text/plain, */*"}
def show(tag,r,n=220):
    print(f"## {tag}: {r.status_code} {r.headers.get('content-type')} {len(r.content)}B | {r.text[:n]!r}",flush=True)
def go(tag,f):
    try: f()
    except Exception as e: print(f"## {tag}: EXC {type(e).__name__} {str(e)[:200]}",flush=True)
S={"User-Agent":"setup-scanner (personal research; https://github.com/Zerdin-MK/setup-scanner)","Accept-Encoding":"gzip, deflate"}
go("SEC tickers",lambda:show("SEC tickers",requests.get("https://www.sec.gov/files/company_tickers.json",headers=S,timeout=20),400)); time.sleep(1)
go("SEC sub",lambda:show("SEC sub",requests.get("https://data.sec.gov/submissions/CIK0001682852.json",headers=S,timeout=20),200))
for d in ("2026-12-29","2027-01-05","2027-02-24"):
    def f(d=d):
        r=requests.get(f"https://api.nasdaq.com/api/calendar/earnings?date={d}",headers=UA,timeout=25); show("NDQ earn "+d,r,120)
        rows=(r.json().get("data") or {}).get("rows") or []; print("   rows",len(rows),[x["symbol"] for x in rows][:8], rows[:1])
    go("NDQ earn "+d,f)
import yfinance as yf; print("yf",yf.__version__); logging.basicConfig(level=logging.INFO); yf.config.debug.hide_exceptions=False if hasattr(yf,'config') else None
for s in ("MRNA","AAPL","AMC"):
    go("yf cal "+s,lambda:print("## yf cal",s,yf.Ticker(s).calendar,flush=True))
def cals():
    c=yf.Calendars(start="2026-12-28",end="2027-01-08"); x=c.get_earnings_calendar(limit=100); print("## yf Calendars",len(x)); print(x.head(5).to_string())
go("yf Calendars",cals)
go("yf dates",lambda:print("## yf dates",yf.Ticker("MRNA").get_earnings_dates(limit=8),flush=True))
B={**UA,"Referer":"https://www.ishares.com/us/products/239710/ishares-russell-2000-etf"}
P="https://www.ishares.com/us/products/239710/ishares-russell-2000-etf"
go("ish csv",lambda:show("ish csv",requests.get(P+"/1467271812596.ajax?fileType=csv&fileName=IWM_holdings&dataType=fund",headers=B,timeout=30),300))
go("ish page",lambda:show("ish page",requests.get(P,headers=B,timeout=30),200))
go("vg",lambda:show("vg",requests.get("https://investor.vanguard.com/investment-products/etfs/profile/api/VTWO/portfolio-holding/stock?start=1&count=500",headers=UA,timeout=30),200))
go("vg2",lambda:show("vg2",requests.get("https://investor.vanguard.com/investment-products/etfs/profile/api/VTWO/portfolio-holding/stock",headers=UA,timeout=30),200))
