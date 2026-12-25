"""在临时目录检查 Linux 入口，不操作用户的真实技能目录。"""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from scripts import manage_research_skill_entry as entry


@unittest.skipUnless(sys.platform == "linux", "Linux 入口")
class EntryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.link = self.root / ".agents/skills/company-triplet"
        self.source = self.root / "skills/company-triplet"
        self.home = self.root / "home"
        for change in (patch.object(entry, "ROOT", self.root),
                       patch.object(entry, "SYSTEM", self.root / "system"),
                       patch.dict("os.environ", HOME=str(self.home), CODEX_HOME="")):
            change.start()
            self.addCleanup(change.stop)
        for name in (*entry.REQUIRED, "attachment.md"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.touch()
        (self.source / "SKILL.md").write_text("---\nname: company-triplet\n---\n")
        self.manifest = self.root / entry.MANIFEST
        self.manifest.write_text(json.dumps({"modules": [{"segments": [{"path": "attachment.md"}]}]}))

    def test_missing_install_check_repeat(self):
        with self.assertRaises(ValueError):
            entry.manage()
        self.assertFalse(self.link.parent.exists())
        entry.manage(True)
        inode = self.link.lstat().st_ino
        entry.manage()
        entry.manage(True)
        self.assertEqual(self.link.lstat().st_ino, inode)
        self.assertTrue((self.link / "SKILL.md").samefile(self.source / "SKILL.md"))

    def test_wrong_target_copy_and_dangling(self):
        self.link.parent.mkdir(parents=True)
        for target in ("missing", self.root, self.source):
            self.link.symlink_to(target)
            for install in (True, False):
                with self.assertRaises(ValueError):
                    entry.manage(install)
            self.assertEqual(self.link.readlink(), Path(target))
            self.link.unlink()
        self.link.mkdir()
        with self.assertRaises(ValueError):
            entry.manage(True)
        self.assertTrue(self.link.is_dir())

    def test_duplicate_and_retired(self):
        entry.manage(True)
        for path in (self.link.parent / "alias", self.home / ".agents/skills/company-triplet",
                     self.home / ".codex/skills/valuation", entry.SYSTEM / "company-triplet"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(self.source if path.name == "alias" else "missing")
            with self.assertRaises(ValueError):
                entry.manage()
            path.unlink()

    def test_redirected_parent(self):
        (self.root / ".agents").symlink_to(self.root)
        with self.assertRaises(ValueError):
            entry.manage(True)

    def test_missing_and_escaping_attachment(self):
        (self.root / "attachment.md").unlink()
        with self.assertRaises(FileNotFoundError):
            entry.manage(True)
        (self.root / "attachment.md").symlink_to(Path(__file__).resolve())
        with self.assertRaises(ValueError):
            entry.manage(True)
        self.assertFalse(self.link.parent.exists())
