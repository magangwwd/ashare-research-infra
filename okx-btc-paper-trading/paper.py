"""Read-only BTC-USDT-SWAP hourly candle replay; never submits orders."""
import argparse, csv, json, time, math
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen, Request

HOUR=3600000
SGT=timezone(timedelta(hours=8))
FEE=.0005; SLIP=.0002; FUND=.0003
START=1000.; RISK=.01; DAILY=.02; DD=.08; LEVERAGE=3

def stamp(t): return datetime.fromtimestamp(t/1000,SGT).isoformat()
def fetch(start):
    out={}; after=None
    endpoint='https://www.okx.com/api/v5/market/history-candles'
    expected=(int(time.time()*1000)//HOUR-1)*HOUR
    while True:
        q={'instId':'BTC-USDT-SWAP','bar':'1H','limit':'100'}
        if after is not None: q['after']=str(after)
        with urlopen(Request(endpoint+'?'+urlencode(q),headers={'User-Agent':'paper-simulator/1.0'}),timeout=20) as res: data=json.load(res)
        if data.get('code')!='0' or not data.get('data'): raise RuntimeError('OKX data unavailable or incomplete')
        rows=data['data']; new=min(int(x[0]) for x in rows)
        for x in rows:
            t=int(x[0])
            if x[-1]=='1' and t<=expected:
                bar=(t,*map(float,x[1:5]))
                if t in out and out[t]!=bar: raise RuntimeError('conflicting candles')
                out[t]=bar
        if new<=start-24*HOUR: break
        if after is not None and new>=after: raise RuntimeError('pagination stalled')
        after=new; time.sleep(.25)
    if not out or max(out)!=expected: raise RuntimeError('latest completed hour missing')
    return sorted(out.values())

def replay(bars,start):
    bars=sorted(bars)
    relevant=[b for b in bars if b[0]>=start-24*HOUR]
    if len(relevant)<24 or relevant[0][0]!=start-24*HOUR or any(b[0]-a[0]!=HOUR for a,b in zip(relevant,relevant[1:])): raise ValueError('missing hourly bars; no result written')
    if any(not all(math.isfinite(v) and v>0 for v in b[1:]) or b[2]<max(b[1],b[4]) or b[3]>min(b[1],b[4]) for b in relevant): raise ValueError('invalid OHLC')
    equity=peak=START; day=None; day_start=START; trades=[]; journal=[]; maxdd=0; halted=False
    for i in range(21,len(bars)):
        t,o,h,l,c=bars[i]
        if t<start: continue
        date=stamp(t)[:10]
        if date!=day: day=date; day_start=equity
        closes=[b[4] for b in bars[i-20:i]]; fast=sum(closes[-5:])/5; slow=sum(closes)/20
        old=[b[4] for b in bars[i-21:i-1]]; prevfast=sum(old[-5:])/5; prevslow=sum(old)/20
        side=1 if prevfast<=prevslow and fast>slow else -1 if prevfast>=prevslow and fast<slow else 0
        reason='无均线交叉'; net=0
        if halted: reason='回撤暂停'
        elif equity<=day_start*(1-DAILY): reason='当日亏损暂停'
        elif side:
            entry=o*(1+side*SLIP); stop=entry*(1-side*.01); target=entry*(1+side*.02)
            budget=min(equity*RISK,equity-day_start*(1-DAILY),equity-peak*(1-DD))
            qty=min(max(0,budget)/(entry*(.01+2*FEE+3*SLIP+FUND)),equity*LEVERAGE/entry)
            if qty<=1e-12: reason='风险额度不足'
            else:
                stop_hit=(l<=stop if side==1 else h>=stop); target_hit=(h>=target if side==1 else l<=target)
                raw=stop if stop_hit else target if target_hit else c
                exit_price=raw*(1-side*SLIP); reason='止损（同根双触发优先）' if stop_hit else '止盈' if target_hit else '小时收盘'
                gross=side*qty*(exit_price-entry); fee=qty*(entry+exit_price)*FEE; funding=qty*entry*FUND
                net=gross-fee-funding; equity+=net; peak=max(peak,equity); maxdd=max(maxdd,1-equity/peak)
                halted=maxdd>=DD-1e-10
                trades.append(dict(time=stamp(t),side='LONG' if side==1 else 'SHORT',entry=entry,exit=exit_price,qty_btc=qty,margin=qty*entry/LEVERAGE,stop=stop,target=target,gross=gross,fee=fee,funding_reserve=funding,net=net,equity=equity,drawdown=1-equity/peak,reason=reason))
        journal.append(dict(time=stamp(t),close=c,equity=equity,net=net,reason=reason))
    wins=sum(t['net']>0 for t in trades); losses=sum(t['net']<0 for t in trades)
    gp=sum(max(0,t['net']) for t in trades); gl=-sum(min(0,t['net']) for t in trades)
    summary=dict(start=stamp(start),last_bar=journal[-1]['time'] if journal else None,initial=START,equity=equity,net=equity-START,return_pct=(equity/START-1)*100,trades=len(trades),wins=wins,losses=losses,win_rate=wins/len(trades) if trades else None,profit_factor=gp/gl if gl else None,max_realized_drawdown=maxdd,halted=halted,assessment='样本不足' if len(trades)<100 else '需独立样本、分期及成本敏感性检验；不代表稳定盈利')
    return trades,journal,summary

def write_csv(path,rows,fields):
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields); w.writeheader(); w.writerows(rows)

def main():
    p=argparse.ArgumentParser(); p.add_argument('--start',default='2026-11-30T11:00:00+08:00'); p.add_argument('--out',default='results'); p.add_argument('--fixture',action='store_true'); a=p.parse_args()
    start=int(datetime.fromisoformat(a.start).timestamp()*1000)
    if start%HOUR: raise ValueError('start must be hourly aligned')
    if a.fixture:
        bars=[]
        for i in range(220):
            v=60000+1000*math.sin(i/5); c=60000+1000*math.sin((i+1)/5)
            bars.append((start+(i-24)*HOUR,v,max(v,c)+300,min(v,c)-300,c))
    else: bars=fetch(start)
    trades,journal,summary=replay(bars,start)
    assert abs(summary['equity']-START-sum(t['net'] for t in trades))<1e-7
    assert all(t['margin']>0 for t in trades)
    if a.fixture: assert trades
    summary['mode']='SYNTHETIC_TEST' if a.fixture else 'PAPER_REPLAY'; summary['instrument']='BTC-USDT-SWAP'; summary['strategy']='MA5/20-cross-v1'; out=Path(a.out); out.mkdir(parents=True,exist_ok=True)
    write_csv(out/'trades.csv',trades,['time','side','entry','exit','qty_btc','margin','stop','target','gross','fee','funding_reserve','net','equity','drawdown','reason'])
    write_csv(out/'journal.csv',journal,['time','close','equity','net','reason'])
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Simulation output written; mode:',summary['mode'])
if __name__=='__main__': main()
