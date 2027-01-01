import unittest
from unittest.mock import patch
from survival.reader import size_ladder


def sample():
    keys="face threshold_bp above entry_depth four_sides stressed three_consecutive distinct_runs".split()
    return [dict(zip(keys,row)) for row in [[25,10,1071,626,492,120,10,5],[25,31,217,90,68,25,0,0],[25,72,55,2,0,0,0,0],[100,10,1071,336,178,3,0,0],[100,31,217,53,31,0,0,0],[100,72,55,0,0,0,0,0],[500,10,1071,23,3,0,0,0],[500,31,217,8,0,0,0,0],[500,72,55,0,0,0,0,0]]]


class LadderTests(unittest.TestCase):
    def test_complete_panel(self):
        with patch("survival.reader.read_csv",return_value=sample()):
            got=size_ladder(None)
        self.assertEqual(len(got),9)
        self.assertEqual(got["100_31"],[217,53,31,0,0,0])
        self.assertEqual(got["25_10"][-2:],[10,5])

    def test_missing_or_repeated(self):
        for s in (sample()[:-1],sample()+sample()[:1]):
            with self.subTest(length=len(s)):
                with patch("survival.reader.read_csv",return_value=s),self.assertRaises(ValueError):
                    size_ladder(None)

    def test_cannot_add_survivors(self):
        for i,field,value in [(0,"four_sides",1800),(5,"entry_depth",4),(7,"entry_depth",44),
                              (1,"distinct_runs",1),(2,"stressed",-1),(4,"above",222)]:
            s=sample()
            s[i][field]=value
            with self.subTest(i=i):
                with patch("survival.reader.read_csv",return_value=s),self.assertRaises(ValueError):
                    size_ladder(None)
