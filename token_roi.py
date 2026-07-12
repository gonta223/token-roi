#!/usr/bin/env python3
"""
token-roi — 消費トークン(=円コスト)に対する利益率・成果効率を計るCLI

3つの問いに答える:
  1) いくら使った?   cost  : トークン量 + モデル → コスト(USD/円)
  2) 儲かってる?     roi   : コスト + 売上 → 利益・ROI%・損益分岐
  3) 効率いい?       yield : トークン → 成果1件あたりのトークン/単価

batch / yield-batch でJSONL・CSVログを一括集計(足を引っ張る施策が上に来る)。
標準ライブラリのみ・依存ゼロ。単価は pricing.json で差し替え可能。

単価の探索順: --pricing > $TOKEN_ROI_PRICING > スクリプト隣のpricing.json > 内蔵デフォルト
"""
from __future__ import annotations

__version__ = "1.0.0"

import argparse
import csv
import json
import os
import sys
import unicodedata
from pathlib import Path

HERE = Path(__file__).resolve().parent

# USD per 1M tokens。2026-07時点の公式値(Claude)。cache_*は省略時に自動導出:
#   cache_read = in x 0.1 / cache_write_5m = in x 1.25 / cache_write_1h = in x 2.0
DEFAULT_PRICING = {
    "usd_jpy_default": 155,
    "models": {
        "claude-fable-5":    {"in": 10.0, "out": 50.0, "note": "Fable 5 / 1M context"},
        "claude-opus-4-8":   {"in": 5.0,  "out": 25.0, "note": "Opus 4.8 / 1M context"},
        "claude-opus-4-7":   {"in": 5.0,  "out": 25.0, "note": "Opus 4.7"},
        "claude-sonnet-5":   {"in": 3.0,  "out": 15.0, "note": "Sonnet 5 (通常価格。〜2026-08-31はintro $2/$10)"},
        "claude-sonnet-4-6": {"in": 3.0,  "out": 15.0, "note": "Sonnet 4.6"},
        "claude-haiku-4-5":  {"in": 1.0,  "out": 5.0,  "note": "Haiku 4.5 / 200K context"},
        "claude-opus-4-6":   {"in": 5.0,  "out": 25.0, "note": "Opus 4.6"},
        "claude-opus-4-5":   {"in": 5.0,  "out": 25.0, "note": "Opus 4.5 (legacy)"},
        "claude-sonnet-4-5": {"in": 3.0,  "out": 15.0, "note": "Sonnet 4.5 (legacy)"},
        "gpt-5.2":           {"in": 5.0,  "out": 15.0, "note": "想定値", "unverified": True},
        "gpt-5.2-codex":     {"in": 5.0,  "out": 15.0, "note": "想定値", "unverified": True},
    },
    "flat_services": {
        "x-api-read":     {"unit": "URL/read",   "usd": 0.005},
        "x-api-post-url": {"unit": "URL付き投稿", "usd": 0.20},
    },
}


# ---------- 単価テーブル ----------
def load_pricing(path_arg: str | None = None) -> tuple[dict, str]:
    """pricingと読み込み元の説明を返す"""
    candidates = []
    if path_arg:
        candidates.append((Path(path_arg), f"--pricing {path_arg}"))
    if os.environ.get("TOKEN_ROI_PRICING"):
        p = os.environ["TOKEN_ROI_PRICING"]
        candidates.append((Path(p), f"$TOKEN_ROI_PRICING ({p})"))
    candidates.append((HERE / "pricing.json", str(HERE / "pricing.json")))

    for path, label in candidates:
        if path.exists():
            with open(path, encoding="utf-8") as f:
                return json.load(f), label
        if path_arg and label.startswith("--pricing"):
            raise SystemExit(f"[error] pricingファイルなし: {path}")
    return DEFAULT_PRICING, "内蔵デフォルト"


def model_rates(pricing: dict, model: str) -> dict:
    """モデルの単価(キャッシュ料金は省略時に自動導出)。部分一致も許す。"""
    models = pricing["models"]
    if model not in models:
        # 前方一致(日付サフィックス付きID対応: claude-haiku-4-5-20251001等) → 部分一致
        hits = [k for k in models if model.lower().startswith(k.lower())]
        if not hits:
            hits = [k for k in models if model.lower() in k.lower()]
        if len(hits) == 1:
            model = hits[0]
        elif len(hits) > 1:
            raise SystemExit(f"[error] '{model}' は曖昧です。候補: {', '.join(hits)}")
        else:
            raise SystemExit(
                f"[error] 未知のモデル: {model}\n  使えるモデル: {', '.join(models)}")
    m = dict(models[model])
    m.setdefault("cache_read", round(m["in"] * 0.1, 4))
    m.setdefault("cache_write_5m", round(m["in"] * 1.25, 4))
    m.setdefault("cache_write_1h", round(m["in"] * 2.0, 4))
    m["_resolved"] = model
    return m


