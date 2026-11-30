"""Conservative pilot: extract unambiguous INR quarterly facts from NSE XBRL instances."""
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit, urljoin
import hashlib
import json
from collections import Counter
import math
import time
import xml.etree.ElementTree as ET
import requests

X='http://www.xbrl.org/2003/instance'
TAGS={'revenue':('RevenueFromOperations',),'profit':('ProfitLossAttributableToOwnersOfParent',),'eps':('DilutedEarningsLossPerShare','DilutedEarningsPerShare')}
HOSTS={'nsearchives.nseindia.com','nsearchives.nseindia.in','archives.nseindia.com','www.nseindia.com','www.nseindia.in'}
def local(s): return s.rsplit('}',1)[-1]
PARSER_VERSION = "2.1"
def parse(raw,end,isin,symbol=None):
    if len(raw)>12_000_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper(): raise ValueError('Unsafe or oversized XML')
    root=ET.fromstring(raw)
    if root.tag!=f'{{{X}}}xbrl': raise ValueError('Not an XBRL instance')
    end=date.fromisoformat(str(end)); expected=(isin or '').strip().upper()
    if not expected: raise ValueError('Missing expected ISIN')
    contexts={}; units={}; meta={}
    for c in root.findall(f'{{{X}}}context'):
        if any(local(n.tag) in ('segment','scenario','explicitMember','typedMember') for n in c.iter()): continue
        ident=c.findtext(f'.//{{{X}}}identifier'); start=c.findtext(f'.//{{{X}}}startDate'); stop=c.findtext(f'.//{{{X}}}endDate')
        if not ident or not start or not stop: continue
        try: a,b=date.fromisoformat(start),date.fromisoformat(stop)
        except ValueError: continue
        contexts[c.get('id')]=(ident.strip(),a,b)
    for n in root:
        if local(n.tag) in ('ISIN','Symbol','NatureOfReportStandaloneConsolidated','DescriptionOfPresentationCurrency') and n.get('contextRef') in contexts:
            meta.setdefault(n.get('contextRef'),{}).setdefault(local(n.tag),set()).add((n.text or '').strip().upper())
    identities=set(); bases=set()
    for cid,m in meta.items():
        ident,a,b=contexts[cid]
        if b!=end or m.get('ISIN')!={expected}: continue
        if symbol and m.get('Symbol')!={symbol.upper()}: continue
        if m.get('DescriptionOfPresentationCurrency')!={'INR'}: continue
        basis=m.get('NatureOfReportStandaloneConsolidated',set())
        if len(basis)==1 and next(iter(basis)) in ('STANDALONE','CONSOLIDATED'):
            identities.add(ident); bases.update(basis)
    if len(identities)!=1 or len(bases)!=1: raise ValueError('Unverified or ambiguous filing identity/report basis')
    identity=next(iter(identities)); basis=next(iter(bases))
    for u in root.findall(f'{{{X}}}unit'):
        measures=[(n.text or '').split(':')[-1] for n in u.iter() if local(n.tag)=='measure']
        divide=any(local(n.tag)=='divide' for n in u.iter()); units[u.get('id')]='INR/share' if divide and measures==['INR','shares'] else 'INR' if not divide and measures==['INR'] else None
    tags={'revenue':('RevenueFromOperations',),'total_pat':('ProfitLossForPeriod',),'profit':('ProfitLossForPeriod',) if basis=='STANDALONE' else ('ProfitOrLossAttributableToOwnersOfParent','ProfitLossAttributableToOwnersOfParent'),'eps':('DilutedEarningsLossPerShareFromContinuingAndDiscontinuedOperations','DilutedEarningsLossPerShare','DilutedEarningsPerShare')}
    def facts(target):
        out={}
        for metric,names in tags.items():
            for name in names:
                found=[]
                for n in root:
                    ctx=contexts.get(n.get('contextRef'))
                    if local(n.tag)!=name or not ctx or ctx[0]!=identity or ctx[2]!=target or not 75<=(ctx[2]-ctx[1]).days<=105 or units.get(n.get('unitRef'))!=('INR/share' if metric=='eps' else 'INR'): continue
                    try: v=float(Decimal((n.text or '').strip()))
                    except (InvalidOperation,ValueError,OverflowError): continue
                    if math.isfinite(v): found.append((v,ctx[1].isoformat(),n.get('contextRef')))
                if found:
                    if len({(x[0],x[1]) for x in found})==1: out[metric]={'value':found[0][0],'tag':name,'start':found[0][1],'context':found[0][2]}
                    break
        return out
    current=facts(end)
    if not current: raise ValueError('No unambiguous quarterly facts; half-year/YTD not treated as quarter')
    prior_candidates=sorted({b for ident,a,b in contexts.values() if ident==identity and 75<=(b-a).days<=105 and 350<=(end-b).days<=380})
    prior=prior_candidates[0] if len(prior_candidates)==1 else None
    previous=facts(prior) if prior else {}; growth={k:(current[k]['value']/previous[k]['value']-1)*100 for k in current.keys() & previous.keys() if previous[k]['value']>0}
    return {'current':current,'prior_year':previous,'yoy_pct':growth,'period_end':str(end),'prior_period':str(prior) if prior else None,'basis':basis.lower(),'parser_version':PARSER_VERSION,'sha256':hashlib.sha256(raw).hexdigest()}

