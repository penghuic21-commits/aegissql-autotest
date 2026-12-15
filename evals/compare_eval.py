"""AegisSQL AI Agent A/B 回归对比评测脚本。

对比两份由 run_eval.py 生成的 JSON 评测报告（默认 baseline_v1 vs prompt_v2），
自动校验样本同口径性，输出大盘增量对比表、分类对比表及逐题翻转清单（提升 / 劣化 / 残留）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# 确保 Windows 终端输出中文时不触发编码异常
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:
    pass


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_V1_PATH = PROJECT_ROOT / "evals" / "results" / "eval_baseline_v1.json"
DEFAULT_V2_PATH = PROJECT_ROOT / "evals" / "results" / "eval_prompt_v2.json"
DEFAULT_OUT_PATH = PROJECT_ROOT / "evals" / "results" / "ab_compare_v1_vs_v2.md"


def load_eval_report(path: Path) -> dict[str, Any]:
    """加载单份评测 JSON 报告。"""
    if not path.exists():
        raise FileNotFoundError(f"未找到评测报告文件：{path}")
    return json.loads(path.read_text(encoding="utf-8"))


def fmt_delta(val1: float, val2: float, unit: str = "", higher_is_better: bool = True) -> str:
    """格式化数值变化差值，直观展示正负向波动。"""
    diff = round(val2 - val1, 2)
    sign = "+" if diff > 0 else ""
    if diff == 0:
        return f"0{unit} (持平)"
    improved = (diff > 0) if higher_is_better else (diff < 0)
    mark = "↑ 正向" if improved else "↓ 需关注"
    return f"{sign}{diff}{unit} ({mark})"


def render_ab_report(v1_data: dict[str, Any], v2_data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """对比两份报告并生成 Markdown 报告内容与关键摘要。"""
    s1 = v1_data["summary"]
    s2 = v2_data["summary"]
    cases1 = {c["id"]: c for c in v1_data["cases"]}
    cases2 = {c["id"]: c for c in v2_data["cases"]}

    if set(cases1.keys()) != set(cases2.keys()):
        only1 = sorted(set(cases1.keys()) - set(cases2.keys()))
        only2 = sorted(set(cases2.keys()) - set(cases1.keys()))
        raise ValueError(
            f"两份报告题号集合不一致，无法保证同口径 A/B 对比！仅v1={only1}，仅v2={only2}"
        )

    ordered_ids = [c["id"] for c in v1_data["cases"]]

    # 逐题分类统计翻转情况
    improved_cases: list[tuple[dict[str, Any], dict[str, Any]]] = []
    regressed_cases: list[tuple[dict[str, Any], dict[str, Any]]] = []
    still_fail_cases: list[tuple[dict[str, Any], dict[str, Any]]] = []
    still_pass_count = 0

    for cid in ordered_ids:
        c1, c2 = cases1[cid], cases2[cid]
        p1, p2 = bool(c1["final_pass"]), bool(c2["final_pass"])
        if not p1 and p2:
            improved_cases.append((c1, c2))
        elif p1 and not p2:
            regressed_cases.append((c1, c2))
        elif not p1 and not p2:
            still_fail_cases.append((c1, c2))
        else:
            still_pass_count += 1

    # 读取回归集与能力集指标
    reg1 = (s1.get("by_eval_type") or {}).get("regression", {})
    reg2 = (s2.get("by_eval_type") or {}).get("regression", {})
    cap1 = (s1.get("by_eval_type") or {}).get("capability", {})
    cap2 = (s2.get("by_eval_type") or {}).get("capability", {})

    t1 = s1.get("tokens") or {}
    t2 = s2.get("tokens") or {}

    regression_gate = (
        "**0 劣化（通过回归门禁）**"
        if len(regressed_cases) == 0
        else f"**⚠️ 发现 {len(regressed_cases)} 条劣化，未通过门禁**"
    )

    lines: list[str] = [
        f"# AegisSQL A/B 回归评测对比报告（`{s1['tag']}` vs `{s2['tag']}`）",
        "",
        f"- **基准版本（v1）**：`{s1['tag']}`（{s1.get('generated_at', '')}，样本数 {s1['total_cases']}）",
        f"- **实验版本（v2）**：`{s2['tag']}`（{s2.get('generated_at', '')}，样本数 {s2['total_cases']}）",
        f"- **回归门禁结论**：{regression_gate}",
        "",
        "## 一、核心大盘增量对比",
        "",
        "| 核心指标 | v1 基线 (`" + s1["tag"] + "`) | v2 实验 (`" + s2["tag"] + "`) | 变化幅度 |",
        "| :--- | :--- | :--- | :--- |",
        f"| **总通过率（Final Pass Rate）** | {s1['final_pass_rate']}% ({s1['final_pass_count']}/{s1['total_cases']}) | **{s2['final_pass_rate']}%** ({s2['final_pass_count']}/{s2['total_cases']}) | {fmt_delta(s1['final_pass_rate'], s2['final_pass_rate'], '%')} |",
        f"| **Code-based 规则通过率** | {s1['code_pass_rate']}% ({s1['code_pass_count']}/{s1['total_cases']}) | **{s2['code_pass_rate']}%** ({s2['code_pass_count']}/{s2['total_cases']}) | {fmt_delta(s1['code_pass_rate'], s2['code_pass_rate'], '%')} |",
        f"| **回归集通过率 (`regression`)** | {reg1.get('pass_rate', 0)}% ({reg1.get('final_pass', 0)}/{reg1.get('total', 0)}) | **{reg2.get('pass_rate', 0)}%** ({reg2.get('final_pass', 0)}/{reg2.get('total', 0)}) | {fmt_delta(reg1.get('pass_rate', 0), reg2.get('pass_rate', 0), '%')} |",
        f"| **能力集通过率 (`capability`)** | {cap1.get('pass_rate', 0)}% ({cap1.get('final_pass', 0)}/{cap1.get('total', 0)}) | **{cap2.get('pass_rate', 0)}%** ({cap2.get('final_pass', 0)}/{cap2.get('total', 0)}) | {fmt_delta(cap1.get('pass_rate', 0), cap2.get('pass_rate', 0), '%')} |",
        f"| **Judge 综合均分（/5.0）** | {s1['avg_judge_overall_score']} | **{s2['avg_judge_overall_score']}** | {fmt_delta(s1['avg_judge_overall_score'], s2['avg_judge_overall_score'])} |",
        f"| **忠实度均分（Faithfulness）** | {s1['avg_faithfulness_score']} | **{s2['avg_faithfulness_score']}** | {fmt_delta(s1['avg_faithfulness_score'], s2['avg_faithfulness_score'])} |",
        f"| **TTFT P50 (ms)** | {s1['ttft_p50_ms']} | {s2['ttft_p50_ms']} | {fmt_delta(s1['ttft_p50_ms'], s2['ttft_p50_ms'], 'ms', higher_is_better=False)} |",
        f"| **TTFT P95 (ms)** | {s1['ttft_p95_ms']} | {s2['ttft_p95_ms']} | {fmt_delta(s1['ttft_p95_ms'], s2['ttft_p95_ms'], 'ms', higher_is_better=False)} |",
        f"| **端到端总耗时 P50 (ms)** | {s1['total_p50_ms']} | {s2['total_p50_ms']} | {fmt_delta(s1['total_p50_ms'], s2['total_p50_ms'], 'ms', higher_is_better=False)} |",
        f"| **端到端总耗时 P95 (ms)** | {s1['total_p95_ms']} | {s2['total_p95_ms']} | {fmt_delta(s1['total_p95_ms'], s2['total_p95_ms'], 'ms', higher_is_better=False)} |",
        f"| **总 Token 消耗** | {t1.get('total_tokens', 0)} | {t2.get('total_tokens', 0)} | {fmt_delta(t1.get('total_tokens', 0), t2.get('total_tokens', 0), '', higher_is_better=False)} |",
        f"| **估算成本 (RMB)** | ¥{t1.get('estimated_cost_rmb', 0)} | ¥{t2.get('estimated_cost_rmb', 0)} | {fmt_delta(t1.get('estimated_cost_rmb', 0), t2.get('estimated_cost_rmb', 0), '', higher_is_better=False)} |",
        "",
        "## 二、五大业务分类对比",
        "",
        "| 分类 | v1 通过率 (Judge均分) | v2 通过率 (Judge均分) | 通过率变化 |",
        "| :--- | :--- | :--- | :--- |",
    ]

    all_cats = list((s1.get("by_category") or {}).keys())
    for cat in all_cats:
        cat1 = s1["by_category"].get(cat, {})
        cat2 = s2["by_category"].get(cat, {})
        lines.append(
            f"| `{cat}` | {cat1.get('pass_rate', 0)}% ({cat1.get('avg_judge_score', 0)}) | "
            f"**{cat2.get('pass_rate', 0)}%** ({cat2.get('avg_judge_score', 0)}) | "
            f"{fmt_delta(cat1.get('pass_rate', 0), cat2.get('pass_rate', 0), '%')} |"
        )

    lines.extend([
        "",
        f"## 三、正向提升清单（FAIL → PASS，共 {len(improved_cases)} 条）",
        "",
    ])
    if not improved_cases:
        lines.append("无新增通过用例。")
    else:
        for c1, c2 in improved_cases:
            p1_payload = c1["sse"].get("payload") or {}
            p2_payload = c2["sse"].get("payload") or {}
            lines.extend([
                f"- **`{c1['id']}`**（{c1['category']} / {c1['eval_type']}）：{c1['question']}",
                f"  - **v1 表现**：状态 `{p1_payload.get('status')}`，Judge `{c1['judge_eval']['overall_score']}/5`，失败原因：{'; '.join(c1['code_eval']['fail_reasons']) or c1['judge_eval']['reason']}",
                f"  - **v2 表现**：状态 `{p2_payload.get('status')}`，Judge **`{c2['judge_eval']['overall_score']}/5`**，理由：{c2['judge_eval']['reason']}",
            ])

    lines.extend([
        "",
        f"## 四、劣化告警清单（PASS → FAIL，共 {len(regressed_cases)} 条）",
        "",
    ])
    if not regressed_cases:
        lines.append("**0 劣化（通过回归门禁）**：所有 v1 已通过用例在 v2 中均保持通过。")
    else:
        for c1, c2 in regressed_cases:
            p2_payload = c2["sse"].get("payload") or {}
            lines.extend([
                f"- **⚠️ `{c2['id']}`**（{c2['category']} / {c2['eval_type']}）：{c2['question']}",
                f"  - **v1 Judge**：`{c1['judge_eval']['overall_score']}/5`（PASS）",
                f"  - **v2 劣化**：状态 `{p2_payload.get('status')}`，Judge `{c2['judge_eval']['overall_score']}/5`，失败原因：{'; '.join(c2['code_eval']['fail_reasons']) or c2['judge_eval']['reason']}",
            ])

    lines.extend([
        "",
        f"## 五、仍未通过清单（FAIL → FAIL，共 {len(still_fail_cases)} 条）",
        "",
    ])
    if not still_fail_cases:
        lines.append("无残留失败用例。")
    else:
        for c1, c2 in still_fail_cases:
            p2_payload = c2["sse"].get("payload") or {}
            lines.extend([
                f"- **`{c2['id']}`**（{c2['category']} / {c2['eval_type']}）：{c2['question']}",
                f"  - **v2 状态**：`{p2_payload.get('status')}` | Judge：`{c2['judge_eval']['overall_score']}/5`",
                f"  - **规则失败**：{'; '.join(c2['code_eval']['fail_reasons']) or '无'}",
                f"  - **Judge 理由**：{c2['judge_eval']['reason']}",
            ])

    meta_summary = {
        "improved": len(improved_cases),
        "regressed": len(regressed_cases),
        "still_fail": len(still_fail_cases),
        "still_pass": still_pass_count,
    }
    return "\n".join(lines) + "\n", meta_summary


def main() -> None:
    parser = argparse.ArgumentParser(description="AegisSQL A/B 回归评测对比脚本")
    parser.add_argument("--v1", type=Path, default=DEFAULT_V1_PATH, help="基线版本 JSON 报告路径")
    parser.add_argument("--v2", type=Path, default=DEFAULT_V2_PATH, help="实验版本 JSON 报告路径")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="输出对比 Markdown 报告路径")
    args = parser.parse_args()

    v1_data = load_eval_report(args.v1)
    v2_data = load_eval_report(args.v2)
    report_md, meta = render_ab_report(v1_data, v2_data)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report_md, encoding="utf-8")

    s1, s2 = v1_data["summary"], v2_data["summary"]
    print(f"=== A/B 回归对比完成 ({s1['tag']} vs {s2['tag']}) ===")
    print(f"总通过率: {s1['final_pass_rate']}% -> {s2['final_pass_rate']}% ({fmt_delta(s1['final_pass_rate'], s2['final_pass_rate'], '%')})")
    print(f"Judge 均分: {s1['avg_judge_overall_score']} -> {s2['avg_judge_overall_score']} ({fmt_delta(s1['avg_judge_overall_score'], s2['avg_judge_overall_score'])})")
    print(f"TTFT P95: {s1['ttft_p95_ms']}ms -> {s2['ttft_p95_ms']}ms")
    print(
        f"翻转统计: 提升(FAIL->PASS)={meta['improved']} | "
        f"劣化(PASS->FAIL)={meta['regressed']} | 残留(FAIL->FAIL)={meta['still_fail']}"
    )
    print(f"对比报告已生成: {args.out}")


if __name__ == "__main__":
    main()
