"""Read-only CN discovery helper. External evidence only, no ledger or pool access."""
import argparse
from datetime import date, datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import time
from urllib.parse import urljoin, urlsplit

from scripts.earnings_discovery import BEIJING, parse_cn_report_title

NAMES = {"002142": "宁波银行", "600036": "招商银行", "600690": "海尔智家", "600276": "恒瑞医药",
         "688018": "乐鑫科技", "000999": "华润三九"}
HOST = {"002142": "www.nbcb.com.cn", "600036": "s3gw.cmbimg.cn", "600690": "smart-home.haier.com",
        "600276": "manager.wisdomir.com", "688018": "www.espressif.com",
        "000999": "www.999.com.cn"}
IR = {"600036": "https://www.cmbchina.com/api/v1/cmbir/getPerformanceReport",
      "600690": "https://smart-home.haier.com/cn/investor-relations/",
      "688018": "https://www.espressif.com/zh-hans/company/investor-relations/reports"}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check(status, body, kind):
    if status != 200:
        raise ValueError({555: "http_555", 403: "http_403_forbidden",
                          503: "http_503_unavailable"}.get(status, f"http_{status}"))
    prefix = body[:8192].lower()
    if b"<html" in prefix or b"<!doctype html" in prefix or b"<script" in prefix:
        require(kind == "html" and not re.search(rb"captcha|challenge-platform|acw_sc__v2", prefix),
                "html_instead_of_document_or_challenge")
    if kind == "pdf":
        require(body.startswith(b"%PDF-") and body.rstrip().endswith(b"%%EOF"), "bad_pdf")
    elif kind == "json":
        json.loads(body)
    else:
        require(body.strip(), "empty_page")
    return body


def pdf_match(body, code, period, end):
    text = subprocess.run(["pdftotext", "-layout", "-", "-"], input=body,
                          capture_output=True, check=True, timeout=30).stdout.decode()
    text = re.sub(r"\s", "", text)
    title = {"Q1": "第?1季度", "Q3": "第?3季度", "FY": "年?度", "H1": "半年度"}[period[4:]]
    head = text[:1700]
    require(NAMES[code] in head and re.search(r"代码[:：]?" + code + r"(?!\d)", head), "wrong_issuer")
    head = head.translate(str.maketrans("〇○零一二三四五六七八九", "000123456789"))
    require(re.search(period[:4] + "年" + title + "报告", head) and "报告摘要" not in head,
            "wrong_report")
    require(all(part in text for part in ("资产负债表", "利润表", "现金流量表")),
            "incomplete_financial_statements")
    d = date.fromisoformat(end)
    require(re.search(f"{d.year}年0?{d.month}月{d.day}日", text), "missing_period_end")


def sse(get, code, start, day):
    rows = []
    expected = None
    for i in range(1, 51):
        url = ("https://query.sse.com.cn/security/stock/queryCompanyBulletin.do?"
               f"isPagination=true&productId={code}&keyWord=&securityType=0101%2C120100%2C020100%2C020200%2C120200"
               f"&reportType2=&reportType=ALL&beginDate={start}&endDate={day}&pageHelp.pageSize=100"
               f"&pageHelp.pageNo={i}&pageHelp.beginPage={i}&pageHelp.endPage={i}&pageHelp.cacheSize=1")
        page = json.loads(get(url, "json"))["pageHelp"]
        sizes = (page["pageCount"], page["total"])
        expected = expected or sizes
        require(page["pageNo"] == i and sizes == expected and page["data"], "unstable_page")
        rows.extend(page["data"])
        if i == sizes[0]:
            break
    require(i == sizes[0] and len(rows) == sizes[1] == len({r["URL"] for r in rows}), "page_gap")
    reports = []
    for row in rows:
        title, dt = row["TITLE"], date.fromisoformat(row["SSEDATE"])
        require(row["SECURITY_CODE"] == code and start <= dt <= day, "wrong_window_or_code")
        if title.endswith("第三支柱报告"):
            continue
        if "报告" in title:
            require(not re.search("更正|修订|补充公告|取消披露", title), "manual_revision_check")
        result = parse_cn_report_title(title)
        if result:
            require(row["SECURITY_NAME"] == NAMES[code] and NAMES[code] in title, "issuer_mismatch")
            reports.append((result, dt.isoformat(), title))
    require(reports, "no_full_report_in_window")
    latest = max(reports, key=lambda r: r[0][1])
    require(sum(r[0] == latest[0] for r in reports) == 1, "ambiguous_latest")
    return latest, len(rows)


