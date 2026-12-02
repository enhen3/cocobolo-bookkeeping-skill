"""Tests for next-month workflow, cross-month cumulative sheet (累计), and monthly insights.

Uses only fictional data generated at test time inside temporary directories.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import history
import insights
import run_month
from export_share import pdf_bytes, png_bytes
from export_workbook import workbook_bytes
from month_view import D, MonthView, Txn, load_month
from roundtrip import read_detail_edits

FORBIDDEN_ADVICE_WORDS = ("浪费", "应该", "建议", "最好", "不要", "节制", "克制")


def _run_cli(*argv: str) -> tuple[int, dict, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        code = run_month.main(list(argv))
    out_text = stdout_buf.getvalue().strip()
    assert "Traceback" not in out_text, f"unexpected traceback on stdout: {out_text}"
    return code, json.loads(out_text), stderr_buf.getvalue()


def _write_alipay_csv(path: Path, rows: list[tuple[str, str, str, str, str, str, str, str]]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["交易时间", "金额", "收/支", "收/付款方式", "交易对方", "商品说明", "交易状态", "交易订单号"])
        for row in rows:
            writer.writerow(row)
    return path


def _make_view(
    month: str,
    txns: list[tuple[str, str, str, str, str, str]],
    *,
    previous_label: str | None = None,
    previous_income: str | None = None,
    previous_expense: str | None = None,
    previous_categories: dict[str, str] | None = None,
) -> MonthView:
    built = []
    for idx, (dt, cat, merchant, amt, status, note) in enumerate(txns, 1):
        built.append(Txn(
            txn_id=f"T{dt.replace('-', '')}-{idx:02d}",
            date=dt,
            member="我",
            category=cat,
            merchant=merchant,
            amount=D(amt),
            source="支付宝",
            note=note,
            status=status,
        ))
    return MonthView(
        month=month,
        members=["我"],
        transactions=built,
        previous_label=previous_label,
        previous_income=D(previous_income) if previous_income is not None else None,
        previous_expense=D(previous_expense) if previous_expense is not None else None,
        previous_categories={k: D(v) for k, v in (previous_categories or {}).items()},
        owner_map={"我": {"id": "wo", "account": "Assets:Wo:Bank"}},
    )


class NextMonthAndCumulativeTests(unittest.TestCase):
    def test_next_month_autofills_previous_reuses_memory_and_builds_cumulative_without_double_counting(self):
        with tempfile.TemporaryDirectory(prefix="ledger-hist-3m-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"

            # Error when next-month has no prior stored batch and no --month
            dummy = _write_alipay_csv(root / "dummy.csv", [
                ("2026-10-01 09:00:00", "20.00", "支出", "余额", "示例早餐店", "", "交易成功", "D-1"),
            ])
            code_err, res_err, _ = _run_cli("next-month", "--data-dir", str(data_dir), "--inputs", str(dummy))
            self.assertEqual(code_err, 1)
            self.assertFalse(res_err["ok"])
            self.assertIn("what_you_can_do", res_err)

            # Month 1 (2026-10): create TWO batches (batch-001 and batch-002) to verify no double counting!
            m10_csv_v1 = _write_alipay_csv(root / "m10_v1.csv", [
                ("2026-10-05 10:00:00", "10000.00", "收入", "余额", "示例公司", "工资", "交易成功", "M10-1"),
                ("2026-10-08 12:00:00", "400.00", "支出", "余额", "示例食堂", "餐费", "交易成功", "M10-2"),
                ("2026-10-10 15:00:00", "200.00", "支出", "余额", "示例超市", "日用品", "交易成功", "M10-3"),
            ])
            code, r10_q, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-10", "--inputs", str(m10_csv_v1),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r10_q["action"], "needs_answers")
            self.assertIsNone(r10_q["previous_month_used"])
            self.assertIsInstance(r10_q["elapsed_seconds"], float)

            ans10 = []
            for q in r10_q["questions"]:
                if "示例公司" in q["text"]:
                    ans10.append({"id": q["id"], "answer": "工资收入"})
                elif "示例食堂" in q["text"]:
                    ans10.append({"id": q["id"], "answer": "餐饮"})
                else:
                    ans10.append({"id": q["id"], "answer": "日用"})
            ans10_path = root / "ans10.json"
            ans10_path.write_text(json.dumps(ans10, ensure_ascii=False), encoding="utf-8")

            code, r10_b1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-10",
                "--inputs", str(m10_csv_v1), "--answers", str(ans10_path),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r10_b1["action"], "exported")
            self.assertEqual(Path(r10_b1["batch_dir"]).name, "batch-001")
            self.assertIsNone(r10_b1["previous_month_used"])

            # Single-month workbook must still have 累计 with the single-month note
            wb10 = openpyxl.load_workbook(r10_b1["workbook"])
            self.assertEqual(wb10.sheetnames[:4], ["总览", "明细", "分类汇总", "累计"])
            self.assertIn("从下个月起，这里会显示每月变化", str(wb10["累计"]["B5"].value))
            wb10.close()

            # Re-run 2026-10 with a slightly higher 餐饮 amount (500.00 instead of 400.00) -> batch-002
            # Memory already knows all 3 merchants so this exports directly!
            m10_csv_v2 = _write_alipay_csv(root / "m10_v2.csv", [
                ("2026-10-05 10:00:00", "10000.00", "收入", "余额", "示例公司", "工资", "交易成功", "M10-1B"),
                ("2026-10-08 12:00:00", "500.00", "支出", "余额", "示例食堂", "餐费", "交易成功", "M10-2B"),
                ("2026-10-10 15:00:00", "200.00", "支出", "余额", "示例超市", "日用品", "交易成功", "M10-3B"),
            ])
            code, r10_b2, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-10", "--inputs", str(m10_csv_v2),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r10_b2["action"], "exported")
            self.assertEqual(Path(r10_b2["batch_dir"]).name, "batch-002")

            # Month 2 (2026-11) via `next-month` WITHOUT --month (defaults to 2026-11!):
            # - 示例公司, 示例食堂, 示例超市 are auto-categorized by memory
            # - ONLY new merchant 示例健身房 triggers a question!
            m11_csv = _write_alipay_csv(root / "m11.csv", [
                ("2026-11-05 10:00:00", "11000.00", "收入", "余额", "示例公司", "工资", "交易成功", "M11-1"),
                ("2026-11-08 12:00:00", "700.00", "支出", "余额", "示例食堂", "餐费", "交易成功", "M11-2"),
                ("2026-11-10 15:00:00", "250.00", "支出", "余额", "示例超市", "日用品", "交易成功", "M11-3"),
                ("2026-11-12 19:00:00", "180.00", "支出", "余额", "示例健身房", "月卡", "交易成功", "M11-4"),
            ])
            code, r11_q, _ = _run_cli("next-month", "--data-dir", str(data_dir), "--inputs", str(m11_csv))
            self.assertEqual(code, 0)
            self.assertEqual(r11_q["action"], "needs_answers")
            self.assertEqual(r11_q["month"], "2026-11")
            self.assertEqual(r11_q["previous_month_used"], "2026-10")
            self.assertIsInstance(r11_q["elapsed_seconds"], float)
            self.assertEqual(len(r11_q["questions"]), 1)
            self.assertIn("示例健身房", r11_q["questions"][0]["text"])
            self.assertEqual(len(r11_q["auto_categorized"]), 3)

            ans11_path = root / "ans11.json"
            ans11_path.write_text(json.dumps([
                {"id": r11_q["questions"][0]["id"], "answer": "娱乐"}
            ], ensure_ascii=False), encoding="utf-8")
            code, r11_done, _ = _run_cli(
                "next-month", "--data-dir", str(data_dir), "--inputs", str(m11_csv), "--answers", str(ans11_path),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r11_done["action"], "exported")
            self.assertEqual(r11_done["month"], "2026-11")
            self.assertEqual(r11_done["previous_month_used"], "2026-10")
            self.assertGreaterEqual(r11_done["elapsed_seconds"], 0.0)

            # Verify previous comparison auto-filled from 2026-10 batch-002 (expense 700, not batch-001's 600!)
            m11_view = load_month(Path(r11_done["month_data"]))
            self.assertEqual(m11_view.previous_label, "10 月")
            self.assertEqual(m11_view.previous_income, D("10000.00"))
            self.assertEqual(m11_view.previous_expense, D("700.00"))
            self.assertEqual(m11_view.previous_categories["餐饮"], D("500.00"))

            # Edit 2026-11 月报.xlsx 明细: recategorize 示例健身房 from 娱乐 -> 医疗,
            # AND edit a cell on 累计 to confirm readback ignores 累计 cleanly!
            m11_wb_path = Path(r11_done["workbook"])
            book = openpyxl.load_workbook(m11_wb_path)
            detail = book["明细"]
            for r in range(5, detail.max_row + 1):
                if detail.cell(r, 5).value == "示例健身房":
                    detail.cell(r, 4, "医疗")
                    break
            book["累计"]["B2"] = "手工涂改累计页不应影响读回"
            book.save(m11_wb_path)
            book.close()

            rb = read_detail_edits(m11_wb_path)
            self.assertTrue(rb["ok"])
            self.assertEqual(len(rb["edits"]), 4)

            # Month 3 (2026-12) via `next-month` (auto-defaults to 2026-12):
            # - Reads back 2026-11's edit -> updates memory so 示例健身房 is now auto-categorized as 医疗!
            # - All rows known -> exports in ONE shot without asking!
            m12_csv = _write_alipay_csv(root / "m12.csv", [
                ("2026-12-05 10:00:00", "12000.00", "收入", "余额", "示例公司", "工资", "交易成功", "M12-1"),
                ("2026-12-08 12:00:00", "900.00", "支出", "余额", "示例食堂", "餐费", "交易成功", "M12-2"),
                ("2026-12-10 15:00:00", "300.00", "支出", "余额", "示例超市", "日用品", "交易成功", "M12-3"),
                ("2026-12-12 19:00:00", "185.00", "支出", "余额", "示例健身房", "月卡", "交易成功", "M12-4"),
            ])
            code, r12_done, _ = _run_cli("next-month", "--data-dir", str(data_dir), "--inputs", str(m12_csv))
            self.assertEqual(code, 0)
            self.assertEqual(r12_done["action"], "exported")
            self.assertEqual(r12_done["month"], "2026-12")
            self.assertEqual(r12_done["previous_month_used"], "2026-11")
            self.assertEqual(len(r12_done["readback_updates"]), 1)
            self.assertEqual(r12_done["readback_updates"][0]["new_category"], "医疗")
            gym_auto = next(item for item in r12_done["auto_categorized"] if item["merchant"] == "示例健身房")
            self.assertEqual(gym_auto["category"], "医疗")

            # Verify history collection deduplicates 2026-10's 2 batches
            collected = history.collect_history(data_dir, load_month(Path(r12_done["month_data"])))
            self.assertEqual([m.month for m in collected], ["2026-10", "2026-11", "2026-12"])
            self.assertEqual(collected[0].expense, D("700.00"))  # batch-002 only, NOT 600+700!

            # Inspect 2026-12 workbook's 累计 sheet thoroughly
            wb12_path = Path(r12_done["workbook"])
            wb12 = openpyxl.load_workbook(wb12_path)
            try:
                self.assertEqual(wb12.sheetnames[:4], ["总览", "明细", "分类汇总", "累计"])
                cum = wb12["累计"]
                self.assertEqual(cum["B3"].value, "2026 年累计")
                # YTD KPI cards:
                # Income: 10000 + 11000 + 12000 = 33000
                # Expense: 700 + 1130 + 1385 = 3215
                # Surplus: 33000 - 3215 = 29785
                # Months: 3
                self.assertAlmostEqual(cum["B8"].value, 33000.00, places=2)
                self.assertAlmostEqual(cum["E8"].value, 3215.00, places=2)
                self.assertAlmostEqual(cum["H8"].value, 29785.00, places=2)
                self.assertEqual(cum["K8"].value, 3)

                # Monthly table rows (rows 13..15) + total (row 16)
                self.assertEqual(cum["B13"].value, "2026-10")
                self.assertAlmostEqual(cum["C13"].value, 10000.00, places=2)
                self.assertAlmostEqual(cum["D13"].value, 700.00, places=2)
                self.assertEqual(cum["B14"].value, "2026-11")
                self.assertAlmostEqual(cum["D14"].value, 1130.00, places=2)
                self.assertEqual(cum["B15"].value, "2026-12")
                self.assertAlmostEqual(cum["D15"].value, 1385.00, places=2)
                self.assertEqual(cum["B16"].value, "合计")
                self.assertAlmostEqual(cum["C16"].value, 33000.00, places=2)
                self.assertAlmostEqual(cum["D16"].value, 3215.00, places=2)

                # Native chart + DataBarRule + freeze_panes + print setup
                self.assertEqual(len(cum._charts), 1)
                self.assertTrue(list(cum.conditional_formatting))
                self.assertEqual(cum.freeze_panes, "A5")
                self.assertEqual(cum.page_setup.orientation, "landscape")
                self.assertFalse(cum.sheet_properties.pageSetUpPr.fitToPage)
                self.assertEqual(cum.page_setup.scale, 100)
                self.assertEqual(cum.print_title_rows, "$1:$4")
                from export_workbook import LANDSCAPE_A4_USABLE_PT, _rows_height
                last = int("".join(ch for ch in str(cum.print_area).split(":")[-1] if ch.isdigit()))
                self.assertLessEqual(_rows_height(cum, 1, last), LANDSCAPE_A4_USABLE_PT)
                self.assertEqual(list(cum.row_breaks.brk), [])
                self.assertIsNone(wb12["总览"].print_title_rows)
                self.assertIsNone(wb12["分类汇总"].print_title_rows)
                cum_idx = str(wb12.sheetnames.index("累计"))
                detail_idx = str(wb12.sheetnames.index("明细"))

                # Category-by-month table includes 餐饮 total = 500 + 700 + 900 = 2100
                food_row = None
                for r in range(11, cum.max_row + 1):
                    if cum.cell(r, 3).value == "餐饮":
                        food_row = r
                        break
                self.assertIsNotNone(food_row)
                self.assertAlmostEqual(cum.cell(food_row, 4).value, 500.00, places=2)
                self.assertAlmostEqual(cum.cell(food_row, 5).value, 700.00, places=2)
                self.assertAlmostEqual(cum.cell(food_row, 6).value, 900.00, places=2)
                self.assertAlmostEqual(cum.cell(food_row, 7).value, 2100.00, places=2)

                # Insights rendered on 总览 and in 核对说明.txt and result JSON
                self.assertEqual(wb12["总览"]["B18"].value.strip(), insights.INSIGHTS_TITLE)
                self.assertTrue(len(r12_done["insights"]) >= 1)
                # 示例健身房 appeared in 2026-11 (180) and 2026-12 (185, within ±10%) and NOT in 2026-10!
                self.assertTrue(any(
                    f["kind"] == "new_recurring" and "示例健身房" in f["text"]
                    for f in r12_done["insights"]
                ))
            finally:
                wb12.close()

            # Verify sheet-local Print_Titles in raw xl/workbook.xml (one for 明细, one for 累计)
            with zipfile.ZipFile(wb12_path) as archive:
                wb_xml = ET.fromstring(archive.read("xl/workbook.xml"))
            ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
            print_titles = [
                dn for dn in wb_xml.findall(".//m:definedName", ns)
                if dn.attrib.get("name") == "_xlnm.Print_Titles"
            ]
            local_ids = {dn.attrib.get("localSheetId") for dn in print_titles}
            self.assertEqual(local_ids, {detail_idx, cum_idx})

            # Verify readback on the 3-month workbook still works cleanly
            rb12 = read_detail_edits(wb12_path)
            self.assertTrue(rb12["ok"])
            self.assertEqual(len(rb12["edits"]), 4)


class InsightsTests(unittest.TestCase):
    def _assert_no_advice(self, facts: list[dict]) -> None:
        for fact in facts:
            self.assertIn("kind", fact)
            self.assertIn("text", fact)
            self.assertIn("amount", fact)
            for word in FORBIDDEN_ADVICE_WORDS:
                self.assertNotIn(word, fact["text"], f"forbidden word {word!r} in {fact['text']!r}")

    def test_category_increase_thresholds(self):
        # Positive: +200 yuan and +40% (500 -> 700)
        v_pos = _make_view(
            "2026-11",
            [("2026-11-05", "餐饮", "示例餐厅", "700.00", "已确认", "")],
            previous_label="10 月",
            previous_categories={"餐饮": "500.00"},
        )
        facts_pos = insights.compute_insights(v_pos)
        self.assertEqual(len(facts_pos), 1)
        self.assertEqual(facts_pos[0]["kind"], "category_increase")
        self.assertEqual(facts_pos[0]["amount"], "200.00")
        self.assertIn("餐饮比 10 月多花 200.00 元（+40%）", facts_pos[0]["text"])
        self._assert_no_advice(facts_pos)

        # Negative 1: +90 yuan (< 100) even though +90%
        v_low_yuan = _make_view(
            "2026-11",
            [("2026-11-05", "餐饮", "示例餐厅", "190.00", "已确认", "")],
            previous_label="10 月",
            previous_categories={"餐饮": "100.00"},
        )
        self.assertEqual(insights.compute_insights(v_low_yuan), [])

        # Negative 2: +150 yuan (>= 100) but only +15% (< 20%)
        v_low_pct = _make_view(
            "2026-11",
            [("2026-11-05", "餐饮", "示例餐厅", "1150.00", "已确认", "")],
            previous_label="10 月",
            previous_categories={"餐饮": "1000.00"},
        )
        self.assertEqual(insights.compute_insights(v_low_pct), [])

    def test_large_expense_thresholds_and_pending_excluded(self):
        # Positive: median=100, single=600 (>= 3x median and >= 500)
        v_pos = _make_view("2026-11", [
            ("2026-11-01", "餐饮", "示例A", "80.00", "已确认", ""),
            ("2026-11-02", "餐饮", "示例B", "100.00", "已确认", ""),
            ("2026-11-03", "餐饮", "示例C", "100.00", "已确认", ""),
            ("2026-11-04", "餐饮", "示例D", "120.00", "已确认", ""),
            ("2026-11-10", "购物", "示例大件店", "600.00", "已确认", ""),
        ])
        facts = insights.compute_insights(v_pos)
        self.assertEqual(len(facts), 1)
        self.assertEqual(facts[0]["kind"], "large_expense")
        self.assertEqual(facts[0]["amount"], "600.00")
        self.assertIn("示例大件店", facts[0]["text"])
        self.assertIn("11-10", facts[0]["text"])
        self.assertIn("600.00", facts[0]["text"])
        self._assert_no_advice(facts)

        # Negative 1: >= 3x median (median=50, 3x=150) but < 500
        v_under_500 = _make_view("2026-11", [
            ("2026-11-01", "餐饮", "示例A", "40.00", "已确认", ""),
            ("2026-11-02", "餐饮", "示例B", "50.00", "已确认", ""),
            ("2026-11-03", "购物", "示例C", "400.00", "已确认", ""),
        ])
        self.assertEqual(insights.compute_insights(v_under_500), [])

        # Negative 2: >= 500 but < 3x median (median=250, 3x=750)
        v_under_3x = _make_view("2026-11", [
            ("2026-11-01", "餐饮", "示例A", "200.00", "已确认", ""),
            ("2026-11-02", "餐饮", "示例B", "250.00", "已确认", ""),
            ("2026-11-03", "购物", "示例C", "600.00", "已确认", ""),
        ])
        self.assertEqual(insights.compute_insights(v_under_3x), [])

        # Negative 3: pending txn must NOT trigger large_expense (only pending fact)
        v_pending = _make_view("2026-11", [
            ("2026-11-01", "餐饮", "示例A", "50.00", "已确认", ""),
            ("2026-11-02", "餐饮", "示例B", "60.00", "已确认", ""),
            ("2026-11-03", "购物", "示例待确认大额", "900.00", "待确认", ""),
        ])
        facts_p = insights.compute_insights(v_pending)
        self.assertEqual([f["kind"] for f in facts_p], ["pending"])
        self._assert_no_advice(facts_p)

    def test_new_recurring_cross_month_and_within_month(self):
        # Cross-month positive: 示例云盘 in 2026-11 (30.00) and 2026-12 (32.00, within ±10%), NOT in 2026-10
        m10 = _make_view("2026-10", [
            ("2026-10-05", "通讯", "示例老宽带", "99.00", "已确认", ""),
        ])
        m11 = _make_view("2026-11", [
            ("2026-11-05", "通讯", "示例老宽带", "99.00", "已确认", ""),
            ("2026-11-12", "通讯", "示例云盘", "30.00", "已确认", ""),
            ("2026-11-15", "娱乐", "示例波动店", "100.00", "已确认", ""),
        ])
        m12 = _make_view("2026-12", [
            ("2026-12-05", "通讯", "示例老宽带", "99.00", "已确认", ""),
            ("2026-12-12", "通讯", "示例云盘", "32.00", "已确认", ""),
            ("2026-12-15", "娱乐", "示例波动店", "130.00", "已确认", ""),  # +30% > ±10%
        ])
        facts = insights.compute_insights(m12, history=[m10, m11, m12])
        rec_facts = [f for f in facts if f["kind"] == "new_recurring"]
        self.assertEqual(len(rec_facts), 1)
        self.assertIn("示例云盘", rec_facts[0]["text"])
        self.assertNotIn("示例老宽带", rec_facts[0]["text"])
        self.assertNotIn("示例波动店", rec_facts[0]["text"])
        self._assert_no_advice(facts)

        # Within-month positive (no prior month): 2 same-amount charges
        m_sub = _make_view("2026-11", [
            ("2026-11-02", "娱乐", "示例会员", "25.00", "已确认", ""),
            ("2026-11-16", "娱乐", "示例会员", "25.00", "已确认", ""),
            ("2026-11-20", "餐饮", "示例餐馆", "40.00", "已确认", ""),
        ])
        facts_sub = insights.compute_insights(m_sub)
        self.assertEqual([f["kind"] for f in facts_sub], ["new_recurring"])
        self.assertIn("示例会员", facts_sub[0]["text"])
        self.assertIn("2 笔", facts_sub[0]["text"])
        self._assert_no_advice(facts_sub)

        # Within-month negative: same merchant with different amounts
        m_diff = _make_view("2026-11", [
            ("2026-11-02", "餐饮", "示例餐馆", "25.00", "已确认", ""),
            ("2026-11-16", "餐饮", "示例餐馆", "38.00", "已确认", ""),
        ])
        self.assertEqual(insights.compute_insights(m_diff), [])

    def test_insights_cap_at_three_and_plain_month_autofills_previous(self):
        # All 4 candidates present -> strictly capped at 3 (a, b, c; pending omitted because 3 already full)
        m11 = _make_view("2026-11", [
            ("2026-11-05", "餐饮", "示例餐厅", "200.00", "已确认", ""),
            ("2026-11-12", "通讯", "示例云盘", "50.00", "已确认", ""),
        ])
        m12 = _make_view("2026-12", [
            ("2026-12-01", "餐饮", "示例早餐", "30.00", "已确认", ""),
            ("2026-12-02", "餐饮", "示例午餐", "40.00", "已确认", ""),
            ("2026-12-03", "餐饮", "示例晚餐", "50.00", "已确认", ""),
            ("2026-12-05", "餐饮", "示例宴席", "900.00", "已确认", ""),
            ("2026-12-12", "通讯", "示例云盘", "50.00", "已确认", ""),
            ("2026-12-20", "购物", "示例未知", "180.00", "待确认", ""),
        ])
        facts = insights.compute_insights(m12, history=[m11, m12])
        self.assertEqual(len(facts), 3)
        self.assertEqual([f["kind"] for f in facts], ["category_increase", "large_expense", "new_recurring"])
        self._assert_no_advice(facts)

        # Plain `run_month.py month` also auto-fills previous from stored prior batch
        with tempfile.TemporaryDirectory(prefix="ledger-plain-month-prev-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            c1 = _write_alipay_csv(root / "c1.csv", [
                ("2026-10-05 10:00:00", "100.00", "支出", "余额", "示例食堂", "", "交易成功", "P-1"),
            ])
            code, q1, _ = _run_cli("month", "--data-dir", str(data_dir), "--month", "2026-10", "--inputs", str(c1))
            self.assertEqual(code, 0)
            a1 = root / "a1.json"
            a1.write_text(json.dumps([{"id": q1["questions"][0]["id"], "answer": "餐饮"}], ensure_ascii=False), encoding="utf-8")
            code, r1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-10", "--inputs", str(c1), "--answers", str(a1),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r1["action"], "exported")

            c2 = _write_alipay_csv(root / "c2.csv", [
                ("2026-11-05 10:00:00", "250.00", "支出", "余额", "示例食堂", "", "交易成功", "P-2"),
            ])
            code, r2, _ = _run_cli("month", "--data-dir", str(data_dir), "--month", "2026-11", "--inputs", str(c2))
            self.assertEqual(code, 0)
            self.assertEqual(r2["action"], "exported")
            self.assertEqual(r2["previous_month_used"], "2026-10")
            v2 = load_month(Path(r2["month_data"]))
            self.assertEqual(v2.previous_label, "10 月")
            self.assertEqual(v2.previous_expense, D("100.00"))

    def test_empty_insights_rendering_and_demo_insights(self):
        # Empty insights case renders EMPTY_INSIGHTS_TEXT cleanly on workbook, share PNG/PDF, and note
        empty_view = _make_view("2026-11", [
            ("2026-11-02", "工资收入", "示例公司", "5000.00", "已确认", ""),
            ("2026-11-05", "餐饮", "示例餐馆", "45.00", "已确认", ""),
        ])
        self.assertEqual(insights.compute_insights(empty_view), [])

        with tempfile.TemporaryDirectory(prefix="ledger-empty-ins-") as tmp:
            out_dir = Path(tmp) / "out"
            res = run_month.export_month(empty_view, out_dir)
            self.assertEqual(res["insights"], [])
            note_text = Path(res["note"]).read_text(encoding="utf-8")
            self.assertIn(insights.INSIGHTS_TITLE, note_text)
            self.assertIn(insights.EMPTY_INSIGHTS_TEXT, note_text)

            wb = openpyxl.load_workbook(res["workbook"])
            try:
                self.assertEqual(wb["总览"]["B18"].value.strip(), insights.INSIGHTS_TITLE)
                self.assertEqual(wb["总览"]["B19"].value.strip(), insights.EMPTY_INSIGHTS_TEXT)
            finally:
                wb.close()
        self.assertTrue(png_bytes(empty_view).startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(pdf_bytes(empty_view).startswith(b"%PDF"))

        # Demo month has >= 1 insight and single-month 累计 note
        with tempfile.TemporaryDirectory(prefix="ledger-demo-ins-") as tmp:
            demo_res = run_month.demo(Path(tmp))
            self.assertTrue(demo_res["ok"])
            self.assertGreaterEqual(len(demo_res["insights"]), 1)
            self._assert_no_advice(demo_res["insights"])
            demo_note = Path(demo_res["note"]).read_text(encoding="utf-8")
            self.assertIn(insights.INSIGHTS_TITLE, demo_note)
            self.assertIn(demo_res["insights"][0]["text"], demo_note)
            wb_demo = openpyxl.load_workbook(demo_res["workbook"])
            try:
                self.assertEqual(wb_demo.sheetnames[:4], ["总览", "明细", "分类汇总", "累计"])
                self.assertIn("从下个月起，这里会显示每月变化", str(wb_demo["累计"]["B5"].value))
                self.assertEqual(wb_demo["总览"]["B18"].value.strip(), insights.INSIGHTS_TITLE)
            finally:
                wb_demo.close()


    def test_large_expense_skips_recurring_fixed(self):
        # 居住 + 房东/物业 is excluded even without a prior month
        housing = _make_view("2026-12", [
            ("2026-12-01", "餐饮", "示例早餐", "40.00", "已确认", ""),
            ("2026-12-02", "餐饮", "示例午餐", "50.00", "已确认", ""),
            ("2026-12-03", "日用", "示例超市", "80.00", "已确认", ""),
            ("2026-12-07", "居住", "示例房东", "2250.00", "已确认", "房租"),
            ("2026-12-07", "居住", "示例物业", "250.00", "已确认", ""),
        ])
        facts = insights.compute_insights(housing)
        self.assertFalse(any(f["kind"] == "large_expense" for f in facts), facts)
        self._assert_no_advice(facts)

        # Same merchant and similar amount (±10%) in a prior month is excluded
        prior = _make_view("2026-11", [
            ("2026-11-01", "餐饮", "示例早餐", "40.00", "已确认", ""),
            ("2026-11-08", "教育", "示例培训班", "800.00", "已确认", ""),
        ])
        current = _make_view("2026-12", [
            ("2026-12-01", "餐饮", "示例早餐", "42.00", "已确认", ""),
            ("2026-12-02", "餐饮", "示例午餐", "50.00", "已确认", ""),
            ("2026-12-08", "教育", "示例培训班", "820.00", "已确认", ""),  # +2.5% vs 800
        ])
        facts_r = insights.compute_insights(current, history=[prior, current])
        self.assertFalse(any(f["kind"] == "large_expense" for f in facts_r), facts_r)

        # A new one-off large spend is still reported; recurring rent is skipped
        mixed = _make_view("2026-12", [
            ("2026-12-01", "餐饮", "示例早餐", "40.00", "已确认", ""),
            ("2026-12-02", "餐饮", "示例午餐", "50.00", "已确认", ""),
            ("2026-12-03", "日用", "示例超市", "80.00", "已确认", ""),
            ("2026-12-07", "居住", "示例房东", "2250.00", "已确认", ""),
            ("2026-12-20", "购物", "示例大件店", "900.00", "已确认", ""),
        ])
        facts_m = insights.compute_insights(mixed, history=[prior, mixed])
        large = [f for f in facts_m if f["kind"] == "large_expense"]
        self.assertEqual(len(large), 1)
        self.assertIn("示例大件店", large[0]["text"])
        self.assertNotIn("示例房东", large[0]["text"])
        self._assert_no_advice(facts_m)

    def test_pending_banner_hides_bank_serial_and_long_history_breaks_cleanly(self):
        from export_workbook import LANDSCAPE_A4_USABLE_PT, _rows_height, workbook_bytes
        from questions import BANK_SERIAL_LABEL, display_merchant, format_pending_banner, purpose_question

        self.assertEqual(display_merchant("202612-08-279"), BANK_SERIAL_LABEL)
        self.assertEqual(display_merchant("T20261103-08"), BANK_SERIAL_LABEL)
        self.assertEqual(display_merchant("示例超市"), "示例超市")
        prompt = purpose_question(date="2026-12-03", merchant="202612-08-279", amount="147.20", source="招商银行")
        self.assertIn(BANK_SERIAL_LABEL, prompt)
        self.assertNotIn("202612-08-279", prompt)

        view = _make_view("2026-12", [
            ("2026-12-03", "购物", "202612-08-279", "147.20", "待确认", "202612-08-279"),
            ("2026-12-05", "购物", "202612-10-964", "214.13", "待确认", ""),
            ("2026-12-11", "购物", "202612-19-971", "4.60", "待确认", ""),
            ("2026-12-12", "购物", "示例超市", "80.00", "已确认", ""),
        ])
        view.transactions[0].source = "招商银行"
        view.transactions[0].member = "爱人"
        view.transactions[1].source = "招商银行"
        view.transactions[1].member = "爱人"
        view.transactions[2].source = "招商银行"
        view.transactions[2].member = "我"
        banner = format_pending_banner(view.pending)
        self.assertIn("12-03 招商银行 147.20 元（爱人）", banner)
        self.assertIn("另有 1 笔", banner)
        self.assertNotIn("202612-08-279", banner)
        self.assertNotIn("202612-10-964", banner)

        wb = openpyxl.load_workbook(io.BytesIO(workbook_bytes(view)))
        try:
            callout = str(wb["总览"]["B16"].value)
            self.assertIn("12-03 招商银行 147.20 元（爱人）", callout)
            self.assertIn("另有 1 笔", callout)
            self.assertNotIn("202612-08-279", callout)
        finally:
            wb.close()
        self.assertTrue(png_bytes(view).startswith(bytes((0x89, 0x50, 0x4E, 0x47, 13, 10, 26, 10))))

        # 12 stored months cannot fit on one landscape page: break before the category table
        months = []
        for index in range(1, 13):
            mon = f"2026-{index:02d}"
            months.append(_make_view(mon, [
                (f"{mon}-05", "工资收入", "示例公司", "10000.00", "已确认", ""),
                (f"{mon}-08", "餐饮", "示例食堂", "800.00", "已确认", ""),
                (f"{mon}-10", "居住", "示例房东", "2500.00", "已确认", ""),
            ]))
        long_wb = openpyxl.load_workbook(io.BytesIO(workbook_bytes(months[-1], history=months)))
        try:
            cum = long_wb["累计"]
            self.assertFalse(cum.sheet_properties.pageSetUpPr.fitToPage)
            self.assertEqual(cum.page_setup.scale, 100)
            breaks = [brk.id for brk in (cum.row_breaks.brk or [])]
            self.assertEqual(len(breaks), 1)
            title_row = next(r for r in range(1, cum.max_row + 1) if cum.cell(r, 2).value == "各月分类支出（元）")
            self.assertEqual(breaks[0], title_row - 1)
            last = int("".join(ch for ch in str(cum.print_area).split(":")[-1] if ch.isdigit()))
            self.assertLessEqual(_rows_height(cum, 1, 4) + _rows_height(cum, title_row, last), LANDSCAPE_A4_USABLE_PT)
        finally:
            long_wb.close()




if __name__ == "__main__":
    unittest.main()
