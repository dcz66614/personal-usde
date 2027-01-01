import unittest
from survival.common import HOUR, DAY
from survival.regime import interval, PRE, POST, WINDOW, compare
from survival.spreads import side_average
from survival.collect_spreads import normalize
from lab.pricing import num


class RuleTransitions(unittest.TestCase):
    def test_exact_rate_and_clock(self):
        before=[(h,.0001) for h in range(PRE,PRE+WINDOW*DAY,4*HOUR)]
        after=[(h,.00005) for h in range(POST,POST+WINDOW*DAY,4*HOUR)]
        r=compare("BTC",before+after,before+after,0)
        self.assertEqual(r["group"],"4h")
        self.assertAlmostEqual(r["diff_delta"],0)
        self.assertAlmostEqual(r["delta"],-3.)
        eight=after[::2]
        self.assertEqual(compare("A",before+eight,[],0)["group"],"change")
        self.assertIsNone(interval(eight[:-1],POST))
        self.assertIsNone(interval([(h+65000,x) for h,x in eight],POST))
        self.assertIsNone(interval(eight[:1]+eight,POST))
        self.assertIsNone(compare("X",[],[],0))

    def test_buy_sell_signed_prices(self):
        self.assertEqual(side_average([["-.1",1],[".2",1]],True,2,".1"),num(".05"))
        self.assertEqual(side_average([[".1",1],["-.1",1]],False,2,".1"),0)
        self.assertIsNone(side_average([],False,1,".1"))
        self.assertIsNone(side_average([["0",1]],False,2,".1"))
        with self.assertRaises(ValueError):
            side_average([["-.1",1],[".2",1]],False,2,".1")

    def test_spread_direction(self):
        spec=dict(baseCcy="BTC",state="live",quoteCcy="USDT",sprdType="linear",szCcy="BTC",
                  legs=[dict(side="buy",instId="BTC-USDT-SWAP"),dict(side="sell",instId="BTC-USDT")],
                  sprdId="BTC-USDT_BTC-USDT-SWAP",lotSz=".01",minSz=".02",tickSz=".1")
        self.assertEqual(normalize("OKX",spec)["coin"],"BTC")
        self.assertIsNone(normalize("OKX",dict(spec,szCcy="USD")))
        spec["legs"][1]["side"]="buy"
        self.assertIsNone(normalize("OKX",spec))
