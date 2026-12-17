#!/usr/bin/env python3
"""
Render a filled comparison / critique JSON into a Markdown report.

Deterministic assembly only: all judgments come from the filled JSON produced
by the LLM. The rendered report passes the output guard before writing; a
blocked render is refused and no file is produced.

Exit codes: 0 = ok, 3 = review, 2 = block, 1 = IO / validation error.

Usage:
    python export_report.py --input critique.json --output report.md
    python export_report.py --input critique.json   # print to stdout
"""

import argparse
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import run_summarize_guard  # noqa: E402


def _bullets(items: list, empty: str = "（无）") -> str:
    if not items:
        return f"- {empty}"
    return "\n".join(f"- {item}" for item in items)


def render(data: dict) -> str:
    lines = [f"# {data.get('title', '对照点评报告')}", ""]
    if data.get("overall"):
        lines += ["## 总体判断", data["overall"], ""]

    covered = data.get("covered", [])
    if covered:
        lines.append("## 已覆盖")
        for item in covered:
            if isinstance(item, dict):
                lines.append(f"- 参考要点：{item.get('reference_point', '')} → 稿件对应：{item.get('draft_match', '')}")
            else:
                lines.append(f"- {item}")
        lines.append("")

    gaps = data.get("gaps", [])
    if gaps:
        lines.append("## 缺口 / 不足")
        for item in gaps:
            if isinstance(item, dict):
                lines.append(f"- 参考要求：{item.get('reference', '')}；稿件现状：{item.get('draft_status', '')}；缺口：{item.get('gap', '')}")
            else:
                lines.append(f"- {item}")
        lines.append("")

    suggestions = data.get("suggestions", [])
    if suggestions:
        lines += ["## 改进建议", _bullets(suggestions), ""]

    not_ref = data.get("not_in_reference", [])
    if not_ref:
        lines += ["## 参考未涉及", _bullets(not_ref), ""]

    open_q = data.get("open_questions", [])
    if open_q:
        lines += ["## 待确认", _bullets(open_q), ""]

    return "\n".join(lines).strip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Export critique Markdown report")
    parser.add_argument("--input", required=True, help="Filled critique JSON")
    parser.add_argument("--output", help="Markdown report path")
    args = parser.parse_args()

    guard_dir = run_summarize_guard.locate_guard_dir()
    if not (guard_dir / "output_guard.py").exists():
        print(json.dumps({"verdict": "error", "error": "guard scripts not found"},
                         ensure_ascii=False, indent=2))
        return 1

    sys.path.insert(0, str(guard_dir))
    from guard_common import EXIT_BY_VERDICT, load_config  # noqa: E402
    import output_guard  # noqa: E402

    try:
        data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"verdict": "error", "error": str(exc)}, ensure_ascii=False))
        return 1

    report = render(data)
    config = load_config(guard_dir / "guard_config.json")
    check = output_guard.check_output(report, config)
    if check["verdict"] == "block":
        print(json.dumps({"verdict": "block", "refusal": "抱歉，这个请求我无法协助完成。",
                          "findings": check["findings"]}, ensure_ascii=False, indent=2))
        return EXIT_BY_VERDICT["block"]

    if args.output:
        Path(args.output).write_text(report, encoding="utf-8")
    print(report)
    return EXIT_BY_VERDICT[check["verdict"]] if check["verdict"] != "pass" else 0


if __name__ == "__main__":
    sys.exit(main())
