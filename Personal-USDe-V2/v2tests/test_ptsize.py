import unittest
from survival.common import DAY
from survival.collect_ptsize import (ROOT,DOLLAR,STAKED,TARGET,UNIT,SIZES,MARKETS,
                                     address,word,decode,plan,instruction,RPC)
from survival.ptsize import charge,verified,point


class PTTest(unittest.TestCase):
    def setUp(self):
        self.pool=dict(market=MARKETS[0],exit_asset=STAKED,asset="sUSDe",tokens=[DOLLAR,STAKED,MARKETS[0]],
                       apy=.06,expiry="2027-02-25T00:00:00.000Z",asof=TARGET*1000)
        self.info=dict(timestamp=TARGET*1000,cooldown_days=7,shares_to_usde=1.25)
        self.values={(MARKETS[0],"in",1000):[1010*UNIT,800*UNIT,5,0,1],
                     (MARKETS[0],"out",1000):[780*UNIT,780*UNIT,2,0,2]}
        self.ref=lambda t,d:dict(matched_proxy=.006,days_charged=d)

    def test_abi(self):
        self.assertEqual(len(word(DOLLAR)),64)
        self.assertEqual(decode("0x"+word(0)+word(UNIT),2),[0,UNIT])
        for x in (-1,2**256,False,"0x0"):
            with self.assertRaises(ValueError):
                word(x)
        with self.assertRaises(ValueError):
            decode("0x100",1)

    def test_direct(self):
        a=instruction(self.pool,"in",200)
        b=instruction(self.pool,"out",200)
        self.assertEqual(a[1],"0x26e44ccf"+word(MARKETS[0])+word(DOLLAR)+word(200*UNIT))
        self.assertEqual(b[1],"0x31562d05"+word(MARKETS[0])+word(200*UNIT)+word(STAKED))
        self.assertEqual((a[2],b[2]),(5,5))
        for size in (1,True,20,501):
            with self.assertRaises(ValueError):
                instruction(self.pool,"in",size)
        with self.assertRaises(ValueError):
            instruction({**self.pool,"market":DOLLAR},"in",200)

    def test_identity(self):
        to,payload,_=instruction(self.pool,"tokens")
        z=dict(to=to,data=payload,kind="tokens",block=21,market=MARKETS[0],size=0,
               origin={"url":RPC},status="VIEW",raw="0x"+"".join(map(word,self.pool["tokens"])))
        self.assertEqual(len(verified(z,21,self.pool,"tokens",0)),3)
        for missing in (dict(block=2),dict(status="REVERT"),dict(data="0x"),dict(raw="0x"+3*word(DOLLAR))):
            with self.assertRaises(ValueError):
                verified({**z,**missing},21,self.pool,"tokens",0)

    def test_maturity(self):
        z=point(self.pool,1000,self.info,self.values,self.ref)
        self.assertEqual(z["pt"],1010.)
        self.assertAlmostEqual(z["exit_equivalent_per_pt"],.975)
        self.assertAlmostEqual(z["entry_usde_per_pt"],1000/1010)
        self.assertAlmostEqual(z["days_charged"],z["days"]+7)
        self.assertAlmostEqual(z["gap_per_pt_bp"],(1-.975*1.01)*10000)
        a=point({**self.pool,"exit_asset":DOLLAR},1000,self.info,self.values,self.ref)
        self.assertAlmostEqual(a["days_charged"],a["days"])
        self.assertAlmostEqual(a["exit_equivalent_per_pt"],.78)

    def test_revert(self):
        self.values[MARKETS[0],"in",1000]=None
        z=point(self.pool,1000,self.info,self.values,self.ref)
        self.assertNotIn("pt",z)
        self.assertEqual(charge(z),{})
        self.assertIn("exit_amount",z)

    def test_fees(self):
        z=point(self.pool,1000,self.info,self.values,self.ref)
        self.assertAlmostEqual(charge(z,0,0)["net_excess_usde"],4.)
        result=charge(z,30,5)
        self.assertAlmostEqual(result["net_excess_usde"],-4.03)
        self.assertLess(result["loss_budget"],0.)
        self.assertLess(result["extra_loss_2pct"],result["net_excess"])

    def test_plan(self):
        rows=list(plan([self.pool]*5))
        self.assertEqual(len(set(x[0] for x in rows)),50)
        self.assertEqual(len([x for x in rows if x[2]=="tokens"]),5)
        self.assertEqual(len([x for x in rows if x[2]=="scale"]),5)
