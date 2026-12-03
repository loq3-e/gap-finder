"""
call_gemini.py の結果（同じケースを複数回実行したもの）を多数決で集計し、想定ラベルと照合するスクリプト。

使い方:
    python scripts/call_gemini.py --cases-file cases.json --out 結果.json --repeat 3
    python scripts/evaluate.py --results 結果.json --cases cases.json --out-md 評価.md

    # 章・パターン別に集計する（cases.json の各ケースに "chapter", "pattern" などのキーを入れておく）
    python scripts/evaluate.py --results 結果.json --cases cases.json --group-by chapter pattern

ケースJSONで使うキー:
    case_id            ケースID（必須）
    expected_concepts  想定ラベル（必須。概念IDのリスト。[] は「不足概念なし」が正解）
    expected_mode      "exact"（既定）：多数決の(a)が想定ラベルと完全一致で一致（余分・不足があれば不一致）
                       "any"          ：多数決の(a)が空でなく、すべて想定ラベルの候補に含まれていれば一致（曖昧ケース用）
    その他のキー        --group-by で集計の軸に使える（例：chapter, pattern, explanation_type）

多数決のルール:
    スキーマ検証に通った試行だけを数える。各概念IDについて、有効な試行の過半数（半数より多く）で
    (a)に出力されたものを「多数決の(a)」とする。3回実行なら2回以上出た概念。
    確信度(c)は最も多かった値（同数なら併記）。

結果JSONの試行番号:
    "trial" キーがあればそれを使う。なければ case_id 末尾の「_試行N」から読み取る（2026-11-20の揺れ確認の形式）。
"""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path


def load_results(path: Path) -> dict[str, list[dict]]:
    """case_id ごとに試行の結果をまとめる"""
    by_case = defaultdict(list)
    for r in json.loads(path.read_text(encoding="utf-8")):
        cid, trial = r["case_id"], r.get("trial")
        m = re.match(r"^(.*)_試行(\d+)$", cid)
        if m and trial is None:
            cid, trial = m.group(1), int(m.group(2))
        by_case[cid].append({**r, "case_id": cid, "trial": trial or 1})
    return by_case


def predicted_set(r: dict) -> frozenset[str] | None:
    """スキーマ検証に通った試行の(a)の集合。通らなかった試行は None"""
    if r.get("parsed") is None or r.get("schema_errors"):
        return None
    return frozenset(item["id"] for item in r["parsed"].get("a", []))


def is_match(pred: frozenset[str], expected: set[str], mode: str) -> bool:
    if mode == "any":
        return bool(pred) and pred <= expected
    return pred == expected


def evaluate_case(case: dict, trials: list[dict]) -> dict:
    expected = set(case.get("expected_concepts", []))
    mode = case.get("expected_mode", "exact")
    sets = [predicted_set(t) for t in trials]
    valid = [s for s in sets if s is not None]
    n = len(valid)

    counts = Counter(cid for s in valid for cid in s)
    majority = frozenset(cid for cid, k in counts.items() if k > n / 2)
    confs = Counter(t["parsed"]["c"] for t, s in zip(trials, sets) if s is not None)
    top = max(confs.values()) if confs else 0
    set_counts = Counter(valid)
    modal_set, modal_k = set_counts.most_common(1)[0] if valid else (frozenset(), 0)

    return {
        "case_id": case["case_id"],
        "expected": sorted(expected),
        "expected_mode": mode,
        "n_trials": len(trials),
        "n_valid": n,
        "schema_errors": len(trials) - n,
        "majority": sorted(majority),
        "match": is_match(majority, expected, mode) if n else False,
        "trial_match_rate": (sum(is_match(s, expected, mode) for s in valid) / n) if n else 0.0,
        "concept_counts": dict(sorted(counts.items(), key=lambda kv: -kv[1])),
        "agreement": f"{modal_k}/{n}",  # 最も多かった(a)の組み合わせが何回出たか
        "modal_set": sorted(modal_set),
        "confidence": sorted(c for c, k in confs.items() if k == top),
        "confidence_counts": dict(confs),
        "extra": sorted(majority - expected) if mode == "exact" else [],
        "missing": sorted(expected - majority) if mode == "exact" else [],
        **{k: v for k, v in case.items() if k not in ("case_id", "problem", "answer", "explanation", "expected_concepts", "expected_mode")},
    }


