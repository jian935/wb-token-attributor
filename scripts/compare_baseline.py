#!/usr/bin/env python3
"""同一任务的费用对比：把本软件与基线工具的差值拆到固定注入与其余部分。只读。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

COMPARABLE_CALL_GAP = 0.3


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def pick_baseline(args) -> dict:
    if args.baseline:
        data = load_json(args.baseline.expanduser())
        return {
            "calls": int(data["calls"]),
            "prompt": int(data["prompt"]),
            "completion": int(data.get("completion") or 0),
            "first_prompt": int(data.get("first_prompt") or 0),
            "source": str(data.get("source") or "baseline"),
        }
    missing = [
        name
        for name, value in (
            ("--calls", args.calls),
            ("--prompt", args.prompt),
            ("--first-prompt", args.first_prompt),
        )
        if value is None
    ]
    if missing:
        raise ValueError(f"缺少基线数据：{', '.join(missing)}")
    return {
        "calls": int(args.calls),
        "prompt": int(args.prompt),
        "completion": int(args.completion or 0),
        "first_prompt": int(args.first_prompt),
        "source": args.baseline_name,
    }


def compare(attr: dict, baseline: dict) -> dict:
    calls_wb = int(attr["calls"])
    base_wb = float(attr["base_injection"]["tokens"])
    prompt_wb = int(attr["tokens"]["prompt"])
    completion_wb = int(attr["tokens"]["completion"])

    calls_bl = baseline["calls"]
    base_bl = float(baseline["first_prompt"])
    prompt_bl = baseline["prompt"]
    completion_bl = baseline["completion"]

    gap = abs(calls_wb - calls_bl) / max(calls_wb, calls_bl, 1)
    comparable = gap <= COMPARABLE_CALL_GAP

    fixed_gap_per_call = base_wb - base_bl
    shared_calls = min(calls_wb, calls_bl)
    fixed_gap_total = fixed_gap_per_call * shared_calls

    total_gap = prompt_wb - prompt_bl
    residual_gap = total_gap - fixed_gap_total

    return {
        "ok": True,
        "baseline_source": baseline["source"],
        "comparable": comparable,
        "call_gap_ratio": round(gap, 4),
        "rows": [
            {
                "metric": "单轮固定注入",
                "workbuddy": round(base_wb, 1),
                "baseline": round(base_bl, 1),
                "diff": round(fixed_gap_per_call, 1),
            },
            {
                "metric": "每轮平均输入",
                "workbuddy": round(prompt_wb / calls_wb, 1),
                "baseline": round(prompt_bl / calls_bl, 1),
                "diff": round(prompt_wb / calls_wb - prompt_bl / calls_bl, 1),
            },
            {
                "metric": "输入总量",
                "workbuddy": prompt_wb,
                "baseline": prompt_bl,
                "diff": total_gap,
            },
            {
                "metric": "输出总量",
                "workbuddy": completion_wb,
                "baseline": completion_bl,
                "diff": completion_wb - completion_bl,
            },
            {
                "metric": "调用轮数",
                "workbuddy": calls_wb,
                "baseline": calls_bl,
                "diff": calls_wb - calls_bl,
            },
        ],
        "attribution": {
            "fixed_injection_gap": round(fixed_gap_total, 1),
            "residual_gap": round(residual_gap, 1),
            "fixed_share_of_gap": round(fixed_gap_total / total_gap, 4) if total_gap else 0.0,
        },
        "note": (
            "轮数差异超过 30%，总量不可直接相减，只看单轮指标"
            if not comparable
            else "轮数接近，可对总量做差值归因"
        ),
    }


def render(data: dict) -> str:
    lines = [
        f"## 与基线对比（{data['baseline_source']}）",
        "",
        f"- 轮数差异：{data['call_gap_ratio']*100:.1f}%　{data['note']}",
        "",
        "| 指标 | 本软件 | 基线 | 差值 |",
        "|---|---:|---:|---:|",
    ]
    for row in data["rows"]:
        lines.append(
            f"| {row['metric']} | {int(row['workbuddy']):,} | {int(row['baseline']):,} | {int(row['diff']):+,} |"
        )
    attr = data["attribution"]
    if data["comparable"]:
        lines += [
            "",
            "### 差值归因",
            f"- 固定注入差异贡献：{int(attr['fixed_injection_gap']):+,} token"
            f"（占总差值 {attr['fixed_share_of_gap']*100:.1f}%）",
            f"- 其余部分贡献：{int(attr['residual_gap']):+,} token",
            "- 归因基于单轮固定注入乘以共同轮数，属推断口径",
        ]
    else:
        lines += [
            "",
            "### 差值归因",
            "- 轮数差异过大，本轮不做差值归因。",
            "- 需要同一任务、相同轮数的两次运行才能相减；当前只看单轮指标。",
        ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="同任务费用对比（只读）")
    parser.add_argument("--workbuddy", type=Path, required=True, help="本软件归因结果 JSON")
    parser.add_argument("--baseline", type=Path, help="基线数据 JSON")
    parser.add_argument("--calls", type=int, help="基线轮数")
    parser.add_argument("--prompt", type=int, help="基线输入总量")
    parser.add_argument("--completion", type=int, default=0, help="基线输出总量")
    parser.add_argument("--first-prompt", type=int, help="基线首轮输入")
    parser.add_argument("--baseline-name", default="DSH", help="基线名称")
    parser.add_argument("--out", type=Path, help="对比结果 JSON 输出路径")
    parser.add_argument("--json-only", action="store_true")
    args = parser.parse_args()

    try:
        attr = load_json(args.workbuddy.expanduser())
        baseline = pick_baseline(args)
    except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    if not attr.get("ok"):
        print(json.dumps({"ok": False, "error": "归因结果无效"}, ensure_ascii=False))
        return 1

    data = compare(attr, baseline)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(data, ensure_ascii=False, indent=2) if args.json_only else render(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
