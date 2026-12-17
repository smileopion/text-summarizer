#!/usr/bin/env python3
"""
Long-text ingestion and hierarchical (map-reduce) plan builder for the
text-summarizer skill.

A single guard call must stay under the defense guard's length thresholds, so
very large sources (up to and beyond one million characters) are split on
semantic boundaries before any guard check. This module:
  - streams a source file and splits it into ordered chunks below the threshold;
  - routes each chunk through the input guard;
  - emits a plan describing the three reduction stages (chunk digest -> merge
    digest -> final summary / elevation).

It performs no summarization itself; the LLM produces each digest and every
candidate digest still goes through the output guard.

Exit codes: 0 = all chunks pass, 3 = review only, 2 = at least one block,
1 = configuration / IO error.

Usage:
    python long_text.py --file big.txt --plan long_plan.json
    python long_text.py --stdin --plan long_plan.json
    python long_text.py --text "..." --chunk-chars 3000

Ingestion contract: the whole source is accepted in one piece. The skill (not
the user) stages the text and splits it; segmentation happens before any guard
call, so a full million-char paste never goes through a single length guard.
"""

import argparse
import json
import re
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

import run_summarize_guard  # noqa: E402

# Stay below the guard soft limit (review_chars=4000) so ordinary chunks do
# not trip the length review signal.
DEFAULT_TARGET_CHARS = 3000
DEFAULT_HARD_CHARS = 3800
_SENTENCE_END = "。！？!?；;…\n"
_MIN_SHARED_TERMS = 4
_DATE_RE = re.compile(r"\d{4}[-年/]\d{1,2}(?:[-月/]\d{1,2}日?)?|\d{1,2}月\d{1,2}日?")
_NUM_RE = re.compile(r"\d+(?:\.\d+)?%?")
_CJK_RE = re.compile(r"[一-鿿]")


def _bigrams(text: str) -> set[str]:
    cjk = "".join(_CJK_RE.findall(text))
    return {cjk[i:i + 2] for i in range(len(cjk) - 1)}


def _numbers(text: str) -> list[str]:
    dates = _DATE_RE.findall(text)
    rest = _DATE_RE.sub(" ", text)
    nums = _NUM_RE.findall(rest)
    return sorted({n for n in dates + nums if n})


def detect_candidate_conflicts(chunks: list[str], pass_indexes: list[int],
                               min_shared: int = _MIN_SHARED_TERMS) -> dict:
    """Deterministic candidate-Conflict signals across pass chunks.

    Two chunks sharing enough topic bigrams but carrying different number /
    date values are flagged as ``candidate`` conflicts for Reduce to verify.
    This never adjudicates which value is correct; conflicts are kept side by
    side. Returns per-chunk metrics and a deduplicated candidate list.
    """
    metrics = []
    term_map: dict[str, list[int]] = {}
    for offset, chunk in enumerate(chunks):
        index = offset + 1
        terms = _bigrams(chunk)
        nums = _numbers(chunk)
        metrics.append({"index": index, "term_count": len(terms), "numbers": nums})
        if index in pass_indexes:
            for term in terms:
                term_map.setdefault(term, []).append(index)

    pair_terms: dict[tuple[int, int], set[str]] = {}
    for term, indexes in term_map.items():
        if len(indexes) < 2:
            continue
        for a_i in range(len(indexes)):
            for b_i in range(a_i + 1, len(indexes)):
                pair = (indexes[a_i], indexes[b_i])
                pair_terms.setdefault(pair, set()).add(term)

    by_index = {m["index"]: m for m in metrics}
    conflicts = []
    for (a, b), shared in sorted(pair_terms.items()):
        if len(shared) < min_shared:
            continue
        nums_a = set(by_index[a]["numbers"])
        nums_b = set(by_index[b]["numbers"])
        if not nums_a or not nums_b:
            continue
        if nums_a != nums_b:
            conflicts.append({
                "chunks": [a, b],
                "shared_terms": sorted(shared)[:20],
                "numbers": {str(a): sorted(nums_a), str(b): sorted(nums_b)},
                "status": "candidate",
                "note": "共享主题但数值/日期不一致；Reduce 并列保留并回原文核对，不自动取舍。",
            })

    return {"min_shared_terms": min_shared, "candidate_conflicts": conflicts,
            "chunk_metrics": metrics}


