"""只读核对命名批次。任何输出都是观察结果，不能授权、启动研究或写入。"""
import argparse
import hashlib
import json
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zipfile import ZipFile

if __package__:
    from .earnings_discovery import POOL_FILES, period_key, parse_time
    from .earnings_hal import STAGES
else:
    from earnings_discovery import POOL_FILES, period_key, parse_time
    from earnings_hal import STAGES

ROOT = Path(__file__).resolve().parents[1]
BATCH = "us-seven-20261226"
SOURCE = "727824ac111ce729ced1dd1c5b46c54342d176b5"
ARCHIVE_SHA = "5c9e0a108d97d0618bfcc20d3007e7da396ad17b188282112720a22bbf7e1601"
DAY = "2026-12-26"
BRANCH = "integration/cloud-20261225"
PAGES = {"COST.US": "Costco", "ADBE.US": "Adobe(ADBE)", "MU.US": "Micron(MU)",
         "SNPS.US": "Synopsys(SNPS)", "AZO.US": "AutoZone(AZO)",
         "CTAS.US": "Cintas(CTAS)", "ACN.US": "埃森哲"}
INDEX = "00-首页/公司索引.md"
POOLS = ["data/" + name for name in (*POOL_FILES, "watchlist_out_of_scope.json")]
BJ = timezone(timedelta(hours=8))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def git(*args):
    return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=ROOT)


def files_at(rev):
    return {path: git("show", rev + ":" + path) for path in POOLS}


def entries(files):
    result = {}
    for path, raw in files.items():
        for row in json.loads(raw)["entries"]:
            code = row["code"]
            require(code not in result, "跨池重复代码")
            result[code] = (path, row)
    return result


def pinned_report(archive, code, original):
    # 整包字节绑定，绝不解压到库或当作今日 manifest 恢复。
    import io
    data = archive.read_bytes()
    require(sha(data) == ARCHIVE_SHA, "发现包与原始冻结摘要不符")
    with ZipFile(io.BytesIO(data)) as z:
        rows = [r for r in json.loads(z.read("record-input.json")) if r["code"] == code]
        require(len(rows) == 1 and rows[0]["status"] == "verified_new_report", "没有唯一新增披露")
        obs = rows[0]
        src = obs["official_sources"][0]
        raw = z.read(src["evidence_path"])
        require(sha(raw) == src["sha256"], "原始证据不符")
        evidence = json.loads(raw)
    report = obs["latest_report"]
    path, company = original
    require(evidence["code"] == src["company_code"] == code and
            evidence["name"] == company["name"] and evidence["watchlist_path"] == path and
            evidence["incorporated_period"] == company["lastEarningsIncorporated"] and
            evidence["report_period"] == report["period"] and evidence["report_end"] == report["period_end"] and
            evidence["document"]["url"] == report["official_url"] == src["url"] and
            parse_time(obs["checked_at"]).astimezone(BJ).date().isoformat() == DAY, "期次或来源基线不符")
    old, new = period_key(company["lastEarningsIncorporated"]), period_key(report["period"])
    require(old[0] == new[0] == "fiscal" and old < new, "不属于新增财季")
    return report, src["sha256"]


def index_lines(rev, code):
    prefix = "- [[" + PAGES[code] + "]]"
    lines = git("show", rev + ":" + INDEX).decode().splitlines()
    target = [line for line in lines if line.startswith(prefix)]
    require(len(target) == 1, "索引目标不唯一")
    return target[0], [line for line in lines if not line.startswith(prefix)]


