import asyncio
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from importlib.util import find_spec
import json
import os
import unittest
from unittest.mock import patch,Mock
from muse_watch.listing import (krw,diff,headline,notice,local_time,korean_packet,bulletin,authentication,
                                 ticket,upbit,request,FEED,NOTICES,STREAM,poll,main,CAP)
from muse_watch.account_api import Unavailable


def stamp():
    return local_time("2026-02-02T10:11:12+09:00")


def news():
    return dict(type="announcement",event_type="CREATED",category="trade",uuid="123",
                 title="자산(TEST) KRW 마켓 디지털 자산 추가",
                 url="https://www.upbit.com/service_center/notice?id=123&view=share",
                 first_listed_at="2026-02-02T10:11:12+09:00",listed_at="2026-02-02T10:11:12+09:00",
                 timestamp=stamp(),stream_type="REALTIME")


def feeds():
    return [{"pc_url":"https://feed.bithumb.com/notice/55","title":"입출금 일시 중지 (TEST)",
           "published_at":"2026-02-02 10:11:12","modified_at":"2026-02-02 10:11:12"}]


class Announcements(unittest.TestCase):
    def test_no_secrets_or_text(self):
        raw=news()
        raw["title"]+=" secrets-notice-text https://invalid.example"
        result=korean_packet(json.dumps(raw),stamp()+854,{"TEST"})
        self.assertEqual(result["since_first_ms"],854)
        self.assertEqual(result["reason"],"NEW_MARKET_POSSIBLE")
        self.assertEqual(result["priority"],3)
        self.assertNotIn("secrets-notice-text",json.dumps(result))
        self.assertNotIn("example",json.dumps(result))

    def test_updates_are_not_new(self):
        raw=dict(news(),event_type="UPDATED",listed_at="2026-02-02T10:13:12+09:00")
        a=korean_packet(json.dumps(raw),stamp()+121000,{"TEST"})
        self.assertEqual(a["kind"],"UPDATED")
        self.assertEqual(a["since_first_ms"],121000)
        self.assertEqual(a["since_update_ms"],1000)
        self.assertTrue(a["timing_review"])

    def test_invalid_clock(self):
        for edits in (dict(listed_at="2026-02-02T11:11:12+09:00"),dict(url="https://other.example/"),
                      dict(stream_type="SNAPSHOT"),dict(type="data"),dict(event_type="other"),
                      dict(url="https://www.upbit.com/service_center/notice?id=1&key=2")):
            with self.assertRaises(Unavailable):
                korean_packet(json.dumps(dict(news(),**edits)),stamp(),[])
        with self.assertRaises(ValueError):
            local_time("2026-02-02T11:11:12")

    def test_modern_notice_key(self):
        ref="aaaabbbb-abcd-aaaa-8000-000000001234"
        x=dict(news(),uuid=ref,url="https://upbit.com/service_center/notice?id="+ref)
        item=korean_packet(json.dumps(x),stamp(),[])
        self.assertFalse(item["identity_review"])
        self.assertEqual(item["notice"],ref)
        x["uuid"]="321"
        self.assertTrue(korean_packet(json.dumps(x),stamp(),[])["identity_review"])
        with self.assertRaises(Unavailable):
            korean_packet(json.dumps(dict(x,uuid="test&")),stamp(),[])

    def test_multiple_outcomes(self):
        x=notice("Bithumb","가상자산(AA) 거래유의종목 지정 해제 및 디지털(BB) 거래지원 종료",
            "456",stamp(),stamp(),stamp(),["AA"],"CHANGED")
        self.assertEqual(x["reason"],"MULTI_ASSET_REVIEW")
        self.assertEqual(x["priority"],3)
        self.assertEqual(headline("가상자산(AA) 거래유의종목 지정 해제")[0],"STATUS_CHANGE_REVIEW")

    def test_caution(self):
        items=[dict(market="KRW-"+x,market_event=dict(warning=False,caution={"one":False}),
                market_warning="NONE") for x in ("BTC","ETH",*(str(x) for x in range(50)))]
        items[0]["market_event"]["caution"]["one"]=True
        items[1]["market_warning"]="CAUTION"
        a=krw(items,"Upbit")
        b=krw(items,"Bithumb")
        self.assertEqual(a["BTC"],"CAUTION")
        self.assertEqual(b["ETH"],"CAUTION")
        self.assertEqual(len(diff(a,b,"Upbit",["ETH"])),2)
        self.assertNotEqual(krw(items,"Bithumb")["BTC"],"CAUTION")
        with self.assertRaises(Unavailable):
            krw(items+items,"Upbit")

    def test_pair_change(self):
        x=diff({"BTC":"NO_FLAG","AAA":"NO_FLAG"},{"BTC":"NO_FLAG","F":"NO_FLAG"},"Upbit",["F"])
        self.assertEqual([r["reason"] for r in x],["PAIR_MISSING","NEW_PAIR"])
        self.assertEqual(x[1]["priority"],3)
        with self.assertRaises(Unavailable):
            diff({"a":1,"b":2},{},'Upbit',[])

    def test_korean_types(self):
        self.assertEqual(headline("원화 마켓 추가 (API3)")[0],"NEW_MARKET_POSSIBLE")
        self.assertEqual(headline("거래지원 종료 (TEST)")[0],"DELIST_OR_WARNING")
        self.assertEqual(headline("서비스 점검")[0],"SERVICE_CHANGE")
        self.assertEqual(headline("거래지원 (F) (F) (KST)")[1],["F"])

    def test_edit_predates_publication(self):
        feed=feeds()
        feed[0]["modified_at"]="2026-02-02 09:01:00"
        seen,items,gap=bulletin(feed,None,stamp()+800,[])
        self.assertTrue(items[0]["modified_before_publication"])
        self.assertTrue(items[0]["timing_review"])
        self.assertEqual(items[0]["since_first_ms"],800)
        self.assertGreater(items[0]["since_update_ms"],3600000)
        feed[0]["published_at"]="2026-02-02 10:11:14"
        self.assertEqual(len(bulletin(feed,seen,stamp()+2500,[])[1]),1)
        with self.assertRaises(Unavailable):
            bulletin(feed,seen,stamp()-30001,[])
        bad=dict(news(),listed_at="2026-02-02T09:01:00+09:00")
        with self.assertRaises(Unavailable):
            korean_packet(json.dumps(bad),stamp(),[])

    def test_public_ages(self):
        a,items,gap=bulletin(feeds(),None,stamp()+10,[])
        self.assertFalse(gap)
        self.assertEqual(items[0]["kind"],"INITIAL_HISTORY")
        b,items,gap=bulletin(feeds(),a,stamp()+20,["TEST"])
        self.assertEqual(items,[])
        self.assertEqual(a,b)
        changes=feeds()
        changes[0]["modified_at"]="2026-02-02 10:13:12"
        q,items,gap=bulletin(changes,a,stamp()+121000,["TEST"])
        self.assertEqual(items[0]["kind"],"CHANGED")
        changes[0]["pc_url"]="https://feed.bithumb.com/notice/61"
        self.assertTrue(bulletin(changes,q,stamp()+121000,["TEST"])[2])

    def test_no_backdated_alerts(self):
        self.assertFalse(bulletin(feeds(),None,stamp()+7200000,[])[1])
        with self.assertRaises(Unavailable):
            bulletin(feeds()*2,None,stamp(),[])

    def test_no_auth_without_optin(self):
        self.assertEqual(json.loads(ticket())[1],dict(type="announcement"))
        with patch.dict(os.environ,{},clear=True),self.assertRaises(Unavailable):
            authentication()
        with patch("muse_watch.listing.authentication") as auth, redirect_stdout(StringIO()):
            self.assertEqual(main(["--demo"]),0)
            auth.assert_not_called()

    @unittest.skipUnless(find_spec("jwt"),"optional PyJWT")
    def test_auth(self):
        import jwt
        with patch.dict(os.environ,{"MUSE_UPBIT_KEY":"fake-key","MUSE_UPBIT_SECRET":"a"*80},clear=True):
            def signed():
                return jwt.decode(authentication()["Authorization"].split(" ")[1],"a"*80,algorithms=["HS512"])
            token=signed()
            self.assertEqual(set(token),{"access_key","nonce"})
            self.assertNotEqual(token["nonce"],signed()["nonce"])

    @patch("muse_watch.listing.HTTPSConnection")
    def test_no_redirect(self,client):
        r=client.return_value.getresponse.return_value
        r.status=302
        for location in ("https://invalid.example","https://feed-api.bithumb.com/v1/notices?count=20&key=1"):
            r.getheader.return_value=location
            with self.assertRaises(Unavailable):
                request(FEED)

    @patch("muse_watch.listing.HTTPSConnection")
    def test_official_feed(self,client):
        responses=[Mock(status=302),Mock(status=200)]
        responses[0].getheader.return_value="https://feed-api.bithumb.com:443"+NOTICES
        responses[1].read.return_value=json.dumps(feeds()).encode()
        client.return_value.getresponse.side_effect=responses
        self.assertEqual(request(FEED),feeds())
        self.assertEqual(client.call_args_list[-1].args[0],"feed-api.bithumb.com")
        for call in client.return_value.request.call_args_list:
            self.assertNotIn("Authorization",call.kwargs["headers"])
            self.assertEqual(call.args,("GET",NOTICES))

    def test_limit_ends(self):
        with patch("muse_watch.listing.request",side_effect=Unavailable("RATE_LIMIT")) as q:
            with redirect_stdout(StringIO()) as out:
                self.assertTrue(asyncio.run(poll(FEED,[],None,20)))
            q.assert_called_once()
            self.assertIn("GAP",out.getvalue())
