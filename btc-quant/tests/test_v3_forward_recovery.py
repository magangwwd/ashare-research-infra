"""Synthetic recovery boundary tests: no network, no production state."""
from datetime import date, datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from test_v3_forward import p, CFG, Freeze, rows

root=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location("v3_recovery_test",root/"forward"/"recovery.py")
r=importlib.util.module_from_spec(spec)
with patch.dict(sys.modules,{"paper":p}):
    spec.loader.exec_module(r)

OLD=date(2026,11,30)
HASH="a"*64
PLAN_HASH="b"*64
SEED_HASH="c"*64
PREV_HASH="d"*64

def clock(day):
    return datetime.combine(day,datetime.min.time(),timezone.utc)+timedelta(hours=12)

def fixture():
    data=rows(date(2026,12,12))
    old=p.genesis(CFG,data)
    old.update(state_asof_utc=str(OLD),cash_usdt=950.0,nav_usdt=950.0,
        hwm_usdt=1050.0,drawdown=100/1050,risk_state="REDUCED",
        trades_cumulative=2,friction_cumulative_usdt=1.0,
        data_prefix_sha256=p.canon_hash([x for x in data if x["date"]<=OLD]))
    plan=r.make_plan(old,HASH,HASH,r.APPROVAL,clock(date(2026,12,8)))
    return data,old,plan

def through(data,day):
    return [x for x in data if x["date"]<=day]

