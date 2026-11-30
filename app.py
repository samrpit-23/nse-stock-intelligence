import math
from urllib.parse import urlsplit
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import pandas as pd
import psycopg
import streamlit as st

st.set_page_config(page_title='NSE Stock Intelligence',layout='wide')
class DBConnectionError(Exception):
    pass

class DBSchemaError(Exception):
    pass

def connect_db(db):
    try:
        dsn = str(st.secrets[db]).strip()
        if not dsn.startswith(('postgresql://', 'postgres://')):
            raise DBConnectionError(f'{db}: expected a PostgreSQL URI, not a psql command.')
        return psycopg.connect(dsn, connect_timeout=30, sslmode='require')
    except psycopg.OperationalError as exc:
        msg = str(exc).lower()
        tests = [
            (('password authentication failed', 'authentication failed', 'invalid password'), 'Authentication failed: copy the current Neon connection URI.'),
            (('could not translate host', 'name or service not known', 'nodename nor servname'), 'DNS lookup failed: check Neon hostname.'),
            (('timeout', 'timed out'), 'Connection timed out: check Neon compute and network access.'),
            (('unsupported startup parameter', 'startup parameter'), 'Pooler rejected a startup parameter: use direct connection.'),
            (('does not exist',), 'Database or role not found: check Neon database and role selection.'),
            (('ssl', 'certificate', 'tls'), 'TLS connection failed: check connection URI and SSL settings.'),
            (('quota', 'compute limit', 'compute time'), 'Neon quota may be exhausted: check usage dashboard.'),
            (('connection refused', 'network is unreachable'), 'Database network connection failed.'),
        ]
        reason = next((label for keys,label in tests if any(k in msg for k in keys)), 'Connection failed; check Neon endpoint, access restrictions and usage. Raw error withheld for credential safety.')
        raise DBConnectionError(f'{db}: {reason}') from None

@st.cache_data(ttl=300,show_spinner=False)
def query(db, sql, params=()):
    with connect_db(db) as conn:
        with conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute("SET LOCAL search_path TO public, pg_catalog")
            cur.execute("SET LOCAL statement_timeout = '30000ms'")
            try:
                cur.execute(sql,params)
                return pd.DataFrame(cur.fetchall(),columns=[c.name for c in cur.description])
            except psycopg.errors.UndefinedTable as exc:
                import re
                match = re.search(r'relation "([A-Za-z0-9_.]+)" does not exist', str(exc))
                relation = match.group(1) if match else "unknown relation"
                raise DBSchemaError(f"{db}: missing or inaccessible relation: {relation}. Verify the Neon project, branch, database and schema.") from None
F='FINANCIAL_DB_URL'; M='MARKET_DB_URL'
def financial(sql,params=()): return query(F,sql,params)
def market(sql,params=()): return query(M,sql,params)
def show(df): st.dataframe(df,hide_index=True,use_container_width=True)
def detail(db,sql,symbol):
    d=query(db,sql,(symbol,)); return d.iloc[0].to_dict() if not d.empty else {}
def number(v):
    try: return float(v) if math.isfinite(float(v)) else None
    except (ValueError,TypeError): return None
def fmt(v):
    n=number(v); return '—' if n is None else f'₹{n:,.2f}'
def pct(v):
    n=number(v); return '—' if n is None else f'{n:.2f}%'

def results_data():
    r=financial("""SELECT r.symbol,c.segment,c.eligible,r.announced_at,r.period_end,r.status,r.checked_at,r.error,
        r.payload->>'consolidated' AS basis,
        r.payload->>'creation_Date' AS received_at_raw,
        r.payload->>'broadcast_Date' AS broadcast_raw,
        v.calculated_at AS valuation_at,
        v.payload->>'status' AS valuation_status
        FROM public.result_announcements r LEFT JOIN public.companies c USING(symbol)
        LEFT JOIN public.valuation_latest v USING(symbol)
        ORDER BY r.announced_at DESC NULLS LAST,r.symbol""")
    r['announced_at']=pd.to_datetime(r.announced_at,utc=True).dt.tz_convert('Asia/Kolkata')
    return r

