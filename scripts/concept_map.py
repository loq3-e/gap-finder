"""
AIの出力JSON（(a)不足概念・(b)根拠・(c)確信度・(d)内省質問）と概念IDのprerequisitesから、
学習者向けの概念マップ（HTML＋インラインSVG）を生成するスクリプト。M4用。

外部ライブラリ不要（標準ライブラリのみ）。

使い方（M3の生出力10件をまとめて変換）:
    python scripts/concept_map.py \
        --raw-dir 手法 --raw-pattern "M3実行結果_{case_id}_raw.txt" \
        --cases 手法/M3追加検証_自己説明なし/cases.json \
        --out-dir 手法/M4概念マップ

使い方（call_gemini.py の --out で保存した結果JSONから変換）:
    python scripts/concept_map.py --results 手法/M3実行結果.json \
        --cases 手法/M3追加検証_自己説明なし/cases.json --out-dir 手法/M4概念マップ

概念マップに載せる範囲:
    (a)の不足概念と、その前提概念を --depth 段さかのぼったもの（既定2段、0で全祖先）。
"""

import argparse
import html
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from call_gemini import load_valid_concept_ids, validate_output  # noqa: E402

CONCEPT_FILE = ROOT / "手法" / "概念ID.md"

CONF_LABEL = {"high": "高", "medium": "中", "low": "低"}

# ---- レイアウト定数 ----
NODE_W, NODE_H = 176, 58
GAP_X, GAP_Y = 28, 56
PAD = 24
CHARS_PER_LINE = 12


def load_concepts() -> dict[str, dict]:
    return {c["id"]: c for c in json.loads(CONCEPT_FILE.read_text(encoding="utf-8"))}


# ---------------------------------------------------------------- グラフ構築
def build_subgraph(concepts: dict, missing: list[str], depth: int) -> tuple[set[str], list[tuple[str, str]]]:
    """不足概念から前提方向に depth 段さかのぼったノード集合と、その中の辺(前提→概念)を返す"""
    nodes = set(missing)
    frontier = set(missing)
    level = 0
    while frontier and (depth == 0 or level < depth):
        nxt = set()
        for cid in frontier:
            for p in concepts[cid]["prerequisites"]:
                if p not in nodes:
                    nxt.add(p)
        nodes |= nxt
        frontier = nxt
        level += 1
    edges = [(p, c) for c in nodes for p in concepts[c]["prerequisites"] if p in nodes]
    return nodes, sorted(edges)


def layout(nodes: set[str], edges: list[tuple[str, str]]) -> dict[str, tuple[float, float]]:
    """最長路で層を決め（基礎ほど上）、重心法で層内の順序を整える"""
    preds = {n: [p for p, c in edges if c == n] for n in nodes}
    layer: dict[str, int] = {}

    def lv(n):
        if n not in layer:
            layer[n] = 0 if not preds[n] else 1 + max(lv(p) for p in preds[n])
        return layer[n]

    for n in nodes:
        lv(n)
    n_layers = max(layer.values()) + 1
    rows = [sorted(n for n in nodes if layer[n] == i) for i in range(n_layers)]

    # 重心法（上→下を2往復）
    succs = {n: [c for p, c in edges if p == n] for n in nodes}
    for _ in range(2):
        for i in range(1, n_layers):
            pos = {n: k for k, n in enumerate(rows[i - 1])}
            rows[i].sort(key=lambda n: (sum(pos[p] for p in preds[n] if p in pos) / max(1, len([p for p in preds[n] if p in pos]))) if any(p in pos for p in preds[n]) else 1e9)
        for i in range(n_layers - 2, -1, -1):
            pos = {n: k for k, n in enumerate(rows[i + 1])}
            rows[i].sort(key=lambda n: (sum(pos[c] for c in succs[n] if c in pos) / max(1, len([c for c in succs[n] if c in pos]))) if any(c in pos for c in succs[n]) else 1e9)

    width = max(len(r) for r in rows)
    coords = {}
    for i, r in enumerate(rows):
        offset = (width - len(r)) * (NODE_W + GAP_X) / 2
        for k, n in enumerate(r):
            coords[n] = (PAD + offset + k * (NODE_W + GAP_X), PAD + i * (NODE_H + GAP_Y))
    return coords


def wrap(text: str, n: int = CHARS_PER_LINE) -> list[str]:
    """全角1・半角0.55として幅で折り返す。英数字の連続は途中で切らない"""
    tokens, buf = [], ""
    for ch in text:
        if ch.isascii() and ch.isalnum():
            buf += ch
        else:
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
    if buf:
        tokens.append(buf)
    width = lambda s: sum(0.55 if c.isascii() else 1 for c in s)  # noqa: E731
    lines, cur = [], ""
    for t in tokens:
        if cur and width(cur + t) > n and t not in "）)」、。・":  # 行頭禁則
            lines.append(cur)
            cur = ""
        cur += t
    if cur:
        lines.append(cur)
    if len(lines) > 2:
        lines = [lines[0], lines[1][:-1] + "…"]
    return lines


