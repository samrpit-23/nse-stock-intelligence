"""Read-only, end-of-day research scanner. All levels use latest raw price scale."""
import numpy as np
import pandas as pd

def rsi(s):
    d=s.diff(); g=d.clip(lower=0).ewm(alpha=1/14,adjust=False,min_periods=14).mean(); l=(-d.clip(upper=0)).ewm(alpha=1/14,adjust=False,min_periods=14).mean()
    return (100-100/(1+g/l)).where(l!=0, np.where(g>0,100,50))

def pivots(s,low=True):
    a=s.to_numpy(); return [(i,float(a[i])) for i in range(2,len(a)-2) if (a[i]<min(a[i-2:i]) and a[i]<=min(a[i+1:i+3])) if low] if low else [(i,float(a[i])) for i in range(2,len(a)-2) if a[i]>max(a[i-2:i]) and a[i]>=max(a[i+1:i+3])]

def analyze(frame, today, max_stop=2., min_reward=2., target_pct=3., near=3.):
    p=frame.copy().sort_values('trading_date').drop_duplicates('trading_date'); p['trading_date']=pd.to_datetime(p.trading_date)
    for c in ['open','high','low','close','adjusted_close','volume']: p[c]=pd.to_numeric(p[c],errors='coerce')
    if len(p)<125: return {'status':'Insufficient history'}
    if p[['high','low','close','adjusted_close','volume']].tail(125).isna().any().any() or (p[['close','adjusted_close','low','high']].tail(125)<=0).any().any(): return {'status':'Missing/invalid OHLCV'}
    p=p.dropna(subset=['high','low','close','adjusted_close','volume']); p=p[(p.close>0)&(p.adjusted_close>0)&(p.low>0)&(p.high>=p.low)&(p.close>=p.low)&(p.close<=p.high)&(p.volume>=0)]
    if len(p)<125 or p.trading_date.iloc[-1]!=pd.to_datetime(frame.trading_date).max(): return {'status':'Invalid recent bar'}
    close=float(p.close.iloc[-1]); ratio=(p.adjusted_close/p.close)/(p.adjusted_close.iloc[-1]/close)
    h=p.high*ratio; l=p.low*ratio; c=p.close*ratio; prev=c.shift(); tr=pd.concat([h-l,(h-prev).abs(),(l-prev).abs()],axis=1).max(axis=1); atr=float(tr.ewm(alpha=1/14,adjust=False,min_periods=14).mean().iloc[-1]); rrsi=rsi(c)
    w=pd.DataFrame({'high':h,'low':l,'close':c,'date':p.trading_date}).set_index('date').resample('W-FRI').agg({'high':'max','low':'min','close':'last'}).dropna(); w=w[w.index.date<=today] # exclude unfinished week
    lows=pivots(l); highs=pivots(h,False); wl=pivots(w.low); wh=pivots(w.high,False)
    supports=[v for i,v in lows if i>=len(p)-90 and v<=close]; weekly=[v for i,v in wl if i>=len(w)-26 and v<=close]; resist=[v for i,v in highs if i>=len(p)-125 and v>close]+[v for i,v in wh if i>=len(w)-40 and v>close]
    support=max(supports,default=None); ws=max(weekly,default=None); resistance=min(resist,default=None)
    div=False
    if len(lows)>=2:
        (i,a),(j,b)=lows[-2:]; div=bool(j-i>=5 and len(p)-1-j<=12 and b<a and rrsi.iloc[j]>rrsi.iloc[i]+3)
    ema20=float(c.ewm(span=20,adjust=False).mean().iloc[-1]); ema50=float(c.ewm(span=50,adjust=False).mean().iloc[-1]); traded=float((p.close*p.volume).tail(20).median()); age=(today-p.trading_date.iloc[-1].date()).days
    fall=float((1-c.iloc[-15]/h.iloc[-90:-15].max())*100); width=float((h.tail(15).max()/l.tail(15).min()-1)*100); consolidation=fall>=15 and width<=10
    ds=(close/support-1)*100 if support else None; dw=(close/ws-1)*100 if ws else None; dr=float(rrsi.iloc[-1]); wr=float(rsi(w.close).iloc[-1]) if len(w)>=16 else None
    score=20*bool(ds is not None and ds<=near)+20*bool(dw is not None and dw<=near)+15*bool(30<=dr<=50)+15*div+15*consolidation+15*bool(close>=ema20 and ema20>=ema50)
    out={'price':close,'price_date':p.trading_date.iloc[-1].date(),'age_days':age,'rsi_daily':dr,'rsi_weekly':wr,'atr':atr,'ema20':ema20,'ema50':ema50,'support':support,'weekly_support':ws,'resistance':resistance,'distance_support_pct':ds,'distance_weekly_pct':dw,'bullish_divergence':div,'fall_consolidation':consolidation,'median_turnover':traded,'setup_score':score,'status':'Watch'}
    if age>4 or age<0: out['status']='Stale prices'; return out
    if close<10 or traded<2.5e6: out['status']='Liquidity/price filter'; return out
    if not support or not resistance or ds>near or atr<=0: return out
    stop=support-.25*atr; risk=close-stop; target=min(close*(1+target_pct/100),resistance); reward=target-close
    if stop<=0 or risk<=0 or reward<=0: return out
    out.update(stop=stop,target1=min(close*1.02,target),target2=target,risk_pct=100*risk/close,reward_pct=100*reward/close,rr=reward/risk,entry_low=max(support,stop+0.01),entry_high=min(stop/(1-max_stop/100), (target+min_reward*stop)/(1+min_reward),support*(1+near/100)))
    if out['entry_high']<out['entry_low']: out['status']='No feasible entry'; return out
    if risk/close*100<=max_stop and reward/risk>=min_reward and reward/close>=.02 and out['entry_low']<=close<=out['entry_high']: out['status']='Research candidate'
    else: out['status']='Wait / risk too high'
    return out