class Links(HTMLParser):
    def __init__(self, data):
        super().__init__()
        self.links, self.href, self.label = [], None, ""
        self.feed(data.decode("utf-8-sig"))
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href, self.label = dict(attrs).get("href"), ""

    def handle_data(self, data):
        if self.href:
            self.label += data

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.links.append((re.sub(r"\s", "", self.label), self.href))
            self.href = None


def attachment(get, code, target):
    base = IR[code]
    if code == "600036":
        data = json.loads(get(base, "json"))
        require(data["returnCode"] == "SUC0000", "issuer_feed_error")
        groups, = [g["reports"] for g in data["body"] if g["type"] == "A"]
        links = [(r["title"], r["attFileName"]) for g in groups for r in g["reports"]
                 if r["reportLang"] == "A" and str(r["reportYear"]) == target[0][:4]]
    else:
        links = Links(get(base, "html")).links
    # Some IR filenames start with the publication year of the previous FY report.
    matches = {urljoin(base, href) for title, href in links
               if NAMES[code] in title and urlsplit(href).path.lower().endswith(".pdf")
               and parse_cn_report_title(re.sub(r"^.*?20\d\d-\d\d-\d\d_", "", title)) == target}
    require(len(matches) == 1, "missing_or_ambiguous_ir_match")
    return matches.pop()


def cr999(get):
    rows = []
    for section in ("annualReport", "semiannualReports", "quarterlyReport"):
        group, counts = [], None
        for i in range(1, 51):
            suffix = "" if i == 1 else f"_{i}"
            url = f"https://www.999.com.cn/{section}/index{suffix}.html"
            html = get(url, "html").decode()
            sizes = tuple(int(re.search(p, html)[1]) for p in (r"共(\d+)页", r"(\d+)条记录"))
            counts = counts or sizes
            require(counts == sizes and re.search(fr'crc-pub-page-sel">\s*{i}\s*</a>', html), "bad_page")
            for item in html.split('<p class="desc">')[1:]:
                title = item.split("<")[0].strip()
                require("华润三九" in title and not re.search("修订|更正|摘要", title), "manual_title")
                target = parse_cn_report_title(title)
                require(target, "unparsed_report")
                href = re.search(r'href="([^"]+\.pdf)"', item.split("</li>")[0], re.I)[1]
                stamp = re.search(r"/(20\d\d-\d\d-\d\d)/", href)[1]
                group.append((target, stamp, title, urljoin(url, href)))
            if i == sizes[0]:
                break
        require(i == sizes[0] and len(group) == sizes[1] == len({r[-1] for r in group}), "page_gap")
        rows.extend(group)
    latest = max(rows, key=lambda r: r[0][1])
    require(sum(r[0] == latest[0] for r in rows) == 1, "ambiguous_latest")
    return latest, len(rows)


def nbcb(get):
    """Follow the public periodic-report archive, including every numbered page."""
    base = "https://www.nbcb.com.cn/about_nbcb/information_diclosure/periodic_report/"
    rows, expected = [], None
    for i in range(1, 51):
        url = base if i == 1 else base + f"index_{i-1}.shtml?page={i}"
        body = get(url, "html")
        counts = tuple(int(re.search(key + rb"\s*=\s*(\d+);", body)[1])
                       for key in (b"PAGE_COUNT", b"RECORD_COUNT"))
        expected = expected or counts
        page = [(t, urljoin(base, link)) for t, link in Links(body).links
                if "/periodic_report/" in link and link.endswith(".shtml")]
        require(counts == expected and page and all(href.startswith(base) for _, href in page),
                "unstable_nbcb_page")
        rows.extend(page)
        if i == counts[0]:
            break
    require(i == counts[0] and len(rows) == counts[1] == len({u for _, u in rows}), "page_gap")
    stamps = [date.fromisoformat(label[-10:]) for label, _ in rows]
    require(stamps == sorted(stamps, reverse=True), "unordered_archive")
    candidates = []
    for (label, detail), stamp in zip(rows, stamps):
        title = label[:-10]
        require(not re.search("更正|修订|补充|取消|勘误|更新|撤回", title), "manual_revision_check")
        # Check previous publication dates too, so a later reissue cannot hide a duplicate.
        if stamp.year < stamps[0].year - 1:
            break
        require("宁波银行" in title, "manual_title")
        if "摘要" in title or "英文" in title:
            continue
        target = parse_cn_report_title(title)
        require(target, "unparsed_report")
        candidates.append((target, title, detail, stamp))
    require(candidates, "missing_full_report")
    target, title, detail, published = max(candidates, key=lambda row: row[0][1])
    require(published == stamps[0], "manual_latest_check")
    require(sum(c[0] == target for c in candidates) == 1, "ambiguous_latest")
    links = Links(get(detail, "html")).links
    pdf, = {urljoin(detail, href) for name, href in links
            if name == title and href.lower().endswith(".pdf")}
    require(pdf.startswith(base), "unexpected_attachment")
    return (target, published.isoformat(), title, pdf), len(rows)


