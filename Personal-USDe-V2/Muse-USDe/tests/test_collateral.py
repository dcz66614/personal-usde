import contextlib
import io
from unittest import TestCase
from unittest.mock import patch
from muse_watch.collateral import lookup,normalize,main
from muse_watch.account_api import Unavailable


class Collateral(TestCase):
    def test_brackets(self):
        x=dict(currency="ABC",collateralRatioList=[
            {"minQty":"0","maxQty":"20","collateralRatio":".7"},
            {"minQty":"20","maxQty":"","collateralRatio":".3"}])
        with patch("muse_watch.collateral.get_table",return_value=[x]):
            d=lookup("Bybit",["ABC"],40.)
            self.assertEqual(d["table"]["ABC"]["ratio_for_input"],.5)
            self.assertIsNone(d["margin_credit"])
            self.assertEqual(lookup("Bybit",["ZZ"])["state"],"PARTIAL_OR_UNKNOWN")
            x["collateralRatioList"][1]["minQty"]="21"
            with self.assertRaises(Unavailable):
                lookup("Bybit",["ABC"])
        with patch("muse_watch.collateral.get_table") as f:
            with self.assertRaises(Unavailable):
                lookup("BinancePro",["ABC"],50.)
            f.assert_not_called()

    def test_restricted(self):
        y=dict(ccy="BTC",collateralRestrict=True,details=[dict(minAmt="0",maxAmt="4",discountRate=".9")])
        self.assertIsNone(normalize("OKX",y,5.))
        y["collateralRestrict"]=False
        self.assertIsNone(normalize("OKX",y,5.)["ratio_for_input"])
        self.assertAlmostEqual(.9,normalize("OKX",y,4.)["ratio_for_input"])

    def test_pro_units_unknown(self):
        z=dict(asset="X",collateralInfo=[dict(tierFloor="0",tierCap="30",collateralRate=".8")])
        self.assertEqual(normalize("BinancePro",z)["levels"][0]["ratio"],.8)
        with patch("muse_watch.collateral.get_table",side_effect=RuntimeError("secret")),contextlib.redirect_stdout(io.StringIO()) as s:
            self.assertEqual(main(["BinancePro","TEST"]),2)
            self.assertNotIn("secret",s.getvalue())
