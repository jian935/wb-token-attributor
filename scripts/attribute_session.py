#!/usr/bin/env python3
"""会话级 token 归因：把一次任务的花费拆成固定注入税、上下文累积、工具返回和输出。

只读会话日志，只输出聚合数字、字段名与工具名，不导出对话正文。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
PROJECTS_DIR = Path.home() / ".workbuddy" / "projects"


@dataclass
class Block:
    kind: str
    name: str
    tokens: float
    turn: int


def make_counter() -> tuple:
    """优先用 tiktoken 精确计数，缺失时退化为字符估算。"""
    try:
        import tiktoken  # noqa: F401

        enc = tiktoken.get_encoding("cl100k_base")

        def count(text: str) -> float:
            return float(len(enc.encode(text)))

        return count, "tiktoken:cl100k_base"
    except Exception:
        def count(text: str) -> float:
            cjk = len(CJK_RE.findall(text))
            return cjk * 1.0 + (len(text) - cjk) / 3.6

        return count, "cjk-aware-estimate"


def text_of(value) -> str:
    """从多种内容结构里取出纯文本，取不到返回空串。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        inner = value.get("text")
        return inner if isinstance(inner, str) else ""
    if isinstance(value, list):
        parts = []
        for item in value:
            got = text_of(item)
            if got:
                parts.append(got)
        return "".join(parts)
    return ""


def iter_records(path: Path):
    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def collect_sessions(root: Path) -> list[tuple[Path, int, float]]:
    if not root.is_dir():
        return []
    found = []
    for entry in root.iterdir():
        if not entry.is_dir():
            continue
        for item in entry.glob("*.jsonl"):
            try:
                stat = item.stat()
            except OSError:
                continue
            if stat.st_size > 512:
                found.append((item, stat.st_size, stat.st_mtime))
    found.sort(key=lambda row: row[1], reverse=True)
    return found


