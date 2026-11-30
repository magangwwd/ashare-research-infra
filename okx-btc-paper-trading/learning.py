"""Research-only champion/challenger evaluation. No orders or auto promotion."""
import argparse
import csv
import hashlib
import json
import math
import os
import statistics
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
import paper

H=paper.HOUR
DAY=24*H
FORWARD=int(datetime.fromisoformat("2026-12-01T00:00:00+08:00").timestamp()*1000)
TRAIN=FORWARD-84*DAY
VALID=FORWARD-28*DAY
WARMUP=200
# Pre-registered before the forward period. Do not modify these in place.
SPECS=[
    ("MA5_20","ma",5,20,False),
    ("MA3_15","ma",3,15,False),
    ("MA8_30","ma",8,30,False),
    ("EMA5_20","ema",5,20,False),
    ("EMA8_30","ema",8,30,False),
    ("RSI14_30_70","rsi",14,30,False),
    ("DONCHIAN20","breakout",20,0,False),
    ("MA5_20_ATR","ma",5,20,True),
    ("MA5_20_TREND","trend",5,20,False),
]
BASE=SPECS[0][0]

def ema(xs,n):
    v=xs[0]; a=2/(n+1)
    for x in xs[1:]: v=a*x+(1-a)*v
    return v

def rsi(xs,n):
    ds=[b-a for a,b in zip(xs[-n-1:],xs[-n:])]
    up=sum(max(x,0) for x in ds); down=sum(max(-x,0) for x in ds)
    return 50 if up==down==0 else 100 if not down else 100-100/(1+up/down)

def atr(bs):
    return sum(max(b[2]-b[3],abs(b[2]-a[4]),abs(b[3]-a[4])) for a,b in zip(bs[-15:],bs[-14:]))/14

def sign_cross(old,new):
    return 1 if old<=0<new else -1 if old>=0>new else 0

def features(bars,i):
    p=bars[i-WARMUP:i]; xs=[b[4] for b in p]
    a=atr(p); vol=a/xs[-1]
    trend=xs[-1]/xs[-49]-1
    regime="UP" if trend>.02 else "DOWN" if trend<-.02 else "RANGE"
    return p,xs,a,vol,regime

def signal(spec,p,xs,regime):
    _,kind,f,s,_=spec
    if kind in ("ma","ema","trend"):
        def delta(x):
            avg=lambda n: ema(x,n) if kind=="ema" else sum(x[-n:])/n
            return avg(f)-avg(s)
        side=sign_cross(delta(xs[:-1]),delta(xs))
        if kind=="trend" and ((side==1 and regime!="UP") or (side==-1 and regime!="DOWN")): return 0
        return side
    if kind=="rsi":
        old,new=rsi(xs[:-1],f),rsi(xs,f)
        return 1 if old<s<=new else -1 if old>100-s>=new else 0
    return 1 if xs[-1]>max(b[2] for b in p[-f-1:-1]) else -1 if xs[-1]<min(b[3] for b in p[-f-1:-1]) else 0

def validate(bars,start,end):
    xs=[b for b in bars if start-WARMUP*H<=b[0]<end]
    if not xs or xs[0][0]!=start-WARMUP*H or xs[-1][0]!=end-H or len(xs)!=(end-start)//H+WARMUP:
        raise ValueError("incomplete requested data window")
    for i,b in enumerate(xs):
        if b[0]!=start-WARMUP*H+i*H or not all(math.isfinite(x) and x>0 for x in b[1:]) or b[2]<max(b[1],b[4]) or b[3]>min(b[1],b[4]):
            raise ValueError("gap, duplicate or invalid OHLC")
    return xs