def check_staged(code, before, report):
    """只读检查待提交内容，返回实际哈希供控制面逐一比对外部独审结果。"""
    after = files_at("")
    old, new = entries(before), entries(after)
    require(old.keys() == new.keys() and {k for k in old if old[k] != new[k]} == {code},
            "公司集合改变或有非目标公司变动")
    path, row = new[code]
    require(row["name"] == old[code][1]["name"] and
            period_key(row["lastEarningsIncorporated"]) == period_key(report["period"]) and
            row["watchlistLevel"] == json.loads(after[path])["watchlistLevel"], "目标期次、公司或档位错误")
    for name in POOLS:
        a, b = json.loads(before[name]), json.loads(after[name])
        require([r for r in a["entries"] if r["code"] != code] ==
                [r for r in b["entries"] if r["code"] != code], "其他公司顺序改变")
        for key in ("entries", "version", "updated_at"):
            a.pop(key, None)
            b.pop(key, None)
        require(a == b, "名单元数据超范围")
    page = "01-公司/" + PAGES[code] + ".md"
    changed = set(git("diff", "--cached", "--no-renames", "--name-only", "-z", "HEAD").decode().strip("\0").split("\0"))
    fixed = {page, INDEX, path, old[code][0]}
    require(fixed <= changed, "缺少公司页、索引或跨档名单")
    extra = changed - fixed
    added = set(git("diff", "--cached", "--diff-filter=A", "--name-only", "-z", "HEAD").decode().strip("\0").split("\0"))
    require(extra == added and all(re.fullmatch(r"(深度分析|管理层档案|估值分析)/[^/]+\.md", f) for f in extra),
            "仅可新增报告，不能改历史或其他路径")
    require(len({f.split('/')[0] for f in extra}) == len(extra), "报告路径重复")
    if row["watchlistLevel"] != "NONE":
        require(len(extra) == 3, "入池必须有三份报告")
    else:
        require(row.get("target_price") is None and min(row["cScore"], row["mScore"]) < 70,
                "非标准退出须人工复核")
    page_text = git("show", ":" + page).decode()
    for file in changed:
        require(git("ls-files", "-s", "--", file).startswith(b"100644 "), "非普通文档")
    for file in extra:
        title = Path(file).stem
        require(any(title.startswith(n + " ") for n in (row["name"], PAGES[code], PAGES[code].split("(")[0]))
                and title in page_text, "报告不属于目标公司或公司页未引用")
    target, others = index_lines("", code)
    previous, unchanged = index_lines("HEAD", code)
    require(target != previous and others == unchanged, "索引须仅修改本公司")
    return {f: sha(git("show", ":" + f)) for f in sorted(changed)}


def inspect(archive, code, stage, task_id, expected_head):
    require(code in PAGES and stage in STAGES and re.fullmatch(r"[\w.:-]{1,128}", task_id), "批次范围错误")
    require(git("branch", "--show-current").decode().strip() == BRANCH, "工作线错误")
    head = git("rev-parse", "HEAD").decode().strip()
    require(head == expected_head, "工作线已有变化")
    git("merge-base", "--is-ancestor", SOURCE, head)
    reviews = ROOT / "data/reviews"
    require(not any((reviews / name).exists() for name in
                    ("earnings-update-active.lock.json", "earnings-publication.lock.json"))
            and not any((reviews / "earnings-research-slots").glob("*.lock.json")), "已有更新锁")
    index_before = git("ls-files", "--stage", "-z")
    original, current = files_at(SOURCE), files_at(head)
    base = entries(original)[code]
    report, evidence_hash = pinned_report(archive, code, base)
    actual = entries(current)[code]
    period = actual[1]["lastEarningsIncorporated"]
    duplicate = period_key(period) == period_key(report["period"])
    require(duplicate or actual == base, "本公司基线已变化，重新核验")
    if not duplicate:
        page = "01-公司/" + PAGES[code] + ".md"
        require(index_lines(SOURCE, code)[0] == index_lines(head, code)[0], "公司索引已更新")
        require(git("show", SOURCE + ":" + page) == git("show", head + ":" + page), "公司页已有后续修改")
    require(not git("diff", "--name-only") and not git("ls-files", "--others", "--exclude-standard"),
            "工作树有未暂存或未跟踪改动")
    staged = {}
    if stage == "publish" and not duplicate:
        staged = check_staged(code, current, report)
    else:
        require(not git("diff", "--cached", "--name-only"), "存在待提交修改")
    require(git("rev-parse", "HEAD").decode().strip() == head, "检查期间基线移动")
    require(index_before == git("ls-files", "--stage", "-z"), "检查期间暂存区变化")
    now = datetime.now(BJ)
    return dict(batch=BATCH, task_id=task_id, stage=stage, code=code, source_commit=SOURCE,
                source_day=DAY, observed_at=now.isoformat(), beijing_day=now.date().isoformat(),
                head=head, source_pool_hashes={p: sha(original[p]) for p in POOLS},
                current_pool_hashes={p: sha(current[p]) for p in POOLS},
                archive_sha256=ARCHIVE_SHA, evidence_sha256=evidence_hash, baseline=period,
                report=report, staged_sha256=staged, duplicate=duplicate, read_only=True,
                disclosure_key=code + "|" + report["period_end"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--code", choices=PAGES, required=True)
    parser.add_argument("--stage", choices=STAGES, required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--expected-head", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(inspect(**vars(args)), ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
