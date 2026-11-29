"""Conservative, reproducible valuation estimates; all monetary inputs in INR."""
import math
from statistics import median
from datetime import date

VERSION='1.2'
def num(x):
    try:
        x=float(x); return x if math.isfinite(x) else None
    except (TypeError,ValueError): return None

def pick(row,*keys):
    for k in keys:
        v=num(row.get(k))
        if v is not None: return v
    return None

def dcf(fcf, growth, wacc, terminal, net_debt, shares):
    if fcf<=0 or shares<=0 or not (-1<growth) or not (0<=terminal<wacc):
        raise ValueError('Invalid DCF assumptions')
    flows=[fcf*(1+growth)**i for i in range(1,6)]
    pv=[v/(1+wacc)**i for i,v in enumerate(flows,1)]
    tv=flows[-1]*(1+terminal)/(wacc-terminal)
    enterprise=sum(pv)+tv/(1+wacc)**5
    return {'projected_fcff':flows,'discounted_fcff':pv,'terminal_value':tv,'enterprise_value':enterprise,'equity_value':enterprise-net_debt,'fair_value':(enterprise-net_debt)/shares,'growth':growth,'wacc':wacc,'terminal_growth':terminal}

def evaluate(rows, profile, a, symbol):
    tables={}
    for freq,stmt,period,metric,value in rows:
        tables.setdefault((freq,stmt),{}).setdefault(period,{})[metric]=value
    def latest(freq,stmt):
        t=tables.get((freq,stmt),{}); return (max(t),t[max(t)]) if t else (None,{})
    di,inc=latest('yearly','income'); db,bal=latest('yearly','balance'); dc,cf=latest('yearly','cashflow')
    qb,qbal=latest('quarterly','balance')
    if qb and (not db or qb>=db): db,bal=qb,qbal
    sector=str(profile.get('sector') or '').lower(); industry=str(profile.get('industry') or '').lower()
    financial=('financial' in sector or any(k in industry for k in ('bank','insurance','credit services','mortgage','capital market','asset management')) or symbol in {'HDFCBANK','APTUS','BSE'})
    regulated=('bank' in industry or 'mortgage' in industry or 'credit services' in industry or symbol in {'HDFCBANK','APTUS'}) and 'insurance' not in industry
    price=num(a.get('close')); shares=num(profile.get('sharesOutstanding')); currency=profile.get('financialCurrency')
    earnings=pick(inc,'NetIncomeCommonStockholders','NetIncome'); equity=pick(bal,'StockholdersEquity','CommonStockEquity'); debt=pick(bal,'TotalDebt'); cash=pick(bal,'CashCashEquivalentsAndShortTermInvestments','CashAndCashEquivalents')
    rev=pick(inc,'TotalRevenue'); ebit=pick(inc,'EBIT','OperatingIncome'); cfo=pick(cf,'OperatingCashFlow'); capex=pick(cf,'CapitalExpenditure'); fcf=(cfo-abs(capex)) if cfo is not None and capex is not None else None
    annual_balance=tables.get(('yearly','balance'),{}); matched=annual_balance.get(di,{})
    annual_equity=pick(matched,'StockholdersEquity','CommonStockEquity'); roe=earnings/annual_equity if earnings is not None and annual_equity and annual_equity>0 else None
    metrics={'roe_end_equity':roe,'net_margin':earnings/rev if earnings is not None and rev and rev>0 else None,'debt_to_equity':debt/equity if debt is not None and equity and equity>0 else None,'cash_conversion':cfo/earnings if cfo is not None and earnings and earnings>0 and dc==di else None,'annual_cfo_less_capex':fcf,'book_value_per_share':equity/shares if equity is not None and shares and shares>0 else None}
    result={'model_version':VERSION,'symbol':symbol,'method':None,'status':'unavailable','reason':None,'price':price,'financial_currency':currency,'annual_income_period':str(di) if di else None,'annual_cashflow_period':str(dc) if dc else None,'balance_period':str(db) if db else None,'metrics':metrics,'scenarios':{},'assumptions':{},'warnings':['Annual cash flows are not refreshed by quarterly income results alone.','Valuation is a scenario estimate, not a swing target.']}
    scenarios={}
    if currency!='INR' or not shares or shares<=0 or not price or price<=0:
        result['reason']='Missing INR financial currency, price or share count'
    elif not di or (date.today()-di).days>550 or not db or (date.today()-db).days>550:
        result['reason']='Missing or stale annual income / balance sheet'
    elif financial:
        if regulated and roe is not None and roe>0 and equity and equity>0:
            result['method']='justified_pb'; result['assumptions']={'roe_proxy':roe,'cost_of_equity':.14,'growth':.04,'book_value_per_share':equity/shares}
            for name,ke,g in [('bear',.16,.03),('base',.14,.04),('bull',.12,.05)]:
                sustainable=min(g,roe*.8); pb=(roe-sustainable)/(ke-sustainable)
                scenarios[name]={'fair_value':max(0,equity/shares*pb),'justified_pb':pb,'cost_of_equity':ke,'growth':sustainable}
        else: result['reason']='Sector requires a dedicated valuation model or valid positive ROE/book equity'
    else:
        # Reconstruct FCFF from operating profit, noncash D&A, signed working-capital cash impact and capex.
        da=pick(cf,'DepreciationAndAmortization','DepreciationAmortizationDepletion'); wc=pick(cf,'ChangeInWorkingCapital'); tax=pick(inc,'TaxProvision'); pretax=pick(inc,'PretaxIncome')
        if dc!=di or any(v is None for v in (ebit,da,wc,capex,debt,cash)):
            result['reason']='Aligned annual EBIT, D&A, working capital, capex, debt and cash required'
        else:
            rate=min(.35,max(.15,tax/pretax)) if tax is not None and pretax and pretax>0 else .25
            base=ebit*(1-rate)+da+wc-abs(capex)
            annual_fcff=[]
            for period, income in sorted(tables.get(('yearly','income'),{}).items(),reverse=True)[:3]:
                flow=tables.get(('yearly','cashflow'),{}).get(period,{})
                e=pick(income,'EBIT','OperatingIncome'); d=pick(flow,'DepreciationAndAmortization','DepreciationAmortizationDepletion'); w=pick(flow,'ChangeInWorkingCapital'); c=pick(flow,'CapitalExpenditure')
                t=pick(income,'TaxProvision'); pt=pick(income,'PretaxIncome')
                if all(v is not None for v in (e,d,w,c)):
                    tr=min(.35,max(.15,t/pt)) if t is not None and pt and pt>0 else .25
                    annual_fcff.append({'period':str(period),'fcff':e*(1-tr)+d+w-abs(c)})
            latest_base=base
            if len(annual_fcff)==3 and sum(x['fcff']>0 for x in annual_fcff)>=2: base=median(x['fcff'] for x in annual_fcff)
            revenues=[(d,pick(v,'TotalRevenue')) for d,v in sorted(tables.get(('yearly','income'),{}).items()) if pick(v,'TotalRevenue') is not None and pick(v,'TotalRevenue')>0]
            growth=.08; growth_basis='default 8% assumption'
            if len(revenues)>=3:
                old,new=revenues[-3],revenues[-1]; years=(new[0]-old[0]).days/365.25
                if 1.7<=years<=2.3:
                    growth=max(-.05,min(.15,(new[1]/old[1])**(1/years)-1)); growth_basis='bounded historical revenue CAGR proxy, not FCFF forecast' 
            result['method']='fcff_dcf'; result['assumptions']={'base_fcff':base,'ebit':ebit,'tax_rate':rate,'depreciation':da,'working_capital_cash_impact':wc,'capex':abs(capex),'net_debt':debt-cash,'shares':shares,'forecast_years':5,'growth_basis':growth_basis,'latest_fcff':latest_base,'historical_fcff':annual_fcff,'normalised_fcff':base,'base_growth':growth}
            if base<=0: result['reason']='Non-positive annual FCFF; standard DCF not suitable'
            else:
                for name,g,w,t in [('bear',max(-.15,growth-.05),.15,.03),('base',growth,.13,.04),('bull',min(.20,growth+.05),.11,.05)]: scenarios[name]=dcf(base,g,w,t,debt-cash,shares)
    if scenarios and any(x['fair_value']<=0 for x in scenarios.values()):
        scenarios={}; result['reason']='DCF scenario implies non-positive equity value; not a usable price estimate'
    # Earnings-based sensitivity, not a market-peer estimate. Only aligned INR EPS.
    if not scenarios and currency=='INR' and price and price>0 and di and (date.today()-di).days<=550 and not regulated and 'insurance' not in industry:
        eps=num(a.get('DilutedEPS_ttm'))
        if eps is None: eps=pick(inc,'DilutedEPS','BasicEPS')
        if eps and eps>0:
            growth=num(a.get('NetIncome_yoy_pct'))
            g=max(0,min(.12,growth/100)) if growth is not None else .04
            result['method']='earnings_yield_sensitivity'; result['assumptions']={'eps':eps,'growth_proxy':g,'multiples':'illustrative hurdle-rate sensitivity; not peer PE','previous_reason':result['reason']}
            for name,rate in [('bear',.18),('base',.14),('bull',.11)]:
                multiple=(1+g)/rate
                scenarios[name]={'fair_value':eps*multiple,'pe_multiple':multiple,'earnings_yield_hurdle':rate}
            result['warnings'].append('Earnings sensitivity is not DCF or a verified market-relative valuation.')
    if scenarios:
        fair=scenarios['base']['fair_value']; result.update(status='estimated',reason=None,scenarios=scenarios,fair_value=fair,upside_pct=(fair/price-1)*100,buy_below_20pct=fair*.8)
    # Separate auditable quality and technical components; no zero imputation.
    checks=[]
    def check(name,value,threshold,higher=True):
        if value is not None: checks.append({'metric':name,'value':value,'threshold':threshold,'pass':value>=threshold if higher else value<=threshold})
    check('roe',roe,.12); check('profit_positive',earnings,1); check('revenue_yoy_pct',num(a.get('TotalRevenue_yoy_pct')),5); check('profit_yoy_pct',num(a.get('NetIncome_yoy_pct')),5)
    if not financial:
        check('debt_to_equity',metrics['debt_to_equity'],1,False); check('cash_conversion',metrics['cash_conversion'],.8)
    expected=4 if financial else 6
    quality=100*sum(c['pass'] for c in checks)/len(checks) if len(checks)>=expected-1 else None
    ema20=num(a.get('ema20')); ema50=num(a.get('ema50')); rsi=num(a.get('rsi14'))
    technical=100*((price>=ema20)+(ema20>=ema50)+(40<=rsi<=65))/3 if all(v is not None for v in (price,ema20,ema50,rsi)) else None
    upside=result.get('upside_pct'); valuation=max(0,min(100,50+upside)) if upside is not None else None
    score=.45*quality+.35*valuation+.20*technical if all(v is not None for v in (quality,valuation,technical)) else None
    result['ranking']={'score':score,'quality_score':quality,'valuation_score':valuation,'technical_score':technical,'quality_checks':checks,'quality_coverage':len(checks)/expected,'weights':{'quality':.45,'valuation':.35,'technical':.20},'status':'provisional' if score is not None else 'insufficient_data'}
    result['input_coverage']={'quality_checks_available':len(checks),'quality_checks_expected':expected,'fraction':len(checks)/expected,'note':'Coverage only, not valuation accuracy or confidence probability'}
    return result


def persist(f,s,a):
    from psycopg.types.json import Jsonb
    rows=f.execute("SELECT frequency,statement,period_end,metric,value FROM financials WHERE symbol=%s AND source='yfinance'",(s,)).fetchall()
    p=f.execute('SELECT payload FROM company_profiles WHERE symbol=%s',(s,)).fetchone()
    result=evaluate(rows,p[0] if p else {},a,s)
    f.execute('INSERT INTO valuation_latest(symbol,payload) VALUES(%s,%s) ON CONFLICT(symbol) DO UPDATE SET payload=excluded.payload,calculated_at=now()', (s,Jsonb(result)))
    f.execute('INSERT INTO valuation_history(symbol,payload) SELECT %s,%s WHERE NOT EXISTS (SELECT 1 FROM (SELECT payload FROM valuation_history WHERE symbol=%s ORDER BY calculated_at DESC LIMIT 1) x WHERE x.payload=%s)',(s,Jsonb(result),s,Jsonb(result)))
    print('VALUATION',s,result['status'],result.get('method'),result.get('fair_value'),result['ranking']['score'],result['reason'] or '',flush=True)
    return result