def token_cost_usd(pricing: dict, model: str, in_tok: int = 0, out_tok: int = 0,
                   cache_read: int = 0, cache_write: int = 0,
                   cache_ttl: str = "5m",
                   cache_write_5m: int = 0, cache_write_1h: int = 0) -> float:
    m = model_rates(pricing, model)
    # cache_write(+ttl) は後方互換の別名。TTL別の明示指定と併用可
    if cache_ttl == "1h":
        cache_write_1h += cache_write
    else:
        cache_write_5m += cache_write
    return (in_tok / 1e6 * m["in"] + out_tok / 1e6 * m["out"]
            + cache_read / 1e6 * m["cache_read"]
            + cache_write_5m / 1e6 * m["cache_write_5m"]
            + cache_write_1h / 1e6 * m["cache_write_1h"])


# ---------- 表示ユーティリティ ----------
def yen(x: float) -> str:
    return f"¥{x:,.0f}"


def disp_width(s: str) -> int:
    """全角=2, 半角=1 の表示幅"""
    return sum(2 if unicodedata.east_asian_width(c) in "FW" else 1 for c in s)


def pad(s: str, width: int, right: bool = False) -> str:
    gap = " " * max(0, width - disp_width(s))
    return gap + s if right else s + gap


def clip(s: str, width: int) -> str:
    if disp_width(s) <= width:
        return s
    out, w = "", 0
    for c in s:
        cw = 2 if unicodedata.east_asian_width(c) in "FW" else 1
        if w + cw > width - 1:
            return out + "…"
        out += c
        w += cw
    return out


def render_table(headers: list, rows: list, right_cols: set) -> str:
    """East Asian Width対応のテーブル描画"""
    table = [headers] + rows
    widths = [max(disp_width(str(r[i])) for r in table) for i in range(len(headers))]
    lines = []
    for ri, row in enumerate(table):
        cells = [pad(str(c), widths[i], right=(i in right_cols and ri > 0))
                 for i, c in enumerate(row)]
        lines.append("  ".join(cells).rstrip())
        if ri == 0:
            lines.append("-" * (sum(widths) + 2 * (len(widths) - 1)))
    return "\n".join(lines)


def fmt_pct(x: float) -> str:
    return "∞" if x == float("inf") else f"{x:+,.1f}%"


def emit(payload: dict, as_json: bool):
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return True
    return False


# ---------- cost ----------
def cmd_cost(args, pricing):
    rate = args.jpy or pricing.get("usd_jpy_default", 155)
    m = model_rates(pricing, args.model)
    usd = token_cost_usd(pricing, args.model, args.input, args.output,
                         args.cache_read, args.cache_write, args.cache_ttl)
    result = {
        "model": m["_resolved"], "input": args.input, "output": args.output,
        "cache_read": args.cache_read, "cache_write": args.cache_write,
        "usd_jpy": rate, "cost_usd": round(usd, 6), "cost_jpy": round(usd * rate, 2),
    }
    if emit(result, args.json):
        return result
    print(f"モデル          : {m['_resolved']}")
    print(f"入力トークン    : {args.input:,}")
    print(f"出力トークン    : {args.output:,}")
    if args.cache_read or args.cache_write:
        print(f"キャッシュread  : {args.cache_read:,}")
        print(f"キャッシュwrite : {args.cache_write:,} (TTL {args.cache_ttl})")
    print(f"為替(USD/JPY)   : {rate}")
    print("-" * 34)
    print(f"コスト(USD)     : ${usd:,.4f}")
    print(f"コスト(円)      : {yen(usd * rate)}")
    if m.get("unverified"):
        print("⚠️  このモデルの単価は未確認の想定値です。実請求と突き合わせてください。")
    return result


# ---------- roi ----------
def _resolve_cost(pricing, args, rate):
    """(コスト円, 由来の説明) を返す"""
    if args.cost is not None:
        cost = args.cost + args.other
        src = "明示指定" + (f" + その他{yen(args.other)}" if args.other else "")
        return cost, src
    if args.model:
        usd = token_cost_usd(pricing, args.model, args.input, args.output,
                             getattr(args, "cache_read", 0),
                             getattr(args, "cache_write", 0),
                             getattr(args, "cache_ttl", "5m"))
        src = f"{args.model} のトークン換算"
        if args.other:
            src += f" + その他{yen(args.other)}"
        return usd * rate + args.other, src
    return None, None


