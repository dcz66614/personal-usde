"""Observed coin and line-item funding caps are scenario inputs, never margin credit."""
import unittest
from muse_watch.account_views import View,bybit
from muse_watch.account_risk import summarize,rate_shock


def by():
    class Example:
        def get(self,route,**params):
            return {
                "by_info":{"marginMode":"REGULAR_MARGIN","unifiedMarginStatus":5},
                "by_balance":{"list":[dict(accountType="UNIFIED",accountMMRate=".08",coin=[dict(
                    coin="BTC",walletBalance="1.03",borrowAmount="0",spotBorrow="0",locked="0",
                    collateralSwitch=True,marginCollateral=True)])]},
                "by_positions":dict(category="inverse",list=[dict(size="100",side="Sell",
                    symbol="BTCUSD",avgPrice="100",markPrice="100",positionStatus="Normal",adlRankIndicator=1)],
                    nextPageCursor=""),
                "by_instrument":dict(list=[self.row])}[route]
    x=Example()
    x.row=dict(symbol="BTCUSD",baseCoin="BTC",settleCoin="BTC",quoteCoin="USD",status="Trading",
               contractType="InversePerpetual",fundingInterval=480,lowerFundingRate="-0.005")
    return x


NOW=1798386600000


class CoinCosts(unittest.TestCase):
    def test_cap_replay(self):
        a=bybit(by(),("CM",))
        r=summarize(a,NOW,details=False,origin="SIMULATED")
        z=r["coins"]["BTC"]["cap_scenario"]
        self.assertIsNone(z["immediate_credit"])
        self.assertAlmostEqual(z["before_reserve_fraction"],.03)
        self.assertAlmostEqual(z["headroom_over_principal"],-.073)
        self.assertAlmostEqual(z["lowest_factor_at_equality"],.005/.027)
        self.assertNotIn("observed_extra_coin",z)
        self.assertIn("PREFUND_SCENARIO_SHORTFALL",{x["code"] for x in r["warnings"]})
        self.assertAlmostEqual(next(iter(r["positions"].values()))["short_debit_cap"],.005)
        q=summarize(a,NOW,origin="SIMULATED",details=True,low=.5,payments=2)
        self.assertAlmostEqual(q["coins"]["BTC"]["cap_scenario"]["required_extra_coin"],.023)
        self.assertNotIn("PREFUND_SCENARIO_SHORTFALL",{x["code"] for x in q["warnings"]})

    def test_missing_maximum(self):
        for field in ("lowerFundingRate","fundingInterval","contractType"):
            obj=by()
            del obj.row[field]
            v=bybit(obj,("CM",))
            r=summarize(v,NOW)
            self.assertIsNone(r["coins"]["BTC"]["cap_scenario"])

    def test_delivery_no_funding(self):
        obj=by()
        obj.row.update(contractType="InverseFutures",deliveryTime="1800000000000")
        v=bybit(obj,("CM",))
        z=summarize(v,NOW)["coins"]["BTC"]
        self.assertTrue(z["cap_scenario"]["only_delivery"])
        self.assertEqual(z["cap_scenario"]["debit_at_low_over_principal"],0.)
        self.assertIsNone(z["after_two_debits_proxy"])

    def test_multiple_distinct_legs(self):
        v=View("Bybit","EXAMPLE")
        v.balance("BTC","UTA",1.1)
        v.position("A","BTC","inverse","short",20,50,100,None,1,5,"cross",cap=.01,period=240)
        v.position("B","BTC","inverse","short",60,100,120,None,1,5,"cross",cap=.005,period=60)
        r=summarize(v,NOW,low=.1,payments=2,details=True)
        self.assertAlmostEqual(r["coins"]["BTC"]["cap_scenario"]["required_extra_coin"],.093)
        v.balance("USD","UTA",50000000.)
        z=summarize(v,NOW,low=.1,payments=2)
        self.assertAlmostEqual(z["coins"]["BTC"]["cap_scenario"]["headroom_over_principal"],.007)

    def test_bad_args(self):
        v=bybit(by(),("CM",))
        for p in (dict(low=0),dict(low=-1),dict(payments=0),dict(payments=True),dict(low=1.1)):
            with self.assertRaises(ValueError):
                summarize(v,NOW,**p)
