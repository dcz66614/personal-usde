import unittest
from survival.call_cover import net_call,needed,marginal,size,select,pressure


def sample(**kw):
    base=dict(coin="TEST",index=10.,strike=12.5,ask=.02,days=14.,contract="X",
              available=20.,maximum=200.,minimum=1.,step=1.,delivery_rate=.0002)
    base.update(kw)
    return dict(**base,**marginal(base,.04))


class CallInsurance(unittest.TestCase):
    def test_no_hedge_if_index_not_moving(self):
        a={x["event"]:x for x in pressure(sample())}
        self.assertEqual(a["mark_only"]["call_terminal_after_fees"],0.)
        self.assertEqual(a["one_minute_at_5x"]["call_terminal_after_fees"],0.)
        self.assertAlmostEqual(a["joint_5x"]["call_terminal_after_fees"],3.749)
        self.assertEqual(a["mark_only"]["posted_required"],a["joint_5x"]["posted_required"])
        self.assertGreater(a["mark_only"]["posted_if_90pct_now"],a["joint_5x"]["posted_if_90pct_now"])

    def test_charges(self):
        self.assertAlmostEqual(net_call(1.2501,1.26,1.25,.0002),.0000875)
        self.assertAlmostEqual(sample()["premium_fraction"],.00214)
        self.assertAlmostEqual(sample(ask=1.)["premium_fraction"],.1003)
        self.assertAlmostEqual(needed(5.),4.72680412371134)

    def test_explicit_limit(self):
        self.assertTrue(size(sample(),100.)["eligible"])
        self.assertTrue(size(sample(),11.)["oversized"])
        self.assertFalse(size(sample(),220.)["visible"])
        self.assertIsNone(size(sample(),220.)["excess"])
        self.assertIsNone(select([sample()],14.,1.5))
        self.assertIsNone(select([sample()],30.,1.25))
        self.assertEqual(select([sample(),sample(ask=.01,days=17.)],14.,1.25)["days"],14.)
