"""No network and no external files."""
from hashlib import sha256
from io import BytesIO
import unittest
from zipfile import ZipFile
from survival.collect_needle import check,decode,path,jobs
from survival.common import timestamp,DAY
from survival.needle import first,Bar,alerts,latency,capacity,timing,lead,tradable,alarm_block

T=timestamp("2025-09-12")
U=path("HIFIUSDT",T,"mark")


def packed(data,name=None):
    out=BytesIO()
    with ZipFile(out,"w") as z:
        z.writestr(name or U.split("/")[-1].replace("zip","csv"),data)
    return out.getvalue()


def line(unit=1,t=T):
    return f"{t*unit},1,2,1,1.8,0,{(t+60000)*unit-1},40,4,0,0,0\n"


def books():
    b=Bar(100,100,100,100,2000,1)
    return {k:dict.fromkeys(range(-60,91),b) for k in ("mark","index","swap","spot")}


class Needles(unittest.TestCase):
    def test_schedule(self):
        out=jobs([{"symbol":"HIFIUSDT","at":t,"eligible":True} for t in (T,T+DAY)])
        self.assertEqual(len(out),12)
        self.assertTrue(out["HIFIUSDT",T,"mark"])
        self.assertFalse(out["HIFIUSDT",T-DAY,"mark"])
        with self.assertRaises(ValueError):
            path("hifiusdt",T,"spot")

    def test_archive_microseconds_and_headers(self):
        for unit in (1,1000):
            r=decode(packed("open_time,...\n"+line(unit)),U,T,"spot",True)
            self.assertEqual(r["rows"][0],[T,"1","2","1","1.8","40",4])
            self.assertEqual(r["observed"],1)

    def test_previous_tail(self):
        x=packed(line()+line(t=T+1439*60000))
        r=decode(x,U,T,"mark",False)
        self.assertEqual(len(r["rows"]),1)
        self.assertEqual(r["observed"],2)

    def test_corruption(self):
        for data in (packed(line()*2),packed(line(),"wrong.csv"),packed(line().replace(",2,",",0,"))):
            with self.assertRaises(ValueError):
                decode(data,U,T,"mark",True)
        raw=packed(line())
        h=sha256(raw).hexdigest()
        check(raw,(h+"  HIFIUSDT-1m-2025-09-12.zip").encode(),U)
        with self.assertRaises(ValueError):
            check(raw,(h+"  wrong.zip").encode(),U)

    def test_one_step_jump_is_not_predicted(self):
        b=books()
        b["mark"][15]=Bar(100,210,99,102,0,60)
        a=alerts(b,100,until=18)
        self.assertEqual(first(b["mark"],100,2),15)
        self.assertEqual(a["height"],[15])
        self.assertIsNone(lead(a["height"],15))
        self.assertIsNone(lead(a["fast"],15))
        self.assertFalse(latency(b,a,15)[0]["room_1"])

    def test_future_data_not_used(self):
        b=books()
        b["mark"][5]=Bar(100,105,99,104,0,60)
        old=alerts(b,100,until=10)
        b["mark"][10]=Bar(100,205,99,202,0,60)
        self.assertEqual(old,alerts(b,100,until=10))
        self.assertEqual(old["pace"],[5])
        self.assertEqual(old["joint"],[5])

    def test_conservative_timing(self):
        b=books()
        t=latency(b,{"height":[8]},10)[0]
        self.assertEqual(t["lead"],1)
        self.assertTrue(t["room_1"])
        self.assertFalse(t["strict_1"])
        row=latency(b,{"height":[0]},10)[0]
        self.assertTrue(row["strict_5"])
        self.assertEqual(row["prior_capacity_5"],120)
        self.assertFalse(row["room_15"])
        self.assertEqual(alarm_block([dict(row,paired_day=False)])["lag_5"]["volume_ok"],1)

    def test_cap_does_not_use_execution_minute(self):
        b=books()
        b["spot"][0]=Bar(100,100,100,100,0,0)
        self.assertFalse(tradable(b,0))
        self.assertEqual(capacity(b,0),120)
        self.assertLess(capacity(b,1),120)
        del b["spot"][-2]
        self.assertIsNone(capacity(b,0))

    def test_price_divergence(self):
        b=books()
        b["mark"][0]=Bar(100,220,95,105,0,60)
        v=timing(b,100,0)
        self.assertAlmostEqual(v["spot_close_gap"],.05)
        self.assertAlmostEqual(v["spot_peak_gap_floor"],1.2)
        self.assertEqual(v["previous_close"],1)


if __name__=="__main__":
    unittest.main()
