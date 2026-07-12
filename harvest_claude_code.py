#!/usr/bin/env python3
"""
harvest_claude_code.py — ローカルのClaude Codeセッションログを徹底走査して
実測トークンを token-roi 用の台帳JSONLに変換するハーベスタ。

探す場所（実在するものだけ・シンボリックリンクは実体で重複排除）:
  ~/.claude/projects/**/*.jsonl
  ~/claude-data/projects/**/*.jsonl
  ~/.config/claude/projects/**/*.jsonl
  + --dir で追加可

取るもの: assistantメッセージの usage
  input_tokens / output_tokens / cache_read_input_tokens /
  cache_creation.ephemeral_5m_input_tokens / ephemeral_1h_input_tokens
モデル別・プロジェクト別に集計し、token-roi batch がそのまま食える行を出す。

使い方:
  python3 harvest_claude_code.py --since 2026-07-01                # 今月ぶん標準出力へ
  python3 harvest_claude_code.py --month 2026-07 --by model        # モデル別
  python3 harvest_claude_code.py --since 2026-07-01 --out ledger.jsonl
依存ゼロ・読み取り専用（ログには一切書き込まない）。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOTS = [
    "~/.claude/projects",
    "~/claude-data/projects",
    "~/.config/claude/projects",
]

SKIP_MODELS = {"<synthetic>", "", None}


def iter_log_files(extra_dirs):
    seen = set()
    roots = [Path(p).expanduser() for p in DEFAULT_ROOTS] + \
            [Path(p).expanduser() for p in (extra_dirs or [])]
    for root in roots:
        if not root.exists():
            continue
        for f in root.rglob("*.jsonl"):
            try:
                real = f.resolve()
            except OSError:
                continue
            if real in seen or not real.is_file():
                continue
            seen.add(real)
            yield f, real


def project_label(path: Path) -> str:
    """projects/<slug>/session.jsonl の <slug> を人間可読に。
    slugは元パスの'/'を'-'に置換したもの。共通プレフィックス(Users-<name>-等)を落とし、
    末尾の意味ある部分だけ残す。"""
    slug = path.parent.name
    parts = [p for p in slug.split("-") if p]
    # ホームディレクトリ由来の定型プレフィックスを除去
    while parts and parts[0] in ("Users", "home", "root"):
        parts = parts[2:] if len(parts) > 1 else []
    label = "/".join(parts[-3:]) if parts else slug
    return label or "unknown"


def parse_ts(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def harvest(files, since=None, until=None, verbose=False):
    """(label, model) -> 集計dict"""
    agg = defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0,
                               "cache_write_5m": 0, "cache_write_1h": 0,
                               "messages": 0, "sessions": set()})
    seen_msg = set()
    n_files = 0
    for f, real in files:
        n_files += 1
        label = project_label(f)
        try:
            fh = open(real, errors="ignore")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = d.get("message") or {}
                u = msg.get("usage")
                if not isinstance(u, dict):
                    continue
                model = msg.get("model")
                if model in SKIP_MODELS:
                    continue
                ts = parse_ts(d.get("timestamp"))
                if since and (not ts or ts < since):
                    continue
                if until and ts and ts >= until:
                    continue
                mid = msg.get("id") or d.get("uuid")
                if mid and (mid in seen_msg):
                    continue  # resume等での重複レコードを1回だけ数える
                if mid:
                    seen_msg.add(mid)
                cc = u.get("cache_creation") or {}
                a = agg[(label, model)]
                a["input"] += u.get("input_tokens", 0) or 0
                a["output"] += u.get("output_tokens", 0) or 0
                a["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
                if cc:
                    a["cache_write_5m"] += cc.get("ephemeral_5m_input_tokens", 0) or 0
                    a["cache_write_1h"] += cc.get("ephemeral_1h_input_tokens", 0) or 0
                else:
                    a["cache_write_5m"] += u.get("cache_creation_input_tokens", 0) or 0
                a["messages"] += 1
                a["sessions"].add(real.name)
        if verbose:
            print(f"  scanned: {f}", file=sys.stderr)
    return agg, n_files


def rows_from(agg, by):
    if by == "model":
        merged = defaultdict(lambda: {"input": 0, "output": 0, "cache_read": 0,
                                      "cache_write_5m": 0, "cache_write_1h": 0,
                                      "messages": 0, "sessions": set()})
        for (label, model), a in agg.items():
            m = merged[model]
            for k in ("input", "output", "cache_read", "cache_write_5m",
                      "cache_write_1h", "messages"):
                m[k] += a[k]
            m["sessions"] |= a["sessions"]
        items = [(model, model, a) for model, a in merged.items()]
    else:  # project(既定): プロジェクト×モデル
        items = [(f"{label} [{model.replace('claude-', '')}]", model, a)
                 for (label, model), a in agg.items()]

    rows = []
    for label, model, a in sorted(items, key=lambda x: -(x[2]["cache_read"] + x[2]["input"])):
        rows.append({
            "label": label[:48], "model": model,
            "input": a["input"], "output": a["output"],
            "cache_read": a["cache_read"],
            "cache_write_5m": a["cache_write_5m"],
            "cache_write_1h": a["cache_write_1h"],
            "messages": a["messages"], "sessions": len(a["sessions"]),
            "revenue": 0,
        })
    return rows


def main():
    p = argparse.ArgumentParser(description="Claude Codeログ→token-roi台帳ハーベスタ(読み取り専用)")
    p.add_argument("--since", help="YYYY-MM-DD 以降のみ")
    p.add_argument("--until", help="YYYY-MM-DD 未満のみ")
    p.add_argument("--month", help="YYYY-MM 指定(since/untilの短縮)")
    p.add_argument("--by", choices=["project", "model"], default="project")
    p.add_argument("--dir", action="append", help="追加で走査するディレクトリ")
    p.add_argument("--out", help="台帳JSONLの出力先(未指定は標準出力)")
    p.add_argument("--allocate-cost", type=float, metavar="円",
                   help="実請求額(サブスク月額等)を各行にAPI換算コスト比で按分し、"
                        "cost列(円)として書き込む。API換算値はapi_value_jpy列に残す")
    p.add_argument("--verbose", action="store_true")
    a = p.parse_args()

    since = until = None
    if a.month:
        y, m = map(int, a.month.split("-"))
        since = datetime(y, m, 1, tzinfo=timezone.utc)
        until = datetime(y + (m == 12), m % 12 + 1, 1, tzinfo=timezone.utc)
    if a.since:
        since = datetime.fromisoformat(a.since).replace(tzinfo=timezone.utc)
    if a.until:
        until = datetime.fromisoformat(a.until).replace(tzinfo=timezone.utc)

    agg, n_files = harvest(iter_log_files(a.dir), since, until, a.verbose)
    rows = rows_from(agg, a.by)

    if a.allocate_cost:
        # 実請求額をAPI換算コスト比で按分(単価差を反映するためトークン数比ではなくコスト比)
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            from token_roi import load_pricing, token_cost_usd
            pricing, _ = load_pricing()
            rate = pricing.get("usd_jpy_default", 155)
            for r in rows:
                r["api_value_jpy"] = round(token_cost_usd(
                    pricing, r["model"], r["input"], r["output"], r["cache_read"],
                    cache_write_5m=r["cache_write_5m"],
                    cache_write_1h=r["cache_write_1h"]) * rate, 2)
            total_value = sum(r["api_value_jpy"] for r in rows) or 1
            for r in rows:
                r["cost"] = round(a.allocate_cost * r["api_value_jpy"] / total_value, 2)
                r.pop("model", None)  # cost直指定を優先させる(token-roiはcost優先だが明示)
            print(f"[allocate] 実請求{a.allocate_cost:,.0f}円をAPI換算比で按分 "
                  f"(API換算合計={total_value:,.0f}円 → 実効レート約1/{total_value/a.allocate_cost:,.0f})",
                  file=sys.stderr)
        except Exception as e:
            sys.exit(f"[error] 按分に失敗: {e}")

    out = open(a.out, "w", encoding="utf-8") if a.out else sys.stdout
    for r in rows:
        out.write(json.dumps(r, ensure_ascii=False) + "\n")
    if a.out:
        out.close()
    total_tok = sum(r["input"] + r["output"] + r["cache_read"]
                    + r["cache_write_5m"] + r["cache_write_1h"] for r in rows)
    print(f"[harvest] files={n_files} rows={len(rows)} total_tokens={total_tok:,}"
          + (f" -> {a.out}" if a.out else ""), file=sys.stderr)


if __name__ == "__main__":
    main()
