"""Separate virtual training cycles, retaining all historical P&L; no live orders."""
import argparse, json, math
from datetime import datetime
from pathlib import Path
import paper as P

H=P.HOUR
START=int(datetime.fromisoformat("2026-11-30T11:00:00+08:00").timestamp()*1000)
RESET_DD=P.DD-0.0001  # 7.99%, avoid asymptotic risk-budget stall
COOLDOWN=72*H
MIN_INTERVAL=30*24*H

def ms(s): return int(datetime.fromisoformat(s).timestamp()*1000)

def replay_cycles(bars,start):
    end=bars[-1][0]+H
    cycles=[]; all_trades=[]; current=start; next_start=None
    while current<end:
        trades,journal,_=P.replay(bars,current)
        trigger=next((t for t in trades if t["drawdown"]>=RESET_DD or t["equity"]<=P.START*(1-P.DD)),None)
        if trigger:
            close=ms(trigger["time"])+H
            trades=[t for t in trades if ms(t["time"])<close]
            journal=[j for j in journal if ms(j["time"])<close]
            next_start=max(close+COOLDOWN,current+MIN_INTERVAL)
        else:
            close=end; next_start=None
        net=sum(t["net"] for t in trades)
        eq=P.START+net
        n=len(cycles)+1
        cycles.append(dict(cycle=n,start=P.stamp(current),end_exclusive=P.stamp(close),initial=P.START,
            equity=eq,net=net,trades=len(trades),max_dd=max((t["drawdown"] for t in trades),default=0),
            status="ENDED_RISK" if trigger else "ACTIVE",
            reset_reason=("DRAWDOWN" if trigger["drawdown"]>=RESET_DD else "CAPITAL_LOSS") if trigger else None,
            next_eligible_start=P.stamp(next_start) if next_start else None))
        all_trades.extend(dict(cycle=n,**t) for t in trades)
        if not trigger or next_start>=end: break
        current=next_start
    total=sum(c["net"] for c in cycles)
    assert abs(total-sum(t["net"] for t in all_trades))<1e-7
    last=cycles[-1] if cycles else None
    return cycles,all_trades,dict(mode="RESTARTABLE_PAPER_RESEARCH",as_of=P.stamp(end),
        policy="v1-frozen-replay-cycles",cycle_count=len(cycles),restart_count=max(0,len(cycles)-1),
        lifetime_net=total,total_virtual_allocations=P.START*len(cycles),
        lifetime_net_over_allocations=total/(P.START*len(cycles)) if cycles else None,
        current_cycle_equity=last["equity"] if last and last["status"]=="ACTIVE" else None,
        state="COOLDOWN" if last and last["status"]=="ENDED_RISK" else "ACTIVE" if last else "AWAITING_DATA",
        next_eligible_start=P.stamp(next_start) if next_start else None,
        limitations=["Separate training ledger; not V1 or additive to V2/V3.","Virtual reset is not income. Historical losses remain.",
            "Deterministic completed-candle replay, not real-time matching; immutable run snapshots preserve revisions.",
            "Fixed 7.99% realized drawdown buffer or 8% initial-capital loss; not guaranteed hard loss cap."])

def main():
    a=argparse.ArgumentParser(); a.add_argument("--out",required=True); a.add_argument("--fixture",action="store_true"); args=a.parse_args()
    if args.fixture:
        bars=[]
        for i in range(24+100*24):
            o=60000+1500*math.sin(i/5); c=60000+1500*math.sin((i+1)/5)
            bars.append((START+(i-24)*H,o,max(o,c)*1.05,min(o,c)*.95,c))
    else: bars=P.fetch(START)
    cycles,trades,report=replay_cycles(bars,START)
    if args.fixture:
        assert len(cycles)>=2 and report["lifetime_net"]<0
        assert report["lifetime_net"]==sum(c["net"] for c in cycles)
        for a,b in zip(cycles,cycles[1:]):
            assert ms(b["start"])>=ms(a["end_exclusive"])+COOLDOWN
            assert ms(b["start"])>=ms(a["start"])+MIN_INTERVAL
            assert a["status"]=="ENDED_RISK"
        cut=bars[:len(bars)//2]; c2,t2,r2=replay_cycles(cut,START)
        assert trades[:len(t2)]==t2
        report["mode"]="SYNTHETIC_TEST"
    out=Path(args.out); out.mkdir(parents=True,exist_ok=True)
    (out/"cycle_summary.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    (out/"cycles.json").write_text(json.dumps(cycles,ensure_ascii=False,indent=2),encoding="utf-8")
    fields=["cycle","time","side","entry","exit","qty_btc","margin","stop","target","gross","fee","funding_reserve","net","equity","drawdown","reason"]
    P.write_csv(out/"cycle_trades.csv",trades,fields)
    print("Separate training-cycle evidence written; original V1 unchanged.")
if __name__=="__main__": main()