def result_panel(r,overview=False):
    today=datetime.now(ZoneInfo('Asia/Kolkata')).date()
    day=r.announced_at.dt.date
    a,b,c,d=st.columns(4)
    a.metric('Today',int((day==today).sum())); b.metric('Yesterday',int((day==today-timedelta(days=1)).sum()))
    c.metric('Stored filings',len(r)); d.metric('Unknown date',int(r.announced_at.isna().sum()))
    st.caption('IST • Counts are filings, not unique companies. Unknown dates are not treated as today. Valuation snapshots are not proof of official result verification.')
    if r.announced_at.isna().any(): st.warning('Some announcement timestamps are missing. Run updated monitor to repair stored payloads.')
    if overview:
        show(r[['symbol','segment','announced_at','period_end','basis','status','valuation_status']].head(15))
    else:
        period=st.radio('Announced',['All','Today','Yesterday','Last 7 days','Last 30 days','Unknown date'],horizontal=True)
        if period=='Unknown date': r=r[r.announced_at.isna()]
        elif period!='All':
            n={'Today':0,'Yesterday':1,'Last 7 days':6,'Last 30 days':29}[period]
            r=r[(day>=today-timedelta(days=n)) & (day<=today-timedelta(days=1 if period=='Yesterday' else 0))]
        st.caption(f'{len(r)} matching filings'); show(r)

