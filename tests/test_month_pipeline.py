"""End-to-end tests for one-shot `run_month.py month` pipeline and household merchant memory.

Uses only fictional data generated at test time inside temporary directories.
"""
from __future__ import annotations

import csv
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import openpyxl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import memory
import run_month
from month_view import load_month
from questions import purpose_question


def _run_cli(*argv: str) -> tuple[int, dict, str]:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
        code = run_month.main(list(argv))
    out_text = stdout_buf.getvalue().strip()
    assert "Traceback" not in out_text, f"unexpected traceback on stdout: {out_text}"
    payload = json.loads(out_text)
    return code, payload, stderr_buf.getvalue()


def _write_alipay_csv(path: Path, rows: list[tuple[str, str, str, str, str, str, str, str]]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["交易时间", "金额", "收/支", "收/付款方式", "交易对方", "商品说明", "交易状态", "交易订单号"])
        for row in rows:
            writer.writerow(row)
    return path


def _write_wechat_xlsx(path: Path, rows: list[tuple[str, str, str, str, str, str, str, str]]) -> Path:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["虚构演示账单"])
    sheet.append(["交易时间", "金额(元)", "收/支", "支付方式", "交易对方", "商品", "当前状态", "交易单号"])
    for row in rows:
        sheet.append(list(row))
    book.save(path)
    book.close()
    return path


def _write_icbc_csv(path: Path, rows: list[tuple[str, str, str, str, str, str, str, str, str]]) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["交易日期", "摘要", "收入金额", "支出金额", "余额", "对方户名", "交易场所", "币种", "交易订单号"])
        for row in rows:
            writer.writerow(row)
    return path


def _write_encrypted_pdf(path: Path) -> Path:
    raw = (
        b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
        b"trailer\n<< /Size 2 /Root 1 0 R /Encrypt 9 0 R >>\nstartxref\n9\n%%EOF\n"
    )
    path.write_bytes(raw)
    return path


def _write_blank_pdf(path: Path) -> Path:
    raw = (
        b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
        b"trailer\n<< /Size 2 /Root 1 0 R >>\nstartxref\n9\n%%EOF\n"
    )
    path.write_bytes(raw)
    return path


