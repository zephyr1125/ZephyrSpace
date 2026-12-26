"""所有额度及仓库均为临时测试夹具。"""
from datetime import datetime, timedelta, timezone
from dataclasses import replace
import io
import json
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

from scripts import earnings_batch as batch, earnings_hal as hal, earnings_discovery as discovery


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 26, 15, 30, tzinfo=timezone.utc)
        self.week = dict(window_minutes=10080, remaining_percent=21, reset_after_seconds=8000)
        self.usage = dict(plan="test", windows=[self.week], credits={})
        self.request = hal.Action("test", "inspect", "test-instance", "a"*40, "TEST.US|fixture", "fixture")
        self.host = Mock()
        self.host.require_bound_action.return_value.action = self.request
        claimed = set()

        def claim(binding, started):
            if binding.action in claimed:
                return False
            claimed.add(binding.action)
            return True

        self.host.claim_once.side_effect = claim
        self.host.read_openai_usage.return_value = self.usage
        self.host.check_account_and_service.return_value = True

    def run_stage(self):
        return hal.dispatch_normal(self.host, self.request, lambda: self.start)

    def test_normal_and_host_replay(self):
        self.host.dispatch_once.return_value = "test-action"
        self.assertEqual(self.run_stage(), "test-action")
        with self.assertRaisesRegex(ValueError, "重放"):
            self.run_stage()
        self.host.dispatch_once.assert_called_once()
        self.assertEqual(self.host.read_openai_usage.call_count, 2)
        self.assertNotIn("ordinaryUsageAllowed", self.usage)
        self.assertNotIn("resetsAt", self.week)

    def test_no_binding_or_extra(self):
        with self.assertRaises(ValueError):
            hal.dispatch_normal(None, self.request)
        self.host.require_bound_action.return_value = None
        with self.assertRaises(ValueError):
            self.run_stage()
        self.request = replace(self.request, mode="pre-reset-extra")
        with self.assertRaises(ValueError):
            self.run_stage()
        self.host.read_openai_usage.assert_not_called()
        self.host.dispatch_once.assert_not_called()

    def test_other_environment_or_plain_receipt(self):
        with self.assertRaises(ValueError):
            hal.dispatch_normal(self.host, vars(self.request))
        self.request = replace(self.request, instance="other")
        with self.assertRaises(ValueError):
            self.run_stage()
        self.host.read_openai_usage.assert_not_called()
        self.host.dispatch_once.assert_not_called()

    def test_unconfirmed_service(self):
        self.host.check_account_and_service.return_value = None
        with self.assertRaises(ValueError):
            self.run_stage()
        self.host.dispatch_once.assert_not_called()

    def test_missing_ambiguous_exhausted_boundary(self):
        short = dict(self.week, window_minutes=300)
        for windows in ([], [short], [self.week]*2, [self.week, dict(short, remaining_percent=0)],
                        *[[dict(self.week, remaining_percent=x)] for x in (20, 19, True, "80", float("nan"), 101)]):
            self.usage["windows"] = windows
            with self.assertRaises(ValueError):
                self.run_stage()
        self.host.dispatch_once.assert_not_called()

    def test_expired_at_dispatch(self):
        for age in (-1, 1800, 3600):
            times = iter([self.start, self.start, self.start + timedelta(seconds=age)])
            with self.assertRaises(ValueError):
                hal.dispatch_normal(self.host, self.request, lambda: next(times))
        self.week["reset_after_seconds"] = 1
        with self.assertRaises(ValueError):
            hal.check_usage(self.usage, started=self.start, now=self.start + timedelta(seconds=1))
        self.host.dispatch_once.assert_not_called()

    def test_windows_rpc_contract(self):
        # Windows helper with in-memory stdio, no real child or user profile.
        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "fixture.json"
            proc = Mock(stdin=io.StringIO(), stdout=iter([json.dumps(dict(id=1, result={})),
                json.dumps(dict(id=2, result=dict(ordinaryUsageAllowed=True, rateLimits=dict(
                    limitId="codex", primary=dict(windowDurationMins=10080, usedPercent=50)))))]))
            helper = batch.ROOT / "scripts/read_codex_quota.py"
            with patch.object(Path, "glob", return_value=[helper]), patch("subprocess.Popen", return_value=proc), \
                    patch("sys.argv", [str(helper), "--output", str(output)]), patch("builtins.print"):
                runpy.run_path(str(helper))
            self.assertIn("account/rateLimits/read", proc.stdin.getvalue())
            snapshot = json.loads(output.read_bytes())
            discovery.quota_gate(snapshot, datetime.now(timezone.utc))
            for source in ("HAL", snapshot["source"] + " HAL"):
                with self.assertRaises(ValueError):
                    discovery.quota_gate(dict(snapshot, source=source), datetime.now(timezone.utc))


class BatchTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        self.root.mkdir()
        self.archive = self.root.parent / "test.zip"
        self.replace("ROOT", self.root)
        self.git("init", "-q", "-b", batch.BRANCH)
        self.code = "COST.US"
        self.page = "01-公司/Costco.md"
        self.row = dict(code=self.code, name="Costco", lastEarningsIncorporated="FY2026", watchlistLevel="A_CORE")
        self.other = dict(self.row, name="Other", code="OTHER.US")
        self.pool = batch.POOLS[0]
        for path in batch.POOLS:
            self.write(path, json.dumps(dict(watchlistLevel="A_CORE", entries=[self.row, self.other] if path == self.pool else [])))
        self.write(self.page, "old")
        self.write(batch.INDEX, "- [[Costco]]\n- [[Other]]")
        self.commit()
        self.head = self.git("rev-parse", "HEAD")
        self.replace("SOURCE", self.head)
        raw = json.dumps(dict(code=self.code, name="Costco", incorporated_period="FY2026", watchlist_path=self.pool,
                              report_period="Q1 FY2027", report_end="2026-11-30", document=dict(url="test"))).encode()
        obs = dict(code=self.code, status="verified_new_report", checked_at="2026-12-26T11:00:00+08:00",
                   official_sources=[dict(evidence_path="e", sha256=batch.sha(raw), company_code=self.code, url="test")],
                   latest_report=dict(period="Q1 FY2027", period_end="2026-11-30", official_url="test"))
        with ZipFile(self.archive, "w") as z:
            z.writestr("record-input.json", json.dumps([obs]))
            z.writestr("e", raw)
        self.replace("ARCHIVE_SHA", batch.sha(self.archive.read_bytes()))

    def replace(self, key, value):
        change = patch.object(batch, key, value)
        change.start()
        self.addCleanup(change.stop)

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                                        "-c", "commit.gpgsign=false", *args], cwd=self.root).decode().strip()

    def commit(self):
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")

    def write(self, path, value):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value, encoding="utf8")

    def inspect(self, stage="inspect"):
        return batch.inspect(self.archive, self.code, stage, "test", self.head)

    def stage(self):
        self.row.update(lastEarningsIncorporated="Q1 FY2027")
        self.write(self.pool, json.dumps(dict(watchlistLevel="A_CORE", entries=[self.row, self.other])))
        self.write(batch.INDEX, "- [[Costco]] Q1\n- [[Other]]")
        self.write(self.page, "Costco test")
        for kind in ("深度分析", "管理层档案", "估值分析"):
            self.write(kind + "/Costco test.md", "fixture")
        self.git("add", ".")

    def test_readonly_no_queue_or_manifest(self):
        self.assertTrue(self.inspect()["read_only"])
        self.assertEqual(self.git("status", "--porcelain"), "")
        self.assertFalse((self.root / "data/reviews").exists())
        self.archive.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.inspect()

    def test_publish_recheck_and_duplicate(self):
        self.stage()
        self.assertEqual(len(self.inspect("publish")["staged_sha256"]), 6)
        self.commit()
        with self.assertRaises(ValueError):
            self.inspect()
        self.head = self.git("rev-parse", "HEAD")
        self.assertTrue(self.inspect("publish")["duplicate"])
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_later_index_change_and_lock(self):
        lock = self.root / "data/reviews/earnings-publication.lock.json"
        lock.parent.mkdir(parents=True)
        lock.write_text("{}")
        with self.assertRaisesRegex(ValueError, "更新锁"):
            self.inspect()
        lock.unlink()
        self.write(batch.INDEX, "- [[Costco]] changed\n- [[Other]]")
        self.commit()
        self.head = self.git("rev-parse", "HEAD")
        with self.assertRaisesRegex(ValueError, "索引已更新"):
            self.inspect()

    def test_unrelated_change(self):
        self.other.update(name="Changed")
        self.stage()
        with self.assertRaises(ValueError):
            self.inspect("publish")
        self.assertFalse((self.root / "data/reviews").exists())