def run(bars,start,end,spec,mult=1):
    if end<=start:
        return [],{"trades":0,"net":0,"max_dd":0,"profit_factor":None,"sharpe":None,"calmar":None,"days":0,"halted":False,"monthly_net":{}}
    bs=validate(bars,start,end); eq=peak=1000.; maxdd=0.; day=None; deq=eq; daily=[]; ts=[]; halted=False
    fee=paper.FEE*mult; slip=paper.SLIP*mult; fund=paper.FUND*mult
    for i in range(WARMUP,len(bs)):
        t,o,h,l,c=bs[i]; date=paper.stamp(t)[:10]
        if day!=date:
            if day is not None: daily.append(eq/deq-1)
            day=date; deq=eq
        if halted or eq<=deq*(1-paper.DAILY): continue
        p,xs,a,vol,regime=features(bs,i)
        side=signal(spec,p,xs,regime)
        if not side: continue
        entry=o*(1+side*slip)
        stopdist=min(.025,max(.006,1.5*a/xs[-1])) if spec[-1] else .01
        stop=entry*(1-side*stopdist); target=entry*(1+side*stopdist*2)
        risk=min(eq*paper.RISK,eq-deq*(1-paper.DAILY),eq-peak*(1-paper.DD))
        qty=min(max(0,risk)/(entry*(stopdist+2*fee+3*slip+fund)),eq*paper.LEVERAGE/entry)
        if qty<=1e-12: continue
        hitstop=l<=stop if side==1 else h>=stop
        hittarget=h>=target if side==1 else l<=target
        raw=stop if hitstop else target if hittarget else c
        exit_price=raw*(1-side*slip)
        gross=side*qty*(exit_price-entry); fees=qty*(entry+exit_price)*fee; funding=qty*entry*fund
        net=gross-fees-funding; eq+=net; peak=max(peak,eq); dd=1-eq/peak; maxdd=max(maxdd,dd)
        halted=maxdd>=paper.DD-1e-10
        # All market features computed exclusively before the entry hour.
        ts.append(dict(time=paper.stamp(t),strategy=spec[0],side="LONG" if side==1 else "SHORT",regime=regime,
                       atr_pct=vol,volatility="HIGH" if vol>=.01 else "LOW" if vol<.003 else "MID",
                       entry=entry,exit=exit_price,qty_btc=qty,gross=gross,fees=fees,funding_reserve=funding,
                       net=net,equity=eq,drawdown=dd,exit_reason="STOP" if hitstop else "TARGET" if hittarget else "TIME"))
    if day is not None: daily.append(eq/deq-1)
    gp=sum(max(0,t["net"]) for t in ts); gl=-sum(min(0,t["net"]) for t in ts)
    days=(end-start)/DAY; sharpe=None
    if len(daily)>1 and statistics.stdev(daily)>0: sharpe=statistics.mean(daily)/statistics.stdev(daily)*math.sqrt(365)
    calmar=((eq/1000)**(365/days)-1)/maxdd if days>=28 and maxdd>0 and eq>0 else None
    monthly=defaultdict(float)
    for t in ts: monthly[t["time"][:7]]+=t["net"]
    return ts,dict(trades=len(ts),net=eq-1000,equity=eq,return_pct=(eq/1000-1)*100,
                   win_rate=sum(t["net"]>0 for t in ts)/len(ts) if ts else None,profit_factor=gp/gl if gl else None,
                   max_dd=maxdd,sharpe=sharpe,calmar=calmar,days=days,halted=halted,monthly_net=dict(monthly))

def grouped(ts):
    out=defaultdict(list)
    for t in ts:
        for k in ("regime","volatility","side","exit_reason"):
            out[k+":"+t[k]].append(t["net"])
    return {k:dict(count=len(v),net=sum(v),losses=sum(x<0 for x in v),mean=sum(v)/len(v)) for k,v in sorted(out.items())}

def validation_gate(m,stress):
    return m["trades"]>=30 and m["net"]>0 and (m["profit_factor"] or 0)>=1.5 and m["max_dd"]<=.08 and stress["net"]>0

def forward_gate(m,stress,base):
    checks=dict(days=m["days"]>=84,trades=m["trades"]>=100,net=m["net"]>0,
        profit_factor=(m["profit_factor"] or 0)>=1.5,sharpe=(m["sharpe"] or 0)>=1,
        calmar=(m["calmar"] or 0)>=1.5,drawdown=m["max_dd"]<=.08,double_cost=stress["net"]>0,
        beats_base=m["net"]>base["net"],not_halted=not m["halted"])
    return checks

