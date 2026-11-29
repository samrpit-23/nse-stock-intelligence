"""Conservative pilot: extract unambiguous INR quarterly facts from NSE XBRL instances."""
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit
import hashlib
import math
import xml.etree.ElementTree as ET
import requests

X='http://www.xbrl.org/2003/instance'
TAGS={'revenue':('RevenueFromOperations',),'profit':('ProfitLossAttributableToOwnersOfParent',),'eps':('DilutedEarningsLossPerShare','DilutedEarningsPerShare')}
HOSTS={'nsearchives.nseindia.com','nsearchives.nseindia.in','archives.nseindia.com','www.nseindia.com','www.nseindia.in'}
def local(s): return s.rsplit('}',1)[-1]
def parse(raw,end,isin):
    if len(raw)>12_000_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): raise ValueError('Unsafe or oversized XML')
    root=ET.fromstring(raw)
    if root.tag!=f'{{{X}}}xbrl': raise ValueError('Not an XBRL instance')
    contexts={}; units={}
    for c in root.findall(f'{{{X}}}context'):
        if any(local(n.tag) in ('segment','scenario','explicitMember','typedMember') for n in c.iter()): continue
        ident=c.find(f'.//{{{X}}}identifier'); start=c.findtext(f'.//{{{X}}}startDate'); stop=c.findtext(f'.//{{{X}}}endDate')
        if ident is None or not isin or (ident.text or '').strip().upper()!=isin.upper() or not start or not stop: continue
        try: a,b=date.fromisoformat(start),date.fromisoformat(stop)
        except ValueError: continue
        if 75<=(b-a).days<=105: contexts[c.get('id')]=(a,b)
    for u in root.findall(f'{{{X}}}unit'):
        measures=[(n.text or '').split(':')[-1] for n in u.iter() if local(n.tag)=='measure']
        divide=any(local(n.tag)=='divide' for n in u.iter()); units[u.get('id')]='INR/share' if divide and measures==['INR','shares'] else 'INR' if not divide and measures==['INR'] else None
    def facts(target):
        out={}
        for metric,tags in TAGS.items():
            found=[]
            for n in root:
                ctx=contexts.get(n.get('contextRef'))
                if local(n.tag) not in tags or not ctx or ctx[1]!=target or units.get(n.get('unitRef'))!=('INR/share' if metric=='eps' else 'INR'): continue
                try: v=float(Decimal((n.text or '').strip()))
                except (InvalidOperation,ValueError,OverflowError): continue
                if math.isfinite(v): found.append((v,local(n.tag),ctx[0].isoformat(),n.get('contextRef')))
            if found and len({(x[0],x[2]) for x in found})==1: out[metric]={'value':found[0][0],'tag':found[0][1],'start':found[0][2],'context':found[0][3]}
        return out
    current=facts(end)
    if not current: raise ValueError('No unambiguous quarterly INR facts with matching ISIN; taxonomy/context needs review')
    prior_candidates=sorted(x for x in {v[1] for v in contexts.values()} if 350<=(end-x).days<=380)
    prior=prior_candidates[0] if len(prior_candidates)==1 else None
    previous=facts(prior) if prior else {}; growth={k:(current[k]['value']/previous[k]['value']-1)*100 for k in current.keys() & previous.keys() if previous[k]['value']>0}
    return {'current':current,'prior_year':previous,'yoy_pct':growth,'period_end':str(end),'prior_period':str(prior) if prior else None,'sha256':hashlib.sha256(raw).hexdigest()}

def fetch(url):
    p=urlsplit(url)
    if p.scheme!='https' or p.hostname not in HOSTS or p.username or p.password or p.port not in (None,443): raise ValueError('Unsupported official URL')
    with requests.get(url,timeout=(10,35),stream=True,allow_redirects=False) as r:
        if r.status_code!=200: raise ValueError(f'XBRL HTTP {r.status_code}')
        buf=bytearray()
        for chunk in r.iter_content(65536):
            buf.extend(chunk)
            if len(buf)>12_000_000: raise ValueError('Oversized filing')
        return bytes(buf)

def run(f,limit):
    from psycopg.types.json import Jsonb
    f.execute('''CREATE TABLE IF NOT EXISTS public.official_result_analysis(event_id text PRIMARY KEY REFERENCES public.result_announcements(event_id), status text NOT NULL, payload jsonb NOT NULL, checked_at timestamptz DEFAULT now())'''); f.commit()
    rows=f.execute('''SELECT r.event_id,r.symbol,r.period_end,r.payload,c.isin FROM public.result_announcements r LEFT JOIN public.companies c USING(symbol) LEFT JOIN public.official_result_analysis a USING(event_id) WHERE a.event_id IS NULL OR (a.status <> 'parsed' AND a.checked_at < now()-interval '12 hours') ORDER BY (a.event_id IS NOT NULL),r.announced_at DESC NULLS LAST LIMIT %s''',(limit,)).fetchall(); f.commit()
    for eid,s,end,p,isin in rows:
        url=p.get('xbrl'); basis=str(p.get('consolidated') or 'unknown'); status='pending'; result={'basis':basis}
        try:
            if not isinstance(url,str) or not url or not end: raise ValueError('Missing XBRL URL or period')
            result.update(parse(fetch(url),end,isin)); result['url']=url; status='parsed'
        except (ValueError,ET.ParseError,requests.RequestException) as exc: result['reason']=str(exc)[:300] if not isinstance(exc,requests.RequestException) else 'Network request failed'
        f.execute('INSERT INTO public.official_result_analysis(event_id,status,payload) VALUES(%s,%s,%s) ON CONFLICT(event_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,checked_at=now()',(eid,status,Jsonb(result))); f.commit(); print('OFFICIAL',s,status, list(result.get('current',{})),result.get('reason',''),flush=True)
