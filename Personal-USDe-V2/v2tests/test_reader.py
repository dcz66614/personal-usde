"""Reader checks use only fixed fixtures. End-to-end numeric parity is a separate local CLI probe."""
import json
import unittest

from survival.reader import article,embed,inline,number,register,table,url


class Reader(unittest.TestCase):
    def test_html_and_script_data(self):
        text="</script><div> & \u2028"
        encoded=embed({"k":text})
        self.assertNotIn("<",encoded)
        self.assertEqual(json.loads(encoded)["k"],text)
        self.assertNotIn("<img",inline("<img>"))

    def test_links(self):
        self.assertIn("https://a.example/x?a=3&amp;b",inline("[link](https://a.example/x?a=3&b)"))
        self.assertIn("noopener",inline("[报告](v2results/data.csv)"))
        for bad in ("//abc", "http://a/x","/tmp/f", "javascript:alert", "data:text/html",
                    "../desk.txt", "x/y/z.csv","https://user@a/x","x\\home.csv"):
            with self.assertRaises(ValueError):
                url(bad)

    def test_headings(self):
        toc,out=article("# 预览\n## 01　核验\n### 小节\n> 一个例子\n- **整段**\n- [数据](list.md)")
        self.assertIn("#c01",toc)
        self.assertEqual(out.count("section"),2)
        self.assertIn("<blockquote>",out)
        self.assertIn("<strong>整段</strong>",out)
        self.assertEqual(out.count("<li>"),2)
        with self.assertRaises(ValueError):
            article("## 02　跳过开头")

    def test_table(self):
        v=table(["| A | B |","|:--|--:|","| 只读 | 未知 |"])
        self.assertIn('scope="col"',v)
        self.assertIn('scope="row"',v)
        self.assertIn("未知",v)
        with self.assertRaises(ValueError):
            table(["|a|b|","|--|--|","|x|"])

    def test_empty_is_not_zero(self):
        self.assertIsNone(number(""))
        self.assertEqual(number("0"),0)
        with self.assertRaises(ValueError):
            number("nan")

    def test_index(self):
        _,items=register()
        self.assertGreater(len(items),300)
        self.assertTrue(all(x["title"] and x["claim"] for x in items))
        self.assertIn("D67",{x["id"] for x in items})


if __name__=="__main__":
    unittest.main()
