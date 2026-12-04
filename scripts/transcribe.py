"""
M5の答案スキャン（PDF）をGeminiに書き起こさせ、cases.json の answer / explanation を埋めるスクリプト。
書き起こしは不足概念の判定とは別の呼び出しで行い、判定AIには従来どおりテキストを入力する
（M3と入力の形をそろえ、手書きの読み間違いと判定の誤りを切り分けるため）。

使い方:
    python scripts/transcribe.py                 # 全員（答案/P01.pdf〜）
    python scripts/transcribe.py --only P03 P06  # 一部だけやり直す
    python scripts/transcribe.py --overwrite     # cases.json の記入済みの欄も上書きする
    python scripts/transcribe.py --reuse         # APIを呼ばず、保存済みの書き起こしから cases.json を埋める

入出力（すべて 手法/M5/非公開/ の中。リポジトリには入らない）:
    答案/P01.pdf        1人分の答案（問1〜問4、各問2ページ）
    書き起こし/P01.json  Geminiの書き起こし（生の出力も含む）
    cases.json          answer / explanation を埋める（既定では空欄のケースだけ）
    書き起こし確認.md    原本と見比べて確認するための一覧（判読できない箇所・解答欄のずれのメモつき）

書き起こしたあとは、必ず原本と見比べて確認・修正すること。
"""

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from call_gemini import MODEL, ROOT, call_gemini  # noqa: E402

DATA = ROOT / "手法" / "M5" / "非公開"
QUESTIONS = ["問1", "問2", "問3", "問4"]

PROMPT = """\
あなたは手書き答案の書き起こし担当です。添付のPDFは、線形代数の問題セット（問1〜問4）に対する1人の学習者の答案のスキャンです。
各問は2ページで、1ページ目に印刷された問題文と「解答（途中式も書く）」欄、2ページ目に「問N 解答（続き）」欄と、ページ下部の枠で囲まれた「自己説明」欄があります。
答案の手書き部分を、以下のルールに従って忠実に書き起こしてください。

[問題（参考。印刷されている問題文は書き起こさない）]
{problems}

[書き起こしのルール]
1. 手書きで書かれた内容だけを書き起こす。印刷された問題文・見出しは含めない。
2. 書かれているとおりに書き起こす。誤りを直したり、省略を補ったり、要約したり、解釈や説明を加えたりしない。計算が誤っていてもそのまま書く。
3. 書かれている順序（上から下、左から右）を保ち、式や文の区切りごとに改行する。
4. プレーンテキストで書く。LaTeX記法は使わない。
   - 行列：[[1,2],[3,4]]（行ごと）　ベクトル：(1,2,3) または縦ベクトルなら [[1],[2],[3]]
   - 分数：a/b　累乗・添字：x^2、a_1　逆行列：A^{{-1}}　行列式：det A または |A|
   - λ、≠、→、⇔ などの記号はそのまま使う
   - 行基本変形の矢印やメモ（例：「②-①×2」）も書かれていれば残す
5. 線で消された部分は、元の位置に「（消した跡：〜）」として残す。消された内容が読めない場合は「（消した跡：判読不能）」とする。
6. 読めない文字・式は「（判読不能）」とし、その箇所を unclear に書く。推測で補わない。
7. 枠で囲まれた「自己説明」欄の中の文字は explanation に、それ以外（解答欄）の文字は answer に入れる。
8. 学習者が解答欄を取り違えている場合がある（例：問2の続きを問3のページに書いた、自己説明欄の外に自己説明を書いた）。
   ページの位置ではなく、書かれている内容（どの問題の計算・説明か）で、どの問の answer / explanation かを判断する。
   そのように判断した場合は、どのページのどこに書かれていたものをどの問に割り当てたかを placement_note に書く。answer や explanation の中には注記を書かない。
9. 解答欄に何も書かれていない場合、answer は「（無回答）」とする。自己説明欄に何も書かれていない場合、explanation は「（記入なし）」とする。

[出力形式]
JSONのみを出力する。キーは "問1"〜"問4" の4つで、それぞれ次の形にする。
{{
  "answer": "解答欄の書き起こし",
  "explanation": "自己説明欄の書き起こし",
  "pages": [その問の内容が書かれていたPDFのページ番号（1始まり）],
  "placement_note": "解答欄のずれ・割り当ての判断（なければ空文字）",
  "unclear": ["判読できなかった箇所の説明（なければ空のリスト）"]
}}
"""


_ITEM = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "explanation": {"type": "string"},
        "pages": {"type": "array", "items": {"type": "integer"}},
        "placement_note": {"type": "string"},
        "unclear": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["answer", "explanation", "pages", "placement_note", "unclear"],
}
SCHEMA = {"type": "object", "properties": {q: _ITEM for q in QUESTIONS}, "required": QUESTIONS}