def render_svg(concepts: dict, nodes: set[str], edges, missing: list[str]) -> str:
    coords = layout(nodes, edges)
    w = max(x for x, _ in coords.values()) + NODE_W + PAD
    h = max(y for _, y in coords.values()) + NODE_H + PAD
    out = [f'<svg viewBox="0 0 {w:.0f} {h:.0f}" width="{w:.0f}" role="img" aria-label="概念マップ">',
           '<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">'
           '<path d="M0,0 L10,5 L0,10 z" fill="var(--edge)"/></marker></defs>']
    for p, c in edges:
        x1, y1 = coords[p]
        x2, y2 = coords[c]
        sx, sy, ex, ey = x1 + NODE_W / 2, y1 + NODE_H, x2 + NODE_W / 2, y2
        my = (sy + ey) / 2
        hot = " hot" if c in missing else ""
        out.append(f'<path class="edge{hot}" d="M{sx:.0f},{sy:.0f} C{sx:.0f},{my:.0f} {ex:.0f},{my:.0f} {ex:.0f},{ey - 2:.0f}" marker-end="url(#arr)"/>')
    for n in sorted(nodes):
        x, y = coords[n]
        c = concepts[n]
        cls = "node missing" if n in missing else "node prereq"
        lines = wrap(c["name"])
        out.append(f'<g class="{cls}" data-id="{n}" transform="translate({x:.0f},{y:.0f})">')
        out.append(f'<title>{html.escape(c["name"])}（{n}）\n{html.escape(c["definition"])}</title>')
        out.append(f'<rect width="{NODE_W}" height="{NODE_H}" rx="10"/>')
        ty = 22 if len(lines) == 1 else 16
        for i, line in enumerate(lines):
            out.append(f'<text class="nm" x="{NODE_W / 2}" y="{ty + i * 16}">{html.escape(line)}</text>')
        out.append(f'<text class="id" x="{NODE_W / 2}" y="{NODE_H - 8}">{n}</text>')
        out.append("</g>")
    out.append("</svg>")
    return "\n".join(out)


# ---------------------------------------------------------------- HTML
CSS = """
:root{--bg:#f7f7f5;--card:#fff;--fg:#1f2328;--muted:#656d76;--line:#d8dadd;--edge:#9aa1a9;
--miss:#c2410c;--miss-bg:#fff1e8;--pre-bg:#f1f3f5;--q:#1d4ed8;--q-bg:#eef3ff;
--hi:#b91c1c;--md:#b45309;--lo:#4b5563}
@media (prefers-color-scheme:dark){:root{--bg:#15171a;--card:#1e2125;--fg:#e6e8eb;--muted:#9aa1a9;--line:#33383e;--edge:#6b737c;
--miss:#fb923c;--miss-bg:#3a2416;--pre-bg:#262a2f;--q:#93b4ff;--q-bg:#1c2540;--hi:#f87171;--md:#fbbf24;--lo:#9ca3af}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 system-ui,-apple-system,"Hiragino Sans","Noto Sans JP",sans-serif}
main{max-width:1000px;margin:0 auto;padding:24px 16px 48px}
h1{font-size:20px;margin:0 0 4px}.sub{color:var(--muted);font-size:13px;margin:0 0 20px}
section{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin:0 0 16px}
h2{font-size:15px;margin:0 0 10px;display:flex;align-items:center;gap:8px}
.tag{font-size:11px;font-weight:600;border-radius:4px;padding:1px 6px;color:#fff}
.tag.a{background:var(--miss)}.tag.b{background:var(--muted)}.tag.c{background:var(--md)}.tag.d{background:var(--q)}
.map{overflow-x:auto}.map svg{display:block;margin:0 auto;max-width:100%;height:auto}
.edge{fill:none;stroke:var(--edge);stroke-width:1.4}.edge.hot{stroke:var(--miss);stroke-width:2}
.node rect{stroke-width:1.5}.node text{text-anchor:middle;fill:var(--fg)}
.node .nm{font-size:13px;font-weight:600}.node .id{font-size:10.5px;fill:var(--muted)}
.node.missing rect{fill:var(--miss-bg);stroke:var(--miss);stroke-width:2.5}
.node.prereq rect{fill:var(--pre-bg);stroke:var(--line)}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:12.5px;color:var(--muted);margin-top:10px}
.legend i{display:inline-block;width:14px;height:10px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.lg-m{background:var(--miss-bg);border:2px solid var(--miss)}.lg-p{background:var(--pre-bg);border:1px solid var(--line)}
ul.concepts{margin:0;padding-left:18px}ul.concepts li{margin:4px 0}.def{color:var(--muted);font-size:13.5px}
.conf{display:inline-flex;align-items:center;gap:10px}.meter{display:inline-flex;gap:3px}
.meter span{width:22px;height:8px;border-radius:2px;background:var(--line)}
.conf.high .meter span{background:var(--hi)}.conf.medium .meter span:nth-child(-n+2){background:var(--md)}.conf.low .meter span:first-child{background:var(--lo)}
.conf b{font-size:16px}.conf.high b{color:var(--hi)}.conf.medium b{color:var(--md)}.conf.low b{color:var(--lo)}
.question{background:var(--q-bg);border-left:4px solid var(--q);border-radius:6px;padding:10px 14px;margin:0}
.empty{color:var(--muted);text-align:center;padding:24px 0}
details summary{cursor:pointer;color:var(--muted);font-size:13.5px}pre{white-space:pre-wrap;margin:6px 0 0;font:13px/1.6 ui-monospace,Menlo,monospace}
dl{margin:8px 0 0}dt{font-weight:600;font-size:13px;margin-top:8px}dd{margin:2px 0 0}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{border-bottom:1px solid var(--line);padding:8px;text-align:left}
a{color:var(--q)}
"""


