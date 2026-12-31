import json
import unittest
import tempfile
from pathlib import Path
from datetime import date
from unittest.mock import patch

from scripts.earnings_cn_ir import attachment, check, cr999, inspect, main, pdf_match, sse

DAY = date(2026, 12, 31)
START = date(2026, 9, 1)
ROW = dict(SECURITY_CODE="600036", SECURITY_NAME="招商银行", TITLE="招商银行2026年第三季度报告",
           SSEDATE="2026-10-31", URL="/a.pdf")


def pages(*rows, total=1, page=1):
    raw = dict(pageHelp=dict(pageNo=page, pageCount=1, total=total, data=rows))
    return lambda *_: json.dumps(raw)


class TestPublicIR(unittest.TestCase):
    def test_denials(self):
        for status in (555, 403, 503):
            with self.assertRaisesRegex(ValueError, f"http_{status}"):
                check(status, b"%PDF-test%%EOF", "pdf")

    def test_challenge_and_truncation(self):
        for body in (b"<html><script>", b"%PDF-1.7", b""):
            with self.assertRaises(ValueError):
                check(200, body, "pdf")

    def test_latest(self):
        pillar = dict(ROW, TITLE="招商银行2026年第三季度第三支柱报告", URL="/b.pdf")
        latest, count = sse(pages(pillar, ROW, total=2), "600036", START, DAY)
        self.assertEqual((count, latest[0]), (2, ("2026Q3", "2026-09-30")))

    def test_incomplete_or_ambiguous(self):
        for get in (pages(ROW, total=2), pages(ROW, ROW, total=2), pages(ROW, page=2),
                    pages(dict(ROW, SECURITY_CODE="600690")), pages(dict(ROW, SSEDATE="2027-01-01")),
                    pages(dict(ROW, TITLE=ROW["TITLE"] + "修订版")), pages(dict(ROW, TITLE="年度报告摘要"))):
            with self.assertRaises(ValueError):
                sse(get, "600036", START, DAY)

    def test_ir_lag(self):
        page = '<a href="/report.pdf">海尔智家2026年第一季度报告</a>'
        with self.assertRaisesRegex(ValueError, "missing_or_ambiguous"):
            attachment(lambda *_: page.encode(), "600690", ("2026Q3", "2026-09-30"))

    def test_ir_missing_rows(self):
        with self.assertRaisesRegex(ValueError, "page_gap"):
            cr999(lambda *_: '共1页2条记录<a class="crc-pub-page-sel">1</a>'.encode())

    @patch("scripts.earnings_cn_ir.subprocess.run")
    def test_pdf_identity_and_date(self, run):
        text = "华润三九 证券代码：000999 证券简称：华润三九 2026年第三季度报告 2026年09月30日 资产负债表 利润表 现金流量表"
        for old, new in (("000999", "600690"), ("第三", "第一"), ("09月", "03月"), ("现金流量表", ""), ("报告", "报告摘要")):
            run.return_value.stdout = text.replace(old, new).encode()
            with self.assertRaises(ValueError):
                pdf_match(b"", "000999", "2026Q3", "2026-09-30")
        run.return_value.stdout = text.encode()
        pdf_match(b"", "000999", "2026Q3", "2026-09-30")

    def test_future_links(self):
        page = ('<a href="/new.pdf">688018_乐鑫科技_2028-03-10_乐鑫科技2027年年度报告</a>'
                '<a href="/next.pdf">乐鑫科技2028年第一季度报告</a>')
        for target, suffix in [(("2027FY", "2027-12-31"), "new"), (("2028Q1", "2028-03-31"), "next")]:
            self.assertEqual(attachment(lambda *_: page.encode(), "688018", target),
                             f"https://www.espressif.com/{suffix}.pdf")

    def test_manual_link_required_before_network(self):
        for link in (None, "https://example.org/abc.pdf"):
            with self.assertRaisesRegex(ValueError, "issuer_link_required"):
                inspect(self.fail, "600276", START, DAY, link)

    def test_network_failure_is_not_no_update(self):
        import requests
        for error in (requests.Timeout, requests.ConnectionError):
            with tempfile.TemporaryDirectory() as root:
                path = Path(root) / "run"
                args = ["ir", "600036", "--since", "2020-01-01", "--out", str(path)]
                with patch("sys.argv", args), patch("requests.get", side_effect=error) as fetch:
                    self.assertEqual(main(), 1)
                    fetch.assert_called_once()
                audit = json.loads((path / "audit.json").read_text(encoding="utf-8"))
                self.assertEqual((audit["status"], audit["reason"]), ("failed", error.__name__))
                self.assertNotIn("period", audit)


class TestNbcb(unittest.TestCase):
    base = "https://www.nbcb.com.cn/about_nbcb/information_diclosure/periodic_report/"

    def pages(self):
        def page(name, title, stamp):
            return ('var RECORD_COUNT= 2; var PAGE_COUNT = 2;'
                    f'<a href="{self.base}{name}.shtml">宁波银行股份有限公司{title}{stamp}</a>').encode()
        return {self.base: page("new", "2028年第一季度报告", "2028-04-25"),
                self.base + "index_1.shtml?page=2": page("old", "2027年年度报告", "2028-04-20"),
                self.base + "new.shtml": '<a href="./new.pdf">宁波银行股份有限公司2028年第一季度报告</a>'.encode(),
                self.base + "new.pdf": b"%PDF-test%%EOF"}

    @patch("scripts.earnings_cn_ir.pdf_match")
    def test_public_archive(self, match):
        pages = self.pages()
        result = inspect(lambda u, k: pages.pop(u), "002142", START, date(2028, 4, 26))
        self.assertFalse(pages)
        self.assertEqual(result["status"], "evidence_only")
        self.assertEqual(result["catalog_date"], "2028-04-25")
        self.assertEqual(result["date_basis"], "IR listing")
        match.assert_called_once_with(b"%PDF-test%%EOF", "002142", "2028Q1", "2028-03-31")

    def test_reject_gaps_redirects_and_stale_selection(self):
        for old, new in [(b"old.shtml", b"new.shtml"), (b"COUNT= 2", b"COUNT= 9"),
                         (b"2028-04-20", b"2028-04-29"), (b"./new.pdf", b"https://example.org/new.pdf")]:
            pages = self.pages()
            with self.assertRaises(ValueError):
                inspect(lambda u, k: pages[u].replace(old, new), "002142", START, date(2028, 4, 30))

    def test_cross_date_duplicate_or_revision(self):
        for title in ("2028年第一季度报告", "2027年年度报告（修订版）"):
            pages = self.pages()
            with self.assertRaisesRegex(ValueError, "ambiguous_latest|manual_revision_check"):
                inspect(lambda u, k: pages[u].replace("2027年年度报告".encode(), title.encode()),
                        "002142", START, date(2028, 4, 30))

    def test_missing_second_page(self):
        pages = self.pages()
        with self.assertRaisesRegex(ValueError, "http_503"):
            inspect(lambda u, k: check(503 if "?page=2" in u else 200, pages[u], k),
                    "002142", START, date(2028, 4, 30))
