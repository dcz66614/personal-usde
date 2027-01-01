import unittest
from dataclasses import replace
from types import SimpleNamespace

from survival.common import START, DAY
from survival.hourly import Hour
from survival.premium import Rule, catalogue, stamp, pick, run
from survival.rotation import Scenario


class TestWait(unittest.TestCase):
    def setUp(self):
        x=Hour(100.,100.,100.,100.,100.,105.,95.,100.,1e6,None,None,0.,False)
        self.z=[x]*48
        self.z[6]=replace(x,fc=101.)
        self.z[8]=replace(x,fo=101.,rate=.005,coin_payment=.00005)
        self.day=[SimpleNamespace(funding_ok=True)]*2
        self.cfg=Scenario(venue="Bybit",kind="inverse",reserve=0.,pad=.03)

    def replay(self,rule=Rule()):
        raw={"BTC":self.z}
        q={START:.03,START+DAY:.03}
        return run(raw,{"BTC":self.day},catalogue(raw),q,self.cfg,rule,end=48)

    def test_clock(self):
        data=catalogue({"BTC":self.z})
        self.assertIsNone(pick(data,7,Rule()))
        self.assertEqual(pick(data,8,Rule())[0],6)
        self.assertIsNone(pick(data,8,Rule(acceptable_funding=True)))
        with self.assertRaises(ValueError):
            pick(data,8,Rule(threshold=29))

    def test_single_fill(self):
        info,ledger=self.replay()
        self.assertEqual(info["state"],"COMPLETE")
        self.assertEqual(len(ledger),1)
        r=ledger[0]
        self.assertEqual((r["opened"],r["closed"],r["signal_end"]),(stamp(8),stamp(10),stamp(7)))
        self.assertLessEqual(r["capital"],1000.)
        self.assertAlmostEqual(r["funding"],0.)
        self.assertGreater(r["pnl"],0)
        self.assertAlmostEqual(r["pnl"],r["basis"]+r["pad"]+r["funding"]-r["fees"])

    def test_exit_gets_settlement(self):
        self.z[10]=replace(self.z[10],rate=-.004,coin_payment=-.00004)
        info,ledger=self.replay()
        self.assertEqual(info["tally"]["receipts"],1)
        self.assertAlmostEqual(info["funding"],-.00004*ledger[0]["face"]*99.95)

    def test_no_lookahead_rerank(self):
        alt=self.z.copy()
        alt[6]=replace(alt[6],fc=100.9)
        self.z[8]=replace(self.z[8],fo=100.)
        self.assertEqual(pick(catalogue({"BTC":self.z,"ETH":alt}),8,Rule())[2],"BTC")
        info,ledger=self.replay()
        self.assertEqual(ledger,[])
        self.assertEqual(info["tally"]["vanished"],1)
        self.assertAlmostEqual(info["annual"],info["bill"])
        self.assertLess(self.replay(Rule(recheck=False))[0]["pnl"],0)

    def test_spot_gap(self):
        self.z[9]=None
        info,ledger=self.replay()
        self.assertEqual(info["state"],"HELD_DATA_GAP")
        self.assertIsNone(info["annual"])
        self.assertIsNone(info["excess_usd"])

    def test_zero_exit(self):
        self.z[10]=replace(self.z[10],turnover=0.)
        self.assertEqual(self.replay()[0]["state"],"EXIT_UNVERIFIED")

    def test_cap_from_completed_history(self):
        for i in range(1,7):
            self.z[i]=replace(self.z[i],turnover=10000.)
        r=self.replay()[1][0]
        self.assertEqual(r["face"],60)

    def test_stop_on_margin(self):
        self.z[9]=replace(self.z[9],mh=1000.,rate=-.18,coin_payment=-.0018)
        self.assertEqual(self.replay()[0]["state"],"MODEL_FLOOR_BREACH")

    def test_reserve_comes_before_holding_timeout(self):
        self.z[8]=replace(self.z[8],fc=101.)
        self.z[9]=replace(self.z[9],mo=60.,ml=59.,fc=101.)
        row=self.replay()[1][0]
        self.assertEqual((row["hours"],row["reason"]),(2,"reserve_open"))

    def test_entry_gap_is_never_a_free_blind_fill(self):
        self.z[8]=None
        self.assertEqual(self.replay()[0]["tally"]["opening_unknown"],1)
        self.assertEqual(self.replay(Rule(recheck=False))[0]["state"],"ENTRY_UNVERIFIED")

    def test_invalid_bounds(self):
        with self.assertRaises(ValueError):
            Rule(wait=-1)
        with self.assertRaises(ValueError):
            Rule(slot=1.)
