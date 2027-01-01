"""Allow a lost reserve to show up in the ledger even when the next close succeeds."""
import unittest
from survival.hourly import Clock
from survival.prepaid import analyze, debit_needed, after_payment
from v2tests.test_hourly import h, setup_data


def run_path(data,hold=.02,need=.01,**kw):
    return analyze(data,hold,need,offset=1,end=29,**kw)


class Prepaid(unittest.TestCase):
    def test_units(self):
        self.assertAlmostEqual(.1,debit_needed(.005,.05))
        self.assertAlmostEqual(.02,debit_needed(.005,.5,2))
        x,r=after_payment(.003/100,100,.1)
        self.assertAlmostEqual(-.097,x)
        self.assertAlmostEqual(.885/.097,r)
        self.assertIsNone(after_payment(.012/100,100,.01)[1])
        with self.assertRaises(ValueError):
            debit_needed(.005,0)
        with self.assertRaises(ValueError):
            Clock(prepaid=10)

    def test_veto_before_entry(self):
        s,ledger=run_path(setup_data(),hold=.003)
        self.assertFalse(ledger)
        self.assertEqual(1,s["blocked"])
        self.assertAlmostEqual(s["benchmark"],s["annual"])

    def test_guard_at_reserve_not_zero(self):
        p=setup_data()
        p[2]["BTC"][28]=h(rate=-.011,coin_payment=-.00011)
        p[2]["BTC"][29]=h(rate=-.003,coin_payment=-.00003)
        s,l=run_path(p)
        self.assertEqual((1,0,1),(s["guards"],s["below_principal"],s["short_of_reserve"]))
        self.assertEqual(29,l[0]["end_hour"])
        self.assertAlmostEqual(-.00014*l[0]["face"]*l[0]["exit_spot"],l[0]["funding"])
        # Waiting until the principal actually falls short wouldn't have triggered.
        late,_=run_path(p,primary=False)
        self.assertEqual(late["guards"],0)

    def test_adverse_low_is_audit_only(self):
        p=setup_data()
        p[2]["BTC"][29]=h(ml=40.)
        s,_=run_path(p)
        self.assertEqual((1,0,0),(s["short_of_reserve"],s["guards"],s["below_principal"]))
        self.assertGreater(s["closest_stressed_root"],20.)

    def test_positive_receipts_do_not_rescue(self):
        p=setup_data()
        p[2]["BTC"][27]=h(rate=.05,coin_payment=.0005)
        p[2]["BTC"][28]=h(rate=-.025,coin_payment=-.00025)
        s,ledger=run_path(p,lag=6)
        self.assertEqual((6,1),(s["below_principal"],s["crossed_by_debit"]))
        self.assertGreater(ledger[0]["funding"],0)
        self.assertEqual(34,ledger[0]["end_hour"])

    def test_no_look_forward(self):
        p=setup_data()
        p[2]["BTC"][24]=h(ml=35.,mc=35.)
        s,ledger=run_path(p)
        self.assertEqual(s["blocked"],1)
        self.assertEqual(ledger,[])
