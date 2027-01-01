import unittest
from unittest.mock import patch
from survival.reader import warning_tradeoff

EXPECTED={"margin_100":[283,[258,253,245,2790],[254,242,218,722],[254,242,217,702]],"two":[174,[163,158,152,2899],[162,154,141,831],[162,154,141,811]],"margin_155":[92,[89,89,81,2981],[88,86,80,913],[88,86,80,893]]}


def table():
    rows=[]
    for line,(events,*rules) in EXPECTED.items():
        for key,(one,five,quarter,others) in zip(("height130","height150","height150_pace"),rules):
            rows.append(dict(rule=key,line=line,events=events,known=events,gaps=0,
                             strict_1=one,strict_5=five,strict_15=quarter,false_low=others,
                             false_high=others,method="CENSUS_INTRADAY" if "pace" in key else "CENSUS_DAILY"))
    return rows


class WarningTests(unittest.TestCase):
    def test_complete(self):
        with patch("survival.reader.read_csv",return_value=table()):
            results=warning_tradeoff(None)
            self.assertEqual(results["margin_100"]["height130"]["lead"],[258,253,245])
            self.assertEqual(results["two"]["height150"]["low"],831)

    def test_missing_duplicate_estimate(self):
        for x in [table()[:-1],table()+table(),[dict(r,method="STRATIFIED") for r in table()]]:
            with patch("survival.reader.read_csv",return_value=x),self.assertRaises(ValueError):
                warning_tradeoff(None)

    def test_inconsistent_counts(self):
        for i,k,v in ((0,"known",282),(3,"strict_15",175),(0,"false_low",2789),
                      (0,"strict_15",217),(1,"strict_1",243),(4,"false_low",-1)):
            source=table()
            source[i][k]=v
            with self.subTest(k=k,v=v):
                with patch("survival.reader.read_csv",return_value=source),self.assertRaises(ValueError):
                    warning_tradeoff(None)
