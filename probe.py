import requests, io, pandas as pd
UA={"User-Agent":"Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36"}
for u in ("https://accounts.profunds.com/etfdata/ByFund/UWM-psdlyhld.csv","https://accounts.profunds.com/etfdata/ByFund/URTY-psdlyhld.csv","https://accounts.profunds.com/etfdata/psdlyhld.csv"):
    try:
        r=requests.get(u,headers=UA,timeout=60); L=r.text.splitlines(); print("##",u,r.status_code,r.headers.get("content-type"),len(r.content),len(L)); print("\n".join(L[:9])[:900])
        at=next(i for i,l in enumerate(L) if "Ticker" in l and "," in l); d=pd.read_csv(io.StringIO("\n".join(L[at:])),dtype=str,on_bad_lines="skip"); print(list(d.columns),len(d)); 
        tc=[c for c in d.columns if "Security Ticker" in c or c.strip()=="Ticker"]; print(tc,[d[c].nunique() for c in tc]); print(d.iloc[10:13].to_string()[:900])
    except Exception as e: print("##",u,type(e).__name__,str(e)[:200])