def analyze(path: Path, top_n: int, cache_discount: float | None) -> dict:
    count, method = make_counter()
    turns: list[int] = []
    blocks: list[Block] = []
    completion = 0
    reasoning = 0
    hit = 0
    miss = 0
    model = None
    turn = 0
    first_user_tokens = None
    user_messages = 0

    for record in iter_records(path):
        kind = record.get("type")
        provider = record.get("providerData") or {}
        if kind == "function_call":
            usage = provider.get("rawUsage")
            if not isinstance(usage, dict):
                continue
            prompt = int(usage.get("prompt_tokens") or 0)
            if prompt <= 0:
                continue
            turn += 1
            turns.append(prompt)
            model = model or provider.get("model") or provider.get("requestModelName")
            completion += int(usage.get("completion_tokens") or 0)
            details = usage.get("completion_tokens_details")
            if isinstance(details, dict):
                reasoning += int(details.get("reasoning_tokens") or 0)
            hit += int(usage.get("prompt_cache_hit_tokens") or 0)
            miss += int(usage.get("prompt_cache_miss_tokens") or 0)
        elif kind == "function_call_result":
            if turn == 0:
                continue
            text = text_of(record.get("output"))
            if not text:
                continue
            blocks.append(
                Block("tool", str(record.get("name") or "unknown"), count(text), turn)
            )
        elif kind == "message" and record.get("role") == "user":
            text = text_of(record.get("content"))
            if not text:
                continue
            user_messages += 1
            tokens = count(text)
            if first_user_tokens is None:
                first_user_tokens = tokens
            if turn >= 1:
                blocks.append(Block("user", "user_message", tokens, turn))

    total_calls = len(turns)
    if total_calls == 0:
        return {
            "ok": False,
            "error": "会话内没有可用的用量记录",
            "session": str(path),
        }

    prompt_total = sum(turns)
    first_prompt = turns[0]
    base = float(first_prompt) - float(first_user_tokens or 0)
    base_source = "first_prompt_minus_first_user_message"
    if base <= 0:
        base = first_prompt * 0.85
        base_source = "fallback_first_prompt_85pct"

    fixed_tax = base * total_calls
    variable = max(0.0, prompt_total - fixed_tax)

    # 上下文有上限，超限后会被压缩裁剪，内容并非全程携带。
    # 因此用实测口径：injected_total 是所有内容块的单次注入总量，
    # carry_multiple 表示每单位注入内容平均被重复发送几次。
    injected_total = sum(block.tokens for block in blocks)

    compaction_drops = 0
    compaction_tokens = 0
    for previous, current in zip(turns, turns[1:]):
        if current < previous:
            compaction_drops += 1
            compaction_tokens += previous - current

    by_tool: dict[str, dict] = {}
    for block in blocks:
        slot = by_tool.setdefault(
            block.name,
            {"name": block.name, "kind": block.kind, "blocks": 0, "tokens": 0.0, "upper_bound": 0.0},
        )
        slot["blocks"] += 1
        slot["tokens"] += block.tokens
        slot["upper_bound"] += block.tokens * max(0, total_calls - block.turn)

    carriers = sorted(by_tool.values(), key=lambda item: item["tokens"], reverse=True)
    for slot in carriers:
        slot["share_of_injected"] = slot["tokens"] / injected_total if injected_total else 0.0
        slot["avg_block_tokens"] = slot["tokens"] / slot["blocks"] if slot["blocks"] else 0.0
        slot["tokens"] = round(slot["tokens"], 1)
        slot["upper_bound"] = round(slot["upper_bound"], 1)
        slot["avg_block_tokens"] = round(slot["avg_block_tokens"], 1)
        slot["share_of_injected"] = round(slot["share_of_injected"], 4)

    singles = sorted(blocks, key=lambda block: block.tokens, reverse=True)[:top_n]
    top_blocks = [
        {
            "name": block.name,
            "kind": block.kind,
            "tokens": round(block.tokens, 1),
            "entered_at_turn": block.turn,
            "turns_remaining": max(0, total_calls - block.turn),
            "upper_bound": round(block.tokens * max(0, total_calls - block.turn), 1),
        }
        for block in singles
    ]

    result = {
        "ok": True,
        "schema": "wb-token-attribution/1",
        "session": str(path),
        "session_name": path.stem,
        "model": model,
        "count_method": method,
        "calls": total_calls,
        "user_messages": user_messages,
        "tokens": {
            "prompt": prompt_total,
            "completion": completion,
            "reasoning": reasoning,
            "cache_hit": hit,
            "cache_miss": miss,
            "cache_hit_rate": round(hit / prompt_total, 4) if prompt_total else 0.0,
        },
        "per_call": {
            "first_prompt": first_prompt,
            "avg_prompt": round(prompt_total / total_calls, 1),
            "max_prompt": max(turns),
        },
        "base_injection": {
            "tokens": round(base, 1),
            "source": base_source,
            "evidence_label": "推断",
        },
        "fixed_tax": {
            "tokens": round(fixed_tax, 1),
            "ratio_of_prompt": round(fixed_tax / prompt_total, 4),
        },
        "variable": {
            "tokens": round(variable, 1),
            "ratio_of_prompt": round(variable / prompt_total, 4),
            "avg_per_call": round(variable / total_calls, 1),
        },
        "injection": {
            "total": round(injected_total, 1),
            "avg_context_watermark": round(prompt_total / total_calls, 1),
            "compaction_drops": compaction_drops,
            "compaction_tokens": compaction_tokens,
            "note": "内容块体积取自日志记录，工具返回可能被截断；压缩次数来自每轮输入环比的实测下降",
        },
        "output": {
            "completion": completion,
            "reasoning": reasoning,
            "ratio_of_total": round(completion / (prompt_total + completion), 4),
            "reasoning_share_of_output": round(reasoning / completion, 4) if completion else 0.0,
        },
        "top_carriers": carriers[:top_n],
        "top_blocks": top_blocks,
    }

    if cache_discount is not None:
        effective = miss + hit * cache_discount
        result["billing_equivalent"] = {
            "cache_discount": cache_discount,
            "prompt_equivalent": round(effective, 1),
            "note": "等效计费量按用户给定的缓存折扣折算，不是厂商账单",
        }
    return result