def page(title: str, body: str) -> str:
    return (f'<!doctype html><html lang="ja"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{html.escape(title)}</title><style>{CSS}</style></head>'
            f'<body><main>{body}</main></body></html>')


def render_case(case_id: str, data: dict, concepts: dict, depth: int, case_input: dict | None) -> str:
    missing = [item["id"] for item in data["a"]]
    esc = html.escape

    # (a) 概念マップ
    if missing:
        nodes, edges = build_subgraph(concepts, missing, depth)
        svg = render_svg(concepts, nodes, edges, missing)
        lst = "".join(f'<li><b>{esc(concepts[m]["name"])}</b>（{m}）<div class="def">{esc(concepts[m]["definition"])}</div></li>' for m in missing)
        sec_a = (f'<section id="a"><h2><span class="tag a">a</span>見直したい概念</h2>'
                 f'<div class="map">{svg}</div>'
                 f'<div class="legend"><span><i class="lg-m"></i>見直したい概念</span>'
                 f'<span><i class="lg-p"></i>その前提となる概念</span><span>矢印：前提 → 発展</span></div>'
                 f'<ul class="concepts" style="margin-top:12px">{lst}</ul></section>')
    else:
        sec_a = ('<section id="a"><h2><span class="tag a">a</span>見直したい概念</h2>'
                 '<p class="empty">今回の解答からは、見直しが必要な概念は見つかりませんでした。</p></section>')

    sec_b = f'<section id="b"><h2><span class="tag b">b</span>そう判断した理由</h2><p style="margin:0">{esc(data["b"])}</p></section>'
    c = data["c"]
    sec_c = (f'<section id="c"><h2><span class="tag c">c</span>AIの確信度</h2>'
             f'<div class="conf {c}"><span class="meter"><span></span><span></span><span></span></span>'
             f'<b>{CONF_LABEL[c]}</b><span class="def">（{c}）</span></div></section>')
    sec_d = f'<section id="d"><h2><span class="tag d">d</span>考えてみよう</h2><p class="question">{esc(data["d"])}</p></section>'

    inp = ""
    if case_input:
        inp = (f'<section><details><summary>入力（問題・解答・自己説明）を表示</summary><dl>'
               f'<dt>問題</dt><dd><pre>{esc(case_input.get("problem", ""))}</pre></dd>'
               f'<dt>解答</dt><dd><pre>{esc(case_input.get("answer", ""))}</pre></dd>'
               f'<dt>自己説明</dt><dd><pre>{esc(case_input.get("explanation", ""))}</pre></dd>'
               f'</dl></details></section>')

    body = (f'<h1>{esc(case_id)} の概念マップ</h1><p class="sub"><a href="index.html">一覧へ戻る</a></p>'
            f'{sec_a}{sec_b}{sec_c}{sec_d}{inp}')
    return page(f"{case_id} 概念マップ", body)