def main():
    st.title('NSE Stock Intelligence')
    st.caption('Personal research • database snapshots • provisional valuation, not trade advice')
    if st.sidebar.button('Refresh database view'): st.cache_data.clear(); st.rerun()
    page=st.sidebar.radio('Navigation',['Overview','Stock screener','Latest results','Company analysis','Valuation lab','Technical analysis','Swing scanner','Watchlist','Data health'])
    universe=financial('''SELECT c.symbol,c.name,c.segment,c.eligible,c.eligibility_reason,
        (v.payload->>'price')::double precision AS price,
        (v.payload->>'fair_value')::double precision AS fair_value,
        (v.payload->>'upside_pct')::double precision AS upside_pct,
        (v.payload->'ranking'->>'score')::double precision AS score,
        v.payload->>'method' AS method,v.payload->>'status' AS valuation_status,
        v.payload->>'reason' AS reason,
        (SELECT max(r.announced_at) FROM public.result_announcements r WHERE r.symbol=c.symbol) AS latest_result_at,
        v.calculated_at FROM public.companies c LEFT JOIN public.valuation_latest v USING(symbol)
        WHERE c.active ORDER BY c.symbol''')
    seg=st.sidebar.selectbox('Universe',['All','Nifty 500','Nifty Other','Unverified'])
    eligible=st.sidebar.checkbox('Eligible stocks only',value=True)
    df=universe.copy()
    if seg!='All': df=df[df.segment==seg]
    if eligible: df=df[df.eligible.eq(True)]
    if page=='Swing scanner':
        from swing import render
        render(st,df,market,show)
        return
    if page=='Overview':
        a,b,c,d=st.columns(4); a.metric('Listed universe',len(universe)); b.metric('Valuation records',int(universe.calculated_at.notna().sum())); c.metric('Estimated valuations',int(universe.valuation_status.eq('estimated').sum())); d.metric('Ranked stocks',int(universe.score.notna().sum()))
        st.subheader('Coverage by segment'); show(universe.groupby('segment',dropna=False).agg(listed=('symbol','size'),valuations=('calculated_at','count'),ranked=('score','count')).reset_index())
        st.subheader('Research candidates'); show(df[df.score.notna()].sort_values('score',ascending=False).head(20))
        st.subheader('Latest result announcements — all stocks'); result_panel(results_data(),overview=True)
    elif page=='Stock screener':
        search=st.text_input('Symbol or company name'); only=st.checkbox('Calculated records only',True)
        if search: df=df[df.symbol.str.contains(search,case=False,regex=False)|df.name.fillna('').str.contains(search,case=False,regex=False)]
        if only: df=df[df.calculated_at.notna()]
        method=st.selectbox('Valuation method',['All']+sorted(df.method.dropna().unique().tolist()))
        if method!='All': df=df[df.method==method]
        minscore=st.slider('Minimum score (0 includes unranked)',0,100,0)
        if minscore: df=df[df.score>=minscore]
        sort=st.selectbox('Sort by',['score','upside_pct','latest_result_at','symbol','price'])
        df=df.sort_values(sort,ascending=sort=='symbol',na_position='last'); st.caption(f'{len(df)} matching stocks'); show(df); st.download_button('Export filtered CSV',df.to_csv(index=False),'stocks.csv','text/csv')
    elif page=='Latest results':
        r=results_data()
        if seg!='All': r=r[r.segment==seg]
        if st.checkbox('Apply eligible-only filter to results',value=False): r=r[r.eligible.eq(True)]
        result_panel(r)
        st.subheader('Official XBRL analysis (pilot)')
        if financial("SELECT to_regclass('public.official_result_analysis') IS NOT NULL AS present").iloc[0]['present']:
            o=financial("""SELECT r.symbol,r.announced_at,r.period_end,a.status,a.payload->>'basis' AS basis,(a.payload->'current'->'revenue'->>'value')::float8/1e7 AS revenue_cr,(a.payload->'current'->'profit'->>'value')::float8/1e7 AS owner_profit_cr,(a.payload->'current'->'eps'->>'value')::float8 AS diluted_eps,(a.payload->'yoy_pct'->>'revenue')::float8 AS revenue_yoy_pct,(a.payload->'yoy_pct'->>'profit')::float8 AS profit_yoy_pct,a.payload->>'reason' AS note FROM public.official_result_analysis a JOIN public.result_announcements r USING(event_id) ORDER BY r.announced_at DESC NULLS LAST""")
            st.caption('Separate filing-level pilot results; parsed does not mean fully reconciled or incorporated in valuation. All filings, independent of filters above.'); show(o)
        else: st.info('Run official workflow once to initialise filing analysis.')
    elif page in ['Company analysis','Valuation lab','Technical analysis','Watchlist']:
        if page=='Watchlist':
            st.caption('Session watchlist; not saved across browser sessions.'); selected=st.multiselect('Stocks',universe.symbol.tolist(),key='watch'); show(universe[universe.symbol.isin(selected)]); return
        symbols=df.symbol.tolist()
        if not symbols: st.warning('No matching stocks. Adjust sidebar filters.'); return
        s=st.selectbox('Company',symbols,index=symbols.index('RRKABEL') if 'RRKABEL' in symbols else 0)
        v=detail(F,'SELECT payload,calculated_at FROM public.valuation_latest WHERE symbol=%s',s); p=v.get('payload') or {}; a=detail(F,'SELECT payload,calculated_at FROM public.analytics WHERE symbol=%s',s).get('payload') or {}
        st.subheader(s); cols=st.columns(4); cols[0].metric('Last price',fmt(p.get('price'))); cols[1].metric('Estimated fair value',fmt(p.get('fair_value'))); cols[2].metric('Upside / downside',pct(p.get('upside_pct'))); cols[3].metric('Score',str((p.get('ranking') or {}).get('score') or '—') if (p.get('ranking') or {}).get('score')!=0 else '0')
        st.caption(f"Model: {p.get('method')} | Status: {p.get('status')} | Calculated: {v.get('calculated_at','—')}")
        if p.get('reason'): st.warning(p['reason'])
        if page=='Company analysis':
            profile=detail(F,'SELECT payload FROM public.company_profiles WHERE symbol=%s',s).get('payload') or {}; st.write(profile.get('longBusinessSummary','Business description unavailable')); st.json({k:profile.get(k) for k in ['sector','industry','financialCurrency','marketCap','sharesOutstanding']}); st.subheader('Calculated metrics'); st.json(a)
            freq=st.radio('Frequency',['yearly','quarterly'],horizontal=True); stmt=st.selectbox('Statement',['income','balance','cashflow']); rows=financial('SELECT period_end,metric,value,source FROM public.financials WHERE symbol=%s AND frequency=%s AND statement=%s ORDER BY period_end DESC',(s,freq,stmt)); st.caption('Raw provider monetary units; verify financial currency. Missing values are not zero.');
            if not rows.empty: show(rows.pivot_table(index=['metric','source'],columns='period_end',values='value',aggfunc='first').reset_index())
            else: st.warning('Statement unavailable')
        elif page=='Technical analysis':
            prices=market('SELECT trading_date,open,high,low,close,adjusted_close,volume FROM public.daily_prices WHERE symbol=%s ORDER BY trading_date',(s,));
            if not prices.empty:
                prices['EMA20']=prices.close.ewm(span=20,adjust=False).mean(); prices['EMA50']=prices.close.ewm(span=50,adjust=False).mean(); st.line_chart(prices.set_index('trading_date')[['close','EMA20','EMA50']].tail(250)); st.bar_chart(prices.set_index('trading_date').volume.tail(90)); show(prices.tail(20).sort_values('trading_date',ascending=False))
            st.json(a); st.caption('No validated swing entry/stop-loss engine in this release.')
        else:
            st.subheader('Stored valuation scenarios'); scenarios=p.get('scenarios') or {}; show(pd.DataFrame([{'scenario':k,**x} for k,x in scenarios.items()])) if scenarios else st.info('No valid stored scenarios'); st.json(p.get('assumptions',{})); st.json(p.get('ranking',{}));
            for warning in p.get('warnings',[]): st.caption(warning)
            st.subheader('Interactive FCFF DCF sensitivity'); st.caption('Independent hypothetical calculation, not written to database. Not suitable for banks or NBFCs.')
            if p.get('method')!='fcff_dcf': st.info('No verified FCFF inputs for this company. Manual sensitivity disabled.'); return
            q=p.get('assumptions',{}); base=number(q.get('base_fcff')); debt=number(q.get('net_debt')); shares=number(q.get('shares'))
            if base is None or debt is None or not shares or base<=0 or shares<=0: st.warning('Required inputs missing'); return
            g=st.slider('FCFF growth (%)',-20.,30.,8.)/100; w=st.slider('WACC (%)',5.,25.,13.)/100; t=st.slider('Terminal growth (%)',0.,8.,4.)/100
            if t>=w: st.error('WACC must exceed terminal growth'); return
            flows=[base*(1+g)**i for i in range(1,6)]; pv=[x/(1+w)**i for i,x in enumerate(flows,1)]; tv=flows[-1]*(1+t)/(w-t); ev=sum(pv)+tv/(1+w)**5; fair=(ev-debt)/shares
            st.metric('Scenario fair value',fmt(fair) if fair>0 else 'Non-positive equity value'); show(pd.DataFrame({'year':range(1,6),'FCFF INR':flows,'PV INR':pv})); st.write({'terminal_value_INR':tv,'enterprise_value_INR':ev,'net_debt_INR':debt,'shares':shares})
    else:
        st.subheader('Database health'); show(financial("SELECT relname AS table_name,n_live_tup AS estimated_rows,pg_size_pretty(pg_total_relation_size(relid)) AS size FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC")); show(market("SELECT relname AS table_name,n_live_tup AS estimated_rows,pg_size_pretty(pg_total_relation_size(relid)) AS size FROM pg_stat_user_tables ORDER BY pg_total_relation_size(relid) DESC")); st.subheader('Recent sync attempts'); show(financial('SELECT * FROM public.sync_state ORDER BY last_attempt DESC LIMIT 100')); st.subheader('Valuation status'); show(universe.groupby('valuation_status',dropna=False).size().reset_index(name='companies'))
