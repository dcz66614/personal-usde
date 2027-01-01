"""Prove reader equivalence and fail on sparse or contradictory input."""
import unittest
from unittest.mock import patch
from survival import reader
from survival.collateral_path import classify


class CreditTest(unittest.TestCase):
    def test_crosscheck_both_universes(self):
        groups=reader.collateral_grid(reader.RESULTS)
        vectors=reader.collateral_vectors(reader.RESULTS,groups)
        self.assertEqual(len(vectors),672)
        self.assertIn(["index/0/1/1",80,0,0,[3,1,0,73]],vectors)
        self.assertIn(["index/0/1/1",80,20,0,[6,3,0,68]],vectors)
        self.assertIn(["index/0/1/1",0,20,1,[73,0,0,0]],vectors)
        self.assertEqual({d[0] for d in groups["index/0/1/1"]
                          if d[5] is not None and d[5]>=.8},{"ALPACAUSDT","HIFIUSDT","LSKUSDT"})

    def test_boundary(self):
        d=dict(pressure_minutes=2,unknown_minutes=0,floor=.6,ceiling=.8)
        self.assertEqual(classify(d,.8),"AMBIGUOUS")
        self.assertEqual(classify(d,.8,.2),"FORCED")
        self.assertEqual(classify(d,.80001),"ABOVE")
        d.update(ceiling=None,unknown_minutes=1)
        self.assertEqual(classify(d,.8),"UNKNOWN")
        self.assertEqual(classify(d,.6),"FORCED")
        d.update(unknown_minutes=2,floor=None)
        self.assertEqual(classify(d,0),"FORCED")
        self.assertEqual(classify(d,1),"UNKNOWN")

    def test_missing_duplicate_inverted_or_bad_notice(self):
        raw=reader.read_csv(reader.RESULTS,"collateral_path_days")
        for rows in (raw[1:],raw+[raw[0]],[dict(raw[0],floor="12")]+raw[1:],
                     [dict(raw[0],excluded_by_known_notice="")]+raw[1:]):
            with patch.object(reader,"read_csv",return_value=rows), self.assertRaises(ValueError):
                reader.collateral_grid(reader.RESULTS)

    def test_summary_tamper(self):
        groups=reader.collateral_grid(reader.RESULTS)
        rows=reader.read_csv(reader.RESULTS,"collateral_path_table")
        rows[0]["FORCED"]="76"
        with patch.object(reader,"read_csv",return_value=rows), self.assertRaises(ValueError):
            reader.collateral_vectors(reader.RESULTS,groups)

    def test_allow_only_known_review_example(self):
        self.assertEqual(reader.url("review.example.json"),"review.example.json")
        for v in ["fake.example.json","..//review.example.json","review.example.json.html"]:
            with self.assertRaises(ValueError):
                reader.url(v)