def cmd_roi(args, pricing):
    rate = args.jpy or pricing.get("usd_jpy_default", 155)
    cost_jpy, cost_src = _resolve_cost(pricing, args, rate)
    if cost_jpy is None:
        raise SystemExit("[error] --cost か --model のどちらかを指定してください")

    revenue = args.revenue
    profit = revenue - cost_jpy
    roi = (profit / cost_jpy * 100) if cost_jpy else float("inf")
    multiple = (revenue / cost_jpy) if cost_jpy else float("inf")
    label = args.label or "(無名の施策)"

    result = {"label": label, "cost_jpy": round(cost_jpy, 2), "revenue_jpy": revenue,
              "profit_jpy": round(profit, 2),
              "roi_pct": None if roi == float("inf") else round(roi, 2),
              "multiple": None if multiple == float("inf") else round(multiple, 2),
              "breakeven_jpy": round(cost_jpy, 2)}
    if emit(result, args.json):
        return result

    print(f"施策          : {label}")
    print(f"コスト        : {yen(cost_jpy)}   ({cost_src})")
    print(f"売上/成果     : {yen(revenue)}")
    print("-" * 44)
    print(f"利益          : {yen(profit)}")
    print(f"ROI           : {fmt_pct(roi)}")
    m_s = "∞" if multiple == float("inf") else f"{multiple:,.1f}x"
    print(f"投下回収倍率  : {m_s}  (売上 ÷ コスト)")
    print(f"損益分岐売上  : {yen(cost_jpy)}  (これを超えれば黒字)")
    if profit < 0:
        print(f"🔴 赤字。あと {yen(-profit)} の売上でトントン。")
    elif cost_jpy:
        print(f"🟢 黒字。コスト1円あたり {profit / cost_jpy:,.2f}円の利益。")
    return result


# ---------- batch ----------
def _rows_from_file(path: Path):
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".csv":
        yield from csv.DictReader(text.splitlines())
    else:
        for i, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as e:
                raise SystemExit(f"[error] {path.name} {i}行目のJSONが不正: {e}")


def _row_cost(row: dict, pricing: dict, rate: float):
    other = float(row.get("other", 0) or 0)
    if row.get("cost") not in (None, "", "0", 0):
        return float(row["cost"]) + other
    if row.get("model"):
        usd = token_cost_usd(
            pricing, row["model"],
            int(float(row.get("input", 0) or 0)),
            int(float(row.get("output", 0) or 0)),
            int(float(row.get("cache_read", 0) or 0)),
            int(float(row.get("cache_write", 0) or 0)),
            str(row.get("cache_ttl", "5m") or "5m"),
            int(float(row.get("cache_write_5m", 0) or 0)),
            int(float(row.get("cache_write_1h", 0) or 0)))
        return usd * rate + other
    return other if other else None


def cmd_batch(args, pricing):
    rate = args.jpy or pricing.get("usd_jpy_default", 155)
    path = Path(args.file)
    if not path.exists():
        raise SystemExit(f"[error] ファイルなし: {path}")

    items = []
    for row in _rows_from_file(path):
        label = str(row.get("label", "?"))
        revenue = float(row.get("revenue", 0) or 0)
        cost = _row_cost(row, pricing, rate) or 0.0
        profit = revenue - cost
        roi = (profit / cost * 100) if cost else float("inf")
        items.append({"label": label, "cost_jpy": round(cost, 2),
                      "revenue_jpy": revenue, "profit_jpy": round(profit, 2),
                      "roi_pct": None if roi == float("inf") else round(roi, 2)})

    items.sort(key=lambda r: r["roi_pct"] if r["roi_pct"] is not None else float("inf"))
    tot_c = sum(r["cost_jpy"] for r in items)
    tot_r = sum(r["revenue_jpy"] for r in items)
    tot_p = tot_r - tot_c
    tot_roi = (tot_p / tot_c * 100) if tot_c else None
    totals = {"cost_jpy": round(tot_c, 2), "revenue_jpy": tot_r,
              "profit_jpy": round(tot_p, 2),
              "roi_pct": None if tot_roi is None else round(tot_roi, 2)}
    result = {"items": items, "totals": totals}
    if emit(result, args.json):
        return result

    rows = []
    for r in items:
        roi_s = "∞" if r["roi_pct"] is None else f"{r['roi_pct']:+,.0f}%"
        flag = "🔴" if r["profit_jpy"] < 0 else "🟢"
        rows.append([clip(r["label"], 24), yen(r["cost_jpy"]), yen(r["revenue_jpy"]),
                     yen(r["profit_jpy"]), f"{roi_s} {flag}"])
    tot_roi_s = "—" if tot_roi is None else f"{tot_roi:+,.0f}%"
    rows.append(["合計", yen(tot_c), yen(tot_r), yen(tot_p), tot_roi_s])
    print(render_table(["施策", "コスト", "売上", "利益", "ROI"], rows, {1, 2, 3, 4}))
    return result