def check_display(page_html: str, data: dict) -> list[str]:
    """表示要素の欠損チェック（M4達成基準：表示要素の欠損0件）"""
    errs = []
    for key in ("a", "b", "c", "d"):
        if f'id="{key}"' not in page_html:
            errs.append(f"({key})のセクションがない")
    for item in data["a"]:
        if f'data-id="{item["id"]}"' not in page_html:
            errs.append(f"不足概念 {item['id']} がマップに描画されていない")
    if not data["b"].strip():
        errs.append("(b)が空")
    if not data["d"].strip():
        errs.append("(d)が空")
    return errs


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="AI出力JSONから概念マップHTMLを生成する（M4）")
    ap.add_argument("--raw-dir", type=Path, help="AIの生出力ファイルがあるディレクトリ")
    ap.add_argument("--raw-pattern", default="M3実行結果_{case_id}_raw.txt", help="生出力のファイル名パターン")
    ap.add_argument("--results", type=Path, help="call_gemini.py の --out で保存した結果JSON")
    ap.add_argument("--cases", type=Path, help="ケース入力JSON（case_id, problem, answer, explanation）")
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--depth", type=int, default=2, help="前提概念をさかのぼる段数（0で全祖先）")
    args = ap.parse_args()

    concepts = load_concepts()
    valid_ids = load_valid_concept_ids()
    cases = {c["case_id"]: c for c in json.loads(args.cases.read_text(encoding="utf-8"))} if args.cases else {}

    # (case_id, 生テキスト) を集める
    items: list[tuple[str, str]] = []
    if args.results:
        # 同じケースを複数回実行した結果（--repeat）の場合は、多数決の(a)と同じ(a)を出した試行を代表として使う
        from evaluate import load_results, predicted_set  # noqa: E402
        for cid, trials in load_results(args.results).items():
            sets = [predicted_set(t) for t in trials]
            valid = [s for s in sets if s is not None]
            rep = trials[0]
            if valid:
                counts = {}
                for s in valid:
                    for c in s:
                        counts[c] = counts.get(c, 0) + 1
                majority = frozenset(c for c, k in counts.items() if k > len(valid) / 2)
                rep = next((t for t, s in zip(trials, sets) if s == majority),
                           next(t for t, s in zip(trials, sets) if s is not None))
            items.append((cid, rep["raw_output"]))
    elif args.raw_dir:
        if not cases:
            ap.error("--raw-dir を使う場合は --cases でケース一覧を指定してください")
        for cid in cases:
            f = args.raw_dir / args.raw_pattern.format(case_id=cid)
            items.append((cid, f.read_text(encoding="utf-8") if f.exists() else ""))
    else:
        ap.error("--results か --raw-dir を指定してください")

    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary = []
    for cid, raw in items:
        row = {"case_id": cid, "generated": False, "errors": []}
        data, errs = validate_output(raw, valid_ids) if raw else (None, ["生出力ファイルなし"])
        if data is None or errs:
            row["errors"] = errs
        else:
            html_text = render_case(cid, data, concepts, args.depth, cases.get(cid))
            (args.out_dir / f"{cid}.html").write_text(html_text, encoding="utf-8")
            row["generated"] = True
            row["errors"] = check_display(html_text, data)
            row["missing"] = [i["id"] for i in data["a"]]
            row["confidence"] = data["c"]
        summary.append(row)

    # 一覧ページ
    rows = "".join(
        f'<tr><td>{"<a href=%s>%s</a>" % (html.escape(r["case_id"] + ".html"), html.escape(r["case_id"])) if r["generated"] else html.escape(r["case_id"])}</td>'
        f'<td>{", ".join(r.get("missing", [])) or "—"}</td><td>{r.get("confidence", "—")}</td>'
        f'<td>{"OK" if r["generated"] and not r["errors"] else html.escape("; ".join(r["errors"]))}</td></tr>'
        for r in summary)
    (args.out_dir / "index.html").write_text(page("概念マップ一覧", (
        '<h1>概念マップ一覧</h1><p class="sub">AI出力(a)〜(d)と概念IDの前提関係から自動生成</p>'
        f'<section><table><tr><th>ケース</th><th>不足概念(a)</th><th>確信度(c)</th><th>チェック</th></tr>{rows}</table></section>')),
        encoding="utf-8")

    n = len(summary)
    gen = sum(r["generated"] for r in summary)
    ok = sum(r["generated"] and not r["errors"] for r in summary)
    for r in summary:
        status = "OK" if r["generated"] and not r["errors"] else "NG: " + "; ".join(r["errors"])
        print(f"{r['case_id']}: {status}")
    print(f"\n生成成功率: {gen}/{n}　表示要素の欠損なし: {ok}/{n}")
    print(f"出力先: {args.out_dir / 'index.html'}")
    (args.out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    sys.exit(0 if ok == n else 1)


if __name__ == "__main__":
    main()
