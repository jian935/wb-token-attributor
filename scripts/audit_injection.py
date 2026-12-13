#!/usr/bin/env python3
"""测量每轮都要付费的固定注入源体积。只读，不修改任何文件。"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

WB_ROOT = Path.home() / ".workbuddy"
CHARS_PER_TOKEN = 3.2
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def estimate_tokens(text: str) -> float:
    """中文按约 1 token/字、其余按约 3.6 字符/token 估算，避免纯字符法低估中文。"""
    cjk = len(CJK_RE.findall(text))
    return cjk * 1.0 + (len(text) - cjk) / 3.6

IDENTITY_FILES = (
    ("USER.md", "每轮常驻"),
    ("MEMORY.md", "每轮常驻"),
    ("SOUL.md", "会话启动注入"),
    ("IDENTITY.md", "会话启动注入"),
    ("BOOTSTRAP.md", "会话启动注入"),
)


def make_counter() -> tuple:
    try:
        import tiktoken  # noqa: F401

        encoder = tiktoken.get_encoding("cl100k_base")

        def count(text: str) -> float:
            return float(len(encoder.encode(text)))

        return count, "tiktoken:cl100k_base"
    except Exception:
        def count(text: str) -> float:
            return estimate_tokens(text)

        return count, "cjk-aware-estimate"


def read_text(path: Path, limit: int = 2_000_000) -> str:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return ""


def description_of(document: str) -> str:
    """从 SKILL.md 头部取出 description 字段，用于估算常驻描述的体积。"""
    if not document.startswith("---"):
        return ""
    end = document.find("\n---", 3)
    head = document[3:end] if end != -1 else document[3:4000]
    lines = head.splitlines()
    collecting = False
    buffer: list[str] = []
    for line in lines:
        if collecting:
            if line.strip() and not line.startswith((" ", "\t")) and re.match(r"^[\w-]+\s*:", line):
                break
            buffer.append(line)
        elif re.match(r"^description\s*:", line):
            collecting = True
            buffer.append(re.sub(r"^description\s*:\s*", "", line))
    text = "\n".join(buffer).strip()
    if text.startswith("|") or text.startswith(">"):
        text = text[1:].strip()
    return text.strip("\"'")


def rel(path: Path) -> str:
    try:
        return "~/.workbuddy/" + path.relative_to(WB_ROOT).as_posix()
    except ValueError:
        return str(path)


def audit(include_skills: bool, include_mcp: bool, turns: int | None) -> dict:
    count, method = make_counter()
    recurring: list[dict] = []
    on_demand: list[dict] = []

    for name, mode in IDENTITY_FILES:
        path = WB_ROOT / name
        if not path.is_file():
            continue
        text = read_text(path)
        tokens = round(count(text), 1)
        recurring.append(
            {
                "name": name,
                "path": rel(path),
                "bytes": path.stat().st_size,
                "tokens": tokens,
                "load_mode": mode,
                "total_cost": round(tokens * turns, 1) if turns else None,
            }
        )

    if include_skills:
        skills_root = WB_ROOT / "skills"
        if skills_root.is_dir():
            for entry in sorted(skills_root.iterdir()):
                doc = entry / "SKILL.md"
                if not doc.is_file():
                    continue
                text = read_text(doc)
                desc = description_of(text)
                if not desc:
                    continue
                tokens = round(count(desc), 1)
                on_demand.append(
                    {
                        "name": entry.name,
                        "path": rel(doc),
                        "bytes": len(desc.encode("utf-8")),
                        "tokens": tokens,
                        "load_mode": "描述常驻，正文按需加载",
                        "body_tokens": round(count(text), 1),
                        "total_cost": round(tokens * turns, 1) if turns else None,
                    }
                )

    schema_info = None
    if include_mcp:
        tool_list = WB_ROOT / "mcp-tool-list.json"
        if tool_list.is_file():
            text = read_text(tool_list)
            tool_count = 0
            try:
                data = json.loads(text)
                entries = data.get("entries") if isinstance(data, dict) else None
                if isinstance(entries, list):
                    tool_count = len(entries)
                elif isinstance(entries, dict):
                    tool_count = sum(
                        len(value) if isinstance(value, list) else 1 for value in entries.values()
                    )
            except json.JSONDecodeError:
                tool_count = 0
            schema_info = {
                "path": rel(tool_list),
                "bytes": tool_list.stat().st_size,
                "tool_count": tool_count,
                "tokens_all": round(count(text), 1),
                "tokens_per_tool": round(count(text) / tool_count, 1) if tool_count else None,
                "load_mode": "本地缓存的完整定义；平台通常按需加载，此体积不等于每轮注入量",
            }

    recurring_total = sum(item["tokens"] for item in recurring)
    desc_total = sum(item["tokens"] for item in on_demand)

    return {
        "ok": True,
        "root": str(WB_ROOT),
        "count_method": method,
        "turns": turns,
        "recurring": {
            "items": recurring,
            "total_tokens": round(recurring_total, 1),
            "total_cost": round(recurring_total * turns, 1) if turns else None,
        },
        "skill_descriptions": {
            "items": on_demand,
            "total_tokens": round(desc_total, 1),
            "total_cost": round(desc_total * turns, 1) if turns else None,
        },
        "tool_schema": schema_info,
        "note": "token 为估算值；每轮成本 = 常驻 token × 轮数，按平台实际注入策略决定是否计入",
    }


def render(data: dict) -> str:
    lines = [
        "## 固定注入审计",
        "",
        f"- 根目录：`{data['root']}`　计数方式：{data['count_method']}",
    ]
    if data.get("turns"):
        lines.append(f"- 按 {data['turns']:,} 轮折算总额")
    lines += [
        "",
        "### 每轮常驻",
        "| 来源 | 体积 | 估算 token | 加载方式 | 折算总成本 |",
        "|---|---:|---:|---|---:|",
    ]
    for item in data["recurring"]["items"]:
        cost = f"{int(item['total_cost']):,}" if item.get("total_cost") else "-"
        lines.append(
            f"| {item['name']} | {item['bytes']:,} B | {int(item['tokens']):,} "
            f"| {item['load_mode']} | {cost} |"
        )
    lines.append(
        f"| **合计** | | **{int(data['recurring']['total_tokens']):,}** | | "
        f"{int(data['recurring']['total_cost']):,} |"
        if data["recurring"].get("total_cost")
        else f"| **合计** | | **{int(data['recurring']['total_tokens']):,}** | | - |"
    )

    if data["skill_descriptions"]["items"]:
        lines += [
            "",
            "### 技能描述",
            "| 技能 | 描述 token | 正文 token | 加载方式 |",
            "|---|---:|---:|---|",
        ]
        for item in data["skill_descriptions"]["items"]:
            lines.append(
                f"| {item['name']} | {int(item['tokens']):,} | {int(item['body_tokens']):,} "
                f"| {item['load_mode']} |"
            )
        lines.append(
            f"| **合计** | **{int(data['skill_descriptions']['total_tokens']):,}** | | |"
        )

    schema = data.get("tool_schema")
    if schema:
        per_tool = (
            f"，单工具约 {int(schema['tokens_per_tool']):,}" if schema.get("tokens_per_tool") else ""
        )
        lines += [
            "",
            "### 工具定义",
            f"- `{schema['path']}`：{schema['bytes']:,} B，约 {schema['tool_count']} 个工具，"
            f"估算 {int(schema['tokens_all']):,} token{per_tool}",
            f"- {schema['load_mode']}",
        ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="固定注入源体积审计（只读）")
    parser.add_argument("--out", type=Path, help="审计结果 JSON 输出路径")
    parser.add_argument("--turns", type=int, default=None, help="按给定轮数折算总成本")
    parser.add_argument("--include-skills", action="store_true", help="统计技能描述")
    parser.add_argument("--include-mcp", action="store_true", help="统计工具定义")
    parser.add_argument("--json-only", action="store_true")
    args = parser.parse_args()

    data = audit(args.include_skills, args.include_mcp, args.turns)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json_only else render(data))
    if args.out and not args.json_only:
        print(f"\n结果已写入：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
