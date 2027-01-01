"""Small artificial incremental tapes. Unknown depth is never assigned a dollar fill."""
import io
import unittest
from survival.gate_book import replay,fields,ENTRY,address

B=b"0,1,set,2,45,50,0\n0,2,set,1,43,50,0\n"
Z=b"3600,1,set,2,40,54,0\n3600,2,set,1,46,54,0\n3601,1,take,2,2,55,1\n"
C=b"0.1,1,take,2,5,51,2\n0.1,2,make,1,3,53,1\n0.2,1,take,2,0,54,1\n"


def testlog(x=B+C,y=Z):
    return replay(io.BytesIO(x),io.BytesIO(y),0,[0,50,100,500])


class GateProof(unittest.TestCase):
    def test_zero_delta_and_id(self):
        r=testlog()
        self.assertEqual((54,4,1,0),(r["final_id"],r["events"],r["zero_changes"],r["changed_levels"]))
        self.assertEqual(r["kept"][1][2][0],[2.,45.])
        self.assertEqual(r["kept"][2][3][0],[1.,46.])
        self.assertEqual(r["kept"][2][2][0],[2.,40.])
        self.assertEqual(r["kept"][-1][1],200)

    def test_no_faked_ladder(self):
        for sample in (C,B+C.replace(b"5,51",b"46,51"),B+C.replace(b"53,1",b"52,1"),
                       B+C.replace(b"0.2",b"0.09"),B+C.replace(b"make",b"fill")):
            with self.assertRaises(ValueError):
                testlog(sample)

    def test_next_snapshot_is_independent(self):
        for tail in (Z.replace(b"54,0",b"55,0"),Z.replace(b"40,",b"40.001,")):
            with self.assertRaisesRegex(ValueError,"next hour"):
                testlog(y=tail)

    def test_bad_number_or_side(self):
        for x in (b"0,1,set,2,0,50,0",b"0,1,make,NaN,1,2,1",b"0,2,take,1,-1,4,3",
                  b"0,0,make,2,2,4,3",b"0.00001,1,make,2,3,1,1"):
            with self.assertRaises(ValueError):
                fields(x)

    def test_scope(self):
        self.assertTrue(address("LAB",ENTRY["LAB"]).endswith("LAB_USDT-2026042023.csv.gz"))
        with self.assertRaises(ValueError):
            address("LAB",0)
