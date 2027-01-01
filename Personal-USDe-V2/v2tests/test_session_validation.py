import unittest
from survival.session_validation import public,evaluate,MODE


class PublicSession(unittest.TestCase):
    def test_refuses_private_console(self):
        header=dict(channel="session",kind="START",accounts=[],private_output=False,delivery=False,
                    channels=["marks"],**MODE)
        public(header,["marks"])
        for patch in ({"accounts":["Bybit"]},{"private_output":True},{"delivery":True},
                         {"live":True},{"channels":["watch"]}):
            with self.assertRaises(ValueError):
                public(dict(header,**patch),["marks"])

    def test_partial(self):
        with self.assertRaises(ValueError):
            evaluate([dict(lanes=["marks"],channel="session",kind="START")],["marks"],20)

    def test_unplanned(self):
        with self.assertRaises(ValueError):
            evaluate([dict(lanes=["marks"],channel="OKX",kind="FINISHED")],["marks"],20)


if __name__=="__main__":
    unittest.main()
