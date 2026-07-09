#!/usr/bin/env python3
"""token-roi のテスト。実行: python3 -m unittest test_token_roi -v"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

import token_roi as tr


class TestPricing(unittest.TestCase):
    def setUp(self):
        self.pricing = tr.DEFAULT_PRICING

    def test_opus48_cost(self):
        # Opus 4.8: $5 in / $25 out → 500k in + 100k out = $2.5 + $2.5 = $5.0
        usd = tr.token_cost_usd(self.pricing, "claude-opus-4-8", 500_000, 100_000)
        self.assertAlmostEqual(usd, 5.0)

    def test_fable5_cost(self):
        # Fable 5: $10/$50 → 1M in + 100k out = $10 + $5
        usd = tr.token_cost_usd(self.pricing, "claude-fable-5", 1_000_000, 100_000)
        self.assertAlmostEqual(usd, 15.0)

    def test_cache_rates_derived(self):
        m = tr.model_rates(self.pricing, "claude-opus-4-8")
        self.assertAlmostEqual(m["cache_read"], 0.5)       # in x 0.1
        self.assertAlmostEqual(m["cache_write_5m"], 6.25)  # in x 1.25
        self.assertAlmostEqual(m["cache_write_1h"], 10.0)  # in x 2.0

    def test_cache_cost(self):
        # 1M cache_read on opus 4.8 = $0.5 / 1M cache_write 5m = $6.25
        usd = tr.token_cost_usd(self.pricing, "claude-opus-4-8",
                                cache_read=1_000_000, cache_write=1_000_000)
        self.assertAlmostEqual(usd, 0.5 + 6.25)
        usd1h = tr.token_cost_usd(self.pricing, "claude-opus-4-8",
                                  cache_write=1_000_000, cache_ttl="1h")
        self.assertAlmostEqual(usd1h, 10.0)

    def test_partial_match(self):
        self.assertEqual(tr.model_rates(self.pricing, "fable")["_resolved"],
                         "claude-fable-5")
        self.assertEqual(tr.model_rates(self.pricing, "haiku")["_resolved"],
                         "claude-haiku-4-5")

    def test_ambiguous_match_fails(self):
        with self.assertRaises(SystemExit):
            tr.model_rates(self.pricing, "opus")  # 4-8 と 4-7 で曖昧

    def test_unknown_model_fails(self):
        with self.assertRaises(SystemExit):
            tr.model_rates(self.pricing, "gemini-3")


class TestDisplay(unittest.TestCase):
    def test_disp_width(self):
        self.assertEqual(tr.disp_width("abc"), 3)
        self.assertEqual(tr.disp_width("施策"), 4)
        self.assertEqual(tr.disp_width("X記事12"), 7)

    def test_pad_alignment(self):
        # 全角混じりでも同じ表示幅になる
        a = tr.pad("施策", 10)
        b = tr.pad("abcd", 10)
        self.assertEqual(tr.disp_width(a), tr.disp_width(b))

    def test_clip(self):
        self.assertEqual(tr.clip("abc", 10), "abc")
        clipped = tr.clip("とても長い施策名がここにある", 8)
        self.assertLessEqual(tr.disp_width(clipped), 8)
        self.assertTrue(clipped.endswith("…"))


class TestCommands(unittest.TestCase):
    def run_cmd(self, argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            result = tr.main(argv)
        return result, buf.getvalue()

    def test_roi_profit(self):
        result, out = self.run_cmd(
            ["roi", "--label", "t", "--cost", "1000", "--revenue", "3000"])
        self.assertEqual(result["profit_jpy"], 2000)
        self.assertEqual(result["roi_pct"], 200.0)
        self.assertIn("🟢", out)

    def test_roi_loss(self):
        result, out = self.run_cmd(["roi", "--cost", "2000", "--revenue", "0"])
        self.assertEqual(result["roi_pct"], -100.0)
        self.assertIn("🔴", out)

    def test_roi_from_tokens_with_jpy(self):
        # opus4.8 500k/100k = $5 → 150円/$ で750円
        result, _ = self.run_cmd(
            ["--jpy", "150", "roi", "--model", "claude-opus-4-8",
             "-i", "500000", "-o", "100000", "--revenue", "10000"])
        self.assertAlmostEqual(result["cost_jpy"], 750.0)

    def test_json_output(self):
        _, out = self.run_cmd(
            ["--json", "roi", "--cost", "100", "--revenue", "500"])
        data = json.loads(out)
        self.assertEqual(data["profit_jpy"], 400)

    def test_yield(self):
        result, _ = self.run_cmd(
            ["yield", "--outcome", "10", "--unit", "本",
             "-i", "900000", "-o", "100000"])
        self.assertEqual(result["tokens_per_outcome"], 100000.0)
        self.assertEqual(result["outcomes_per_mtok"], 10.0)

    def test_batch_jsonl_and_totals(self):
        rows = [
            {"label": "A", "cost": 1000, "revenue": 3000},
            {"label": "B", "model": "claude-haiku-4-5",
             "input": 1000000, "output": 0, "revenue": 0},
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                         encoding="utf-8") as f:
            f.write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
            path = f.name
        result, out = self.run_cmd(["--jpy", "155", "batch", path])
        self.assertEqual(len(result["items"]), 2)
        # 赤字(B)が先頭に来る
        self.assertEqual(result["items"][0]["label"], "B")
        self.assertAlmostEqual(result["items"][0]["cost_jpy"], 155.0)  # $1 x 155
        self.assertEqual(result["totals"]["revenue_jpy"], 3000)
        self.assertIn("合計", out)
        Path(path).unlink()

    def test_batch_csv(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False,
                                         encoding="utf-8") as f:
            f.write("label,cost,revenue\nX,500,2000\n")
            path = f.name
        result, _ = self.run_cmd(["batch", path])
        self.assertEqual(result["items"][0]["profit_jpy"], 1500)
        Path(path).unlink()

    def test_yield_batch_sort(self):
        rows = [
            {"label": "eff", "outcome": 100, "input": 100000, "output": 0},
            {"label": "heavy", "outcome": 1, "input": 500000, "output": 0},
        ]
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                         encoding="utf-8") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
            path = f.name
        result, _ = self.run_cmd(["yield-batch", path])
        self.assertEqual(result["items"][0]["label"], "heavy")  # 非効率が上
        Path(path).unlink()


if __name__ == "__main__":
    unittest.main()
