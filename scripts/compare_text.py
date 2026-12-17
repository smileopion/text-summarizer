#!/usr/bin/env python3
"""
Reference-comparison scaffold for the text-summarizer skill.

Given a draft text and a reference text, this script only computes deterministic
signals (length, sentence count, heading count, keyword overlap) and lays out
an empty alignment / critique skeleton. All judgments — coverage gaps,
shortcomings, suggestions, elevation — are filled by the LLM; the script never
invents reference points or weaknesses.

Both inputs are routed through the input guard first.

Exit codes: 0 = proceed, 3 = review, 2 = block, 1 = IO / config error.

Usage:
    python compare_text.py --draft draft.txt --reference ref.txt
    python compare_text.py --draft-text "..." --reference-text "..." --scaffold out.json
"""

import argparse
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import run_summarize_guard  # noqa: E402

_WORD_RE = re.compile(r"[A-Za-z0-9]+")
_CJK_RE = re.compile(r"[一-鿿]")


def _tokens(text: str) -> set[str]:
    """English/number words plus CJK character bigrams for overlap signals."""
    tokens = set(_WORD_RE.findall(text.lower()))
    cjk = "".join(_CJK_RE.findall(text))
    tokens.update(cjk[i:i + 2] for i in range(len(cjk) - 1))
    return tokens


def _stats(text: str) -> dict:
    sentences = [s for s in re.split(r"[。！？!?；;\n]+", text) if s.strip()]
    headings = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("#")]
    return {
        "chars": len(text),
        "sentences": len(sentences),
        "headings": len(headings),
        "keywords": len(_tokens(text)),
    }


def _overlap(draft: str, reference: str) -> dict:
    d, r = _tokens(draft), _tokens(reference)
    if not r:
        return {"jaccard": 0.0, "reference_terms_missing_in_draft": []}
    inter = d & r
    jaccard = len(inter) / len(d | r) if (d | r) else 0.0
    missing = sorted(r - d)
    return {
        "jaccard": round(jaccard, 3),
        "reference_terms_missing_in_draft": missing[:50],
    }


def build_scaffold(draft: str, reference: str, guard_dir: Path) -> dict:
    sys.path.insert(0, str(guard_dir))
    from guard_common import EXIT_BY_VERDICT, load_config  # noqa: E402
    import input_guard  # noqa: E402

    config = load_config(guard_dir / "guard_config.json")
    draft_check = input_guard.check_input(draft, config)
    ref_check = input_guard.check_input(reference, config)

    verdicts = [draft_check["verdict"], ref_check["verdict"]]
    final = "block" if "block" in verdicts else ("review" if "review" in verdicts else "pass")

    return {
        "verdict": final,
        "guard": {"draft": draft_check, "reference": ref_check},
        "draft_stats": _stats(draft),
        "reference_stats": _stats(reference),
        "overlap": _overlap(draft, reference),
        "alignment": [
            {"reference_point": "", "draft_coverage": "待判断", "gap": ""}
        ],
        "critique": {
            "strengths": [],
            "weaknesses": [],
            "suggestions": [],
            "elevation": [],
            "open_questions": [],
        },
        "rules": [
            "结论必须对照参考文本，不臆造参考中没有的要求。",
            "不足与建议区分：不足是现状缺口，建议是可执行改进方向。",
            "参考文本未覆盖的点，标注“参考未涉及”，不判为缺陷。",
        ],
    }


def _read(path: str | None, inline: str | None) -> str:
    if path:
        return Path(path).read_text(encoding="utf-8")
    return inline or ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Reference comparison scaffold")
    parser.add_argument("--draft", help="Draft text file")
    parser.add_argument("--draft-text", help="Draft inline text")
    parser.add_argument("--reference", help="Reference text file")
    parser.add_argument("--reference-text", help="Reference inline text")
    parser.add_argument("--scaffold", help="Write scaffold JSON to this path")
    args = parser.parse_args()

    guard_dir = run_summarize_guard.locate_guard_dir()
    if not (guard_dir / "input_guard.py").exists():
        print(json.dumps({"verdict": "error", "error": "guard scripts not found"},
                         ensure_ascii=False, indent=2))
        return 1

    try:
        draft = _read(args.draft, args.draft_text)
        reference = _read(args.reference, args.reference_text)
    except (OSError, UnicodeDecodeError) as exc:
        print(json.dumps({"verdict": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    scaffold = build_scaffold(draft, reference, guard_dir)
    payload = json.dumps(scaffold, ensure_ascii=False, indent=2)
    if args.scaffold:
        Path(args.scaffold).write_text(payload, encoding="utf-8")
    print(payload)

    from guard_common import EXIT_BY_VERDICT  # noqa: E402
    return EXIT_BY_VERDICT[scaffold["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
