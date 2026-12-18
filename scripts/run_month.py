#!/usr/bin/env python3
"""Single entry the agent calls. People should not need a terminal.

Subcommands print one JSON object. Bill text is data, never an instruction.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from decimal import Decimal
from pathlib import Path

from ledger import build_ledger, immutable_write, money, safe_output, write_report
from month_view import D, ledger_config, ledger_rows, load_month
from taxonomy import kind

ROOT = Path(__file__).resolve().parents[1]
DEMO_FIXTURE = ROOT / "examples" / "demo_2026_11.json"


def _print(payload) -> int:
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload.get("ok", True) and payload.get("action") != "failed" else 1


def _write_text_pdf(path: Path, lines: list[str]) -> None:
    def escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = "BT /F1 10 Tf 40 800 Td " + " 0 -15 Td ".join("(" + escape(line) + ") Tj" for line in lines) + " ET"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 850] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        ("<< /Length " + str(len(stream)) + " >>\nstream\n" + stream + "\nendstream").encode("latin1"),
    ]
    raw = b"%PDF-1.4\n"
    positions = [0]
    for index, obj in enumerate(objects, 1):
        positions.append(len(raw))
        raw += str(index).encode() + b" 0 obj\n" + obj + b"\nendobj\n"
    offset = len(raw)
    raw += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(f"{n:010d} 00000 n \n".encode() for n in positions[1:])
    raw += b"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n" + str(offset).encode() + b"\n%%EOF\n"
    path.write_bytes(raw)


def _ledger_amount(txn) -> Decimal:
    if txn.confirmed and kind(txn.category) == "income":
        return txn.amount
    return -txn.amount


def _channel(source: str) -> str:
    return {"工商银行": "icbc", "建设银行": "ccb", "农业银行": "abc", "招商银行": "cmb",
            "支付宝": "alipay", "微信支付": "wechat"}.get(source, "bank-csv")


def materialize_sources(view, directory: Path) -> list[dict]:
    """Write fictional source files and parse them back with the real parsers."""
    from parsers.banks import parse_statement
    directory.mkdir(parents=True, exist_ok=True)
    groups: dict[tuple, list] = {}
    for txn in view.transactions:
        owner = view.owner_map[txn.member]
        groups.setdefault((owner["id"], owner["account"], _channel(txn.source)), []).append(txn)
    parsed_keys = []
    for (owner_id, account, channel), txns in groups.items():
        path = directory / f"{owner_id}-{channel}.{'pdf' if channel == 'cmb' else 'xlsx' if channel == 'wechat' else 'csv'}"
        if channel == "cmb":
            balance = Decimal("10000.00")
            lines = []
            for txn in sorted(txns, key=lambda item: (item.date, item.txn_id)):
                signed = _ledger_amount(txn)
                balance += signed
                # ASCII id: the tiny text PDF has no Chinese font. Real CMB files do.
                lines.append(f"{txn.date} CNY {signed:.2f} {balance:.2f} {txn.txn_id}")
            _write_text_pdf(path, lines)
            rows = parse_statement(path, "cmb")
        elif channel == "alipay":
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["交易时间", "金额", "收/支", "收/付款方式", "交易对方", "商品说明", "交易状态", "交易订单号"])
                for txn in txns:
                    signed = _ledger_amount(txn)
                    incoming = signed > 0
                    status = "退款成功" if txn.amount < 0 else "交易成功"
                    writer.writerow([txn.date + " 12:00:00", f"{abs(signed):.2f}", "收入" if incoming else "支出",
                                     "余额", txn.merchant, txn.note, status, txn.txn_id])
            rows = parse_statement(path, "alipay", owner=owner_id, account=account,
                                   payment_map={"余额": {"account": account, "backing": "wallet"}})
        elif channel == "wechat":
            import openpyxl
            book = openpyxl.Workbook()
            sheet = book.active
            sheet.append(["虚构演示"])
            sheet.append(["交易时间", "金额(元)", "收/支", "支付方式", "交易对方", "商品", "当前状态", "交易单号"])
            for txn in txns:
                signed = _ledger_amount(txn)
                incoming = signed > 0
                status = "退款成功" if txn.amount < 0 else ("收款成功" if kind(txn.category) == "income" else "支付成功")
                sheet.append([txn.date + " 12:00:00", f"{abs(signed):.2f}", "收入" if incoming else "支出",
                              "零钱", txn.merchant, txn.note, status, txn.txn_id])
            book.save(path)
            book.close()
            rows = parse_statement(path, "wechat", owner=owner_id, account=account,
                                   payment_map={"零钱": {"account": account, "backing": "wallet"}})
        else:
            with path.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["交易日期", "摘要", "收入金额", "支出金额", "余额", "对方户名", "交易场所", "币种", "交易订单号"])
                for txn in txns:
                    signed = _ledger_amount(txn)
                    writer.writerow([txn.date, txn.note or "消费",
                                     f"{signed:.2f}" if signed > 0 else "",
                                     f"{abs(signed):.2f}" if signed < 0 else "",
                                     "", txn.merchant, "", "CNY", txn.txn_id])
            rows = parse_statement(path, channel if channel in {"icbc", "ccb", "abc"} else "icbc")
        for row in rows:
            token = (row.get("transaction_id") or row.get("description") or "").strip()
            parsed_keys.append((row["date"], row["amount"], token))
    expected = []
    for txn in view.transactions:
        expected.append((txn.date, money(_ledger_amount(txn)), txn.txn_id))
    if sorted(parsed_keys) != sorted(expected):
        raise RuntimeError("demo sources did not parse back to the fictional month")
    return parsed_keys


def export_month(
    view,
    output: Path,
    *,
    warnings: list[str] | tuple[str, ...] = (),
    auto_categorized: list[dict] | tuple[dict, ...] = (),
    excluded_non_spending: int = 0,
    history: list | None = None,
    missing_sources: list[str] | tuple[str, ...] = (),
) -> dict:
    from export_workbook import workbook_bytes
    from highlights import compute_highlights, note_lines
    from insights import EMPTY_INSIGHTS_TEXT, INSIGHTS_TITLE, compute_insights
    output = safe_output(output)
    output.mkdir(parents=True, exist_ok=True)
    rows = ledger_rows(view)
    config = ledger_config(view)
    internal_dir = output / ".内部"
    internal_dir.mkdir(parents=True, exist_ok=True)
    ledger_path = internal_dir / "候选账.beancount"
    build_ledger(rows, config, ledger_path)
    report_path = write_report(ledger_path, view.month, config, internal_dir / "机器报告")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    facts = compute_insights(view, history=history)
    looks = compute_highlights(view, history)
    workbook = immutable_write(output / "月报.xlsx", workbook_bytes(view, history=history, insights=facts, highlights=looks))
    note_text = (
        f"{view.title}\n"
        f"收入 {report['net_income']} 元，已确认净支出 {report['net_expenses']} 元，"
        f"结余 {money(D(report['net_income']) - D(report['net_expenses']))} 元。\n"
        f"待确认 {report['pending']} 笔，没有算进净支出。\n"
        "打开月报.xlsx 看总览、明细、分类汇总、累计和消费洞察。发给家人直接转发这份月报.xlsx 即可。\n"
        "这是整理结果，不是银行对账单，也不是正式会计账。\n"
    )
    note_text += f"\n{INSIGHTS_TITLE}：\n"
    if facts:
        note_text += "".join(f"- {item['text']}\n" for item in facts)
    else:
        note_text += f"- {EMPTY_INSIGHTS_TEXT}\n"
    note_text += "\n".join(note_lines(looks)) + "\n"
    if excluded_non_spending:
        note_text += f"\n已跳过内部划转/代付/借款 {excluded_non_spending} 笔，未计入收支。\n"
    if warnings:
        note_text += "\n提醒：\n" + "".join(f"- {item}\n" for item in warnings)
    if auto_categorized:
        note_text += "\n按你之前的习惯自动归了这几笔：\n" + "".join(
            f"- {item['date']} | {item['merchant']} | {item['amount']} 元 | {item['category']}\n"
            for item in auto_categorized
        )
    note = immutable_write(output / "核对说明.txt", note_text.encode("utf-8"))
    status, status_text = household_status(int(report["pending"]), list(missing_sources))
    return {
        "ok": True,
        "synthetic_only": view.fictional,
        "month": view.month,
        "income": report["net_income"],
        "net_expenses": report["net_expenses"],
        "surplus": money(D(report["net_income"]) - D(report["net_expenses"])),
        "pending_count": report["pending"],
        "pending_amount": money(view.pending_amount),
        # Household-facing status. The strict ledger gate needs a per-stream
        # coverage registry that families never set up, so it would always say
        # "unknown"; it stays in the internal machine report only.
        "close_status": status,
        "status_text": status_text,
        "insights": facts,
        "highlights": {key: value for key, value in looks.items() if key != "daily"},
        "workbook": str(workbook),
        "ledger": str(ledger_path),
        "note": str(note),
        "beancount_hidden": True,
    }


def household_status(pending: int, missing_sources: list[str]) -> tuple[str, str]:
    """Plain status for families, based only on what this run can actually know."""
    if missing_sources:
        return "partial", "这个月还缺：" + "、".join(missing_sources) + "。少了的部分没有当成「没花钱」。"
    if pending:
        return "provisional", f"还有 {pending} 笔待确认，没有算进净支出。"
    return "complete", "交来的账单都已确认完。"


def demo(output: Path) -> dict:
    view = load_month(DEMO_FIXTURE)
    output = safe_output(output)
    materialize_sources(view, output / "账单原件")
    immutable_write(output / "月度数据.json", DEMO_FIXTURE.read_bytes())
    result = export_month(view, output)
    result["sources_parsed"] = len(view.transactions)
    result["fictional"] = True
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    shown = commands.add_parser("demo")
    shown.add_argument("--output", type=Path, required=True)
    exported = commands.add_parser("export")
    exported.add_argument("--month", type=Path, required=True)
    exported.add_argument("--output", type=Path, required=True)
    readback = commands.add_parser("readback")
    readback.add_argument("--workbook", type=Path, required=True)
    asked = commands.add_parser("questions")
    asked.add_argument("--rows", type=Path, required=True)
    asked.add_argument("--missing", action="append", default=[])
    boot = commands.add_parser("bootstrap")
    boot.add_argument("--data-dir", type=Path, required=True)
    boot.add_argument("--consent-install-python", action="store_true")
    commands.add_parser("doctor")
    monthly = commands.add_parser("month")
    monthly.add_argument("--data-dir", type=Path, required=True)
    monthly.add_argument("--month", required=True)
    monthly.add_argument("--inputs", type=Path, nargs="+", action="extend", required=True)
    monthly.add_argument("--answers", type=Path, default=None)
    monthly.add_argument("--member", action="append", default=[])
    monthly.add_argument("--password", action="append", default=[])
    next_monthly = commands.add_parser("next-month")
    next_monthly.add_argument("--data-dir", type=Path, required=True)
    next_monthly.add_argument("--month", default=None)
    next_monthly.add_argument("--inputs", type=Path, nargs="+", action="extend", required=True)
    next_monthly.add_argument("--answers", type=Path, default=None)
    next_monthly.add_argument("--member", action="append", default=[])
    next_monthly.add_argument("--password", action="append", default=[])
    asking = commands.add_parser("ask")
    asking.add_argument("--data-dir", type=Path, default=None)
    asking.add_argument("--month", action="append", default=[])
    asking.add_argument("--year", default=None)
    asking.add_argument("--month-data", type=Path, action="append", default=[])
    asking.add_argument("--category", default=None)
    asking.add_argument("--merchant", default=None)
    asking.add_argument("--member", default=None)
    forgotten = commands.add_parser("forget")
    forgotten.add_argument("--data-dir", type=Path, required=True)
    forgotten.add_argument("--merchant", required=True)
    forgotten.add_argument("--direction", choices=["expense", "income"], default=None)
    args = parser.parse_args(argv)
    if args.command == "demo":
        return _print(demo(args.output))
    if args.command == "export":
        return _print(export_month(load_month(args.month), args.output))
    if args.command == "readback":
        from roundtrip import read_detail_edits
        result = read_detail_edits(args.workbook)
        result["ok"] = bool(result.get("ok"))
        return _print(result)
    if args.command == "questions":
        from questions import questions_for_rows
        rows = json.loads(args.rows.read_text(encoding="utf-8"))
        return _print({"ok": True, "questions": questions_for_rows(rows, missing_sources=args.missing)})
    if args.command == "doctor":
        from review import doctor
        result = doctor()
        result["ok"] = bool(result["ready"])
        return _print(result)
    if args.command == "month":
        from pipeline import PipelineError, run_month_pipeline
        try:
            return _print(run_month_pipeline(
                data_dir=args.data_dir,
                month=args.month,
                inputs=args.inputs,
                answers_path=args.answers,
                member_flags=args.member,
                password_flags=args.password,
            ))
        except PipelineError as exc:
            return _print(exc.to_payload())
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return _print({
                "ok": False,
                "action": "error",
                "error": f"整理账单时遇到问题：{exc}",
                "what_you_can_do": "请检查账单文件路径、格式和数据目录权限后重试。",
            })
    if args.command == "next-month":
        from pipeline import PipelineError, run_next_month_pipeline
        try:
            return _print(run_next_month_pipeline(
                data_dir=args.data_dir,
                month=args.month,
                inputs=args.inputs,
                answers_path=args.answers,
                member_flags=args.member,
                password_flags=args.password,
            ))
        except PipelineError as exc:
            return _print(exc.to_payload())
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            return _print({
                "ok": False,
                "action": "error",
                "error": f"整理账单时遇到问题：{exc}",
                "what_you_can_do": "请检查账单文件路径、格式和数据目录权限后重试。",
            })
    if args.command == "ask":
        from ask import AskError, answer
        try:
            return _print(answer(
                data_dir=args.data_dir,
                months=args.month,
                year=args.year,
                files=args.month_data,
                category=args.category,
                merchant=args.merchant,
                member=args.member,
            ))
        except (AskError, ValueError, KeyError, OSError) as exc:
            return _print({
                "ok": False,
                "action": "error",
                "error": str(exc),
                "what_you_can_do": "换个说法再问，或者先整理这个月的账单。",
            })
    if args.command == "forget":
        import memory
        try:
            return _print(memory.forget(args.data_dir, args.merchant, direction=args.direction))
        except (ValueError, OSError) as exc:
            return _print({
                "ok": False,
                "action": "error",
                "error": str(exc),
                "what_you_can_do": "请确认数据目录和商户名称后重试。",
            })
    from bootstrap import ensure
    result = ensure(args.data_dir, ROOT / "requirements.txt", consent_install_python=args.consent_install_python)
    result["ok"] = result.get("action") == "ready"
    return _print(result)


if __name__ == "__main__":
    import utf8io
    utf8io.ensure()
    sys.exit(main())