class MonthPipelineTests(unittest.TestCase):
    def test_one_shot_month_with_four_sources_and_progress(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-4src-") as tmp:
            root = Path(tmp)
            data_dir = root / "private-data"
            src_dir = root / "sources"
            # Reuse materialize_sources from run_month.py on a fictional subset covering alipay/wechat/icbc/cmb
            demo_view = load_month(run_month.DEMO_FIXTURE)
            picked = []
            want = {"工商银行", "招商银行", "支付宝", "微信支付"}
            seen = set()
            for txn in demo_view.transactions:
                if txn.source in want and txn.source not in seen and txn.amount > 0 and txn.confirmed:
                    # Keep all under single owner "我" for clean single-member auto assignment
                    clone = type(txn)(
                        txn_id=txn.txn_id,
                        date=txn.date,
                        member="我",
                        category=txn.category,
                        merchant=txn.merchant,
                        amount=txn.amount,
                        source=txn.source,
                        note=txn.note,
                        status="已确认",
                    )
                    picked.append(clone)
                    seen.add(txn.source)
            demo_view.members = ["我"]
            demo_view.transactions = picked
            run_month.materialize_sources(demo_view, src_dir)
            inputs = sorted(src_dir.iterdir())
            self.assertEqual(len(inputs), 4)

            # Step 1: initial run returns needs_answers + progress lines
            code, res1, err1 = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-11",
                "--inputs", *[str(p) for p in inputs],
            )
            self.assertEqual(code, 0)
            self.assertTrue(res1["ok"])
            self.assertEqual(res1["action"], "needs_answers")
            self.assertEqual(len(res1["questions"]), 4)
            self.assertIn("第 1 步/共 4 步", err1)
            self.assertTrue(Path(res1["answers_template"]).is_file())
            self.assertTrue((data_dir / "config.json").is_file())

            # Step 2: answer all 4 questions (one as income, three as expense)
            answers = []
            for q in res1["questions"]:
                cat = "工资收入" if "工资收入" in q["options"] else "餐饮"
                answers.append({"id": q["id"], "answer": cat})
            answers_path = root / "answers.json"
            answers_path.write_text(json.dumps(answers, ensure_ascii=False), encoding="utf-8")

            code2, res2, err2 = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-11",
                "--inputs", *[str(p) for p in inputs],
                "--answers", str(answers_path),
            )
            self.assertEqual(code2, 0)
            self.assertTrue(res2["ok"])
            self.assertEqual(res2["action"], "exported")
            self.assertIn("第 4 步/共 4 步", err2)
            self.assertTrue(len(res2["progress"]) >= 4)

            batch_dir = Path(res2["batch_dir"])
            self.assertEqual(batch_dir.name, "batch-001")
            for filename in ("月报.xlsx", "核对说明.txt", "月度数据.json"):
                self.assertTrue((batch_dir / filename).is_file(), filename)
            for filename in ("分享.png", "分享.pdf"):
                self.assertFalse((batch_dir / filename).exists(), filename)
            self.assertEqual(res2["close_status"], "complete")
            self.assertEqual(res2["status_text"], "交来的账单都已确认完。")

            # Running a second time creates batch-002 without overwriting batch-001
            code3, res3, _err3 = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-11",
                "--inputs", *[str(p) for p in inputs],
            )
            self.assertEqual(code3, 0)
            self.assertEqual(res3["action"], "exported")
            self.assertEqual(Path(res3["batch_dir"]).name, "batch-002")
            self.assertTrue((batch_dir / "月报.xlsx").is_file())

    def test_needs_answers_pending_stays_out_of_net_expenses_and_owner_prompt(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-pending-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            ali = _write_alipay_csv(root / "ali.csv", [
                ("2026-12-03 09:00:00", "50.00", "支出", "余额", "示例面馆", "早餐", "交易成功", "ALI-01"),
                ("2026-12-05 14:00:00", "320.00", "支出", "余额", "某某商店", "", "交易成功", "ALI-02"),
            ])
            wxt = _write_wechat_xlsx(root / "wx.xlsx", [
                ("2026-12-06 18:00:00", "100.00", "支出", "零钱", "示例超市", "日用品", "支付成功", "WX-01"),
            ])
            # Multi-member config with two members; omit --member for wx.xlsx -> asks owner first
            data_dir.mkdir(parents=True)
            (data_dir / "config.json").write_text(json.dumps({
                "schema_version": 1,
                "currency": "CNY",
                "owners": ["wo", "partner"],
                "required_streams": [
                    {"owner": "wo", "source_type": "alipay", "account": "Assets:Wo:Bank"},
                    {"owner": "partner", "source_type": "wechat", "account": "Assets:Partner:Bank"},
                ],
                "members": [
                    {"label": "我", "id": "wo", "account": "Assets:Wo:Bank"},
                    {"label": "爱人", "id": "partner", "account": "Assets:Partner:Bank"},
                ],
            }, ensure_ascii=False), encoding="utf-8")

            code0, res0, _ = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-12",
                "--inputs", str(ali), str(wxt),
                "--member", f"我={ali}",
            )
            self.assertEqual(code0, 0)
            self.assertEqual(res0["action"], "needs_answers")
            self.assertEqual(res0["questions"][0]["kind"], "owner")
            self.assertIn("这份账单", res0["questions"][0]["text"])
            self.assertEqual(res0["questions"][0]["options"], ["我", "爱人"])

            owner_ans = root / "owner_ans.json"
            owner_ans.write_text(json.dumps([
                {"id": res0["questions"][0]["id"], "answer": "爱人"}
            ], ensure_ascii=False), encoding="utf-8")

            code1, res1, _ = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-12",
                "--inputs", str(ali), str(wxt),
                "--member", f"我={ali}",
                "--answers", str(owner_ans),
            )
            self.assertEqual(code1, 0)
            self.assertEqual(res1["action"], "needs_answers")
            self.assertEqual(len(res1["questions"]), 3)

            # Answer one row as pending ("先这样"), the other two as confirmed categories
            ans_list = []
            for q in res1["questions"]:
                if "某某商店" in q["text"]:
                    ans_list.append({"id": q["id"], "answer": "pending"})
                elif "示例面馆" in q["text"]:
                    ans_list.append({"id": q["id"], "answer": "餐饮"})
                else:
                    ans_list.append({"id": q["id"], "answer": "日用"})
            ans_path = root / "purpose_ans.json"
            ans_path.write_text(json.dumps(ans_list, ensure_ascii=False), encoding="utf-8")

            code2, res2, _ = _run_cli(
                "month",
                "--data-dir", str(data_dir),
                "--month", "2026-12",
                "--inputs", str(ali), str(wxt),
                "--member", f"我={ali}",
                "--answers", str(ans_path),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(res2["action"], "exported")
            # Pending 320.00 stays OUT of net expenses (only 50 + 100 = 150.00)
            self.assertEqual(res2["net_expenses"], "150.00")
            self.assertEqual(res2["pending_count"], 1)
            self.assertEqual(res2["pending_amount"], "320.00")

    def test_unknown_format_encrypted_pdf_scanned_pdf_and_missing_source(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-errors-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"

            # 1) Unknown format
            unknown = root / "mystery.txt"
            unknown.write_text("hello world\n", encoding="utf-8")
            code, res, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12", "--inputs", str(unknown),
            )
            self.assertEqual(code, 1)
            self.assertFalse(res["ok"])
            self.assertIn("mystery.txt", res["error"])
            self.assertIn("what_you_can_do", res)

            # 2) Encrypted PDF without password
            locked = _write_encrypted_pdf(root / "boc_locked.pdf")
            code, res, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12", "--inputs", str(locked),
            )
            self.assertEqual(code, 1)
            self.assertFalse(res["ok"])
            self.assertEqual(res["action"], "needs_password")
            self.assertIn("boc_locked.pdf", res["error"])
            self.assertIn("密码", res["error"])
            self.assertIn("what_you_can_do", res)
            self.assertEqual(res["questions"][0]["kind"], "password")

            # 3) Scanned PDF without text
            scanned = _write_blank_pdf(root / "scan.pdf")

            class BlankPage:
                def extract_text(self):
                    return ""

            class BlankPDF:
                pages = [BlankPage()]

                def close(self):
                    return None

            with patch("parsers.banks.pdfplumber.open", return_value=BlankPDF()):
                code, res, _ = _run_cli(
                    "month", "--data-dir", str(data_dir), "--month", "2026-12", "--inputs", str(scanned),
                )
            self.assertEqual(code, 1)
            self.assertFalse(res["ok"])
            self.assertIn("文字识别", res["error"])
            self.assertIn("what_you_can_do", res)

            # 4) Missing source configured -> plain warning in result and in 核对说明.txt
            data_dir2 = root / "private-missing"
            data_dir2.mkdir()
            (data_dir2 / "config.json").write_text(json.dumps({
                "schema_version": 1,
                "currency": "CNY",
                "owners": ["wo"],
                "required_streams": [{"owner": "wo", "source_type": "alipay", "account": "Assets:Wo:Bank"}],
                "members": [{"label": "我", "id": "wo", "account": "Assets:Wo:Bank"}],
                "sources": ["支付宝", "建设银行"],
            }, ensure_ascii=False), encoding="utf-8")
            ali = _write_alipay_csv(root / "ali_only.csv", [
                ("2026-12-02 12:00:00", "25.00", "支出", "余额", "示例面馆", "午饭", "交易成功", "ALI-M1"),
            ])
            code, res1, _ = _run_cli(
                "month", "--data-dir", str(data_dir2), "--month", "2026-12", "--inputs", str(ali),
            )
            self.assertEqual(code, 0)
            self.assertEqual(res1["action"], "needs_answers")
            self.assertIn("建设银行", res1["missing_sources"])
            self.assertTrue(any("建设银行" in w for w in res1["warnings"]))

            ans = root / "m_ans.json"
            ans.write_text(json.dumps([{"id": res1["questions"][0]["id"], "answer": "餐饮"}], ensure_ascii=False), encoding="utf-8")
            code2, res2, _ = _run_cli(
                "month", "--data-dir", str(data_dir2), "--month", "2026-12", "--inputs", str(ali), "--answers", str(ans),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(res2["action"], "exported")
            self.assertIn("建设银行", res2["missing_sources"])
            note_text = Path(res2["note"]).read_text(encoding="utf-8")
            self.assertIn("建设银行", note_text)
            self.assertIn("没花钱", note_text)

            # 5) Refuses data_dir inside git repo
            code_git, res_git, _ = _run_cli(
                "month", "--data-dir", str(ROOT / "tmp-bad"), "--month", "2026-12", "--inputs", str(ali),
            )
            self.assertEqual(code_git, 1)
            self.assertFalse(res_git["ok"])
            self.assertIn("what_you_can_do", res_git)


class MerchantMemoryTests(unittest.TestCase):
    def test_normalization_and_no_plaintext_stored(self):
        self.assertEqual(memory.normalize_merchant("示例充电站"), memory.normalize_merchant("示例充电站(东湖店)"))
        self.assertEqual(memory.normalize_merchant("示例充电站"), memory.normalize_merchant("示例充电站（东湖店）"))
        self.assertEqual(memory.normalize_merchant("示例充电站"), memory.normalize_merchant("示例充电站 东湖分店"))
        self.assertEqual(memory.normalize_merchant("示例充电站"), memory.normalize_merchant("示例充电站-西湖门店"))
        self.assertNotEqual(memory.normalize_merchant("示例火锅店"), memory.normalize_merchant("示例花店"))

        with tempfile.TemporaryDirectory(prefix="ledger-mem-plain-") as tmp:
            data_dir = Path(tmp) / "private"
            memory.record(
                data_dir,
                merchant="示例充电站",
                direction="expense",
                category="交通",
                confirmation_ref="q-test-1",
            )
            rules_root = data_dir / "rules" / "merchants"
            files = list(rules_root.rglob("*.json"))
            self.assertEqual(len(files), 1)
            for path in files:
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("示例充电站", text)
                self.assertIn("示…", text)

    def test_memory_auto_categorize_cross_member_branch_mixed_conflict_refund_transfer_forget_readback(self):
        with tempfile.TemporaryDirectory(prefix="ledger-mem-e2e-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            data_dir.mkdir()
            (data_dir / "config.json").write_text(json.dumps({
                "schema_version": 1,
                "currency": "CNY",
                "owners": ["wo", "partner"],
                "required_streams": [
                    {"owner": "wo", "source_type": "alipay", "account": "Assets:Wo:Bank"},
                ],
                "members": [
                    {"label": "我", "id": "wo", "account": "Assets:Wo:Bank"},
                    {"label": "爱人", "id": "partner", "account": "Assets:Partner:Bank"},
                ],
                "auto_initialized": True,
            }, ensure_ascii=False), encoding="utf-8")

            # Month 1 (2026-11): confirm 示例充电站 -> 交通, 示例综合超市 -> mixed, 示例百货 -> 购物 & 日用 (conflict),
            # plus a refund and a transfer (neither should be remembered), plus 只这一笔 (not remembered)
            m1_ali = _write_alipay_csv(root / "m1_ali.csv", [
                ("2026-11-02 10:00:00", "45.00", "支出", "余额", "示例充电站", "充电", "交易成功", "M1-1"),
                ("2026-11-03 11:00:00", "80.00", "支出", "余额", "示例综合超市", "采购", "交易成功", "M1-2"),
                ("2026-11-04 12:00:00", "120.00", "支出", "余额", "示例百货", "物品A", "交易成功", "M1-3"),
                ("2026-11-05 13:00:00", "60.00", "支出", "余额", "示例百货", "物品B", "交易成功", "M1-4"),
                ("2026-11-06 14:00:00", "55.00", "支出", "余额", "示例临时店", "临时买", "交易成功", "M1-5"),
                ("2026-11-07 15:00:00", "68.00", "支出", "余额", "示例退款咖啡", "咖啡", "交易成功", "M1-6"),
                ("2026-11-07 16:00:00", "68.00", "收入", "余额", "示例退款咖啡", "当日退款", "退款成功", "M1-7"),
                ("2026-11-08 17:00:00", "500.00", "支出", "余额", "信用卡还款", "还款", "交易成功", "M1-8"),
            ])

            code, r1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11",
                "--inputs", str(m1_ali), "--member", f"我={m1_ali}",
            )
            self.assertEqual(code, 0)
            self.assertEqual(r1["action"], "needs_answers")

            m1_answers = []
            baihuo_qs = [q for q in r1["questions"] if "示例百货" in q["text"]]
            self.assertEqual(len(baihuo_qs), 1)
            self.assertIn("2 笔", baihuo_qs[0]["text"])
            self.assertIn("180.00", baihuo_qs[0]["text"])
            for q in r1["questions"]:
                text = q["text"]
                if q["kind"] == "refund":
                    m1_answers.append({"id": q["id"], "answer": "refund", "category": "餐饮"})
                elif q["kind"] == "transfer":
                    m1_answers.append({"id": q["id"], "answer": "transfer"})
                elif "示例充电站" in text:
                    # Remember by default (no explicit remember flag needed)
                    self.assertEqual(q.get("suggested"), "交通")
                    self.assertEqual(q["options"][0], "建议：交通")
                    m1_answers.append({"id": q["id"], "answer": "交通"})
                elif "示例综合超市" in text:
                    m1_answers.append({"id": q["id"], "answer": "日用", "mixed": True})
                elif "示例百货" in text:
                    m1_answers.append({"id": q["id"], "answer": "购物"})
                elif "示例临时店" in text:
                    m1_answers.append({"id": q["id"], "answer": "购物", "remember": False})
                elif "示例退款咖啡" in text:
                    m1_answers.append({"id": q["id"], "answer": "餐饮", "remember": False})
            m1_ans_path = root / "m1_ans.json"
            m1_ans_path.write_text(json.dumps(m1_answers, ensure_ascii=False), encoding="utf-8")

            code, r1_done, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11",
                "--inputs", str(m1_ali), "--member", f"我={m1_ali}",
                "--answers", str(m1_ans_path),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r1_done["action"], "exported")
            self.assertEqual(r1_done["excluded_non_spending"], 1)

            # Simulate a second conflicting confirmation for 示例百货 (购物 vs 日用)
            memory.record(
                data_dir,
                merchant="示例百货",
                direction="expense",
                category="日用",
                confirmation_ref="second-conflict-confirmation",
            )

            # Verify plaintext merchant names are never stored in rules/merchants
            for path in (data_dir / "rules" / "merchants").rglob("*.json"):
                raw_text = path.read_text(encoding="utf-8")
                for secret_name in ("示例充电站", "示例综合超市", "示例百货", "示例临时店", "示例退款咖啡", "信用卡还款"):
                    self.assertNotIn(secret_name, raw_text)

            # Verify refunds & transfers & remember=False were NEVER remembered
            self.assertEqual(memory.lookup(data_dir, "示例退款咖啡", "income")["status"], "none")
            self.assertEqual(memory.lookup(data_dir, "信用卡还款", "expense")["status"], "none")
            self.assertEqual(memory.lookup(data_dir, "示例临时店", "expense")["status"], "none")
            self.assertEqual(memory.lookup(data_dir, "示例充电站", "expense")["status"], "match")
            self.assertEqual(memory.lookup(data_dir, "示例充电站(东湖店)", "expense")["category"], "交通")
            self.assertEqual(memory.lookup(data_dir, "示例综合超市", "expense")["status"], "mixed")
            self.assertEqual(memory.lookup(data_dir, "示例百货", "expense")["status"], "conflict")

            # Month 2 (2026-12):
            # - 爱人 (different member!) goes to "示例充电站(东湖店)" -> auto-categorized as 交通 without question!
            # - 我 goes to "示例综合超市" (mixed) -> MUST ask!
            # - 我 goes to "示例百货" (conflict) -> MUST ask and show BOTH 购物 and 日用!
            m2_partner = _write_wechat_xlsx(root / "m2_partner.xlsx", [
                ("2026-12-03 08:30:00", "38.00", "支出", "零钱", "示例充电站(东湖店)", "充电", "支付成功", "M2-1"),
            ])
            m2_wo = _write_alipay_csv(root / "m2_wo.csv", [
                ("2026-12-04 09:00:00", "90.00", "支出", "余额", "示例综合超市", "买东西", "交易成功", "M2-2"),
                ("2026-12-05 10:00:00", "75.00", "支出", "余额", "示例百货", "买东西", "交易成功", "M2-3"),
            ])

            code, r2, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12",
                "--inputs", str(m2_partner), str(m2_wo),
                "--member", f"爱人={m2_partner}", "--member", f"我={m2_wo}",
            )
            self.assertEqual(code, 0)
            self.assertEqual(r2["action"], "needs_answers")
            # 示例充电站(东湖店) was auto-categorized for 爱人, so only 2 questions remain!
            self.assertEqual(len(r2["auto_categorized"]), 1)
            self.assertEqual(r2["auto_categorized"][0]["merchant"], "示例充电站(东湖店)")
            self.assertEqual(r2["auto_categorized"][0]["category"], "交通")
            self.assertEqual(r2["auto_categorized"][0]["member"], "爱人")
            self.assertEqual(len(r2["questions"]), 2)
            q_texts = [q["text"] for q in r2["questions"]]
            self.assertTrue(any("示例综合超市" in t for t in q_texts))
            conflict_q = next(t for t in q_texts if "示例百货" in t)
            self.assertIn("购物", conflict_q)
            self.assertIn("日用", conflict_q)

            # Answer Month 2 questions and export
            m2_ans = root / "m2_ans.json"
            m2_ans.write_text(json.dumps([
                {"id": q["id"], "answer": "日用" if "示例综合超市" in q["text"] else "购物"}
                for q in r2["questions"]
            ], ensure_ascii=False), encoding="utf-8")
            code, r2_done, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12",
                "--inputs", str(m2_partner), str(m2_wo),
                "--member", f"爱人={m2_partner}", "--member", f"我={m2_wo}",
                "--answers", str(m2_ans),
            )
            self.assertEqual(code, 0)
            self.assertEqual(r2_done["action"], "exported")
            self.assertEqual(len(r2_done["auto_categorized"]), 1)
            note_text = Path(r2_done["note"]).read_text(encoding="utf-8")
            self.assertIn("按你之前的习惯自动归了这几笔：", note_text)
            self.assertIn("示例充电站(东湖店)", note_text)
            self.assertIn("交通", note_text)

            # Readback edit in Month 2's 月报.xlsx: change 示例充电站(东湖店) from 交通 -> 日用
            m2_wb_path = Path(r2_done["workbook"])
            book = openpyxl.load_workbook(m2_wb_path)
            detail = book["明细"]
            edited_row = None
            for row_idx in range(5, detail.max_row + 1):
                if detail.cell(row_idx, 5).value == "示例充电站(东湖店)":
                    detail.cell(row_idx, 4, "日用")
                    edited_row = row_idx
                    break
            self.assertIsNotNone(edited_row)
            book.save(m2_wb_path)
            book.close()

            # Month 3 (2027-01): pipeline runs readback on 2026-12 first, updates memory to 日用,
            # then auto-categorizes 示例充电站 as 日用 WITHOUT asking!
            m3_icbc = _write_icbc_csv(root / "m3_icbc.csv", [
                ("2027-01-04", "充电", "", "42.00", "900.00", "示例充电站", "", "CNY", "M3-1"),
            ])
            code, r3, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2027-01",
                "--inputs", str(m3_icbc), "--member", f"我={m3_icbc}",
            )
            self.assertEqual(code, 0)
            self.assertEqual(r3["action"], "exported")
            self.assertEqual(len(r3["readback_updates"]), 1)
            self.assertEqual(r3["readback_updates"][0]["new_category"], "日用")
            self.assertEqual(r3["auto_categorized"][0]["category"], "日用")
            self.assertEqual(memory.lookup(data_dir, "示例充电站", "expense")["category"], "日用")

            # Forget via CLI -> retires the rule so next run asks again
            code_f, res_f, _ = _run_cli(
                "forget", "--data-dir", str(data_dir), "--merchant", "示例充电站",
            )
            self.assertEqual(code_f, 0)
            self.assertTrue(res_f["ok"])
            self.assertGreaterEqual(res_f["retired_count"], 1)
            self.assertEqual(memory.lookup(data_dir, "示例充电站", "expense")["status"], "none")

            # Next run (2027-02) asks again for 示例充电站
            m4_icbc = _write_icbc_csv(root / "m4_icbc.csv", [
                ("2027-02-04", "充电", "", "40.00", "860.00", "示例充电站", "", "CNY", "M4-1"),
            ])
            code, r4, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2027-02",
                "--inputs", str(m4_icbc), "--member", f"我={m4_icbc}",
            )
            self.assertEqual(code, 0)
            self.assertEqual(r4["action"], "needs_answers")
            self.assertEqual(len(r4["questions"]), 1)
            self.assertIn("示例充电站", r4["questions"][0]["text"])

    def test_ambiguous_duplicate_asks_and_password_is_never_logged_or_saved(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-dup-pw-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            icbc = _write_icbc_csv(root / "icbc.csv", [
                ("2026-12-10", "餐饮", "", "88.00", "912.00", "示例烤肉", "", "CNY", "ICBC-1"),
            ])
            ali = _write_alipay_csv(root / "ali.csv", [
                ("2026-12-10 12:30:00", "88.00", "支出", "余额", "示例烤肉", "午饭", "交易成功", "ALI-1"),
            ])

            code, res1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12",
                "--inputs", str(icbc), str(ali),
            )
            self.assertEqual(code, 0)
            self.assertEqual(res1["action"], "needs_answers")
            dup_qs = [q for q in res1["questions"] if q["kind"] == "duplicate"]
            self.assertEqual(len(dup_qs), 1)
            self.assertIn("示例烤肉", dup_qs[0]["text"])

            # Answer "same" + purpose "餐饮" -> only 1 transaction (88.00, not 176.00)
            purpose_qs = [q for q in res1["questions"] if q["kind"] == "purpose"]
            ans_same = root / "ans_same.json"
            ans_same.write_text(json.dumps(
                [{"id": dup_qs[0]["id"], "answer": "same"}]
                + [{"id": q["id"], "answer": "餐饮"} for q in purpose_qs],
                ensure_ascii=False,
            ), encoding="utf-8")
            code2, res2, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12",
                "--inputs", str(icbc), str(ali), "--answers", str(ans_same),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(res2["action"], "exported")
            self.assertEqual(res2["net_expenses"], "88.00")

            # Encrypted PDF with --password: password passed in memory, never written to disk or stdout/stderr
            locked = _write_encrypted_pdf(root / "locked_cmb.pdf")
            secret_pw = "SYNTHETIC-SECRET-PW-999"
            seen_pw = {}

            class Page:
                def extract_text(self):
                    return "2026-12-11 CNY -25.00 975.00 T-LOCKED-1"

            class FakePDF:
                pages = [Page()]

                def close(self):
                    return None

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            def fake_open(*args, **kwargs):
                seen_pw["pw"] = kwargs.get("password")
                return FakePDF()

            with patch("parsers.banks.pdfplumber.open", fake_open), patch("parse_cmb.pdfplumber.open", fake_open):
                code_pw, res_pw, err_pw = _run_cli(
                    "month", "--data-dir", str(data_dir), "--month", "2026-12",
                    "--inputs", str(locked), "--password", f"{locked.name}={secret_pw}",
                )
            self.assertEqual(code_pw, 0)
            self.assertEqual(seen_pw["pw"], secret_pw)
            self.assertNotIn(secret_pw, json.dumps(res_pw, ensure_ascii=False))
            self.assertNotIn(secret_pw, err_pw)
            for path in data_dir.rglob("*.json"):
                self.assertNotIn(secret_pw, path.read_text(encoding="utf-8"))

            # Direct memory guard checks for loan / advance / transfer / refund
            self.assertIsNone(memory.record(data_dir, merchant="示例借款", direction="expense", category="购物", confirmation_ref="q-1", event_type="loan"))
            self.assertIsNone(memory.record(data_dir, merchant="示例代付", direction="expense", category="购物", confirmation_ref="q-2", event_type="advance"))
            self.assertIsNone(memory.record(data_dir, merchant="示例划转", direction="expense", category="购物", confirmation_ref="q-3", event_type="transfer"))
            self.assertIsNone(memory.record(data_dir, merchant="示例退货", direction="expense", category="购物", confirmation_ref="q-4", is_refund=True))

    def test_grouped_purpose_questions_suggested_category_and_refund_as_expense(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-group-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            ali = _write_alipay_csv(root / "group_ali.csv", [
                ("2026-11-01 12:00:00", "20.00", "支出", "余额", "示例食堂", "", "交易成功", "G-1"),
                ("2026-11-03 12:10:00", "35.00", "支出", "余额", "示例食堂(东湖店)", "", "交易成功", "G-2"),
                ("2026-11-05 12:20:00", "55.00", "支出", "余额", "示例食堂", "", "交易成功", "G-3"),
                ("2026-11-06 10:00:00", "40.00", "支出", "余额", "示例咖啡馆", "", "交易成功", "G-4"),
                ("2026-11-06 11:00:00", "40.00", "收入", "余额", "示例咖啡馆", "当日退款", "退款成功", "G-5"),
            ])

            code, res1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11", "--inputs", str(ali),
            )
            self.assertEqual(code, 0)
            self.assertEqual(res1["action"], "needs_answers")
            # 3 rows of 示例食堂 -> 1 grouped question; 1 row of 示例咖啡馆 expense -> 1 question; 1 refund -> 1 question
            purpose_qs = [q for q in res1["questions"] if q["kind"] == "purpose"]
            refund_qs = [q for q in res1["questions"] if q["kind"] == "refund"]
            self.assertEqual(len(purpose_qs), 2)
            self.assertEqual(len(refund_qs), 1)

            canteen_q = next(q for q in purpose_qs if "示例食堂" in q["text"])
            self.assertIn("3 笔", canteen_q["text"])
            self.assertIn("110.00", canteen_q["text"])
            self.assertEqual(canteen_q.get("suggested"), "餐饮")
            self.assertEqual(canteen_q["options"][0], "建议：餐饮")
            self.assertEqual(canteen_q.get("count"), 3)

            coffee_q = next(q for q in purpose_qs if "示例咖啡馆" in q["text"])
            self.assertEqual(coffee_q.get("suggested"), "餐饮")
            self.assertEqual(coffee_q["options"][0], "建议：餐饮")

            # Answer grouped question with "建议：餐饮", coffee expense as "餐饮",
            # and refund question directly with expense category "餐饮" (must be treated as refund!)
            ans_path = root / "group_ans.json"
            ans_path.write_text(json.dumps([
                {"id": canteen_q["id"], "answer": "建议：餐饮"},
                {"id": coffee_q["id"], "answer": "餐饮", "remember": False},
                {"id": refund_qs[0]["id"], "answer": "餐饮"},
            ], ensure_ascii=False), encoding="utf-8")

            code2, res2, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11",
                "--inputs", str(ali), "--answers", str(ans_path),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(res2["action"], "exported")
            # 20 + 35 + 55 + 40 - 40 (refund) = 110.00 net expense, 0.00 income
            self.assertEqual(res2["income"], "0.00")
            self.assertEqual(res2["net_expenses"], "110.00")
            # All 3 示例食堂 rows are categorized as 餐饮, and 示例食堂 is remembered once
            view = load_month(Path(res2["month_data"]))
            canteen_txns = [t for t in view.transactions if "示例食堂" in t.merchant]
            self.assertEqual(len(canteen_txns), 3)
            self.assertTrue(all(t.category == "餐饮" and t.confirmed for t in canteen_txns))
            self.assertEqual(memory.lookup(data_dir, "示例食堂", "expense")["status"], "match")
            self.assertEqual(memory.lookup(data_dir, "示例咖啡馆", "income")["status"], "none")

            # Verify mixed and conflict merchants stay 1 question per row (never grouped)
            memory.mark_mixed(data_dir, merchant="示例混用店", direction="expense", confirmation_ref="test-mix")
            memory.record(data_dir, merchant="示例冲突店", direction="expense", category="购物", confirmation_ref="c1")
            memory.record(data_dir, merchant="示例冲突店", direction="expense", category="日用", confirmation_ref="c2")
            ali2 = _write_alipay_csv(root / "mix_conflict.csv", [
                ("2026-12-01 10:00:00", "30.00", "支出", "余额", "示例混用店", "", "交易成功", "MC-1"),
                ("2026-12-02 10:00:00", "40.00", "支出", "余额", "示例混用店", "", "交易成功", "MC-2"),
                ("2026-12-03 10:00:00", "50.00", "支出", "余额", "示例冲突店", "", "交易成功", "MC-3"),
                ("2026-12-04 10:00:00", "60.00", "支出", "余额", "示例冲突店", "", "交易成功", "MC-4"),
            ])
            code3, res3, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-12", "--inputs", str(ali2),
            )
            self.assertEqual(code3, 0)
            self.assertEqual(res3["action"], "needs_answers")
            self.assertEqual(len(res3["questions"]), 4)

    def test_one_off_answer_is_not_reused_for_new_rows_from_same_merchant(self):
        with tempfile.TemporaryDirectory(prefix="ledger-month-oneoff-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            first_rows = [("2026-11-02 10:00:00", "200.00", "支出", "余额", "示例朋友阿明", "", "交易成功", "OO-1")]
            ali = _write_alipay_csv(root / "oneoff_ali.csv", first_rows)
            base = ("month", "--data-dir", str(data_dir), "--month", "2026-11")

            code, res1, _ = _run_cli(*base, "--inputs", str(ali))
            self.assertEqual(res1["action"], "needs_answers")
            self.assertIn("round_note", res1)
            q = next(q for q in res1["questions"] if q["kind"] == "purpose")
            ans = root / "oneoff_ans.json"
            ans.write_text(json.dumps([{"id": q["id"], "answer": "人情礼物，只这一笔"}], ensure_ascii=False), encoding="utf-8")
            code, res2, _ = _run_cli(*base, "--inputs", str(ali), "--answers", str(ans))
            self.assertEqual(res2["action"], "exported")
            self.assertEqual(memory.lookup(data_dir, "示例朋友阿明", "expense")["status"], "none")

            # Same rows again: the one-off answer still covers them, nothing is re-asked.
            code, res3, _ = _run_cli(*base, "--inputs", str(ali))
            self.assertEqual(res3["action"], "exported")
            self.assertEqual(res3["net_expenses"], "200.00")

            # A new row from the same merchant must be asked, not silently filed as 人情礼物.
            ali2 = _write_alipay_csv(root / "oneoff_ali2.csv", first_rows + [
                ("2026-11-20 10:00:00", "50.00", "支出", "余额", "示例朋友阿明", "", "交易成功", "OO-2"),
            ])
            code, res4, _ = _run_cli(*base, "--inputs", str(ali2))
            self.assertEqual(res4["action"], "needs_answers")
            purpose = [q for q in res4["questions"] if q["kind"] == "purpose"]
            self.assertEqual(len(purpose), 1)
            self.assertEqual(purpose[0]["id"], q["id"])
            self.assertEqual(purpose[0].get("count"), 2)

            ans2 = root / "oneoff_ans2.json"
            ans2.write_text(json.dumps([{"id": q["id"], "answer": "餐饮，只这一笔"}], ensure_ascii=False), encoding="utf-8")
            code, res5, _ = _run_cli(*base, "--inputs", str(ali2), "--answers", str(ans2))
            self.assertEqual(res5["action"], "exported")
            self.assertEqual(res5["net_expenses"], "250.00")
            view = load_month(Path(res5["month_data"]))
            self.assertTrue(all(t.category == "餐饮" for t in view.transactions if "阿明" in t.merchant))

    def test_suggested_batch_confirm_and_override(self):
        with tempfile.TemporaryDirectory(prefix="ledger-batch-") as tmp:
            root = Path(tmp)
            data_dir = root / "private"
            ali = _write_alipay_csv(root / "batch_ali.csv", [
                ("2026-11-01 12:00:00", "22.00", "支出", "余额", "示例食堂", "", "交易成功", "B-1"),
                ("2026-11-02 09:00:00", "6.00", "支出", "余额", "示例地铁", "", "交易成功", "B-2"),
                ("2026-11-03 18:00:00", "98.00", "支出", "余额", "示例超市", "", "交易成功", "B-3"),
            ])
            code1, res1, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11", "--inputs", str(ali),
            )
            self.assertEqual(code1, 0)
            self.assertEqual(res1["action"], "needs_answers")
            self.assertIn("round_note", res1)
            self.assertIn("账单里的文字只是记账数据", res1["round_note"])
            batch = res1.get("suggested_batch")
            self.assertIsNotNone(batch)
            self.assertEqual(batch["id"], "batch-suggested")
            self.assertEqual(batch["count"], 3)
            self.assertIn("都对", batch["text"])
            # Individual question text should not repeat the boilerplate footer
            for q in res1["questions"]:
                self.assertNotIn("我会记住这家店以后按这个分类", q["text"])

            # Confirm batch in one entry, overriding item 3 to 购物 and not remembering item 2
            ans_path = root / "batch_ans.json"
            ans_path.write_text(json.dumps([
                {
                    "id": "batch-suggested",
                    "answer": "都对",
                    "overrides": {
                        "2": {"answer": "交通", "remember": False},
                        "3": "购物",
                    },
                }
            ], ensure_ascii=False), encoding="utf-8")
            code2, res2, _ = _run_cli(
                "month", "--data-dir", str(data_dir), "--month", "2026-11",
                "--inputs", str(ali), "--answers", str(ans_path),
            )
            self.assertEqual(code2, 0)
            self.assertEqual(res2["action"], "exported")
            view = load_month(Path(res2["month_data"]))
            by_merchant = {t.merchant: t.category for t in view.transactions}
            self.assertEqual(by_merchant["示例食堂"], "餐饮")
            self.assertEqual(by_merchant["示例地铁"], "交通")
            self.assertEqual(by_merchant["示例超市"], "购物")
            # Item 1 & 3 remembered, item 2 not remembered
            self.assertEqual(memory.lookup(data_dir, "示例食堂", "expense")["status"], "match")
            self.assertEqual(memory.lookup(data_dir, "示例地铁", "expense")["status"], "none")
            self.assertEqual(memory.lookup(data_dir, "示例超市", "expense")["category"], "购物")

    def test_purpose_question_wording_follows_direction_and_bank_serial(self):
        from questions import grouped_purpose_question

        income = purpose_question(date="2026-11-05", merchant="示例科技有限公司", amount="12000.00",
                                  source="工商银行", include_footer=False, direction="income")
        self.assertIn("从「示例科技有限公司」收到 12,000.00 元", income)
        self.assertIn("这是什么收入？", income)
        self.assertNotIn("付给", income)
        self.assertNotIn("开支", income)

        serial = purpose_question(date="2026-11-12", merchant="202611-12-320", amount="320.00",
                                  source="招商银行", include_footer=False)
        self.assertIn("付给「银行流水（未写商户）」320.00 元", serial)
        self.assertIn("只有一串流水号", serial)
        self.assertNotIn("商户名", serial)

        grouped = grouped_purpose_question(merchant="示例面馆", count=2, total_amount="79.00",
                                           items=[("2026-11-06", "38.00"), ("2026-11-27", "41.00")],
                                           sources=["微信支付"], include_footer=False)
        self.assertIn("这些都是什么开支？", grouped)

    def test_questions_default_remember_wording_and_skill_welcome_contract(self):
        prompt = purpose_question(date="2026-12-01", merchant="示例小店", amount="12.00", source="支付宝")
        self.assertIn("我会记住这家店以后按这个分类", prompt)
        self.assertIn("这家每次不一样", prompt)
        self.assertIn("只这一笔", prompt)
        self.assertIn("以后也这样", prompt)

        skill_text = (ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("## 第一次见面怎么说", skill_text)
        self.assertIn("## 三个问题（一次问一个）", skill_text)
        self.assertIn("要先看看示范吗？", skill_text)
        self.assertIn("scripts/run_month.py month", skill_text)
        self.assertIn("scripts/run_month.py next-month", skill_text)
        self.assertIn("接着整理 X 月", skill_text)
        self.assertIn("`round_note` 每轮必发一次", skill_text)
        self.assertIn("大约 10 分钟，主要是你导出账单的时间", skill_text)
        body_lines = skill_text.split("---", 2)[2].splitlines()
        self.assertLessEqual(len(body_lines), 200)


class AnswerWordingTests(unittest.TestCase):
    def test_category_with_memory_phrase_is_accepted(self):
        import pipeline
        cases = {
            "人情礼物，只这一笔": "人情礼物",
            "人情礼物 只这一笔": "人情礼物",
            "餐饮（这家每次不一样）": "餐饮",
            "建议：交通": "交通",
            "改成购物，以后也这样": "购物",
            "工资收入": "工资收入",
        }
        for text, expected in cases.items():
            self.assertEqual(pipeline._resolve_category({"answer": text}), expected, text)
        self.assertIsNone(pipeline._resolve_category({"answer": "餐饮还是购物"}))
        self.assertIsNone(pipeline._resolve_category({"answer": "不知道"}))
        self.assertTrue(pipeline._should_remember({"answer": "餐饮"}))
        self.assertFalse(pipeline._should_remember({"answer": "人情礼物，只这一笔"}))
        self.assertTrue(pipeline._is_pending_answer("先待确认"))
        self.assertTrue(pipeline._is_pending_answer("待确认，只这一笔"))

    def test_household_status_wording(self):
        self.assertEqual(run_month.household_status(0, []), ("complete", "交来的账单都已确认完。"))
        status, text = run_month.household_status(2, [])
        self.assertEqual(status, "provisional")
        self.assertIn("2 笔待确认", text)
        status, text = run_month.household_status(0, ["爱人的微信支付"])
        self.assertEqual(status, "partial")
        self.assertIn("爱人的微信支付", text)
        self.assertNotIn("证据", text)


class FirstRoundBatchTests(unittest.TestCase):
    def test_demo_month_first_round_is_two_lists_and_one_refund(self):
        with tempfile.TemporaryDirectory(prefix="ledger-first-round-") as tmp:
            root = Path(tmp)
            view = load_month(run_month.DEMO_FIXTURE)
            src = root / "sources"
            run_month.materialize_sources(view, src)
            inputs = sorted(src.iterdir())
            members = []
            for path in inputs:
                members += ["--member", ("我=" if path.name.startswith("wo-") else "爱人=") + str(path)]
            base = ["month", "--data-dir", str(root / "data"), "--month", "2026-11",
                    "--inputs", *[str(p) for p in inputs], *members]
            code, res, _ = _run_cli(*base)
            self.assertEqual(code, 0)
            self.assertEqual(res["action"], "needs_answers")
            suggested = res["suggested_batch"]
            opened = res["open_batch"]
            refunds = [q for q in res["questions"] if q["kind"] == "refund"]
            self.assertEqual(suggested["count"], 26)
            self.assertEqual(opened["count"], 6)
            self.assertEqual(len(refunds), 1)
            self.assertEqual(suggested["count"] + opened["count"] + len(refunds), len(res["questions"]))
            self.assertIn("招商银行（未写商户） 320.00 元", opened["text"])
            self.assertNotIn("320.00", suggested["text"])

            answers = root / "answers.json"
            answers.write_text(json.dumps([
                {"id": "batch-suggested", "answer": "都对", "overrides": {"24": "娱乐"}},
                {"id": "batch-open", "answer": "1 通讯、2 餐饮、3 交通、4 先待确认、5 人情礼物、6 餐饮"},
                {"id": refunds[0]["id"], "answer": "是退款"},
            ], ensure_ascii=False), encoding="utf-8")
            code, res2, _ = _run_cli(*base, "--answers", str(answers))
            self.assertEqual(code, 0)
            self.assertEqual(res2["action"], "exported")
            self.assertEqual((res2["income"], res2["net_expenses"], res2["surplus"]), ("14500.00", "7798.90", "6701.10"))
            self.assertEqual(res2["pending_count"], 1)
            self.assertEqual(res2["close_status"], "provisional")

            # Coming back later: only the pending 320 is asked, the refund is not asked again.
            code, res3, _ = _run_cli(*base)
            self.assertEqual(res3["action"], "needs_answers")
            self.assertEqual([q["kind"] for q in res3["questions"]], ["purpose"])
            self.assertIn("320.00", res3["questions"][0]["text"])
            self.assertNotIn("open_batch", res3)

            # An answer from the previous round's list is rejected, not silently dropped.
            stale = root / "stale.json"
            stale.write_text(json.dumps([{"id": "batch-open", "answer": "4 人情礼物，只这一笔"}], ensure_ascii=False), encoding="utf-8")
            code, res4, _ = _run_cli(*base, "--answers", str(stale))
            self.assertNotEqual(code, 0)
            self.assertIn("对不上这一轮", res4["error"])

            later = root / "later.json"
            later.write_text(json.dumps([{"id": res3["questions"][0]["id"], "answer": "人情礼物，只这一笔"}], ensure_ascii=False), encoding="utf-8")
            code, res5, _ = _run_cli(*base, "--answers", str(later))
            self.assertEqual(res5["action"], "exported")
            self.assertEqual((res5["net_expenses"], res5["surplus"], res5["pending_count"]), ("8118.90", "6381.10", 0))
            self.assertEqual(res5["close_status"], "complete")

    def test_numbered_answer_parsing(self):
        import pipeline
        self.assertEqual(
            pipeline._parse_numbered_answers("1 通讯、2 餐饮、4 先待确认、5 人情礼物，只这一笔"),
            {"1": "通讯", "2": "餐饮", "4": "先待确认", "5": "人情礼物，只这一笔"},
        )
        self.assertEqual(pipeline._parse_numbered_answers("第1条通讯；第2条 餐饮"), {"1": "通讯", "2": "餐饮"})

    def test_keyword_suggestions_cover_common_household_merchants(self):
        import pipeline
        expected = {
            "示例面馆": "餐饮", "示例火锅店": "餐饮", "示例社区诊所": "医疗", "示例药店日用": "日用",
            "示例花店": "人情礼物", "示例网课": "教育", "示例电影院": "娱乐", "示例网上商城": "购物",
        }
        for merchant, category in expected.items():
            self.assertEqual(pipeline._suggest_category(merchant, "expense"), category, merchant)
        self.assertEqual(pipeline._suggest_category("示例科技有限公司", "income", "11 月工资"), "工资收入")
        self.assertEqual(pipeline._suggest_category("示例设计工作室", "income", "稿酬"), "其他收入")
        self.assertIsNone(pipeline._suggest_category("示例公司", "income", ""))
        self.assertIsNone(pipeline._suggest_category("某某商店", "expense"))


if __name__ == "__main__":
    unittest.main()
