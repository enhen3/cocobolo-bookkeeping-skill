import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from openpyxl import load_workbook  # noqa: E402

from ask import AskError, answer  # noqa: E402
from highlights import compute_highlights, fixed_charges, top_merchants, traits, week_split  # noqa: E402
from month_view import load_month  # noqa: E402

DEMO = ROOT / "examples" / "demo_2026_11.json"


def _month(tmp: Path, month: str, rows: list[dict], members=("我",)) -> Path:
    payload = {
        "month": month,
        "currency": "CNY",
        "members": list(members),
        "owners": [{"id": f"m{i}", "label": name, "account": f"Assets:M{i}:Bank"} for i, name in enumerate(members)],
        "transactions": [
            {"id": f"T{month.replace('-', '')}-{i:02d}", "source": "支付宝", "note": "", "status": "已确认", "member": members[0], **row}
            for i, row in enumerate(rows, 1)
        ],
    }
    batch = tmp / "runs" / month / "batch-001"
    batch.mkdir(parents=True)
    path = batch / "月度数据.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return path


class HighlightTests(unittest.TestCase):
    def test_demo_highlights_are_plain_facts(self):
        view = load_month(DEMO)
        looks = compute_highlights(view)
        labels = [item["label"] for item in looks["traits"]]
        self.assertEqual(labels[0], "最大开销是居住")
        self.assertLessEqual(len(labels), 3)
        merchants = [item["merchant"] for item in looks["fixed_charges"]]
        self.assertIn("示例通讯公司", merchants)
        self.assertIn("示例房东", merchants)
        # the pending 320 never shows up anywhere
        self.assertNotIn("某某商店", json.dumps(looks, ensure_ascii=False))
        # refunds net out: the coffee bought and refunded the same day is not a top merchant
        self.assertNotIn("示例咖啡", [item["merchant"] for item in looks["top_merchants"]["by_amount"]])
        self.assertEqual(sum(1 for _ in looks["daily"]), 30)

    def test_week_split_leaves_out_housing(self):
        view = load_month(DEMO)
        split = week_split(view)
        self.assertEqual(split["weekday_days"] + split["weekend_days"], 30)
        total = sum(t.amount for t in view.confirmed if t.category not in ("居住", "工资收入", "其他收入"))
        self.assertEqual(f"{total:.2f}", f"{float(split['weekday_total']) + float(split['weekend_total']):.2f}")

    def test_same_merchant_similar_amount_across_months_is_fixed(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            oct_path = _month(tmp, "2026-10", [{"date": "2026-10-03", "category": "娱乐", "merchant": "某视听平台", "amount": "25.00"}])
            nov_path = _month(tmp, "2026-11", [{"date": "2026-11-03", "category": "娱乐", "merchant": "某视听平台", "amount": "25.00"}])
            items = fixed_charges(load_month(nov_path), [load_month(oct_path)])
            self.assertEqual(items[0]["merchant"], "某视听平台")
            self.assertEqual(items[0]["yearly"], "300.00")
            self.assertIn("连续 2 个月", items[0]["reason"])

    def test_empty_month_has_no_traits(self):
        with tempfile.TemporaryDirectory() as raw:
            path = _month(Path(raw), "2026-11", [{"date": "2026-11-05", "category": "工资收入", "merchant": "单位", "amount": "100.00"}])
            view = load_month(path)
            self.assertEqual(traits(view), [])
            self.assertEqual(top_merchants(view)["by_amount"], [])

    def test_workbook_has_highlights_sheet_after_cumulative(self):
        with tempfile.TemporaryDirectory() as raw:
            out = Path(raw) / "demo"
            result = subprocess.run([sys.executable, str(ROOT / "scripts/run_month.py"), "demo", "--output", str(out)],
                                    check=True, capture_output=True, text=True)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["net_expenses"], "7798.90")
            self.assertIn("highlights", payload)
            book = load_workbook(out / "月报.xlsx")
            self.assertEqual(book.sheetnames[:5], ["总览", "明细", "分类汇总", "累计", "消费洞察"])
            self.assertFalse(book["消费洞察"].sheet_properties.pageSetUpPr and book["消费洞察"].sheet_properties.pageSetUpPr.fitToPage)
            note = (out / "核对说明.txt").read_text(encoding="utf-8")
            self.assertIn("可能每月固定扣的钱", note)
            self.assertTrue((out / "月度数据.json").is_file())


class AskTests(unittest.TestCase):
    def test_category_answer_matches_program_totals_and_keeps_pending_apart(self):
        result = answer(files=[DEMO], category="餐饮")
        self.assertEqual(result["total"], "1569.40")
        self.assertEqual(result["pending_count"], 1)
        self.assertIn("没算进去", result["answer_text"])
        self.assertIn("1,569.40", result["answer_text"])

    def test_member_and_merchant_filters(self):
        self.assertEqual(answer(files=[DEMO], merchant="超市")["total"], "818.50")
        self.assertEqual(answer(files=[DEMO], member="爱人", category="日用")["count"], 4)

    def test_unknown_category_or_member_is_refused_not_guessed(self):
        with self.assertRaises(AskError):
            answer(files=[DEMO], category="外卖")
        with self.assertRaises(AskError):
            answer(files=[DEMO], member="不存在的人")

    def test_compares_with_previous_stored_month(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            _month(tmp, "2026-10", [{"date": "2026-10-03", "category": "餐饮", "merchant": "面馆", "amount": "30.00"}])
            _month(tmp, "2026-11", [{"date": "2026-11-03", "category": "餐饮", "merchant": "面馆", "amount": "50.00"}])
            latest = answer(data_dir=tmp, category="餐饮")
            self.assertEqual(latest["months"], ["2026-11"])
            self.assertEqual(latest["previous"]["difference"], "20.00")
            self.assertIn("比 10 月多 20.00 元", latest["answer_text"])
            year = answer(data_dir=tmp, year="2026", category="餐饮")
            self.assertEqual(year["total"], "80.00")
            with self.assertRaises(AskError):
                answer(data_dir=tmp, months=["2026-09"])

    def test_cli_returns_plain_error_payload(self):
        result = subprocess.run([sys.executable, str(ROOT / "scripts/run_month.py"), "ask", "--month-data", str(DEMO), "--category", "外卖"],
                                capture_output=True, text=True)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertIn("能用的分类", payload["error"])


if __name__ == "__main__":
    unittest.main()
