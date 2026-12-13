#!/usr/bin/env python3
"""根据归因与审计结果生成整改计划。只输出计划，不修改任何文件。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

FIXED_TAX_TRIGGER = 0.20
TOOL_SHARE_TRIGGER = 0.10
SINGLE_BLOCK_TRIGGER = 5000
OUTPUT_SHARE_TRIGGER = 0.05
MEMORY_TRIGGER = 3000


def load_json(path: Path | None) -> dict:
    if not path:
        return {}
    return json.loads(path.expanduser().read_text(encoding="utf-8-sig"))


def build(attr: dict, inj: dict) -> list[dict]:
    actions: list[dict] = []
    calls = int(attr.get("calls") or 0)
    base = float(attr.get("base_injection", {}).get("tokens") or 0)
    fixed_ratio = float(attr.get("fixed_tax", {}).get("ratio_of_prompt") or 0)
    output_ratio = float(attr.get("output", {}).get("ratio_of_total") or 0)
    watermark = float(attr.get("injection", {}).get("avg_context_watermark") or 0)
    drops = int(attr.get("injection", {}).get("compaction_drops") or 0)

    if fixed_ratio > FIXED_TAX_TRIGGER and calls:
        actions.append(
            {
                "id": "F1",
                "priority": "P1",
                "target": "常驻记忆与身份文件",
                "action": "把项目记忆按主题拆到按需加载的参考文件，常驻部分只留索引与硬规则",
                "evidence": f"固定注入税占输入 {fixed_ratio*100:.1f}%，单轮固定约 {int(base):,} token",
                "saving_formula": f"每减少 1 token 常驻注入，全任务省 {calls:,} token",
                "saving_upper_bound": int(base * calls * 0.5),
                "upper_bound_note": "上限按常驻注入削减一半估算，实际取决于拆出比例",
                "risk": "拆错会导致模型缺少关键约束，需要复算验证",
                "rollback": "恢复快照中的原文件",
                "needs_confirm": True,
            }
        )

    for slot in attr.get("top_carriers", [])[:6]:
        share = float(slot.get("share_of_injected") or 0)
        if share > TOOL_SHARE_TRIGGER and slot.get("name") not in {"user_message"}:
            actions.append(
                {
                    "id": f"T-{slot['name']}",
                    "priority": "P2",
                    "target": f"工具输出：{slot['name']}",
                    "action": "限制该工具单次返回体量，改用范围限定、行数上限或先摘要再读全文",
                    "evidence": f"占已记录注入量 {share*100:.1f}%，单块均值 {int(slot.get('avg_block_tokens') or 0):,} token",
                    "saving_formula": "削减该工具单次输出体积，收益与其注入量成正比",
                    "saving_upper_bound": int(float(slot.get("tokens") or 0)),
                    "upper_bound_note": "上限为当前注入总量，实际节省取决于削减幅度",
                    "risk": "限制过严会漏掉关键信息，需要任务复算确认结果不变差",
                    "rollback": "取消该工具的调用约束",
                    "needs_confirm": True,
                }
            )

    big_blocks = [
        item for item in attr.get("top_blocks", [])
        if float(item.get("tokens") or 0) > SINGLE_BLOCK_TRIGGER
    ]
    if big_blocks:
        actions.append(
            {
                "id": "B1",
                "priority": "P2",
                "target": "单次大块注入",
                "action": "把超长粘贴与超长工具返回改成先落盘再分段读取，避免一次性进入上下文",
                "evidence": f"有 {len(big_blocks)} 个单块超过 {SINGLE_BLOCK_TRIGGER:,} token，"
                            f"最大 {int(max(float(i['tokens']) for i in big_blocks)):,}",
                "saving_formula": "单次注入减少 X token，若不再重复携带则省约 X token",
                "saving_upper_bound": int(sum(float(i.get("tokens") or 0) for i in big_blocks)),
                "upper_bound_note": "上限为这些大块的体积之和",
                "risk": "分段读取增加轮次，需要权衡",
                "rollback": "恢复原有一次性读取方式",
                "needs_confirm": True,
            }
        )

    if watermark and calls and drops > 0:
        actions.append(
            {
                "id": "C1",
                "priority": "P2",
                "target": "长会话上下文水位",
                "action": "把长任务拆成多个短会话，每段结束前落盘结论，避免上下文长期高位运行",
                "evidence": f"平均上下文水位 {int(watermark):,} token/轮，压缩触发 {drops} 次",
                "saving_formula": "水位下降 Y token/轮，全任务省 Y × 轮数",
                "saving_upper_bound": int(watermark * calls * 0.3),
                "upper_bound_note": "上限按水位下降三成估算",
                "risk": "拆会话会丢失跨段上下文，需要交接文档",
                "rollback": "回到单一长会话",
                "needs_confirm": True,
            }
        )

    for item in inj.get("recurring", {}).get("items", []):
        if float(item.get("tokens") or 0) > MEMORY_TRIGGER:
            actions.append(
                {
                    "id": f"M-{item['name']}",
                    "priority": "P1",
                    "target": item["name"],
                    "action": "把该文件压缩或拆分，保留索引与硬规则，细节移到按需加载",
                    "evidence": f"{int(item['tokens']):,} token 常驻，体积 {item['bytes']:,} B",
                    "saving_formula": f"每减少 1 token，全任务省 {calls:,} token" if calls else "按轮数折算",
                    "saving_upper_bound": int(float(item["tokens"]) * calls * 0.5) if calls else None,
                    "upper_bound_note": "上限按削减一半估算",
                    "risk": "压缩会丢细节，需要确认关键规则仍在",
                    "rollback": "恢复快照中的原文件",
                    "needs_confirm": True,
                }
            )

    if output_ratio and output_ratio < OUTPUT_SHARE_TRIGGER:
        actions.append(
            {
                "id": "N1",
                "priority": "P3",
                "target": "输出压缩",
                "action": "不要投入精力压缩模型输出，它不是成本主项",
                "evidence": f"输出仅占总量 {output_ratio*100:.2f}%",
                "saving_formula": "即使输出减半，总量变化也在 1 个百分点以内",
                "saving_upper_bound": int(float(attr.get("tokens", {}).get("completion") or 0) * 0.5),
                "upper_bound_note": "这是理论最大收益，仍可忽略",
                "risk": "无",
                "rollback": "不适用",
                "needs_confirm": False,
            }
        )

    return actions


def render(actions: list[dict], attr: dict) -> str:
    lines = [
        "## 整改计划",
        "",
        f"- 依据：{attr.get('session_name', '未指定会话')}，{attr.get('calls', 0):,} 轮",
        "- 本计划只作建议，未修改任何文件；执行前需逐条确认并先做快照",
        "",
        "| ID | 级别 | 目标 | 动作 | 证据 | 收益上限 | 风险 |",
        "|---|---|---|---|---|---:|---|",
    ]
    for item in actions:
        bound = item.get("saving_upper_bound")
        bound_text = f"{int(bound):,}" if isinstance(bound, int) else "-"
        lines.append(
            f"| {item['id']} | {item['priority']} | {item['target']} | {item['action']} "
            f"| {item['evidence']} | {bound_text} | {item['risk']} |"
        )
    lines += [
        "",
        "### 执行顺序",
        "1. 先运行快照脚本备份待改文件。",
        "2. 按 P1 → P2 顺序，每次只改一项。",
        "3. 每改一项，用同一任务复算，结果不变差再继续。",
        "4. 收益上限不是承诺值，只有复算得到的差值才能写成实际节省。",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成整改计划（只读，不改文件）")
    parser.add_argument("--attribution", type=Path, required=True, help="归因结果 JSON")
    parser.add_argument("--injection", type=Path, help="注入审计 JSON")
    parser.add_argument("--out", type=Path, help="计划 Markdown 输出路径")
    parser.add_argument("--json", type=Path, help="计划 JSON 输出路径")
    args = parser.parse_args()

    try:
        attr = load_json(args.attribution)
        inj = load_json(args.injection)
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1

    if not attr.get("ok"):
        print(json.dumps({"ok": False, "error": "归因结果无效"}, ensure_ascii=False))
        return 1

    actions = build(attr, inj)
    document = render(actions, attr)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(document, encoding="utf-8")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        payload = {"ok": True, "actions": actions}
        args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(document)
    if args.out:
        print(f"\n计划已写入：{args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
