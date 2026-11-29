import argparse, io, os, json, hashlib, time, math
from pathlib import Path
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import requests
import psycopg
from psycopg.types.json import Jsonb
import yfinance as yf
from valuation import persist
from official_results import run as official_run

ROOT=Path(__file__).parent
IST=ZoneInfo('Asia/Kolkata')
TRIAL=['RELIANCE','TCS','HDFCBANK','INFY','SUNPHARMA','RRKABEL','APTUS','WELCORP','DATAPATTNS','BSE']

def connect(key):
    return psycopg.connect(os.environ[key], connect_timeout=20)

def init(f,m):
    for db,file in [(f,'schema.sql'),(m,'market.sql')]:
        with db.transaction(): db.execute((ROOT/file).read_text())

def get(url,params=None):
    r=requests.get(url,params=params,timeout=40,headers={'User-Agent':'NSE personal research pipeline/1.0','Accept':'*/*'})
    r.raise_for_status(); return r

def csv(url):
    df=pd.read_csv(io.StringIO(get(url).text)); df.columns=df.columns.str.strip(); return df

def universe(f):
    eq=csv('https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv')
    idx=csv('https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv')
    members=set(idx['Symbol'].str.strip())
    if len(members)<450 or len(eq)<1000: raise ValueError('Unexpected universe size; refusing replacement')
    rows=[]
    for _,r in eq.iterrows():
        if str(r['SERIES']).strip()!='EQ': continue
        s=str(r['SYMBOL']).strip(); rows.append((s,str(r['NAME OF COMPANY']),str(r['ISIN NUMBER']), 'Nifty 500' if s in members else 'Nifty Other'))
    if len(rows)<1000 or len(members & {r[0] for r in rows})<450: raise ValueError('Incomplete EQ universe')
    with f.transaction():
        f.execute('UPDATE companies SET active=false')
        with f.cursor() as c: c.executemany('INSERT INTO companies(symbol,name,isin,segment) VALUES(%s,%s,%s,%s) ON CONFLICT(symbol) DO UPDATE SET name=excluded.name,isin=excluded.isin,segment=excluded.segment,active=true,updated_at=now()',rows)
    print('Universe:',len(rows),flush=True)

def finite(x):
    try:
        v=float(x); return v if math.isfinite(v) else None
    except (ValueError,TypeError): return None

def ingest(f,m,s,price_only=False):
    t=yf.Ticker(s+'.NS'); errors=[]; warnings=[]
    existing=m.execute('SELECT max(trading_date) FROM daily_prices WHERE symbol=%s',(s,)).fetchone()[0]; m.commit()
    h=t.history(start=str(existing-timedelta(days=14)) if existing else None,period=None if existing else '5y',auto_adjust=False,raise_errors=True)
    if h.empty: raise ValueError('Empty price history')
    rows=[(s,d.date(),*[finite(r.get(k)) for k in ['Open','High','Low','Close','Adj Close']],int(r.Volume) if pd.notna(r.Volume) else None) for d,r in h.iterrows()]
    with m.transaction():
        with m.cursor() as c: c.executemany('INSERT INTO daily_prices VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(symbol,trading_date) DO UPDATE SET open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,adjusted_close=excluded.adjusted_close,volume=excluded.volume',rows)
    if not price_only:
        for freq in ['yearly','quarterly']:
            for stmt,fn in [('income',t.get_income_stmt),('balance',t.get_balance_sheet),('cashflow',t.get_cash_flow)]:
                try:
                    df=fn(freq=freq); records=[]
                    for d in df.columns:
                        for k,v in df[d].items():
                            v=finite(v)
                            if v is not None: records.append((s,freq,stmt,pd.Timestamp(d).date(),str(k),v,'yfinance'))
                    if not records:
                        if freq == 'quarterly' and stmt == 'cashflow':
                            warnings.append('quarterly/cashflow: unavailable from yfinance; annual cashflow retained')
                            continue
                        raise ValueError('empty statement')
                    with f.transaction():
                        with f.cursor() as c:
                            c.executemany('''INSERT INTO financial_versions(symbol,frequency,statement,period_end,metric,value,source) SELECT %s,%s,%s,%s,%s,%s,%s WHERE NOT EXISTS (SELECT 1 FROM financials WHERE symbol=%s AND frequency=%s AND statement=%s AND period_end=%s AND metric=%s AND source=%s AND value=%s)''',[r+(*r[:5],r[6],r[5]) for r in records])
                            c.executemany('INSERT INTO financials(symbol,frequency,statement,period_end,metric,value,source) VALUES(%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(symbol,frequency,statement,period_end,metric,source) DO UPDATE SET value=excluded.value,fetched_at=now()',records)
                except Exception as e: errors.append(f'{freq}/{stmt}: {e}')
        try:
            info=t.get_info(); profile={k:info.get(k) for k in ['marketCap','sector','industry','sharesOutstanding','currency','financialCurrency','longName']}
            with f.transaction(): f.execute('INSERT INTO company_profiles VALUES(%s,%s,now()) ON CONFLICT(symbol) DO UPDATE SET payload=company_profiles.payload || excluded.payload,fetched_at=now()',(s,Jsonb({k:v for k,v in profile.items() if v is not None})))
        except Exception as e: errors.append(f'profile: {e}')
    calculate(f,m,s)
    if errors: raise ValueError('; '.join(errors + warnings))
    return warnings

