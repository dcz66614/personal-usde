import unittest
from survival.ladder_ticks import timing,START,DAY,HOUR,END


class SlotChecks(unittest.TestCase):
    def setUp(self):
        self.row=dict(entry=START+HOUR,sale=START+30*DAY,policy="weekly",net=12.,cost=4400.,state="BOTH_FLOW")
        self.ref={d:.05 for d in range(START,END,DAY)}

    def test_no_credit(self):
        z=timing([self.row],self.ref,False)
        self.assertEqual(z["ending"],5012.)
        self.assertEqual(z["interest"],0)

    def test_unknown(self):
        z=timing([dict(self.row,state="NO_SALE_FLOW")],self.ref)
        self.assertEqual(z["state"],"FLOW_NOT_MATCHED")
        self.assertIsNone(z["conditional_annual"])
        z=timing([dict(self.row,cost=4510.)],self.ref)
        self.assertEqual(z["state"],"SLOT_LIMIT")
        self.assertIsNone(z["ending"])

    def test_split(self):
        x=dict(self.row,policy="three_sleeves",cost=800.)
        z=timing([x,x,x],self.ref,False)
        self.assertEqual(z["ending"],5036.)
        self.assertEqual(z["passed"],3)
        self.assertEqual(z["minimum_slot_room"],100.)
        with self.assertRaises(ValueError):
            timing([self.row,self.row],self.ref)

    def test_seen_only(self):
        z=timing([self.row,dict(self.row,entry=START+31*DAY,sale=START+50*DAY,state="NO_FILE")],self.ref)
        self.assertEqual(z["passed"],1)
        self.assertIsNone(z["ending"])
