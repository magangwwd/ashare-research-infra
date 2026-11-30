"""Bounded weekly research evolution. Append-only cohort registry; never trades."""
import argparse
import hashlib
import json
import math
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
import learning as L
import paper as P

H=L.H; D=L.DAY; VERSION="v3.0"
BASE=L.SPECS[0]
MIN_GROUP=12
MAX_POOL=12

def dump(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2,sort_keys=True,allow_nan=False),encoding="utf-8")

def fingerprint():
    # A change of engine invalidates comparisons; retain old code to finish old cohorts.
    root=Path(__file__).resolve().parent
    return {n:hashlib.sha256((root/n).read_bytes()).hexdigest() for n in ("paper.py","learning.py","evolution.py")}

def ident(spec):
    return spec[1:]

def diagnosis(trades):
    groups=L.grouped(trades)
    bad={k:v for k,v in groups.items() if v["count"]>=MIN_GROUP and v["net"]<0}
    return groups,bad

def pool_from(bad):
    # Hypotheses are derived only from training losses, not validation/forward results.
    pool=[]
    def add(kind,f,s,atr,why):
        name=f"{kind}_{f}_{s}_{int(atr)}"
        spec=(name,kind,f,s,atr)
        if ident(spec)!=ident(BASE) and not any(ident(x["spec"])==ident(spec) for x in pool):
            pool.append({"spec":spec,"hypothesis":why})
    if "regime:RANGE" in bad:
        for f,s in [(5,20),(8,30),(12,48)]:
            add("trend",f,s,False,"Range losses: test trend-aligned entry")
        for n,threshold in [(10,25),(14,30),(20,35)]:
            add("rsi",n,threshold,False,"Range losses: test mean reversion")
    if any(k in bad for k in ("volatility:HIGH","exit_reason:STOP")):
        for f,s in [(5,20),(8,30),(12,48)]:
            add("ma",f,s,True,"Stop/high-volatility losses: test ATR distance")
    if "volatility:LOW" in bad or "exit_reason:TIME" in bad:
        for n in [12,24,48]:
            add("breakout",n,0,False,"Low-volatility/time-exit losses: test breakout")
    # Fixed bounded exploration even if diagnosis is inconclusive.
    for f,s in [(4,18),(6,24),(9,36),(12,48)]:
        add("ema",f,s,False,"Bounded trend-horizon exploration")
    return pool[:MAX_POOL]

def choose(bars,cut):
    train=cut-84*D; val=cut-28*D
    bt,bm=L.run(bars,train,val,BASE)
    groups,bad=diagnosis(bt)
    pool=pool_from(bad)
    for item in pool:
        _,m=L.run(bars,train,val,tuple(item["spec"]))
        item["train"]=m
        item["train_pass"]=m["trades"]>=30 and m["net"]>max(0,bm["net"]) and m["max_dd"]<=.08 and not m["halted"]
    # One nomination per cohort; no retry using validation outcomes.
    ranked=sorted((p for p in pool if p["train_pass"]),key=lambda p:(-p["train"]["net"],p["spec"][0]))
    picked=ranked[0] if ranked else None
    result={"training_window":[train,val],"validation_window":[val,cut],"baseline_train":bm,
            "training_experience":groups,"loss_hypotheses":bad,"pool":pool,"nominee":None,
            "accepted":False,"failure":"no candidate passed training"}
    if picked:
        spec=tuple(picked["spec"])
        _,m=L.run(bars,val,cut,spec); _,s=L.run(bars,val,cut,spec,2)
        _,b=L.run(bars,val,cut,BASE)
        ok=L.validation_gate(m,s) and m["net"]>b["net"] and not m["halted"]
        result.update(nominee=spec,validation=m,validation_double_cost=s,baseline_validation=b,
                      accepted=ok,failure=None if ok else "single nominee failed untouched validation; no fallback")
    return result

def load_registry(path):
    path.mkdir(parents=True,exist_ok=True)
    out={}
    for file in sorted(path.glob("cohort_*.json")):
        c=json.loads(file.read_text())
        if c["week"] in out or file.name!="cohort_"+c["week"]+".json":
            raise ValueError("invalid duplicate cohort key")
        if c["version"]!=VERSION or c["forward_start"]%H or c["cut"]>c["created_ms"] or c["forward_start"]<=c["created_ms"]:
            raise ValueError("invalid registry chronology/version")
        if c["research"]["accepted"] and not c["research"]["nominee"]:
            raise ValueError("accepted cohort missing nominee")
        out[c["week"]]=c
    return out

def evaluate_cohort(bars,c,end,engine):
    info={"week":c["week"],"forward_start":P.stamp(c["forward_start"])}
    if not c["research"]["accepted"]:
        return dict(info,status="REJECTED_PRE_FORWARD")
    if c["engine"]!=engine:
        return dict(info,status="ENGINE_CHANGED_REQUIRES_PINNED_REPLAY")
    start=c["forward_start"]; stop=min(end,start+84*D)
    if stop<=start: return dict(info,status="AWAITING_FORWARD")
    spec=tuple(c["research"]["nominee"])
    ts,m=L.run(bars,start,stop,spec); _,s=L.run(bars,start,stop,spec,2); _,b=L.run(bars,start,stop,BASE)
    checks=L.forward_gate(m,s,b)
    # No positive claim before 84 days; no promotion even when eligible.
    if m["halted"] or m["max_dd"]>.08: status="RISK_REJECTED"
    elif stop<start+84*D: status="OBSERVING"
    elif all(checks.values()): status="REVIEW_ELIGIBLE"
    else: status="REJECTED_FINAL"
    return dict(info,status=status,nominee=spec,forward_end=P.stamp(stop),metrics=m,stress=s,baseline=b,
                gates=checks,experience=L.grouped(ts),failed_checks=[k for k,v in checks.items() if not v])