def fmt_counts(d: dict, n: int) -> str:
    return "、".join(f"{k} {v}/{n}" for k, v in d.items()) or "なし"


def summarize(rows: list[dict]) -> tuple[int, int, float]:
    k = sum(r["match"] for r in rows)
    rate = sum(r["trial_match_rate"] for r in rows) / len(rows) if rows else 0.0
    return k, len(rows), rate


def render_md(rows: list[dict], group_by: list[str]) -> str:
    k, n, rate = summarize(rows)
    errs = sum(r["schema_errors"] for r in rows)
    total = sum(r["n_trials"] for r in rows)
    out = ["# 多数決評価の結果", "",
           f"- **一致率（多数決）：{k}/{n}（{k / n * 100:.0f}%）**" if n else "- ケースなし",
           f"- 一致した試行の割合（ケース平均）：{rate * 100:.0f}%",
           f"- スキーマエラー：{errs}/{total}試行", "",
           "| ケース | 想定(a) | 多数決の(a) | 判定 | 各概念の出現回数 | 一致した試行 | 確信度 |",
           "|---|---|---|---|---|---|---|"]
    for r in rows:
        exp = (" or ".join(r["expected"]) if r["expected_mode"] == "any" else ", ".join(r["expected"])) or "（なし）"
        maj = ", ".join(r["majority"]) or "（なし）"
        verdict = "一致" if r["match"] else ("不一致（余分：" + ", ".join(r["extra"]) + "）" if r["extra"] and not r["missing"]
                                           else "不一致（不足：" + ", ".join(r["missing"]) + "）" if r["missing"] and not r["extra"]
                                           else "不一致")
        out.append(f"| {r['case_id']} | {exp} | {maj} | {verdict} | {fmt_counts(r['concept_counts'], r['n_valid'])} "
                   f"| {round(r['trial_match_rate'] * r['n_valid'])}/{r['n_valid']} | {fmt_counts(r['confidence_counts'], r['n_valid'])} |")

    for key in group_by:
        groups = defaultdict(list)
        for r in rows:
            groups[str(r.get(key, "（未設定）"))].append(r)
        out += ["", f"## {key}別", "", f"| {key} | 一致率（多数決） | 一致した試行の割合 |", "|---|---|---|"]
        for g, rs in groups.items():
            gk, gn, grate = summarize(rs)
            out.append(f"| {g} | {gk}/{gn}（{gk / gn * 100:.0f}%） | {grate * 100:.0f}% |")
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description="複数回実行の結果を多数決で集計し、想定ラベルと照合する")
    ap.add_argument("--results", type=Path, nargs="+", required=True, help="call_gemini.py の結果JSON（複数可）")
    ap.add_argument("--cases", type=Path, required=True, help="ケースJSON（expected_concepts を含む）")
    ap.add_argument("--group-by", nargs="*", default=[], help="集計の軸にするケースJSONのキー")
    ap.add_argument("--out-md", type=Path, help="結果をMarkdownで保存する")
    ap.add_argument("--out-json", type=Path, help="結果をJSONで保存する")
    args = ap.parse_args()

    cases = {c["case_id"]: c for c in json.loads(args.cases.read_text(encoding="utf-8"))}
    # expected_concepts がないと [] （不足概念なしが正解）として扱われてしまうので、未記入なら止める
    unlabeled = [cid for cid, c in cases.items() if "expected_concepts" not in c]
    if unlabeled:
        sys.exit(f"エラー: expected_concepts（想定ラベル）がないケースがあります: {', '.join(unlabeled)}。"
                 "不足概念なしが正解なら [] と書いてください。")
    by_case = defaultdict(list)
    for p in args.results:
        for cid, trials in load_results(p).items():
            by_case[cid].extend(trials)

    unknown = sorted(set(by_case) - set(cases))
    if unknown:
        print(f"警告: ケースJSONにないケースを無視します: {', '.join(unknown)}", file=sys.stderr)
    rows = [evaluate_case(cases[cid], by_case[cid]) for cid in cases if cid in by_case]
    not_run = [cid for cid in cases if cid not in by_case]
    if not_run:
        print(f"警告: 結果のないケース: {', '.join(not_run)}", file=sys.stderr)

    md = render_md(rows, args.group_by)
    print(md)
    if args.out_md:
        args.out_md.write_text(md, encoding="utf-8")
    if args.out_json:
        args.out_json.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
