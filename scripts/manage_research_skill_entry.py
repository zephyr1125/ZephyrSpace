"""Linux 项目入口。只在 Install 时创建相对目录链接，不替换已有文件。"""
import argparse
import json
import os
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SYSTEM = Path("/etc/codex/skills")
NAME = "company-triplet"
RETIRED = {"stock-prebuy-review", "hk-prebuy", "us-stock-prebuy",
           "deep-company-review", "management-archive", "valuation"}
MANIFEST = "docs/three-report-rule-migration.json"
REQUIRED = (
    "skills/company-triplet/SKILL.md", "deep-prebuy-skill/SKILL.md",
    "management-archive/SKILL.md", "skills/valuation/SKILL.md",
    "docs/three-report-economy-routing.md", "docs/three-report-simple-routing.md",
    "docs/three-report-evidence-contract.md", "docs/three-report-company-page.md",
    "docs/three-report-workpaper.md", MANIFEST, "scripts/triplet_workpaper.py",
    "docs/three-report-closeout.md", "scripts/triplet_run_audit.py",
)


def require_file(root, relative):
    path = root / relative
    if not path.is_relative_to(root) or path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"原件路径异常：{path}")


def skill_name(path):
    with path.open(encoding="utf-8-sig") as stream:
        header = stream.read(8192).split("---", 2)
    if len(header) == 3 and not header[0].strip():
        match = re.search(r"""^name:[ \t]*['"]?([\w-]+)['"]?\s*(?:#.*)?$""", header[1], re.M)
        if match:
            return match[1]
    return None


def check_other_entries(directory, entry):
    if directory.is_symlink():
        raise ValueError(f"发现根目录不能是链接：{directory}")
    if not directory.exists():
        return
    for child in directory.iterdir():
        if child == entry:
            continue
        skill = child / "SKILL.md"
        if (child.name in RETIRED or child.name == NAME or
                (skill.is_file() and (skill.samefile(ROOT / REQUIRED[0]) or
                                      skill_name(skill) in RETIRED | {NAME}))):
            raise ValueError(f"发现旧入口或重复入口：{child}")


def manage(install=False):
    if sys.platform != "linux":
        raise ValueError("仅用于 Linux，Windows 请运行原 PowerShell 脚本")
    for relative in REQUIRED:
        require_file(ROOT, relative)
    source = ROOT / "skills" / NAME
    if skill_name(source / "SKILL.md") != NAME:
        raise ValueError("唯一源的 Skill 名称不符")
    modules = json.loads((ROOT / MANIFEST).read_text(encoding="utf-8"))["modules"]
    if not modules or any(not m["segments"] for m in modules):
        raise ValueError("迁移清单不完整")
    for module in modules:
        for segment in module["segments"]:
            require_file(ROOT, segment["path"])

    directory = ROOT / ".agents" / "skills"
    entry = directory / NAME
    if directory.parent.is_symlink():
        raise ValueError("项目 .agents 不能是链接")
    home = Path.home()
    roots = {base / folder / "skills" for base in (ROOT, home) for folder in (".agents", ".codex")}
    roots.add(SYSTEM)
    if os.environ.get("CODEX_HOME"):
        roots.add(Path(os.environ["CODEX_HOME"]) / "skills")
    for root in roots:
        check_other_entries(root, entry)

    target = os.path.relpath(source, directory)
    if install and not entry.is_symlink() and not entry.exists():
        directory.mkdir(parents=True, exist_ok=True)
        entry.symlink_to(target, target_is_directory=True)
    if (not entry.is_symlink() or os.readlink(entry) != target or
            entry.resolve(strict=True) != source or
            not (entry / "SKILL.md").samefile(source / "SKILL.md")):
        raise ValueError(f"入口缺失或目标错误，要求 {entry} -> {target}")
    print(f"检查通过：{entry} -> {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("Check", "Install"), nargs="?", default="Check")
    try:
        manage(parser.parse_args().mode == "Install")
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        sys.exit(f"入口检查失败：{error}")
