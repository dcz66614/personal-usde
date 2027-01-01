import unittest
from survival.scout_validation import audit,read,PUB,check_text,read_public


class PublicOnly(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows=read(PUB/"scout_okx_pilot.json.gz")

    def test_market(self):
        r=audit(self.rows,"OKX",75)
        self.assertEqual(r["selected"],288)
        self.assertEqual(r["prices"],106182)
        self.assertTrue(r["stream_check"])
        self.assertFalse(audit(read(PUB/"scout_bybit_pilot.json.gz"),"Bybit",75)["stream_check"])

    def test_no_user_data(self):
        for patch in (dict(account_known=True),dict(order="no"),dict(permission="NO"),dict(simulation=True)):
            with self.assertRaises(ValueError):
                audit([dict(self.rows[0],**patch),*self.rows[1:]],"OKX",75)
        with self.assertRaises(ValueError):
            check_text({"mark_ref":{"active":[]}})
        with self.assertRaises(ValueError):
            read_public("another_file")

    def test_missing(self):
        with self.assertRaises(ValueError):
            audit(self.rows[:-1],"OKX",75)
        with self.assertRaises(ValueError):
            audit(self.rows,"Bybit",75)
        with self.assertRaises(ValueError):
            audit(self.rows,"OKX",76)

    def test_totals(self):
        for patch in (dict(current=1),dict(prices=106183),dict(issues={"failed":1})):
            with self.assertRaises(ValueError):
                audit([*self.rows[:-1],dict(self.rows[-1],**patch)],"OKX",75)

    def test_legacy(self):
        rows=read(PUB/"binance_mark_pilot.json.gz")
        self.assertFalse(audit(rows,"Binance",70,True,True)["stream_check"])
        with self.assertRaises(ValueError):
            audit(rows,"Binance",70)

if __name__=="__main__":
    unittest.main()
