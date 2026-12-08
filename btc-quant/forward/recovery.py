#!/usr/bin/env python3
"""Operational recovery only; frozen paper.py, engine and configuration are unchanged."""
import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import paper

DAY=timedelta(days=1)
SCHEMA="BTC_V3_FORWARD_RECOVERY_PLAN_V1"
APPROVAL="RESTART_FLAT_PAPER"

def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write_new(path,obj):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open("x",encoding="utf-8") as f:
        json.dump(obj,f,ensure_ascii=False,indent=2)
        f.write("\n")

def asof(state):
    return date.fromisoformat(state["state_asof_utc"])

def latest_closed(now):
    return min(now.date()-DAY,paper.FORWARD_END_EXCLUSIVE-DAY)

def gap(prior,newest):
    return ("PAPER FORWARD GAP/REPLAY RISK: last processed="+str(prior)+
            " newest="+str(newest)+"; no backdated auto catch-up")

def decision(prior,newest,first=None):
    if prior is None and first is not None:
        if newest<first: return "WAIT"
        if newest==first: return "PROCESS"
        raise ValueError(gap(first-DAY,newest))
    if prior is None:
        if newest==paper.FREEZE_CUTOFF: return "PROCESS"
        raise ValueError("Cannot genesis after cutoff: do not backdate a paper start")
    if newest==prior: return "NOOP"
    if newest!=prior+DAY: raise ValueError(gap(prior,newest))
    return "PROCESS"

def check_old(old):
    if (old.get("schema")!="BTC_V3_FORWARD_DAILY_SHADOW_V1" or
        old.get("frozen_commit")!="d60c667b3654dbfb00efea9bc72241cca3bb8d5c" or
        old.get("strategy_id")!="BTC_V3_DAILY_CANDIDATE_FROZEN_20261015"):
        raise ValueError("old ledger freeze mismatch")
    if old.get("risk_state") not in ("NORMAL","REDUCED"):
        raise ValueError("HALTED/unknown risk cannot restart")
    if float(old["btc_qty"])!=0 or float(old["weekly_target_weight"])!=0:
        raise ValueError("manual position reconciliation required; recovery only for flat zero-target ledger")
    cash=float(old["cash_usdt"]); nav=float(old["nav_usdt"]); hwm=float(old["hwm_usdt"]); dd=float(old["drawdown"])
    if not all(map(math.isfinite,(cash,nav,hwm,dd))) or cash<=0 or hwm<cash or abs(cash-nav)>1e-8 or abs(dd-(hwm-cash)/hwm)>1e-9 or dd>=.15:
        raise ValueError("invalid or halted old account; no restart")

def make_plan(old,old_hash,expected_hash,approval,now):
    if approval!=APPROVAL or old_hash!=expected_hash:
        raise ValueError("explicit approval and matching latest old-state SHA256 required")
    check_old(old)
    # The next *full* UTC day after tomorrow's midnight; at least 24h lead.
    first=now.date()+2*DAY
    if first>=paper.FORWARD_END_EXCLUSIVE:
        raise ValueError("original frozen monitoring window ends; separate reviewed protocol required")
    if latest_closed(now)<=asof(old)+DAY:
        raise ValueError("no confirmed multi-day gap; use normal path")
    return dict(schema=SCHEMA,old_state_sha256=old_hash,old_asof_utc=str(asof(old)),
        frozen_commit=old["frozen_commit"],strategy_id=old["strategy_id"],
        approved_at_utc=now.isoformat(),first_forward_utc=str(first),
        gap_start_utc=str(asof(old)+DAY),gap_end_utc=str(first-DAY),
        original_end_exclusive_utc=str(paper.FORWARD_END_EXCLUSIVE),
        mode="MANUAL_FLAT_RECOVERY_CARRY_CAPITAL_NO_BACKFILL",
        actor=os.environ.get("GITHUB_ACTOR","offline-test"),run_id=os.environ.get("GITHUB_RUN_ID","offline-test"),
        operations_sha=os.environ.get("GITHUB_SHA","offline-test"),
        gap_performance="UNKNOWN_NOT_COUNTED",carry_cash_usdt=old["cash_usdt"],
        carry_hwm_usdt=old["hwm_usdt"],carry_risk_state=old["risk_state"])

