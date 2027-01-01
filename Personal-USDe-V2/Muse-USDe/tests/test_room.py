import unittest
from muse_watch.room import review,capacities,room


def row(t=0):
    return dict(venue="OKX",instrument="EX-USDT-SWAP",edge=.01,unit=.1,kind="linear",
                spot_book=[9.99,10.,60,60],perp_book=[10.1,10.2,500,600],
                assumption="USDT",asof=t,quality="EXCHANGE_STAMPS")


class SizeTests(unittest.TestCase):
    def test_units(self):
        x=room(row())
        self.assertEqual(x["four"],500.)
        self.assertEqual(x["limiting"],["perp_sell"])

    def test_spot_fee_and_thin_exit(self):
        a=dict(row(),spot_book=[9.99,10.,0.,10.])
        z=room(a)
        self.assertAlmostEqual(z["open_only"],99.90)
        self.assertEqual(z["four"],0.)
        a["spot_book"][-1]=100.
        s=review([(0,5000,[a])])
        self.assertEqual((s["above"],s["entry_depth"],s["four_sides"]),(1,1,0))
        self.assertFalse(s["executable"])

    def test_unknowns(self):
        for v in (dict(row(),unit=None),dict(row(),kind="inverse"),dict(row(),unit=0),
                  dict(row(),spot_book=[10,10,None,None]),dict(row(),edge=.20),
                  dict(row(),perp_book=[10.1,10.2,100,float("nan")])):
            with self.assertRaises(ValueError):
                capacities(v)
        self.assertIsNone(review([(1,1000,[])])["stressed"])

    def test_no_guess_on_legacy_rows(self):
        datum=row()
        datum.pop("unit")
        out=review([(0,10000,[datum])])
        self.assertEqual(out["unknown"],1)
        self.assertIsNone(out["four_sides"])
        self.assertEqual(out["observed"],"SIZE_OR_TIME_UNKNOWN")

    def test_interval(self):
        history=[(j,10000,[row(j)]) for j in (0,10000,20000)]
        s=review(history)
        self.assertEqual(s["three_consecutive"],1)
        self.assertEqual(s["examples"][0]["least"],500.)
        self.assertEqual(review(history[:2])["three_consecutive"],0)
        history[1][2][0]["asof"]=15001
        self.assertEqual(review(history)["three_consecutive"],0)
        self.assertEqual(review([(0,10000,[row()]),(10000,10000,[]),history[-1]])["three_consecutive"],0)

    def test_threshold_roundoff(self):
        s=dict(row(),perp_book=[10.01,10.2,500,600],edge=.0010000000000001)
        self.assertEqual(review([(0,5000,[s])],threshold_bp=10)["above"],0)
        s.update(perp_book=[10.01001,10.2,500,600],edge=.001001)
        self.assertEqual(review([(0,5000,[s])],threshold_bp=10)["above"],1)

    def test_duplicate_and_budget(self):
        with self.assertRaises(ValueError):
            review([(0,10000,[row(),row()])])
        for q in (0,True,float("inf")):
            with self.assertRaises(ValueError):
                review([(0,1000,[row()])],face=q)
