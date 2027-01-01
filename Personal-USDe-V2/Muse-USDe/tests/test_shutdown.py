"""Foreground shutdown, reserve units, and notice context, off line."""
import asyncio
import unittest
from muse_watch.stream import finish_streams,listen
from muse_watch.survey import notice_review
from muse_watch.engine import paper_exposure


class Shutdown(unittest.IsolatedAsyncioTestCase):
    async def test_cancels_high_rate_client(self):
        ready=asyncio.Event()
        released=[]
        class F:
            def connected(self,*_):
                pass
            def topics(self,_):
                return ["tickers.BTCUSDT"]
            def receive(self,*_):
                ready.set()
        class WS:
            async def send(self,_):
                pass
            async def recv(self):
                await asyncio.sleep(0)
                return "{}"
            async def __aenter__(self):
                return self
            async def __aexit__(self,*args):
                released.append(1)
        f=F()
        f.cfg=f
        t=asyncio.create_task(listen(f,"linear",lambda *a,**k:WS()))
        async with asyncio.timeout(2):
            await ready.wait()
        self.assertTrue(await finish_streams([t],1))
        self.assertEqual([1],released)
        self.assertTrue(t.cancelled())

    async def test_overrun_must_be_reported(self):
        async def pending():
            try:
                await asyncio.sleep(90)
            except asyncio.CancelledError:
                await asyncio.sleep(90)
        task=asyncio.create_task(pending())
        await asyncio.sleep(0)
        self.assertFalse(await finish_streams([task],.03))
        self.assertTrue(task.done())

    async def test_child_exception_not_healthy(self):
        async def rejected():
            raise OSError("fixture")
        t=asyncio.create_task(rejected())
        await asyncio.sleep(0)
        self.assertFalse(await finish_streams([t],1))
        self.assertTrue(await finish_streams([],1))


class Changes(unittest.TestCase):
    def test_native_coin_stress(self):
        s=dict(kind="inverse",posted=1.03,debit=.001,entry=100,mm=.05,close=.01)
        x=paper_exposure(s,50,55,-.005)
        self.assertAlmostEqual(x["native_after_one_negative"],.019)
        self.assertAlmostEqual(x["native_after_two_stress_debits"],-.011)
        self.assertIsNone(paper_exposure(dict(s,kind="linear"),50,55)["native_after_two_stress_debits"])

    def test_manual_review(self):
        y=notice_review(dict(venue="Bybit",coin="INIT"))
        self.assertEqual("MANUAL_CHECK",y["review"])
        self.assertEqual(2,len(y["historical_flags"]))
        self.assertEqual(1,len(notice_review(dict(venue="OKX",coin="INIT"))["historical_flags"]))
        self.assertEqual([],notice_review(dict(venue="Binance",coin="MOVR"))["historical_flags"])
        self.assertEqual("MANUAL_CHECK",notice_review(dict(venue="OKX",coin="BTC"))["review"])


class CoverageTests(unittest.TestCase):
    def test_overlap_and_excess_delay(self):
        from muse_watch.stream import Coverage
        x=Coverage()
        for t,gaps in [(0,["A","B"]),(500,["A"]),(1000,[]),(1500,["B"]),
                       (2000,[]),(4000,["A"]),(4500,[])]:
            x.record(t,gaps)
        y=x.summary()
        self.assertEqual(2000,y["unobserved_ms"])
        self.assertEqual(2500,y["sampled_ms"])
        self.assertEqual(2000,y["any_gap_ms"])
        self.assertEqual(1000,y["longest_gap_ms"])
        self.assertEqual(3,y["gap_periods"])
        self.assertEqual(1500,y["by_source"]["A"]["missing_ms"])
        self.assertEqual(1000,y["by_source"]["B"]["missing_ms"])
        self.assertEqual(2,y["by_source"]["B"]["periods"])
        with self.assertRaises(ValueError):
            x.record(3500,[])