def validate_plan(plan,old,old_hash):
    check_old(old)
    first=date.fromisoformat(plan["first_forward_utc"])
    approved=datetime.fromisoformat(plan["approved_at_utc"])
    if (plan.get("schema")!=SCHEMA or plan.get("old_state_sha256")!=old_hash or
        plan.get("old_asof_utc")!=str(asof(old)) or plan.get("frozen_commit")!=old["frozen_commit"] or
        plan.get("strategy_id")!=old["strategy_id"] or
        plan.get("mode")!="MANUAL_FLAT_RECOVERY_CARRY_CAPITAL_NO_BACKFILL" or
        plan.get("gap_performance")!="UNKNOWN_NOT_COUNTED" or
        plan.get("carry_cash_usdt")!=old["cash_usdt"] or plan.get("carry_hwm_usdt")!=old["hwm_usdt"] or
        plan.get("carry_risk_state")!=old["risk_state"] or
        approved.utcoffset()!=timedelta(0) or first!=approved.date()+2*DAY or
        not asof(old)+DAY<first<paper.FORWARD_END_EXCLUSIVE or
        plan.get("gap_start_utc")!=str(asof(old)+DAY) or plan.get("gap_end_utc")!=str(first-DAY) or
        plan.get("original_end_exclusive_utc")!=str(paper.FORWARD_END_EXCLUSIVE)):
        raise ValueError("recovery plan/old ledger mismatch")
    return first

def advance(old,old_hash,plan,plan_hash,rows,mod,config,now,previous=None,previous_hash=None,seed=None,seed_hash=None):
    first=validate_plan(plan,old,old_hash)
    newest=rows[-1]["date"]
    if newest!=now.date()-DAY or newest>=paper.FORWARD_END_EXCLUSIVE:
        raise ValueError("only latest fully closed UTC day may be recorded")
    if any(b["date"]!=a["date"]+DAY for a,b in zip(rows,rows[1:])):
        raise ValueError("historical data gap")
    prefix=[r for r in rows if r["date"]<=asof(old)]
    if not prefix or prefix[-1]["date"]!=asof(old) or paper.canon_hash(prefix)!=old["data_prefix_sha256"]:
        raise ValueError("old historical prefix changed")
    if previous is None:
        if decision(None,newest,first)!="PROCESS":
            raise ValueError("recovery has no new eligible day")
        seed=dict(old)
        seed.update(state_asof_utc=str(first-DAY),data_prefix_sha256=paper.canon_hash(rows[:-1]),
            state_kind="RECOVERY_SEED_NOT_A_FORWARD_OBSERVATION",fill_kind="NONE",event=None,
            last_signal_inputs_through_utc=str(first-DAY),recovery_plan_sha256=plan_hash,
            old_state_sha256=old_hash,gap_performance="UNKNOWN_NOT_COUNTED")
        # Seed is a new boundary, not a fabricated observation. Remove legacy record metadata.
        for k in ("previous_state_sha256","observed_and_recorded_at_utc","operational_git_sha"):
            seed.pop(k,None)
        prev=seed
    else:
        if seed is None or not seed_hash or not previous_hash or seed.get("state_kind")!="RECOVERY_SEED_NOT_A_FORWARD_OBSERVATION" or seed.get("recovery_plan_sha256")!=plan_hash or seed.get("old_state_sha256")!=old_hash:
            raise ValueError("recovery seed missing or mismatched")
        if previous.get("recovery_plan_sha256")!=plan_hash or previous.get("recovery_seed_sha256")!=seed_hash or previous.get("old_state_sha256")!=old_hash or asof(previous)<first:
            raise ValueError("previous recovery state mismatch")
        if decision(asof(previous),newest,first)!="PROCESS":
            raise ValueError("no new eligible day")
        prev=previous
    result=paper.step(prev,rows,mod,config)
    result.update(state_kind="PROSPECTIVE_DAILY_SHADOW_REPLAY_AFTER_EXPLICIT_RESTART",
        recovery_plan_sha256=plan_hash,old_state_sha256=old_hash,gap_performance="UNKNOWN_NOT_COUNTED",
        first_forward_utc=str(first),observed_and_recorded_at_utc=now.isoformat(),
        operational_git_sha=os.environ.get("GITHUB_SHA","offline-test"))
    return result,seed