# ---------- yield ----------
def cmd_yield(args, pricing):
    rate = args.jpy or pricing.get("usd_jpy_default", 155)
    if args.outcome <= 0:
        raise SystemExit("[error] --outcome は1以上を指定してください")
    total_tok = args.input + args.output + args.cache_read + args.cache_write
    cost, _ = _resolve_cost(pricing, args, rate)
    n, unit = args.outcome, args.unit or "件"
    label = args.label or "(無名の施策)"
    tok_per = total_tok / n
    per_mtok = n / (total_tok / 1e6) if total_tok else None

    result = {"label": label, "outcome": n, "unit": unit, "tokens": total_tok,
              "cost_jpy": None if cost is None else round(cost, 2),
              "tokens_per_outcome": round(tok_per, 1),
              "outcomes_per_mtok": None if per_mtok is None else round(per_mtok, 2),
              "cost_per_outcome_jpy": None if not cost else round(cost / n, 2)}
    if emit(result, args.json):
        return result

    n_disp = f"{n:,.0f}" if float(n).is_integer() else f"{n:,.2f}"
    print(f"施策            : {label}")
    print(f"成果            : {n_disp} {unit}")
    print(f"消費トークン    : {total_tok:,} tok")
    if cost is not None:
        print(f"コスト          : {yen(cost)}")
    print("-" * 44)
    print(f"{unit}1件あたり     : {tok_per:,.0f} tok")
    pm = "—" if per_mtok is None else f"{per_mtok:,.1f}"
    print(f"100万tokあたり  : {pm} {unit}")
    if cost:
        print(f"{unit}1件の単価     : {yen(cost / n)}")
        print(f"¥1,000あたり    : {n / (cost / 1000):,.2f} {unit}")
    return result


def cmd_yield_batch(args, pricing):
    rate = args.jpy or pricing.get("usd_jpy_default", 155)
    path = Path(args.file)
    if not path.exists():
        raise SystemExit(f"[error] ファイルなし: {path}")

    items = []
    for row in _rows_from_file(path):
        label = str(row.get("label", "?"))
        n = float(row.get("outcome", 0) or 0)
        unit = str(row.get("unit", "件") or "件")
        total_tok = sum(int(float(row.get(k, 0) or 0))
                        for k in ("input", "output", "cache_read", "cache_write"))
        cost = _row_cost(row, pricing, rate)
        tok_per = (total_tok / n) if n else None
        items.append({"label": label, "outcome": n, "unit": unit,
                      "tokens": total_tok,
                      "tokens_per_outcome": None if tok_per is None else round(tok_per, 1),
                      "cost_per_outcome_jpy":
                          None if (cost is None or not n) else round(cost / n, 2)})

    items.sort(key=lambda r: r["tokens_per_outcome"]
               if r["tokens_per_outcome"] is not None else float("inf"), reverse=True)
    result = {"items": items}
    if emit(result, args.json):
        return result

    rows = []
    for r in items:
        n_s = f"{r['outcome']:,.0f}{r['unit']}"
        tp = "—" if r["tokens_per_outcome"] is None else f"{r['tokens_per_outcome']:,.0f}"
        cp = "—" if r["cost_per_outcome_jpy"] is None else yen(r["cost_per_outcome_jpy"])
        rows.append([clip(r["label"], 24), n_s, f"{r['tokens']:,}", tp, cp])
    print(render_table(["施策", "成果", "消費tok", "1件あたりtok", "1件単価"],
                       rows, {1, 2, 3, 4}))
    return result