def inspect_instance(raw, expected_end, expected_isin):
    """Bounded public filing metadata; no credentials or full XML in logs."""
    if len(raw)>12_000_000 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        return {'error':'Unsafe or oversized XML'}
    root=ET.fromstring(raw)
    contexts=[]
    for c in root.findall(f'{{{X}}}context'):
        contexts.append({'id':c.get('id'),'identifier':c.findtext(f'.//{{{X}}}identifier'),
            'start':c.findtext(f'.//{{{X}}}startDate'),'end':c.findtext(f'.//{{{X}}}endDate'),
            'instant':c.findtext(f'.//{{{X}}}instant'),
            'dimensions':[(n.get('dimension'),(n.text or '').strip()[:150]) for n in c.iter() if local(n.tag) in ('explicitMember','typedMember')]})
    units={u.get('id'):[(n.text or '') for n in u.iter() if local(n.tag)=='measure'] for u in root.findall(f'{{{X}}}unit')}
    candidates=[]
    tags=Counter()
    for n in root:
        name=local(n.tag); low=name.lower()
        if n.get('contextRef'): tags[name]+=1
        if any(k in low for k in ('isin','revenue','profit','earningspershare','earningsloss','currency','consolidat','reportingperiod','symbol','income','diluted','basic')) and n.get('contextRef'):
            if len(candidates)<100: candidates.append({'tag':name,'context':n.get('contextRef'),'unit':n.get('unitRef'),'decimals':n.get('decimals'),'value':(n.text or '').strip()[:100]})
    return {'root':root.tag,'expected_end':str(expected_end),'expected_isin':expected_isin,
            'context_count':len(contexts),'contexts':contexts[:40],'units':units,'candidate_facts':candidates,'tag_names':sorted(tags)[:250], 'sha256':hashlib.sha256(raw).hexdigest()}

def validate_url(url):
    p=urlsplit(url)
    if p.scheme!='https' or p.hostname not in HOSTS or p.username or p.password or p.port not in (None,443):
        raise ValueError('Unsupported official URL')
    return p

class FilingSession:
    """Normal first-party HTTP session; respect access denials and rate limits."""
    def __init__(self):
        self.session=requests.Session()
        self.session.headers.update({'User-Agent':'NSE personal research pipeline/1.1','Accept':'application/xml,text/xml,application/octet-stream,*/*'})
        self.warmed=set(); self.denied={}
    def close(self): self.session.close()
    def warm(self, url):
        p=validate_url(url)
        # Cookies are scoped by the server; never copy them across domains.
        origin=p.scheme+'://'+p.netloc
        if origin in self.denied: raise ValueError(self.denied[origin])
        if origin in self.warmed: return
        self.warmed.add(origin)
        try:
            with self.session.get(origin+'/',timeout=(8,12),stream=True,allow_redirects=False) as r:
                print('XBRL SESSION',p.hostname,'HTTP',r.status_code,flush=True)
                if r.status_code in (401,403,429):
                    self.denied[origin]=f'Origin access restricted: HTTP {r.status_code}'
                    raise ValueError(self.denied[origin])
        except requests.RequestException as exc:
            print('XBRL SESSION',p.hostname,type(exc).__name__,flush=True)
    def fetch(self,url):
        p=validate_url(url)
        self.warm(url)
        for attempt in range(2):
            try:
                target=url
                for redirect in range(4):
                    host=validate_url(target).hostname
                    start=time.monotonic()
                    with self.session.get(target,timeout=(10,45),stream=True,allow_redirects=False) as r:
                        print('XBRL HTTP',host,r.status_code,round(time.monotonic()-start,1),'seconds',flush=True)
                        if r.status_code in (301,302,303,307,308):
                            if not r.headers.get('Location'): raise ValueError('Redirect without location')
                            target=urljoin(target,r.headers['Location']); validate_url(target); continue
                        if r.status_code in (401,403,429):
                            self.denied[p.scheme+'://'+p.netloc]=f'XBRL access restricted: HTTP {r.status_code}; no retry'
                            raise ValueError(self.denied[p.scheme+'://'+p.netloc])
                        if r.status_code!=200: raise ValueError(f'XBRL HTTP {r.status_code}')
                        buf=bytearray()
                        for chunk in r.iter_content(65536):
                            buf.extend(chunk)
                            if len(buf)>12_000_000: raise ValueError('Oversized filing')
                        if bytes(buf[:256]).lstrip().lower().startswith((b'<!doctype html',b'<html')): raise ValueError('HTML response instead of XBRL')
                        return bytes(buf)
                raise ValueError('Too many redirects')
            except (requests.Timeout,requests.ConnectionError) as exc:
                print('XBRL TRANSPORT',p.hostname,type(exc).__name__, 'attempt',attempt+1,flush=True)
                if attempt: raise
                time.sleep(3)

