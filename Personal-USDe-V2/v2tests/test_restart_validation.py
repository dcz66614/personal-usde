import unittest
from survival.restart_validation import continuity


def fixture():
    return [dict(seq=i,ms=1000+i*1500,run=run,scope=scope,phase=phase)
            for i,(run,scope,phase) in enumerate(((0,"SESSION","START"),(0,"PAIR_SYNC","OPEN"),
                (0,"SESSION","STOPPED"),(1,"SESSION","START"),(1,"PAIR_SYNC","CLEARED_SIGNAL"),
                (1,"SESSION","STOPPED")),1)]


class RestartAudit(unittest.TestCase):
    def test_gap_not_counted_as_live(self):
        q=continuity(fixture())
        self.assertEqual((q["unobserved_ms"],q["prior_last"],q["next_start"],q["first_clear_seq"]),
                         (1500,3,4,5))
        self.assertEqual(q["account_state"],"UNKNOWN")

    def test_no_invented_recovery(self):
        events=fixture()
        events[4]["phase"]="REMINDER"
        self.assertIsNone(continuity(events)["first_clear_after_ms"])

    def test_missing_cursor_inverted_clock_and_incomplete_session(self):
        for j,k,v in ((3,"seq",3),(3,"ms",10),(2,"phase","FAILED"),(1,"scope","NEWS"),(2,"run",9)):
            rows=fixture()
            rows[j][k]=v
            with self.assertRaises(ValueError):
                continuity(rows)