# ---------- models ----------
def cmd_models(args, pricing, source):
    if args.json:
        print(json.dumps(pricing, ensure_ascii=False, indent=2))
        return
    rate = pricing.get("usd_jpy_default", 155)
    print(f"# 単価テーブル (USD / 1M tokens, 既定為替 {rate})  読み込み元: {source}\n")
    rows = []
    for name in pricing["models"]:
        m = model_rates(pricing, name)
        mark = " ⚠️未確認" if m.get("unverified") else ""
        rows.append([name, f"${m['in']}", f"${m['out']}", f"${m['cache_read']}",
                     f"${m['cache_write_5m']}", (m.get("note", "") + mark).strip()])
    print(render_table(["モデル", "入力", "出力", "c.read", "c.write5m", "備考"],
                       rows, {1, 2, 3, 4}))
    flats = {k: v for k, v in pricing.get("flat_services", {}).items()
             if not k.startswith("_")}
    if flats:
        print("\n# 従量サービス")
        for name, s in flats.items():
            print(f"  {pad(name, 18)} ${s['usd']}/{s['unit']}")
    print("\n単価の変更: pricing.json を編集(--pricing / $TOKEN_ROI_PRICING でも指定可)")


# ---------- CLI ----------
EPILOG = """例:
  %(prog)s cost claude-opus-4-8 -i 500000 -o 100000
  %(prog)s roi --label 提案書自動生成 --model opus -i 500000 -o 100000 --revenue 30000
  %(prog)s roi --label 無人cron --cost 2000 --revenue 0
  %(prog)s batch log.jsonl            # ROI一覧(赤字が上)
  %(prog)s yield --outcome 12 --unit 本 --model sonnet -i 2000000 -o 400000
  %(prog)s models                     # 単価テーブル
"""


def _add_token_args(p, with_cache=True):
    p.add_argument("-i", "--input", type=int, default=0, help="入力トークン")
    p.add_argument("-o", "--output", type=int, default=0, help="出力トークン")
    if with_cache:
        p.add_argument("--cache-read", type=int, default=0, help="キャッシュreadトークン")
        p.add_argument("--cache-write", type=int, default=0, help="キャッシュwriteトークン")
        p.add_argument("--cache-ttl", choices=["5m", "1h"], default="5m",
                       help="キャッシュwriteのTTL(既定5m)")


def build_parser():
    p = argparse.ArgumentParser(
        prog="token-roi",
        description="消費トークン(円コスト)に対する利益率・成果効率を計る",
        epilog=EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    p.add_argument("--jpy", type=float, help="USD/JPY為替(未指定はpricingの既定値)")
    p.add_argument("--json", action="store_true", help="JSONで出力")
    p.add_argument("--pricing", help="pricing.jsonのパス")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("cost", help="トークン+モデル→コスト")
    c.add_argument("model")
    _add_token_args(c)

    r = sub.add_parser("roi", help="コスト+売上→ROI")
    r.add_argument("--label", help="施策名")
    r.add_argument("--revenue", type=float, required=True, help="売上/成果(円)")
    r.add_argument("--cost", type=float, help="コストを円で直接指定")
    r.add_argument("--model", help="トークンからコスト算出する場合のモデル")
    _add_token_args(r)
    r.add_argument("--other", type=float, default=0, help="トークン以外の追加コスト(円)")

    b = sub.add_parser("batch", help="JSONL/CSVを集計してROI一覧(赤字が上)")
    b.add_argument("file", help="label,model,input,output,revenue列を持つjsonl/csv")

    y = sub.add_parser("yield", help="トークン→成果効率(1件あたりtok/単価)")
    y.add_argument("--label", help="施策名")
    y.add_argument("--outcome", type=float, required=True, help="成果の数量")
    y.add_argument("--unit", help="成果の単位名(本/件/枚など)")
    y.add_argument("--model", help="コストも出す場合のモデル")
    _add_token_args(y)
    y.add_argument("--cost", type=float, help="コストを円で直接指定")
    y.add_argument("--other", type=float, default=0, help="追加コスト(円)")

    yb = sub.add_parser("yield-batch", help="JSONL/CSVを成果効率で集計(非効率が上)")
    yb.add_argument("file", help="label,outcome,unit,model,input,output列を持つjsonl/csv")

    sub.add_parser("models", help="単価テーブルを表示")
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    pricing, source = load_pricing(args.pricing)
    if args.cmd == "models":
        return cmd_models(args, pricing, source)
    return {"cost": cmd_cost, "roi": cmd_roi, "batch": cmd_batch,
            "yield": cmd_yield, "yield-batch": cmd_yield_batch}[args.cmd](args, pricing)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