def hk_reference(get, start, day, target):
    url = ("https://www1.hkexnews.hk/search/titleSearchServlet.do?sortDir=0&sortByOptions=DateTime"
           f"&category=0&market=SEHK&stockId=1000260506&documentType=&fromDate={start:%Y%m%d}"
           f"&toDate={day:%Y%m%d}&title=&searchType=1&t1code=-2&t2Gcode=-2&rowRange=500&lang=ZH")
    rows = json.loads(json.loads(get(url, "json"))["result"])
    require(rows and len(rows) == len({r["NEWS_ID"] for r in rows}) and
            all(int(r["TOTAL_COUNT"]) == len(rows) and r["STOCK_CODE"] == "01276" for r in rows),
            "incomplete_hk_reference")
    path, = [r["FILE_LINK"] for r in rows if r["TITLE"].startswith("海外監管公告")
             and parse_cn_report_title(r["TITLE"].replace("報告", "报告")) == target]
    require(re.fullmatch(r"/listedco/listconews/sehk/[0-9/]+_c\.pdf", path), "bad_reference")
    return get("https://www1.hkexnews.hk" + path, "pdf")


def inspect(get, code, start, day, hengrui=None):
    reference = None
    if code == "600276":
        require(hengrui and re.fullmatch(r"https://manager\.wisdomir\.com/files/760/[0-9/]+_\d+_tc\.pdf",
                                         hengrui), "issuer_link_required")
    if code == "002142":
        ((period, end), stamp, title, url), count = nbcb(get)
    elif code == "000999":
        ((period, end), stamp, title, url), count = cr999(get)
    else:
        ((period, end), stamp, title), count = sse(get, code, start, day)
        if code == "600276":
            reference = hk_reference(get, start, day, (period, end))
            url = hengrui
        else:
            url = attachment(get, code, (period, end))
    parts = urlsplit(url)
    require(parts.scheme == "https" and parts.netloc == HOST[code] and not parts.query
            and not parts.fragment and parts.path.lower().endswith(".pdf"), "unexpected_attachment")
    require(date.fromisoformat(end) <= date.fromisoformat(stamp) <= day, "date_mismatch")
    body = get(url, "pdf")
    require(reference is None or body == reference, "hk_copy_differs")
    pdf_match(body, code, period, end)
    return dict(code=code, title=title, period=period, period_end=end, catalog_rows=count,
                catalog_date=stamp,
                date_basis={"000999": "IR path only", "002142": "IR listing"}.get(code, "SSEDATE"),
                url=url, sha256=sha256(body).hexdigest(), status="evidence_only")


def main():
    import requests
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("code", choices=NAMES)
    p.add_argument("--since", type=date.fromisoformat, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--hengrui-url", help="Current issuer attachment verified by operator")
    args = p.parse_args()
    day = datetime.now(BEIJING).date()
    require(args.since <= day, "future_window")
    output = args.out.resolve()
    require(not output.is_relative_to(Path(__file__).resolve().parents[1]), "external_output_only")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    log = []

    def get(url, kind):
        if log:
            time.sleep(1)
        now = datetime.now(BEIJING)
        require(now.date() == day, "day_changed")
        entry = dict(url=url, time=now.isoformat(), kind=kind)
        log.append(entry)
        headers = {"Referer": "https://www.sse.com.cn/"} if url.startswith("https://query.sse.com.cn/") else {}
        with requests.get(url, headers=headers, allow_redirects=False, timeout=(8, 25), stream=True) as r:
            entry.update(status=r.status_code, content_type=r.headers.get("Content-Type"))
            if r.status_code != 200:
                check(r.status_code, b"", kind)
            data = bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                require(len(data) <= 64 * 1024**2, "too_large")
            entry.update(file=f"{len(log):02}.{kind}", sha256=sha256(data).hexdigest())
            (output / entry["file"]).write_bytes(data)
            return check(200, bytes(data), kind)

    try:
        result = inspect(get, args.code, args.since, day, args.hengrui_url)
        require(datetime.now(BEIJING).date() == day, "day_changed")
    except requests.RequestException as error:
        result = dict(code=args.code, status="failed", reason=type(error).__name__)
    except Exception as error:
        result = dict(code=args.code, status="failed", reason=f"{type(error).__name__}: {error}")
    result.update(day=str(day), since=str(args.since), requests=log)
    (output / "audit.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(args.code, result["status"], result.get("reason", result.get("period")))
    return int(result["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
