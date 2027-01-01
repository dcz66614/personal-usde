import contextlib
import io
import json
import unittest
from muse_watch.attention import describe
from muse_watch.session import ACCOUNTS,emit,Job,Health


def label(channel,kind="ROW",**row):
    return describe(channel,kind,row,ACCOUNTS)


class Attention(unittest.TestCase):
    def test_discount_independent_rise(self):
        a=label("marks",criteria=["MARK_INDEX"],mark_index=-.04)
        self.assertEqual(a["tags"],["MARK_BELOW_INDEX"])
        self.assertEqual(a["origin"],"PUBLIC_MARK")
        self.assertFalse(a["liquidation_confirmed"])
        b=label("scout_OKX",criteria=["5S","MARK_INDEX"],mark_index=-.032)
        self.assertEqual(set(b["tags"]),{"MARK_BELOW_INDEX","UPWARD_MARK"})
        self.assertTrue(b["clears_nothing"])
        c=label("scout_Bybit",criteria=["AFTER_GAP","MARK_INDEX"],mark_index=.022)
        self.assertIn("MARK_ABOVE_INDEX",c["tags"])
        self.assertIn("CHECK_DATA_GAP",c["tags"])

    def test_comparison(self):
        x=label("OKX_vs_mark","LOCAL_COMPARISON",rows={"A":{"alerts":["REPORTED_LEVEL_REACHED"]}},
                push_pending=True)
        self.assertEqual(x["origin"],"SNAPSHOT_COMPARISON")
        self.assertIn("RECHECK_ACCOUNT",x["tags"])
        self.assertIn("ESTIMATE_REACHED",x["tags"])
        self.assertFalse(x["liquidation_confirmed"])
        g=label("Bybit",source="LOCAL_COMPARISON",linked=None,state="DATA_GAP")
        self.assertIn("CHECK_DATA_GAP",g["tags"])
        self.assertIn("OLD_ESTIMATE_ONLY",g["tags"])

    def test_concurrent_signals_no_amounts(self):
        codes=["SHORT_DISAPPEARED_CHECK_BOTH_LEGS","SPOT_GONE_SHORT_REMAINS","LIQUIDATION_NEAR",
               "INVERSE_PRINCIPAL_DEFICIT","ADL_RISING","VENUE_LIQ","QUANTITY_MISMATCH"]
        x=label("OKX",source="GET",phase="SNAPSHOT",warnings=[dict(code=k,asset="PRIVATE") for k in codes],
                amount=1123142.78,raced_update=True)
        self.assertEqual(x["origin"],"ACCOUNT_SNAPSHOT")
        self.assertEqual(set(x["tags"]),{"CHECK_REMAINING_LONG","CHECK_REMAINING_SHORT","CHECK_MARGIN",
              "CHECK_COLLATERAL","CHECK_ADL","VENUE_RISK_EVENT","RECHECK_BOTH_LEGS","RECHECK_ACCOUNT"})
        self.assertNotIn("PRIVATE",json.dumps(x))
        self.assertNotIn("1123142",json.dumps(x))

    def test_push(self):
        x=label("OKX",phase="PUSH",notification={"check":["OKX_ADL","ZERO_RECHECK_BOTH_LEGS"]})
        self.assertEqual(x["origin"],"ACCOUNT_PUSH")
        self.assertFalse(x["liquidation_confirmed"])
        self.assertEqual(set(x["tags"]),{"VENUE_RISK_EVENT","RECHECK_ACCOUNT","RECHECK_BOTH_LEGS"})

    def test_no_automatic_clear(self):
        self.assertIn("ACCOUNT_VISIBILITY_UNCERTAIN",label("Binance","STALE")["tags"])
        x=label("Binance","RECEIVING_AGAIN")
        self.assertTrue(x["clears_nothing"])
        self.assertEqual(x["tags"],["RECEIVING_ONLY"])
        self.assertIn("DEMO_ONLY",label("demo_account",phase="SNAPSHOT")["tags"])

    def test_supplement_failure_preserves_data(self):
        f=io.StringIO()
        with contextlib.redirect_stdout(f):
            emit("marks","ROW",3,data={"criteria":None})
        r=json.loads(f.getvalue())
        self.assertIsNone(r["data"]["criteria"])
        self.assertEqual(r["priority"],3)
        self.assertEqual(r["focus"]["tags"],["LABEL_UNAVAILABLE"])
        self.assertFalse(r["live"])

    def test_synthetic_priority_visible(self):
        h=Health(Job("demo_account_stream","muse_watch.account_stream",("--demo",)),0)
        d=dict(source="SIMULATED",messages=[{"priority":3,"check":["OKX_ADL"]}])
        self.assertEqual(h.handle(d,2.)[0],3)
        x=label("demo_account_stream",**d)
        self.assertEqual(x["origin"],"ACCOUNT_PUSH")
        self.assertIn("DEMO_ONLY",x["tags"])
        self.assertIn("VENUE_RISK_EVENT",x["tags"])

    def test_opposite_spread_updates_without_delay(self):
        from muse_watch.scout import Track as Scout
        from muse_watch.binance_mark import Track as Binance
        for stream in (Scout().put,Binance().ingest):
            t=1704067200000
            a=stream("TESTUSDT",t,100.,104.)
            self.assertLess(a["mark_index"],0)
            self.assertIsNone(stream("TESTUSDT",t+1000,100.,104.))
            b=stream("TESTUSDT",t+2000,100.,96.)
            self.assertGreater(b["mark_index"],0)
            self.assertEqual(a["criteria"],b["criteria"])
            c=stream("TESTUSDT",t+3000,100.,104.)
            self.assertLess(c["mark_index"],0)

    def test_end_marker_needed(self):
        h=Health(Job("scout_Bybit","muse_watch.scout",(),live_for=100),0)
        h.handle(dict(source="SCOUT",phase="SAMPLE",current=3,venue="Bybit"),99.)
        h.end(101.,0)
        self.assertEqual(h.failed,"NO_CLEAN_END")


if __name__=="__main__":
    unittest.main()
