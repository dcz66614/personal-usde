import io
from contextlib import redirect_stdout,redirect_stderr
from dataclasses import replace
import json
import unittest
from decimal import Decimal as D
from muse_watch.budget import Scenario,pressure,report,calculate,linear_view,main


class Cost(unittest.TestCase):
    def test_consistent(self):
        self.assertEqual(pressure(5),D("4.585")/D(".97"))
        base=Scenario()
        r=calculate(base,"5")
        self.assertEqual(r["face"],"17")
        self.assertAlmostEqual(r["cash_per_face_with_pad"],4.746805)
        self.assertAlmostEqual(r["required_gross_pct"],(.0072*365/28+5.748355*.04)*100)
        self.assertEqual(r["state"],"BELOW_CASH")
        self.assertIsNone(r["days_to_equal_cash"])

    def test_no_credit_for_cash(self):
        c=Scenario(cash_pct="0")
        r=calculate(c,"5")
        self.assertGreater(r["extra_over_cash"],0.)
        self.assertEqual(r["state"],"UNVERIFIED_POSITIVE_SCENARIO")
        self.assertAlmostEqual(r["required_gross_pct"],.72*365/28)
        self.assertAlmostEqual(r["days_to_equal_cash"],.0072*365/.13)
        self.assertAlmostEqual(r["extra_over_cash"],17*(.13*28/365-.0072))

    def test_marginal_costs(self):
        a=calculate(Scenario(),"5")
        b=calculate(Scenario(convergence_bp="40"),"5")
        self.assertAlmostEqual(b["extra_over_cash"]-a["extra_over_cash"],17*.004)
        self.assertEqual(a["occupied"],b["occupied"])
        self.assertAlmostEqual(a["hedge_pnl"],a["gross_funding"]-a["all_in_cost"])

    def test_capped(self):
        r=calculate(Scenario(already_at_risk="98"),"5")
        self.assertEqual(r["state"],"NO_SIZE")
        self.assertEqual(r["face"],"0")
        self.assertEqual(calculate(Scenario(already_at_risk="101"),"5")["state"],
                         "EXISTING_RISK_OVER_BUDGET")
        q=calculate(Scenario(loss_pct="100",already_at_risk="4600"),"5")
        self.assertEqual(q["state"],"RESERVE_ALREADY_USED")
        for v in ("10","1.5","3.6","5"):
            for step in ("100",".33",".0001","1"):
                for share in ("0","1","2","85","100"):
                    c=Scenario(loss_pct=share,face_step=step)
                    r=calculate(c,v)
                    self.assertLessEqual(r["occupied"],min(4500,50*float(share)))
                    self.assertEqual(D(r["face"])%D(step),0)

    def test_minimum(self):
        r=calculate(Scenario(face_step="2.5",min_face="17"),"5")
        self.assertEqual(D(r["face"]),D("17.5") if r["face_before_rounding"]>=17.5 else D("0"))
        self.assertEqual(calculate(Scenario(min_face="18"),"5")["state"],"NO_SIZE")

    def test_equal_jump_cost(self):
        c=Scenario()
        self.assertLess(calculate(c,"2")["model_needed"],calculate(c,"5")["model_needed"])
        q=replace(c,loss_pct="1")
        self.assertEqual(calculate(c,"5")["required_gross_pct"],calculate(q,"5")["required_gross_pct"])

    def test_invalid(self):
        for k,v in (("days",True),("days",0),("capital",-1),("loss_pct","nan"),
                    ("all_in_bp",10),("capital","1e-99"),("cash_pct",None),("already_at_risk","5005"),
                    ("free_reserve_pct",101),("gross_pct","Inf"),("face_step",0)):
            with self.assertRaises((ArithmeticError,ValueError)):
                calculate(replace(Scenario(),**{k:v}),"2")
        with self.assertRaises(ValueError):
            calculate(Scenario(),"0.999")

    def test_only_ratios(self):
        a=dict(kind="linear",coin="TEST",symbol="TESTUSDT",side="short",quantity=3.,
               entry=51.72,mark=60.,venue_state="NORMAL")
        r=linear_view(a)
        self.assertFalse(r["verified"])
        self.assertIsNone(r["actual_shortfall"])
        self.assertNotIn("quantity",json.dumps(r))
        v=r["tests"][1]
        self.assertAlmostEqual(v["mark_to_open_ratio"],120/51.72)
        self.assertNotIn("example_total_extra_usdt",v)
        self.assertAlmostEqual(linear_view(a,True)["tests"][1]["example_total_extra_usdt"],
                               v["total_extra_per_initial_face"]*3*51.72)
        self.assertEqual(linear_view(dict(a,quantity=0))["state"],"AMOUNT_UNVERIFIED")
        self.assertIsNone(linear_view(dict(a,side="long")))
        self.assertEqual(linear_view(dict(a,symbol="TESTUSDC"))["state"],"CHECK_CONTRACT_UNIT")

    def test_local_normalized_snapshot(self):
        from muse_watch.account_risk import summarize
        from muse_watch.account_views import View
        v=View("Bybit","UTA")
        v.balance("TEST","UTA",3.)
        v.position("TESTUSDT","TEST","linear","short",3.,50.,52.,200.,2,5,"isolated")
        for details in (True,False):
            snap=summarize(v,1704067200000,details=details,origin="SIMULATED")
            see=next(iter(snap["positions"].values()))["linear_stress"]
            self.assertIsNone(see["actual_shortfall"])
            self.assertEqual(see["spot_credit"],0)
            self.assertEqual(see["state"],"STRESS_ONLY")
            self.assertFalse(see["verified"])
            self.assertEqual(len(see["tests"]),4)
            row=see["tests"][2]
            self.assertAlmostEqual(row["mark_to_open_ratio"],5.2)
            self.assertEqual("example_total_extra_usdt" in row,details)
            if details:
                self.assertAlmostEqual(row["example_total_extra_usdt"],float(pressure("5.2"))*150.)

    def test_cli(self):
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(main(["--demo"]),0)
        z=json.loads(out.getvalue())
        self.assertTrue(z["demo"])
        self.assertFalse(z["live"])
        self.assertFalse(z["orders_allowed"])
        self.assertEqual(len(z["rows"]),6)
        for args in ([],["--demo","--shock","2"],["--loss-pct","4"]):
            with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                main(args)

if __name__=="__main__":
    unittest.main()
