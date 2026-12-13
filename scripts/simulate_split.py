#!/usr/bin/env python3
"""分析上下文水位分布，给出降低水位与缩短会话的收益换算。只读。

不做分段重跑的假模拟：历史序列中存在压缩跳变，按段重算会得出非单调结果。
本脚本只使用可直接从实测序列验证的量。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DEFAULT_DROPS = (10_000, 20_000, 30_000, 50_000)
DEFAULT_TARGETS = (60_000, 80_000, 100_000, 150_000)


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


def load_prompts(path: Path) -> list[int]:
    turns: list[int] = []
    for record in iter_records(path):
        if record.get("type") != "function_call":
            continue
        usage = (record.get("providerData") or {}).get("rawUsage")
        if not isinstance(usage, dict):
            continue
        value = int(usage.get("prompt_tokens") or 0)
        if value > 0:
            turns.append(value)
    return turns


def percentile(values: list[int], ratio: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return ordered[index]


def analyze(turns: list[int], drops: tuple[int, ...], targets: tuple[int, ...]) -> dict:
    count = len(turns)
    total = sum(turns)
    base = turns[0]
    water = {
        "mean": round(total / count, 1),
        "p25": percentile(turns, 0.25),
        "p50": percentile(turns, 0.50),
        "p75": percentile(turns, 0.75),
        "max": max(turns),
        "first": base,
    }
    sensitivity = [
        {
            "drop_per_turn": drop,
            "saved_tokens": drop * count,
            "saved_ratio": round(drop * count / total, 4) if total else 0.0,
        }
        for drop in drops
    ]

    advice = []
    for target in targets:
        hit = next((index for index, value in enumerate(turns) if value >= target), None)
        advice.append(
            {
                "target_watermark": target,
                "first_reach_turn": hit,
                "reachable": hit is not None,
            }
        )

    return {
        "ok": True,
        "calls": count,
        "actual_prompt": total,
        "watermark": water,
        "sensitivity": sensitivity,
        "session_length_advice": advice,
        "evidence_label": "推断",
        "method": "水位分布与达标轮次均来自实测每轮输入序列；节省量为线性换算，未做真实重跑",
        "note": "历史序列存在压缩跳变，按固定段长重算会得到非单调结果，故不提供分段模拟",
    }


def render(data: dict) -> str:
    water = data["watermark"]
    lines = [
        "## 上下文水位分析",
        "",
        f"- 轮数 {data['calls']:,}，输入合计 {data['actual_prompt']:,}",
        f"- 水位：首轮 {water['first']:,}　P25 {water['p25']:,}　中位 {water['p50']:,} "
        f"　P75 {water['p75']:,}　最高 {water['max']:,}　均值 {int(water['mean']):,}",
        "",
        "### 水位下降换算",
        "| 水位下降 | 全任务节省 | 占输入总量 |",
        "|---:|---:|---:|",
    ]
    for row in data["sensitivity"]:
        lines.append(
            f"| {row['drop_per_turn']:,} | {row['saved_tokens']:,} | {row['saved_ratio']*100:.1f}% |"
        )
    lines += [
        "",
        "### 水位首次达标轮次",
        "| 目标水位 | 首次达到轮次 | 是否可达 |",
        "|---:|---:|---|",
    ]
    for item in data["session_length_advice"]:
        hit = item["first_reach_turn"]
        lines.append(
            f"| {item['target_watermark']:,} | {hit if hit is not None else '-'} "
            f"| {'可达' if item['reachable'] else '全程未达到'} |"
        )
    lines += [
        "",
        f"- 口径：{data['method']}；证据级别 {data['evidence_label']}",
        f"- 说明：{data['note']}",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="上下文水位分析与换算（只读）")
    parser.add_argument("--session", type=Path, required=True, help="会话 jsonl 文件")
    parser.add_argument("--drop", type=int, action="append", default=[], help="水位下降量，可重复")
    parser.add_argument("--target", type=int, action="append", default=[], help="目标水位，可重复")
    parser.add_argument("--out", type=Path, help="结果 JSON 输出路径")
    parser.add_argument("--json-only", action="store_true")
    args = parser.parse_args()

    target_path = args.session.expanduser()
    if target_path.is_dir():
        candidates = sorted(target_path.glob("*.jsonl"), key=lambda p: p.stat().st_size, reverse=True)
        if not candidates:
            print(json.dumps({"ok": False, "error": f"目录内没有 jsonl：{target_path}"}, ensure_ascii=False))
            return 1
        target_path = candidates[0]
    if not target_path.is_file():
        print(json.dumps({"ok": False, "error": f"会话文件不存在：{target_path}"}, ensure_ascii=False))
        return 1

    try:
        turns = load_prompts(target_path)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"读取失败：{exc}"}, ensure_ascii=False))
        return 1

    if not turns:
        print(json.dumps({"ok": False, "error": "会话内没有可用用量记录"}, ensure_ascii=False))
        return 1

    data = analyze(
        turns,
        tuple(args.drop) if args.drop else DEFAULT_DROPS,
        tuple(args.target) if args.target else DEFAULT_TARGETS,
    )
    data["session"] = str(target_path)
    data["session_name"] = target_path.stem

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json_only else render(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