def main():
    p=argparse.ArgumentParser()
    p.add_argument("mode",choices=("check","prepare","advance"))
    p.add_argument("--old"); p.add_argument("--plan"); p.add_argument("--previous"); p.add_argument("--seed")
    p.add_argument("--expected-sha"); p.add_argument("--approval"); p.add_argument("--env"); p.add_argument("--out")
    p.add_argument("--data"); p.add_argument("--engine"); p.add_argument("--config")
    a=p.parse_args(); now=datetime.now(timezone.utc)
    old=read(a.old) if a.old else None
    old_hash=sha(a.old) if a.old else None
    if a.mode=="prepare":
        if not old: raise ValueError("old ledger required")
        plan=make_plan(old,old_hash,a.expected_sha,a.approval,now)
        write_new(Path(a.out)/"recovery_plan.json",plan)
        # Byte-identical copy; original remains in place.
        (Path(a.out)/"original_last_state.json").write_bytes(Path(a.old).read_bytes())
        return
    plan=read(a.plan) if a.plan else None
    first=validate_plan(plan,old,old_hash) if plan else None
    previous=read(a.previous) if a.previous else None
    if a.mode=="check":
        # Normal ledger uses old, recovery ledger uses its own latest state.
        prev=previous if plan else old
        if plan and previous:
            if not a.seed or previous.get("recovery_seed_sha256")!=sha(a.seed) or previous.get("recovery_plan_sha256")!=sha(a.plan) or previous.get("old_state_sha256")!=old_hash:
                raise ValueError("recovery chain identity mismatch")
        newest=latest_closed(now)
        try:
            status=decision(asof(prev) if prev else None,newest,first)
            if status=="PROCESS" and newest!=now.date()-DAY:
                raise ValueError("frozen monitoring window ended; late final-day replay forbidden")
        except ValueError as exc:
            if a.env:
                with open(a.env,"a",encoding="utf-8") as f: f.write("FORWARD_GAP_DETAIL="+str(exc)+"\n")
            raise
        with open(a.env,"a",encoding="utf-8") as f:
            f.write("PROCESS_NEW="+("true" if status=="PROCESS" else "false")+"\n")
            f.write("LATEST_CLOSED_UTC="+str(newest)+"\n")
        print("Forward preflight:",status,newest)
        return
    if not plan: raise ValueError("recovery plan required")
    config=read(a.config)
    if config.get("strategy_id")!=old["strategy_id"] or config.get("frozen_git_commit")!=old["frozen_commit"]:
        raise ValueError("frozen configuration mismatch")
    mod=paper.freeze_engine(a.engine); rows=mod.load_daily(a.data)
    result,seed=advance(old,old_hash,plan,sha(a.plan),rows,mod,config,now,
        previous,sha(a.previous) if a.previous else None,read(a.seed) if a.seed else None,sha(a.seed) if a.seed else None)
    out=Path(a.out)
    if not previous:
        seed_path=out/"recovery_seed.json"
        write_new(seed_path,seed)
        previous_hash=seed_hash=sha(seed_path)
    else:
        previous_hash=sha(a.previous); seed_hash=sha(a.seed)
    result.update(previous_state_sha256=previous_hash,recovery_seed_sha256=seed_hash)
    write_new(out/("btc_v3_forward_"+result["state_asof_utc"].replace("-","")+"__state.json"),result)

if __name__=="__main__":
    main()
