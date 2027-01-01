from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from survival import verify


class IndependentChecks(TestCase):
    def test_bad_receipts(self):
        for filename in ("bad", "../bad", "output/x", "x\\f", "/file", "v2data/../x"):
            with self.subTest(filename=filename):
                with self.assertRaises(ValueError):
                    verify.entries(["a"*64+"  "+filename] if filename!="bad" else ["bad"])

    def test_no_case_collisions(self):
        with self.assertRaises(ValueError):
            verify.entries(["a"*64+"  A.md","b"*64+"  a.md"])

    def test_missing_reports_fail(self):
        with patch.object(verify,"rows",return_value=[]):
            for f in (verify.fixed_term,verify.early_warning,verify.minute_bounds,verify.minute_review):
                with self.subTest(f=f.__name__):
                    with self.assertRaises(ValueError):
                        f(Path("."))

    def test_pt_pricing_and_missing_entry(self):
        def case(x,m):
            return dict(market=str(m),size_usde=str(x),entry="VIEW",days="365",pt=str(x*1.05),
                    fixed="5",outside_cost_bp="30",matched_proxy=".04",pool_apy=".05",
                    net_excess_usde=str(x*(1.05*.997-1.04)-5),
                    extra_loss_2pct=str(1.05*.997*.98-1.04-5/x))
        record=[case(x,i) for x in (200,1000,5000,10000) for i in range(5)]
        with patch.object(verify,"rows",side_effect=lambda _,key:record if key=="ptsize_quotes" else record*4):
            self.assertEqual(verify.fixed_term(None),20)
            record[0]["entry"]="REVERT"
            with self.assertRaisesRegex(ValueError,"reverted"):
                verify.fixed_term(None)
            record[0].update(pt="",net_excess_usde="")
            self.assertEqual(verify.fixed_term(None),19)
            record[2]["net_excess_usde"]="999"
            with self.assertRaisesRegex(ValueError,"PT net"):
                verify.fixed_term(None)

    def test_spot_discount_attribution(self):
        def lookup(_,key):
            if key=="exitcheck_paths":
                return [dict(threshold=v,coin="RUNE") for v in [31]*3+[10]*15]
            return prices
        prices=[dict(coin="RUNE",spot="100",swap="101",index=str(i),total_bp="100",
                     index_minus_spot_bp=str((i-100)*100),swap_minus_index_bp=str((101-i)*100))
                for i in [102]*284+[101]*6]
        with patch.object(verify,"rows",side_effect=lookup):
            self.assertEqual(verify.minute_review(None),290)
            prices[0]["swap_minus_index_bp"]="100"
            with self.assertRaisesRegex(ValueError,"basis hedge"):
                verify.minute_review(None)

    def test_inverse_book_screen(self):
        symbols=["EX"+str(i) for i in range(18)]
        head=dict(phase="START",account_linked=False,symbols=symbols,spot_fee=.001,
                  assumptions=dict(face=100,slip_bp=5))
        checked=dict(coin=symbols[0],stage="OBSERVE",ages_ms=dict(a=500,b=800),skew_ms=300,
                    spot_paid_usdt=100.,spot_minus30_loss_before_exit_cost=30.,
                    fx_paid_usdc=100/.999/.9995,entry_bp=67.,entry_fx_bp=67.,engine_clocks=True,
                    round_fx_bp=-21.,flat_fx_scenario_bp=None)
        missing=[dict(coin=s,stage="UNVERIFIED",issues=["TIMING"]) for s in symbols[1:]]
        tape=[head,dict(phase="SAMPLE",observations=[checked]+missing),dict(phase="END",samples=1)]
        result=verify.book_proof(tape)
        self.assertEqual((result["eligible"],result["unverified"],result["both65"]),(1,17,1))
        self.assertIsNone(result["best_flat"])
        checked["fx_paid_usdc"]=100.
        with self.assertRaisesRegex(ValueError,"FX premium"):
            verify.book_proof(tape)
        checked["ages_ms"]["b"]=5100
        with self.assertRaisesRegex(ValueError,"stale quote"):
            verify.book_proof(tape)