if st.sidebar.button('Test both database connections'):
    for db in (F, M):
        try:
            with connect_db(db) as conn:
                with conn.cursor() as cur:
                    cur.execute('SELECT 1')
                    cur.fetchone()
            st.sidebar.success(f'{db}: connected')
        except DBConnectionError as exc:
            st.sidebar.error(str(exc))
        except Exception as exc:
            st.sidebar.error(f'{db}: {type(exc).__name__} (details withheld)')
if st.sidebar.checkbox('Database diagnostics (no joins)', value=False):
    st.title('Independent database checks')
    st.caption('Read-only checks. No cross-database joins, no passwords displayed.')
    for db, tables in [(F, ['companies','financials','valuation_latest']), (M, ['daily_prices'])]:
        st.subheader(db)
        try:
            st.write('Configured hostname:', urlsplit(str(st.secrets[db]).strip()).hostname)
            with connect_db(db) as conn:
                conn.execute('SET TRANSACTION READ ONLY')
                cur = conn.execute("SELECT current_database(), current_user, current_schema(), current_setting('search_path'), pg_size_pretty(pg_database_size(current_database()))")
                show(pd.DataFrame(cur.fetchall(), columns=['database','role','schema','search_path','size']))
                cur = conn.execute("SELECT n.nspname AS schema_name,c.relname AS relation,has_schema_privilege(n.oid,'USAGE') AS schema_usage,has_table_privilege(c.oid,'SELECT') AS can_select FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT IN ('pg_catalog','information_schema') AND n.nspname NOT LIKE 'pg_toast%%' AND c.relkind IN ('r','p','v','m','f') ORDER BY 1,2")
                show(pd.DataFrame(cur.fetchall(), columns=[c.name for c in cur.description]))
            for table in tables:
                try:
                    from psycopg import sql
                    with connect_db(db) as conn:
                        conn.execute('SET TRANSACTION READ ONLY')
                        count = conn.execute(sql.SQL('SELECT count(*) FROM {}.{}').format(sql.Identifier('public'),sql.Identifier(table))).fetchone()[0]
                    st.success(f'public.{table}: {count:,} rows')
                except psycopg.Error as exc:
                    st.error(f'public.{table}: {type(exc).__name__} / SQLSTATE {exc.sqlstate}')
        except DBConnectionError as exc:
            st.error(str(exc))
        except Exception as exc:
            st.error(f'Diagnostic failed: {type(exc).__name__} (details withheld)')
    st.stop()
try: main()
except (DBConnectionError, DBSchemaError) as exc:
    st.error(str(exc))
except Exception as exc:
    st.error(f'Database or application error ({type(exc).__name__}). Check Streamlit secrets, database permissions and schema. Credentials are not displayed.')