def render_markdown(data: dict) -> str:
    if not data.get("ok"):
        return f"归因失败：{data.get('error')}"

    tokens = data["tokens"]
    prompt = tokens["prompt"]
    lines = [
        "## Token 费用归因摘要",
        "",
        f"- 会话：`{data['session_name']}`　调用轮数：{data['calls']}　模型：{data.get('model') or '未知'}",
        f"- 计数方式：{data['count_method']}　证据级别：推断（会话字段实测，分层为推断）",
        "",
        "### 总账",
        "| 项 | token | 占比 |",
        "|---|---:|---:|",
        f"| 输入合计 | {prompt:,} | 100% |",
        f"| 　缓存命中 | {tokens['cache_hit']:,} | {tokens['cache_hit_rate']*100:.1f}% |",
        f"| 　缓存未命中 | {tokens['cache_miss']:,} | {(tokens['cache_miss']/prompt*100 if prompt else 0):.1f}% |",
        f"| 输出合计 | {tokens['completion']:,} | 占总量 {data['output']['ratio_of_total']*100:.2f}% |",
        f"| 　其中思考 | {tokens['reasoning']:,} | 占输出 {data['output']['reasoning_share_of_output']*100:.1f}% |",
        "",
        "### 三层归因",
        "| 层 | token | 占输入比 |",
        "|---|---:|---:|",
        f"| 固定注入税 | {int(data['fixed_tax']['tokens']):,} | {data['fixed_tax']['ratio_of_prompt']*100:.1f}% |",
        f"| 上下文携带 | {int(data['variable']['tokens']):,} | {data['variable']['ratio_of_prompt']*100:.1f}% |",
        f"| 输出 | {tokens['completion']:,} | 占总量 {data['output']['ratio_of_total']*100:.2f}% |",
        "",
        f"- 每轮平均输入 {int(data['per_call']['avg_prompt']):,}　首轮输入 {data['per_call']['first_prompt']:,}"
        f"　单轮最高 {data['per_call']['max_prompt']:,}",
        f"- 固定注入估算 {int(data['base_injection']['tokens']):,} token/轮（{data['base_injection']['source']}）",
        f"- 平均上下文水位 {int(data['injection']['avg_context_watermark']):,} token/轮；"
        f"上下文压缩触发 {data['injection']['compaction_drops']} 次，压掉 {int(data['injection']['compaction_tokens']):,}",
        f"- 已记录内容注入合计 {int(data['injection']['total']):,} token（工具返回可能被日志截断，仅作构成参考）",
        "",
        "### 注入来源",
        "| 来源 | 次数 | 单块均值 | 注入总量 | 占注入比 | 理论上限 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for slot in data["top_carriers"]:
        lines.append(
            f"| {slot['name']} | {slot['blocks']} | {int(slot['avg_block_tokens']):,} "
            f"| {int(slot['tokens']):,} | {slot['share_of_injected']*100:.1f}% | {int(slot['upper_bound']):,} |"
        )

    lines += [
        "",
        "### 单块最大",
        "| 来源 | 单块 token | 进入轮次 | 剩余轮数 | 理论上限 |",
        "|---|---:|---:|---:|---:|",
    ]
    for item in data["top_blocks"]:
        lines.append(
            f"| {item['name']} | {int(item['tokens']):,} | {item['entered_at_turn']} "
            f"| {item['turns_remaining']} | {int(item['upper_bound']):,} |"
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="会话级 token 费用归因（只读）")
    parser.add_argument("--session", type=Path, help="会话 jsonl 文件或包含它的目录")
    parser.add_argument("--list", action="store_true", help="列出候选会话")
    parser.add_argument("--root", type=Path, default=PROJECTS_DIR, help="会话根目录")
    parser.add_argument("--out", type=Path, help="归因结果 JSON 输出路径")
    parser.add_argument("--top", type=int, default=12, help="Top 数量")
    parser.add_argument("--cache-discount", type=float, default=None, help="缓存命中单价折扣，例如 0.1")
    parser.add_argument("--json-only", action="store_true", help="只输出 JSON")
    args = parser.parse_args()

    if args.list:
        sessions = collect_sessions(args.root.expanduser())
        if not sessions:
            print(json.dumps({"ok": False, "error": f"未找到会话记录：{args.root}"}, ensure_ascii=False))
            return 1
        rows = [
            {"path": str(path), "size_mb": round(size / 1e6, 1), "mtime": int(mtime)}
            for path, size, mtime in sessions[:40]
        ]
        print(json.dumps({"ok": True, "sessions": rows}, ensure_ascii=False, indent=2))
        return 0

    if not args.session:
        print(json.dumps({"ok": False, "error": "需要 --session 或 --list"}, ensure_ascii=False))
        return 2

    target = args.session.expanduser()
    if target.is_dir():
        candidates = sorted(target.glob("*.jsonl"), key=lambda p: p.stat().st_size, reverse=True)
        if not candidates:
            print(json.dumps({"ok": False, "error": f"目录内没有 jsonl：{target}"}, ensure_ascii=False))
            return 1
        target = candidates[0]
    if not target.is_file():
        print(json.dumps({"ok": False, "error": f"会话文件不存在：{target}"}, ensure_ascii=False))
        return 1

    try:
        data = analyze(target, max(1, min(args.top, 50)), args.cache_discount)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"读取失败：{exc}"}, ensure_ascii=False))
        return 1

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.json_only:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(render_markdown(data))
        if args.out:
            print(f"\n结果已写入：{args.out}")
    return 0 if data.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
