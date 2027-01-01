import unittest
from survival.curve import DAY,fixed,records,panel,timestamp,compare_weeks,summarize,compare_terms


class Curve(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.series=records()

    def test_discount(self):
        self.assertAlmostEqual(1000/(1+fixed(.145,182)),999.26694444444)
        with self.assertRaises(ValueError):
            fixed(1,-1)
        with self.assertRaises(ValueError):
            fixed(float("nan"),32)

    def test_issue_date(self):
        prior=panel(self.series)
        a=prior(timestamp("2026-12-24")+12*3600000,91,13)
        self.assertLess(a["quote"],"2026-12-24")
        b=prior(timestamp("2026-12-27"),182)
        self.assertEqual(b["tranche"],26)
        self.assertEqual(b["coupon_pct"],4.67)
        with self.assertRaises(ValueError):
            prior(timestamp("2027-01-30"),28)

    def test_outcome(self):
        prior=panel(self.series)
        r=dict(weeks=4,start="2026-01-05",end_exclusive="2026-02-02",holder=.001,
               benchmark=.0001,start_draw=-.3)
        result=compare_weeks([r,dict(weeks=1)],prior)
        self.assertEqual(len(result),1)
        self.assertTrue(result[0]["changed"])
        self.assertEqual(summarize(result)[0]["below_fixed"],1)
        with self.assertRaises(ValueError):
            compare_weeks([dict(r,weeks=13)],prior)

    def test_term(self):
        prior=panel(self.series)
        row=dict(venue="test",symbol="none",at="2026-12-27T13:00:00.000+00:00",
              expiry="2027-03-26T08:00:00.000+00:00",mode="test",gross_simple_pct=4.1,simple_apr_pct=2.)
        x=compare_terms([row],prior)[0]
        self.assertEqual(x["tranche"],13)
        self.assertAlmostEqual(x["maturity_minus_target_days"],-1.-8/24)
        self.assertLess(x["gross_minus_match_points"],0.)
