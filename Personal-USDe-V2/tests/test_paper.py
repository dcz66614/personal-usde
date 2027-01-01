import unittest
from decimal import Decimal as D
from lab.demo import demo
from lab.paper import Paper, slices, veto


class PaperTests(unittest.TestCase):
    def post(self):
        p = Paper(D(".1"))
        self.assertTrue(p.quote(0,1,100,100,101,True))
        return p

    def filled(self):
        p = self.post()
        p.maker_fill(10, 1, "x", 1)
        return p

    def neutral(self):
        p = self.filled()
        p.hedge(12, [(100,2)], 100, 11)
        self.assertEqual(p.state,"PAIRED")
        return p

    def test_fill_id(self):
        p = self.filled()
        p.maker_fill(12,1,"x",1)
        self.assertEqual(p.spot,1)
        p.maker_fill(13,1,"x",".4")
        self.assertFalse(p.reconciled)
        self.assertTrue(p.halted)

    def test_stop_on_gap(self):
        p = self.post()
        p.maker_fill(1,3,"x",1)
        self.assertFalse(p.reconciled)
        self.assertRaises(ValueError,p.quote,2,1,100,100,101,True)
        self.assertEqual(p.state,"RECONCILE")

    def test_partial(self):
        p = self.filled()
        p.hedge(20,[(100,".45"),(90,10)],100,19)
        self.assertEqual(p.short,D(".4"))
        self.assertEqual(p.delta,D(".6"))
        self.assertTrue(p.halted)
        self.assertIsNone(p.result()["net"])

    def test_exit_requires_confirmed_positions(self):
        p = self.filled()
        p.hedge(20,[(100,".4")],100,19)
        self.assertRaises(ValueError,p.reduce_mismatch,22,[(100,1)],100,21,D(".1"))
        p.snapshot(24,2,1,D(".4"),True)
        p.reduce_mismatch(25,[(100,1)],100,24,D(".1"))
        self.assertEqual(p.delta,0)

    def test_invalid_hedge_data(self):
        for broken in [[(100,1),(101,2)], [(100,1),(100,2)],[(0,1)],[("NaN",2)],[(100,0)]]:
            p = self.filled()
            p.hedge(20,broken,100,19)
            self.assertEqual(p.short,0)
            self.assertEqual(p.journal[-1]["reason"],"INVALID_HEDGE_BOOK")

    def test_race(self):
        p = self.post()
        p.tick(1500)
        p.maker_fill(1510,1,"late",".5")
        p.hedge(1520,[(100,2)],100,1515)
        self.assertEqual(p.state,"CANCEL_PENDING")
        p.cancel_ack(1550)
        self.assertEqual(p.state,"PAIRED")
        self.assertEqual(p.delta,0)
        p.maker_fill(1560,2,"late2",".5")
        self.assertEqual(p.state,"RECONCILE")

    def test_fee_in_coin(self):
        p = self.post()
        p.maker_fill(10,1,"x",1,D(".001"))
        p.hedge(20,[(100,1)],100,12)
        self.assertEqual(p.delta,D(".099"))
        self.assertEqual(p.spot,D(".999"))
        self.assertTrue(p.halted)

    def test_stale_hedge(self):
        p = self.filled()
        p.hedge(255,[(100,1)],100,0)
        self.assertEqual(p.short,0)
        self.assertEqual(p.journal[-1]["reason"], "STALE_HEDGE")

    def test_leg_timer_not_reset(self):
        p = self.post()
        p.maker_fill(10,1,"x",".5")
        p.maker_fill(240,2,"z",".5")
        p.hedge(260,[(100,1)],100,259)
        self.assertEqual(p.short,0)
        self.assertEqual(p.journal[-1]["reason"],"LEG_TIMEOUT")

    def test_post_only(self):
        p = Paper(D(".1"))
        self.assertRaises(ValueError,p.quote,1,1,101,100,101,True)
        self.assertRaises(ValueError,p.quote,1,1,101,100,101,False)
        self.assertFalse(p.quote(2,1,100,100,101,True,["NO_DATA"]))

    def test_close_can_reduce_despite_veto(self):
        p = self.neutral()
        self.assertTrue(p.quote(20,1,101,100,101,False,["VETO"]))
        p.maker_fill(30,2,"c",1)
        self.assertEqual(p.delta,-1)
        p.hedge(31,[(101,1)],101,30)
        self.assertEqual(p.delta,0)
        self.assertEqual(p.state,"FLAT")
        self.assertEqual(p.result()["net"],D("-.2613"))

    def test_adl(self):
        p = self.neutral()
        p.snapshot(21,2,1,D(".3"),True,"ADL")
        p.reduce_mismatch(25,[(100,".2")],100,22,D(".1"))
        self.assertEqual(p.delta,D(".5"))
        p.snapshot(26,3,D(".8"),D(".3"),True)
        p.reduce_mismatch(27,[(100,5)],100,26,D(".1"))
        self.assertEqual(p.short,p.spot)
        self.assertEqual(p.short,D(".3"))
        self.assertTrue(p.halted)
        self.assertFalse(p.pnl_known)

    def test_negative_delta(self):
        p = self.neutral()
        p.snapshot(23,2,D(".7"),1,True)
        p.reduce_mismatch(24,[(100,3)],100,23,D(".1"))
        self.assertEqual(p.delta,0)
        self.assertEqual(p.short,D(".7"))

    def test_unknown_snapshot(self):
        p = self.neutral()
        p.snapshot(40,1,1,0,False,"ADL")
        self.assertFalse(p.reconciled)
        self.assertRaises(ValueError,p.reduce_mismatch,42,[(100,5)],100,41,D(".1"))

    def test_funding_idempotency(self):
        p = self.neutral()
        p.settle(40,100,"-.001","id")
        p.settle(40,100,"-.001","id")
        self.assertEqual(p.funding,D("-.1"))
        p.settle(40,100,".001","id")
        self.assertEqual(p.state,"RECONCILE")

    def test_slices(self):
        self.assertEqual(slices(10,1,2,80,1,5),[4,3,3])
        self.assertRaises(ValueError,slices,5,1,3,60,1,4)
        self.assertRaises(ValueError,slices,1,".3",".3",100,1,5)


class NoteTests(unittest.IsolatedAsyncioTestCase):
    async def test_veto(self):
        raw = dict(at=1,expires=5,flags=[],evidence="test",coin="A",venue="V")
        self.assertIsNone(await veto(raw,"V","A",2))
        self.assertTrue(await veto(raw,"V","B",2))
        self.assertTrue(await veto(raw,"V","A",5))
        self.assertTrue(await veto(None,"V","A",3))
        for k,x in [("flags",["HACK"]),("action","BUY"),("evidence",""),("expires",9999999)]:
            self.assertTrue(await veto({**raw,k:x},"V","A",2))

    async def test_demo(self):
        r = await demo()
        self.assertEqual(r["roundtrip"]["net"],D("-.443150"))
        self.assertEqual(r["vacuum"]["delta"],D(".6"))
        self.assertEqual(r["adl"]["state"],"HALTED")
        self.assertEqual(r["gap"]["state"],"RECONCILE")
        self.assertIsNone(r["gap"]["net"])