def render(st, universe, market, show):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    st.header('Swing Trading Intelligence'); st.caption('EOD research only • price-based levels, not forecasts • no automatic orders')
    st.write('Confirmed daily/weekly pivots, RSI divergence, consolidation and risk-aware entry zones. Financial valuation remains separate.')
    a,b,c=st.columns(3); max_stop=a.number_input('Max stop distance %',.1,10.,.5,.1); min_rr=b.number_input('Minimum reward/risk',1.,10.,2.,.5); target=c.number_input('Target ceiling %',2.,15.,3.,.5)
    near=st.slider('Maximum distance from daily support %',.5,10.,3.,.5)
    symbols=universe.symbol.dropna().unique().tolist()
    if not symbols: st.info('No stocks match sidebar filters.'); return
    if st.button('Scan stored prices',type='primary'):
        rows=[]; today=datetime.now(ZoneInfo('Asia/Kolkata')).date(); progress=st.progress(0)
        for start in range(0,len(symbols),100):
            batch=symbols[start:start+100]
            prices=market('''SELECT p.* FROM unnest(%s::text[]) AS s(symbol) CROSS JOIN LATERAL (SELECT trading_date,open,high,low,close,adjusted_close,volume,symbol FROM public.daily_prices WHERE symbol=s.symbol ORDER BY trading_date DESC LIMIT 300) p''',(batch,))
            for symbol,g in prices.groupby('symbol'):
                rows.append({'symbol':symbol,**analyze(g,today,max_stop,min_rr,target,near)})
            progress.progress(min(1.,(start+len(batch))/len(symbols)))
        result=pd.DataFrame(rows); st.session_state['swing_result']=result; st.session_state['swing_scope']=(symbols,max_stop,min_rr,target,near)
    if 'swing_result' not in st.session_state: return
    if st.session_state['swing_scope']!=(symbols,max_stop,min_rr,target,near): st.warning('Filters changed. Run scan again.'); return
    result=st.session_state['swing_result']; st.caption(f'{len(result)} of {len(symbols)} stocks with price records. Missing stocks are not ranked.')
    if result.empty: st.info('No price data available.'); return
    result=result.merge(universe[['symbol','segment','fair_value','upside_pct','score','latest_result_at']],on='symbol',how='left').rename(columns={'score':'existing_rank_score'})
    result['candidate']=result.status.eq('Research candidate'); st.metric('Research candidates',int(result.candidate.sum())); show(result.status.value_counts().rename_axis('status').reset_index(name='count'))
    mode=st.selectbox('Setup filter',['All','Research candidate','Bullish divergence','Fall + consolidation','Weekly support nearby'])
    if mode=='Research candidate': result=result[result.candidate]
    elif mode=='Bullish divergence' and 'bullish_divergence' in result: result=result[result.bullish_divergence.eq(True)]
    elif mode=='Fall + consolidation' and 'fall_consolidation' in result: result=result[result.fall_consolidation.eq(True)]
    elif mode=='Weekly support nearby' and 'distance_weekly_pct' in result: result=result[result.distance_weekly_pct<=near]
    cols=['candidate','setup_score','rr']; result=result.sort_values([c for c in cols if c in result],ascending=False,na_position='last'); show(result.drop(columns='candidate')); st.download_button('Download scan CSV',result.to_csv(index=False),'swing_scan.csv','text/csv')
    st.caption('Stop distance is price risk, not account risk. Gaps, fees and slippage can exceed it. A strict 0.5% stop may produce zero candidates. Score is heuristic and not backtested.')