class RecoveryTests(unittest.TestCase):
    def test_normal_and_gap(self):
        self.assertEqual(r.decision(OLD,OLD),"NOOP")
        self.assertEqual(r.decision(OLD,OLD+timedelta(days=1)),"PROCESS")
        with self.assertRaisesRegex(ValueError,"PAPER FORWARD GAP"):
            r.decision(OLD,date(2026,12,7))
        with self.assertRaisesRegex(ValueError,"PAPER FORWARD GAP"):
            r.decision(OLD,OLD-timedelta(days=1))
        self.assertEqual(r.decision(None,p.FREEZE_CUTOFF),"PROCESS")
        with self.assertRaisesRegex(ValueError,"Cannot genesis"):
            r.decision(None,date(2026,12,7))

    def test_plan_future_and_explicit_approval(self):
        data,old,plan=fixture()
        self.assertEqual(plan["first_forward_utc"],"2026-12-10")
        self.assertEqual(plan["gap_start_utc"],"2026-12-01")
        self.assertEqual(plan["gap_end_utc"],"2026-12-09")
        self.assertEqual(plan["gap_performance"],"UNKNOWN_NOT_COUNTED")
        for expected,approval in [(HASH,""),("e"*64,r.APPROVAL)]:
            with self.assertRaises(ValueError):
                r.make_plan(old,HASH,expected,approval,clock(date(2026,12,8)))
        with self.assertRaises(ValueError):
            r.make_plan(old,HASH,HASH,r.APPROVAL,clock(date(2027,1,5)))
        with self.assertRaises(ValueError):
            r.make_plan(old,HASH,HASH,r.APPROVAL,clock(date(2026,12,2)))
        with self.assertRaises(ValueError):
            r.validate_plan(dict(plan,first_forward_utc="2026-12-07"),old,HASH)

    def test_open_position_halt_and_wrong_hash_refused(self):
        _,old,plan=fixture()
        for altered in (dict(old,btc_qty=1),dict(old,weekly_target_weight=.25),
                        dict(old,risk_state="HALTED"),dict(old,drawdown=0)):
            with self.assertRaises(ValueError):
                r.make_plan(altered,HASH,HASH,r.APPROVAL,clock(date(2026,12,8)))
        with self.assertRaises(ValueError):
            r.validate_plan(plan,old,"e"*64)

    def test_first_day_and_successor_no_backfill(self):
        data,old,plan=fixture()
        first=date(2026,12,10)
        self.assertEqual(r.decision(None,first-timedelta(days=1),first),"WAIT")
        result,seed=r.advance(old,HASH,plan,PLAN_HASH,through(data,first),Freeze,CFG,clock(first+timedelta(days=1)))
        self.assertEqual(seed["state_kind"],"RECOVERY_SEED_NOT_A_FORWARD_OBSERVATION")
        self.assertEqual(seed["state_asof_utc"],"2026-12-09")
        self.assertIsNone(seed["event"])
        self.assertEqual(result["state_asof_utc"],str(first))
        self.assertEqual(result["risk_state"],"REDUCED")
        self.assertEqual(result["cash_usdt"],old["cash_usdt"])
        self.assertEqual(result["hwm_usdt"],old["hwm_usdt"])
        self.assertEqual(result["trades_cumulative"],old["trades_cumulative"])
        self.assertEqual(result["friction_cumulative_usdt"],old["friction_cumulative_usdt"])
        self.assertEqual(result["gap_performance"],"UNKNOWN_NOT_COUNTED")
        self.assertNotEqual(result["state_kind"],"PROSPECTIVE_DAILY_SHADOW_REPLAY")
        result.update(recovery_seed_sha256=SEED_HASH)
        nextday=first+timedelta(days=1)
        nxt,_=r.advance(old,HASH,plan,PLAN_HASH,through(data,nextday),Freeze,CFG,clock(nextday+timedelta(days=1)),result,PREV_HASH,seed,SEED_HASH)
        self.assertEqual(nxt["state_asof_utc"],str(nextday))
        with self.assertRaisesRegex(ValueError,"PAPER FORWARD GAP"):
            r.advance(old,HASH,plan,PLAN_HASH,through(data,nextday+timedelta(days=1)),Freeze,CFG,clock(nextday+timedelta(days=2)),result,PREV_HASH,seed,SEED_HASH)
        with self.assertRaisesRegex(ValueError,"seed"):
            r.advance(old,HASH,plan,PLAN_HASH,through(data,nextday),Freeze,CFG,clock(nextday+timedelta(days=1)),result,PREV_HASH)
        with self.assertRaisesRegex(ValueError,"mismatch"):
            r.advance(old,HASH,plan,PLAN_HASH,through(data,nextday),Freeze,CFG,clock(nextday+timedelta(days=1)),result,PREV_HASH,seed,"e"*64)

    def test_late_first_and_changed_history_and_market_gap(self):
        data,old,plan=fixture()
        first=date(2026,12,10)
        with self.assertRaisesRegex(ValueError,"PAPER FORWARD GAP"):
            r.advance(old,HASH,plan,PLAN_HASH,through(data,first+timedelta(days=1)),Freeze,CFG,clock(first+timedelta(days=2)))
        with self.assertRaisesRegex(ValueError,"latest fully closed"):
            r.advance(old,HASH,plan,PLAN_HASH,through(data,first),Freeze,CFG,clock(first+timedelta(days=2)))
        missing=[x for x in through(data,first) if x["date"]!=date(2026,12,2)]
        with self.assertRaisesRegex(ValueError,"historical data gap"):
            r.advance(old,HASH,plan,PLAN_HASH,missing,Freeze,CFG,clock(first+timedelta(days=1)))
        changed=through(data,first)
        changed[100]=dict(changed[100],close=99.0)
        with self.assertRaisesRegex(ValueError,"old historical prefix changed"):
            r.advance(old,HASH,plan,PLAN_HASH,changed,Freeze,CFG,clock(first+timedelta(days=1)))

    def test_immutable_write(self):
        with tempfile.TemporaryDirectory() as t:
            path=Path(t)/"state.json"
            r.write_new(path,{"value":1})
            before=path.read_bytes()
            with self.assertRaises(FileExistsError):
                r.write_new(path,{"value":2})
            self.assertEqual(path.read_bytes(),before)

if __name__=="__main__":
    unittest.main()