def fetch(url):
    client=FilingSession()
    try: return client.fetch(url)
    finally: client.close()

def network_reason(exc):
    if isinstance(exc,requests.exceptions.SSLError): return 'TLS/SSL error'
    if isinstance(exc,requests.ConnectTimeout): return 'Connect timeout'
    if isinstance(exc,requests.ReadTimeout): return 'Read timeout'
    if isinstance(exc,requests.ConnectionError):
        msg=str(exc).lower()
        if 'read timed out' in msg: return 'Read timeout (stream)'
        if any(x in msg for x in ('name resolution','getaddrinfo','failed to resolve')): return 'DNS resolution failure'
        return 'Connection error'
    return type(exc).__name__

def run(f,limit):
    from psycopg.types.json import Jsonb
    f.execute('''CREATE TABLE IF NOT EXISTS public.official_result_analysis(event_id text PRIMARY KEY REFERENCES public.result_announcements(event_id), status text NOT NULL, payload jsonb NOT NULL, checked_at timestamptz DEFAULT now())'''); f.commit()
    rows=f.execute('''SELECT r.event_id,r.symbol,r.period_end,r.payload,c.isin FROM public.result_announcements r LEFT JOIN public.companies c USING(symbol) LEFT JOIN public.official_result_analysis a USING(event_id) WHERE a.event_id IS NULL OR (a.status <> 'parsed' AND (a.payload->>'parser_version' IS DISTINCT FROM '2.1' OR a.checked_at < now()-interval '12 hours' OR a.payload->>'reason' IN ('Network request failed','No unambiguous quarterly INR facts with matching ISIN; taxonomy/context needs review') AND NOT (a.payload ? 'diagnostics'))) ORDER BY CASE WHEN a.payload ? 'diagnostics' AND a.payload->>'parser_version' IS DISTINCT FROM '2.1' THEN 0 WHEN a.event_id IS NULL THEN 1 ELSE 2 END,r.announced_at DESC NULLS LAST LIMIT %s''',(limit,)).fetchall(); f.commit()
    client=FilingSession()
    try:
        for eid,s,end,p,isin in rows:
            url=p.get('xbrl'); basis=str(p.get('consolidated') or 'unknown'); status='pending'; result={'basis':basis,'parser_version':PARSER_VERSION}
            try:
                if not isinstance(url,str) or not url or not end: raise ValueError('Missing XBRL URL or period')
                raw=client.fetch(url)
                result['url']=url
                try:
                    result.update(parse(raw,end,isin,s)); status='parsed' if {'revenue','profit','eps'} <= result['current'].keys() else 'partial'
                except (ValueError,ET.ParseError):
                    try:
                        result['diagnostics']=inspect_instance(raw,end,isin)
                        print('XBRL_DIAGNOSTICS',s,json.dumps(result['diagnostics'],ensure_ascii=True),flush=True)
                    except (ValueError,ET.ParseError) as exc:
                        print('XBRL_DIAGNOSTICS unavailable',s,type(exc).__name__,flush=True)
                    raise
            except (ValueError,ET.ParseError,requests.RequestException) as exc: result['reason']=str(exc)[:300] if not isinstance(exc,requests.RequestException) else network_reason(exc)
            f.execute('INSERT INTO public.official_result_analysis(event_id,status,payload) VALUES(%s,%s,%s) ON CONFLICT(event_id) DO UPDATE SET status=excluded.status,payload=excluded.payload,checked_at=now()',(eid,status,Jsonb(result))); f.commit(); print('OFFICIAL',s,status, list(result.get('current',{})),result.get('reason',''),flush=True)
    finally: client.close()