def transcribe_one(client, pdf: Path, problems: str, model: str) -> tuple[dict, str]:
    from google.genai import types

    contents = [types.Part.from_bytes(data=pdf.read_bytes(), mime_type="application/pdf"),
                PROMPT.format(problems=problems)]
    config = types.GenerateContentConfig(response_mime_type="application/json", response_json_schema=SCHEMA)
    raw = call_gemini(client, contents, config=config, model=model)
    try:
        data = json.loads(raw)
        missing = [q for q in QUESTIONS if q not in data]
        if missing:
            raise ValueError(f"出力に {', '.join(missing)} がありません")
    except ValueError as e:  # 原因を調べられるよう生の出力を残す
        (DATA / "書き起こし" / f"{pdf.stem}_失敗.txt").write_text(raw or "", encoding="utf-8")
        raise ValueError(f"{e}（生の出力を 書き起こし/{pdf.stem}_失敗.txt に保存）") from e
    for q in QUESTIONS:
        for k in ("answer", "explanation"):
            if not str(data[q].get(k, "")).strip():
                data[q][k] = "（無回答）" if k == "answer" else "（記入なし）"
    return data, raw


def render_review(cases: list[dict], notes: dict[str, dict]) -> str:
    out = ["# 書き起こし確認", "",
           "原本（`答案/`）と見比べて、`cases.json` を直接修正する。確認したら「確認」欄に印をつける。", "",
           "| ケース | ページ | 解答欄のずれ | 判読できない箇所 | 確認 |", "|---|---|---|---|---|"]
    for c in cases:
        n = notes.get(c["case_id"])
        if n is None:
            continue
        out.append(f"| {c['case_id']} | {', '.join(map(str, n.get('pages', [])))} | {n.get('placement_note') or '―'} "
                   f"| {'；'.join(n.get('unclear', [])) or '―'} | |")
    for c in cases:
        if c["case_id"] not in notes:
            continue
        out += ["", f"## {c['case_id']}", "", "**解答**", "", "```", c["answer"], "```", "",
                "**自己説明**", "", "```", c["explanation"], "```"]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser(description="答案スキャンをGeminiで書き起こし、cases.json を埋める")
    ap.add_argument("--only", nargs="*", help="対象の協力者ID（例：P03 P06）。省略時は 答案/ のPDFすべて")
    ap.add_argument("--overwrite", action="store_true", help="記入済みの answer / explanation も上書きする")
    ap.add_argument("--reuse", action="store_true", help="APIを呼ばず、保存済みの 書き起こし/*.json から cases.json を埋める")
    ap.add_argument("--model", default=MODEL)
    args = ap.parse_args()

    client = None
    if not args.reuse:
        try:
            from dotenv import load_dotenv
            load_dotenv(ROOT / ".env")
        except ImportError:
            pass
        from google import genai
        client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

    cases_path = DATA / "cases.json"
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    problems = "\n\n".join(f"{q}\n{next(c['problem'] for c in cases if c['question'] == q)}" for q in QUESTIONS)
    pdfs = sorted((DATA / "答案").glob("P*.pdf"))
    if args.only:
        pdfs = [p for p in pdfs if p.stem in args.only]
    out_dir = DATA / "書き起こし"
    out_dir.mkdir(exist_ok=True)

    for i, pdf in enumerate(pdfs, 1):
        pid = pdf.stem
        saved = out_dir / f"{pid}.json"
        if args.reuse:
            if not saved.exists():
                print(f"[{i}/{len(pdfs)}] {pid}：保存済みの書き起こしがないので飛ばします", file=sys.stderr)
                continue
            data = json.loads(saved.read_text(encoding="utf-8"))["result"]
        else:
            print(f"[{i}/{len(pdfs)}] {pid} を書き起こし中...", file=sys.stderr)
            try:
                data, raw = transcribe_one(client, pdf, problems, args.model)
            except Exception as e:  # 1人失敗しても他は続ける
                print(f"  失敗: {e}", file=sys.stderr)
                continue
            saved.write_text(
                json.dumps({"model": args.model, "result": data, "raw_output": raw}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        targets = [c for c in cases if c["participant"] == pid]
        if len(targets) != len(QUESTIONS):
            sys.exit(f"エラー: cases.json で participant が {pid} のケースが{len(targets)}件です（{len(QUESTIONS)}件のはず）")
        for c in targets:
            t = data[c["question"]]
            for k in ("answer", "explanation"):
                if args.overwrite or not c[k].strip():
                    c[k] = t[k]
        cases_path.write_text(json.dumps(cases, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        notes = [f"{q}：{data[q]['placement_note']}" for q in QUESTIONS if data[q].get("placement_note")]
        if notes:
            print("  解答欄のずれ: " + " / ".join(notes), file=sys.stderr)

    # 確認用の一覧は、書き起こし済みの全員分から作り直す
    notes = {}
    for f in sorted(out_dir.glob("P*.json")):
        res = json.loads(f.read_text(encoding="utf-8"))["result"]
        for q in QUESTIONS:
            notes[f"{f.stem}-{q}"] = res[q]
    (DATA / "書き起こし確認.md").write_text(render_review(cases, notes), encoding="utf-8")
    print(f"cases.json と 書き起こし確認.md を更新しました（{DATA}）", file=sys.stderr)


if __name__ == "__main__":
    main()