def evaluate(bars,train,valid,forward,end,out,fixture=False):
    if not train<valid<forward or end<forward: raise ValueError("chronological windows required")
    out.mkdir(parents=True,exist_ok=True)
    all_stats={}; shadow={}; experience={}; failures=[]
    for spec in SPECS:
        name=spec[0]
        _,tr=run(bars,train,valid,spec); _,va=run(bars,valid,forward,spec)
        _,vs=run(bars,valid,forward,spec,2)
        ts,fw=run(bars,forward,end,spec); _,fs=run(bars,forward,end,spec,2)
        all_stats[name]=dict(train=tr,validation=va,validation_double_cost=vs,forward=fw,forward_double_cost=fs)
        shadow[name]=ts; experience[name]=grouped(ts)
        if not validation_gate(va,vs): failures.append(dict(strategy=name,stage="validation",reason="validation thresholds not met"))
    # Selection uses ONLY training scores and pre-forward validation; forward data is not a tuning input.
    ranked=sorted(SPECS,key=lambda sp:(all_stats[sp[0]]["train"]["net"],sp[0]),reverse=True)
    selected=next((sp[0] for sp in ranked if sp[0]!=BASE and validation_gate(all_stats[sp[0]]["validation"],all_stats[sp[0]]["validation_double_cost"]) and all_stats[sp[0]]["train"]["net"]>0),None)
    base=all_stats[BASE]["forward"]; checks={}
    for name,stats in all_stats.items():
        checks[name]=forward_gate(stats["forward"],stats["forward_double_cost"],base)
        if name!=BASE and not all(checks[name].values()):
            failures.append(dict(strategy=name,stage="forward",failed_checks=[k for k,v in checks[name].items() if not v]))
    eligible=bool(selected and all(checks[selected].values()))
    report=dict(mode="SYNTHETIC_TEST" if fixture else "RESEARCH_ONLY",version="v2-fixed-cohort-20261130",
        windows=dict(train=[paper.stamp(train),paper.stamp(valid)],validation=[paper.stamp(valid),paper.stamp(forward)],forward=[paper.stamp(forward),paper.stamp(end)]),
        baseline=BASE,selected_from_pre_forward=selected,forward_checks=checks,review_candidate=selected if eligible and not fixture else None,
        action="HUMAN_REVIEW_ONLY" if eligible and not fixture else "KEEP_BASELINE",stats=all_stats,
        limitations=["hourly OHLC approximation; realized drawdown only; fees and funding modeled","fixed research cohort; no auto promotion; repeated checks not independent evidence","loss groups descriptive not causal; multiple testing risk","minimum thresholds are research gates not proof of future profitability"],
        commit=os.getenv("GITHUB_SHA"),run_id=os.getenv("GITHUB_RUN_ID"))
    fields=["time","strategy","side","regime","atr_pct","volatility","entry","exit","qty_btc","gross","fees","funding_reserve","net","equity","drawdown","exit_reason"]
    for name,ts in shadow.items(): paper.write_csv(out/(name+".csv"),ts,fields)
    for name,obj in [("evaluation.json",report),("experience.json",experience),("failure_memory.json",failures),("candidate_specs.json",SPECS)]:
        (out/name).write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False),encoding="utf-8")
    manifest={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir()) if p.is_file()}
    (out/"manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    return report

def main():
    p=argparse.ArgumentParser(); p.add_argument("--fixture",action="store_true"); p.add_argument("--out",required=True); args=p.parse_args()
    if args.fixture:
        train=TRAIN; valid=train+3*DAY; forward=valid+3*DAY; end=forward+4*DAY
        bars=[]
        for i in range((end-train)//H+WARMUP):
            o=60000+1500*math.sin(i/5)+300*math.sin(i/31); c=60000+1500*math.sin((i+1)/5)+300*math.sin((i+1)/31)
            bars.append((train+(i-WARMUP)*H,o,max(o,c)+300,min(o,c)-300,c))
        result=evaluate(bars,train,valid,forward,end,Path(args.out),True)
        assert result["action"]=="KEEP_BASELINE" and result["review_candidate"] is None
        assert len(result["stats"])==len(SPECS)
        assert any(s["forward"]["trades"]>0 for s in result["stats"].values())
        # Gap rejection and future-data invariance for a fixed train window.
        try: run(bars[:WARMUP+2]+bars[WARMUP+3:],train,valid,SPECS[0])
        except ValueError: pass
        else: raise AssertionError("gap accepted")
        a=run(bars,train,valid,SPECS[0]); b=run([x for x in bars if x[0]<valid],train,valid,SPECS[0])
        assert a==b
    else:
        end=int(datetime.now().timestamp()*1000)//H*H
        if end<FORWARD: raise RuntimeError("forward cohort not yet started")
        bars=paper.fetch(TRAIN-WARMUP*H)
        # Recompute end from the validated exchange snapshot, not a future clock.
        end=bars[-1][0]+H
        evaluate(bars,TRAIN,VALID,FORWARD,end,Path(args.out))
    print("Research evaluation written; no live order or automatic strategy change")

if __name__=="__main__": main()
