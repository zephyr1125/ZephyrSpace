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