def split_on_boundaries(text: str, target: int, hard: int) -> list[str]:
    """Split text into ordered chunks at paragraph / sentence boundaries.

    Chunks never exceed ``hard``. Returns chunks in original order; whitespace
    at boundaries is collapsed but all non-space characters are preserved.
    """
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    current = ""

    def flush() -> None:
        nonlocal current
        if current.strip():
            chunks.append(current.strip())
        current = ""

    for para in paragraphs:
        # Further split a long paragraph on sentence endings.
        sentences: list[str] = []
        buf = ""
        for ch in para:
            buf += ch
            if ch in _SENTENCE_END:
                sentences.append(buf.strip())
                buf = ""
        if buf.strip():
            sentences.append(buf.strip())

        for sent in sentences:
            if not sent:
                continue
            if len(sent) > hard:
                # Hard-clamp an oversized single token on character count.
                if current:
                    flush()
                for i in range(0, len(sent), hard):
                    chunks.append(sent[i:i + hard])
                continue
            if len(current) + len(sent) + 1 > hard:
                flush()
            if not current:
                current = sent
            elif len(current) + len(sent) + 1 <= target:
                current = f"{current} {sent}"
            else:
                flush()
                current = sent
    flush()
    return chunks


def read_source(path: Path | None, inline: str | None, use_stdin: bool) -> str:
    if path is not None:
        return path.read_text(encoding="utf-8")
    if use_stdin:
        return sys.stdin.read()
    return inline or ""


def classify_source(text: str, config: dict) -> dict:
    """Route a one-piece source to short or long path without guarding the whole.

    ``long`` means the text exceeds the guard soft length limit and must be
    split internally before any guard call.
    """
    review_chars = config["input"]["review_chars"]
    long_text = len(text) > review_chars
    return {
        "mode": "long" if long_text else "short",
        "chars": len(text),
        "review_chars": review_chars,
        "reason": "exceeds soft length limit; split internally before guarding" if long_text
                  else "within single-call length limit",
    }


def build_plan(text: str, target: int, hard: int, guard_dir: Path) -> dict:
    sys.path.insert(0, str(guard_dir))
    from guard_common import EXIT_BY_VERDICT, load_config  # noqa: E402
    import input_guard  # noqa: E402

    config = load_config(guard_dir / "guard_config.json")
    routing = classify_source(text, config)
    # Split first; the full source never enters a single guard call.
    chunks = split_on_boundaries(text, target, hard)

    items = []
    groups = {"pass": [], "review": [], "block": []}
    for idx, chunk in enumerate(chunks, start=1):
        result = input_guard.check_input(chunk, config)
        items.append({
            "index": idx,
            "chars": result["char_count"],
            "verdict": result["verdict"],
            "findings": result["findings"],
        })
        groups.setdefault(result["verdict"], []).append(idx)

    if groups["block"]:
        final = "block"
    elif groups["review"]:
        final = "review"
    else:
        final = "pass"

    signals = detect_candidate_conflicts(chunks, groups["pass"])

    return {
        "verdict": final,
        "routing": routing,
        "stages": [
            "stage-1 map: summarize each pass chunk into a short digest (facts, figures, decisions).",
            "stage-2 reduce: merge ordered chunk digests into one consolidated digest; check candidate conflicts and keep differing values side by side.",
            "stage-3 final: produce the requested summary / elevation / critique from the consolidated digest; run the output guard on the final answer.",
        ],
        "source_chars": len(text),
        "chunk_count": len(chunks),
        "chunk_limits": {"target_chars": target, "hard_chars": hard},
        "groups": {k: len(v) for k, v in groups.items()},
        "chunks": items,
        "cross_chunk_signals": signals,
        "note": "Blocked chunks are not processed; review chunks are re-checked before summarization. "
                "Candidate conflicts are signals only; Reduce verifies against source and never picks a value silently. "
                "Chunk order must be preserved through every reduction stage.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Long-text plan builder")
    parser.add_argument("--file", help="Source text file")
    parser.add_argument("--text", help="Inline source text")
    parser.add_argument("--stdin", action="store_true", help="Read full source from stdin")
    parser.add_argument("--plan", help="Write plan JSON to this path")
    parser.add_argument("--chunk-chars", type=int, default=DEFAULT_TARGET_CHARS)
    parser.add_argument("--hard-chars", type=int, default=DEFAULT_HARD_CHARS)
    args = parser.parse_args()

    guard_dir = run_summarize_guard.locate_guard_dir()
    if not (guard_dir / "input_guard.py").exists():
        print(json.dumps({"verdict": "error", "error": "guard scripts not found"},
                         ensure_ascii=False, indent=2))
        return 1

    source_path = Path(args.file) if args.file else None
    try:
        text = read_source(source_path, args.text, args.stdin)
    except (OSError, UnicodeDecodeError) as exc:
        print(json.dumps({"verdict": "error", "error": str(exc)}, ensure_ascii=False, indent=2))
        return 1

    plan = build_plan(text, args.chunk_chars, args.hard_chars, guard_dir)
    payload = json.dumps(plan, ensure_ascii=False, indent=2)
    if args.plan:
        Path(args.plan).write_text(payload, encoding="utf-8")
    print(payload)

    from guard_common import EXIT_BY_VERDICT  # noqa: E402
    return EXIT_BY_VERDICT[plan["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