def current_week(t):
    dt=datetime.fromtimestamp(t/1000,P.SGT)
    return (dt.date()-timedelta(days=dt.weekday())).isoformat()

def execute(bars,registry,out,now,fixture=False):
    engine=fingerprint(); end=bars[-1][0]+H
    if end>now or now-end>=2*H: raise ValueError("stale/future completed bar")
    week=current_week(now); old=load_registry(registry)
    out.mkdir(parents=True,exist_ok=True); new=out/"new_registry"; new.mkdir(exist_ok=True)
    if week not in old:
        # Registration uses a real clock AFTER research (passed clock only in synthetic test).
        result=choose(bars,end)
        created=now if fixture else int(datetime.now(timezone.utc).timestamp()*1000)
        if current_week(created)!=week: raise RuntimeError("week boundary; rerun")
        start=(created//H+2)*H
        c=dict(version=VERSION,week=week,cut=end,created_ms=created,forward_start=start,
               engine=engine,research=result,commit=os.getenv("GITHUB_SHA"),run_id=os.getenv("GITHUB_RUN_ID"))
        dump(new/("cohort_"+week+".json"),c); old[week]=c
    results=[]
    for c in old.values():
        if c["forward_start"]+91*D<end:
            results.append({"week":c["week"],"status":"ARCHIVED_OLDER_COHORT","note":"See historical immutable reports; do not recompute"})
        else: results.append(evaluate_cohort(bars,c,end,engine))
    report=dict(version=VERSION,mode="SYNTHETIC_TEST" if fixture else "RESEARCH_ONLY",
        as_of=P.stamp(end),week=week,registry_size=len(old),cohorts=results,
        action="KEEP_V1",review_only=[r["week"] for r in results if r["status"]=="REVIEW_ELIGIBLE"] if not fixture else [],
        limitations=["weekly cohorts overlap; not independent trials","OHLC approximation, realized drawdown only, modeled cost","immutable cohorts, no retrospective promotion","no automatic strategy replacement"],
        commit=os.getenv("GITHUB_SHA"),run_id=os.getenv("GITHUB_RUN_ID"))
    dump(out/"evolution.json",report)
    dump(out/"failure_memory.json",[r for r in results if r["status"] in ("REJECTED_PRE_FORWARD","RISK_REJECTED","REJECTED_FINAL","ENGINE_CHANGED_REQUIRES_PINNED_REPLAY")])
    dump(out/"registry_snapshot.json",old)
    dump(out/"manifest.json",{str(p.relative_to(out)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.rglob("*")) if p.is_file()})
    return report

def main():
    ap=argparse.ArgumentParser(); ap.add_argument("--registry",required=True); ap.add_argument("--out",required=True); ap.add_argument("--fixture",action="store_true"); a=ap.parse_args()
    registry=Path(a.registry); out=Path(a.out)
    if a.fixture:
        now=L.FORWARD+H; end=now//H*H; start=end-84*D-L.WARMUP*H-H
        bars=[]
        for i in range((end-start)//H):
            o=60000+1500*math.sin(i/5)+500*math.sin(i/31); c=60000+1500*math.sin((i+1)/5)+500*math.sin((i+1)/31)
            bars.append((start+i*H,o,max(o,c)+300,min(o,c)-300,c))
        assert len(pool_from({"regime:RANGE":{}, "exit_reason:STOP":{}}))<=MAX_POOL
        assert pool_from({})!=pool_from({"regime:RANGE":{}})
        r=execute(bars,registry,out,now,True)
        assert r["action"]=="KEEP_V1" and not r["review_only"]
        c=json.loads(next((out/"new_registry").glob("*.json")).read_text())
        assert c["forward_start"]>c["created_ms"] and c["cut"]<=c["created_ms"]
        assert choose(bars,end-H)==choose(bars[:-1],end-H)
        dump(registry/("cohort_"+c["week"]+".json"),c)
        r2=execute(bars,registry,out.parent/"repeat",now,True)
        assert not list((out.parent/"repeat"/"new_registry").glob("*.json")) and r2["registry_size"]==1
    else:
        now=int(datetime.now(timezone.utc).timestamp()*1000)
        old=load_registry(registry)
        start=now//H*H-84*D-L.WARMUP*H
        for c in old.values():
            if c["research"]["accepted"] and c["forward_start"]+91*D>=now:
                start=min(start,c["forward_start"]-L.WARMUP*H)
        bars=P.fetch(start)
        now=int(datetime.now(timezone.utc).timestamp()*1000)
        execute(bars,registry,out,now)
    print("V3 research evidence written; V1 unchanged")

if __name__=="__main__": main()
