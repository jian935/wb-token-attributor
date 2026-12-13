#!/usr/bin/env python3
"""整改前把待改配置复制为快照并核对哈希。只复制，不移动、不删除。"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

WB_ROOT = Path.home() / ".workbuddy"
DEFAULT_TARGETS = (
    "USER.md",
    "MEMORY.md",
    "mcp.json",
    "mcp-tool-list.json",
    "settings.json",
)


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="整改前配置快照（只复制）")
    parser.add_argument("--out", type=Path, required=True, help="快照输出目录")
    parser.add_argument("--target", action="append", default=[], help="额外要快照的文件，可重复")
    parser.add_argument("--include-skills", action="store_true", help="同时快照技能入口文件")
    args = parser.parse_args()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    root = args.out.expanduser().resolve() / stamp
    root.mkdir(parents=True, exist_ok=True)

    names = list(DEFAULT_TARGETS) + list(args.target)
    records = []
    failed = []

    for name in names:
        source = (WB_ROOT / name) if not Path(name).is_absolute() else Path(name)
        if not source.is_file():
            failed.append({"target": name, "reason": "不存在"})
            continue
        destination = root / source.name
        try:
            shutil.copy2(source, destination)
            original = sha256_of(source)
            copied = sha256_of(destination)
            records.append(
                {
                    "target": str(source),
                    "saved_as": str(destination),
                    "bytes": human_size(source),
                    "sha256": original,
                    "verified": original == copied,
                }
            )
        except OSError as exc:
            failed.append({"target": str(source), "reason": str(exc)})

    if args.include_skills:
        skills_root = WB_ROOT / "skills"
        if skills_root.is_dir():
            skill_dir = root / "skills"
            skill_dir.mkdir(exist_ok=True)
            for entry in sorted(skills_root.iterdir()):
                doc = entry / "SKILL.md"
                if not doc.is_file():
                    continue
                destination = skill_dir / f"{entry.name}.SKILL.md"
                try:
                    shutil.copy2(doc, destination)
                    records.append(
                        {
                            "target": str(doc),
                            "saved_as": str(destination),
                            "bytes": human_size(doc),
                            "sha256": sha256_of(doc),
                            "verified": sha256_of(doc) == sha256_of(destination),
                        }
                    )
                except OSError as exc:
                    failed.append({"target": str(doc), "reason": str(exc)})

    manifest = {
        "ok": not failed,
        "created_at": stamp,
        "snapshot_root": str(root),
        "saved": records,
        "skipped": failed,
        "restore_hint": "把 saved 中的文件复制回原路径，逐项核对 sha256 后即恢复",
    }
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0 if records else 1


if __name__ == "__main__":
    raise SystemExit(main())