def calculate(f,m,s):
    prices=m.execute('SELECT close,adjusted_close,volume FROM daily_prices WHERE symbol=%s ORDER BY trading_date DESC LIMIT 250',(s,)).fetchall(); m.commit()
    if not prices: return
    p=pd.DataFrame(prices,columns=['close','adj','volume']).iloc[::-1]; close=float(p.close.iloc[-1]); series=p.adj.fillna(p.close); delta=series.diff(); gain=delta.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean().iloc[-1]; loss=(-delta.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean().iloc[-1]
    traded=finite((p.close*p.volume).tail(20).median()); profile=f.execute('SELECT payload FROM company_profiles WHERE symbol=%s',(s,)).fetchone(); cap=finite(profile[0].get('marketCap')) if profile else None
    q=f.execute("SELECT period_end,metric,value FROM financials WHERE symbol=%s AND frequency='quarterly' AND statement='income' AND source='yfinance' ORDER BY period_end DESC",(s,)).fetchall()
    data={'close':close,'market_cap':cap,'median_traded_value_20d':traded,'rsi14':finite(100-100/(1+gain/loss)) if loss>0 else (100 if gain>0 else None),'ema20':finite(series.ewm(span=20,adjust=False).mean().iloc[-1]),'ema50':finite(series.ewm(span=50,adjust=False).mean().iloc[-1])}
    if q:
        df=pd.DataFrame(q,columns=['date','metric','value']).pivot(index='date',columns='metric',values='value').sort_index(ascending=False)
        data['latest_quarter']=str(df.index[0]);
        for metric in ['TotalRevenue','NetIncome','DilutedEPS']:
            if metric in df:
                x=df[metric]; data[metric+'_latest']=finite(x.iloc[0]); data[metric+'_ttm']=finite(x.iloc[:4].sum(min_count=4)) if len(x)>=4 and 75<= (x.index[0]-x.index[1]).days <=105 and 75<= (x.index[1]-x.index[2]).days <=105 and 75<= (x.index[2]-x.index[3]).days <=105 else None
                data[metric+'_yoy_pct']=finite((x.iloc[0]/x.iloc[4]-1)*100) if len(x)>=5 and x.iloc[4]>0 and 350 <= (x.index[0]-x.index[4]).days <=380 else None
        eps=data.get('DilutedEPS_ttm'); data['pe']=close/eps if eps and eps>0 else None
    eligible=None if cap is None or traded is None else close>=10 and cap>=1e9 and traded>=2.5e6 and len(p)>=125
    f.execute('UPDATE companies SET eligible=CASE WHEN segment=\'Nifty 500\' THEN true ELSE %s END, eligibility_reason=%s WHERE symbol=%s',(eligible,'price/cap/liquidity/history screen; unknown if missing',s))
    f.execute('INSERT INTO analytics VALUES(%s,%s,now()) ON CONFLICT(symbol) DO UPDATE SET payload=excluded.payload,calculated_at=now()',(s,Jsonb(data))); persist(f,s,data); f.commit()

def run_symbol(f,m,s,price_only=False):
    task='price' if price_only else 'financial'; err=None
    warnings=[]
    try:
        warnings=ingest(f,m,s,price_only)
        print('PARTIAL (optional data missing)' if warnings else 'OK',s,task,'; '.join(warnings),flush=True)
    except Exception as e: f.rollback(); m.rollback(); err=str(e)[:1500]; print('FAILED',s,err,flush=True)
    f.execute('''INSERT INTO sync_state(symbol,task,last_success,error) VALUES(%s,%s,CASE WHEN %s::text IS NULL THEN now() ELSE NULL END,%s) ON CONFLICT(symbol,task) DO UPDATE SET last_attempt=now(),last_success=COALESCE(excluded.last_success,sync_state.last_success),error=excluded.error''',(s,task,err,err or ('WARNING: '+ '; '.join(warnings) if warnings else None))); f.commit(); return err is None

def filing_dates(r):
    def parse(keys):
        for k in keys:
            value=r.get(k)
            if not value: continue
            dt=pd.to_datetime(value,dayfirst=True,errors='coerce')
            if not pd.isna(dt): return dt
        return None
    dt=parse(['broadcast_Date','broadcastDate','broadcastDateTime','disseminationTime','an_dt'])
    pe=parse(['qe_Date','periodEnded','periodEndDate','period_ended','toDate'])
    dt=None if dt is None else (dt.tz_localize(IST) if dt.tzinfo is None else dt).to_pydatetime()
    return dt, None if pe is None else pe.date()

def monitor(f,m,days,limit):
    # Repair previously stored raw payloads, without re-fetching or deleting them.
    old=f.execute('SELECT event_id,payload FROM result_announcements WHERE announced_at IS NULL OR period_end IS NULL').fetchall()
    for eid,r in old:
        dt,pe=filing_dates(r)
        f.execute('UPDATE result_announcements SET announced_at=COALESCE(announced_at,%s),period_end=COALESCE(period_end,%s) WHERE event_id=%s',(dt,pe,eid))
    f.commit()
    print('Existing result payloads checked:',len(old),flush=True)
    now=datetime.now(IST); params={'index':'equities','type':'Integrated Filing- Financials','from_date':(now-timedelta(days=days)).strftime('%d-%m-%Y'),'to_date':now.strftime('%d-%m-%Y'),'size':100}
    seen=set(); total=0
    for page in range(1,101):
        raw=get('https://www.nseindia.com/api/integrated-filing-results',{**params,'page':page}).json()
        rows=raw if isinstance(raw,list) else raw.get('data')
        if rows==0 and isinstance(raw,dict) and str(raw.get('msg','')).lower()=='no data found': rows=[]
        if not isinstance(rows,list): raise ValueError('Unexpected NSE response shape')
        if not rows: break
        ids=set()
        for r in rows:
            s=r.get('symbol')
            if not s: raise ValueError('Unknown NSE symbol field')
            dt,pe=filing_dates(r)
            eid=hashlib.sha256(json.dumps(r,sort_keys=True).encode()).hexdigest()
            ids.add(eid)
            f.execute('INSERT INTO result_announcements(event_id,symbol,announced_at,period_end,payload) VALUES(%s,%s,%s,%s,%s) ON CONFLICT(event_id) DO UPDATE SET announced_at=COALESCE(excluded.announced_at,result_announcements.announced_at),period_end=COALESCE(excluded.period_end,result_announcements.period_end)',(eid,s,dt,pe,Jsonb(r)))
        f.commit()
        if ids <= seen: raise ValueError('NSE pagination repeated a page; coverage incomplete')
        seen.update(ids); total+=len(rows)
        expected=raw.get('totalCount') if isinstance(raw,dict) else None
        if expected is not None and str(expected).isdigit() and total>=int(expected): break
        time.sleep(1)
    else: raise ValueError('NSE pagination safety limit reached; reduce date window')
    print('NSE rows:',total,flush=True)
    print('Stored results / dated / period known:',f.execute('SELECT count(*),count(announced_at),count(period_end) FROM result_announcements').fetchone(),flush=True); f.commit()
    pending=f.execute("SELECT a.symbol FROM result_announcements a JOIN companies c USING(symbol) WHERE c.active AND a.status='pending' AND (a.checked_at IS NULL OR a.checked_at < now()-interval '6 hours') GROUP BY a.symbol ORDER BY min(a.checked_at) NULLS FIRST, max(a.announced_at) DESC NULLS LAST, a.symbol LIMIT %s",(limit,)).fetchall(); f.commit()
    for (s,) in pending:
        ok=run_symbol(f,m,s)
        # Yahoo refresh is not verification of the actual exchange filing; never mark updated.
        f.execute("UPDATE result_announcements SET checked_at=now(),error=%s WHERE symbol=%s AND status='pending'",('Awaiting official filing validation' if ok else 'Refresh failed; retry required',s)); f.commit()

def main():
    p=argparse.ArgumentParser(); p.add_argument('mode',choices=['init','universe','trial','backfill','prices','monitor','health','valuation','official']); p.add_argument('--limit',type=int,default=10); p.add_argument('--days',type=int,default=14); a=p.parse_args()
    with connect('FINANCIAL_DB_URL') as f, connect('MARKET_DB_URL') as m:
        init(f,m)
        if a.mode=='init': return
        if a.mode=='universe': universe(f); return
        if a.mode=='monitor': monitor(f,m,a.days,a.limit); official_run(f,a.limit); return
        if a.mode=='official': official_run(f,a.limit); return
        if a.mode=='valuation':
            symbols=f.execute('SELECT c.symbol FROM companies c JOIN analytics a USING(symbol) LEFT JOIN valuation_latest v USING(symbol) WHERE c.active ORDER BY v.calculated_at NULLS FIRST,c.symbol LIMIT %s',(a.limit,)).fetchall(); f.commit()
            if not symbols: raise ValueError('No existing analytics to value')
            for (s,) in symbols: calculate(f,m,s)
            return
        if a.mode=='health':
            for db,table in [(f,'companies'),(f,'financials'),(f,'analytics'),(f,'valuation_latest'),(f,'result_announcements'),(m,'daily_prices')]: print(table,db.execute(f'SELECT count(*) FROM {table}').fetchone()[0])
            return
        if a.mode=='trial':
            # Do not invent index membership if official universe is unavailable.
            with f.transaction():
                for s in TRIAL: f.execute("INSERT INTO companies(symbol,segment) VALUES(%s,'Unverified') ON CONFLICT DO NOTHING",(s,))
            symbols=TRIAL[:a.limit]
        else:
            task='price' if a.mode=='prices' else 'financial'
            freshness = "12 hours" if task=='price' else "7 days"
            symbols=[r[0] for r in f.execute("""SELECT c.symbol FROM companies c LEFT JOIN sync_state j ON c.symbol=j.symbol AND j.task=%s WHERE c.active AND (j.last_attempt IS NULL OR (j.last_attempt < now()-interval '12 hours' AND (j.last_success IS NULL OR j.last_success < now()-%s::interval))) AND (%s='financial' OR EXISTS (SELECT 1 FROM analytics a WHERE a.symbol=c.symbol)) ORDER BY (j.last_attempt IS NOT NULL), CASE WHEN c.segment='Nifty 500' THEN 0 ELSE 1 END,j.last_attempt NULLS FIRST,c.symbol LIMIT %s""",(task,freshness,task,a.limit)).fetchall()]; f.commit()
            if not symbols: print('No due symbols',flush=True); return
        results=[]
        for s in symbols: results.append(run_symbol(f,m,s,a.mode=='prices')); time.sleep(2)
        print(f'Accepted (including optional-data gaps): {sum(results)}/{len(results)}',flush=True)
        if not results or not any(results): raise SystemExit(1)
        if not all(results): print('WARNING: partial batch; inspect sync_state for failed symbols',flush=True)
if __name__=='__main__': main()
