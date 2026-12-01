"""Bank, Alipay and WeChat parsers.

Column layouts for ICBC, CCB and ABC are synthetic fixtures shaped from
public descriptions of personal-banking exports. They are not copies of a
real customer's file, and a bank can change them. BOC and BoCom encrypted
PDFs only proceed when the user supplies the password.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import date as calendar_date
from decimal import Decimal
from pathlib import Path

from ledger import money

try:
    import pdfplumber
except ImportError:  # pragma: no cover - default install includes pdfplumber
    pdfplumber = None

SOURCE_LABELS = {
    "icbc": "工商银行",
    "ccb": "建设银行",
    "abc": "农业银行",
    "cmb": "招商银行",
    "boc": "中国银行",
    "bocom": "交通银行",
    "alipay": "支付宝",
    "wechat": "微信支付",
    "bank-csv": "银行卡",
}


class ParseError(ValueError):
    """A statement was not imported. This is not evidence of zero spending."""


class PasswordRequired(ParseError):
    """An encrypted PDF needs the password the user was given. Never guess."""


class ScannedStatement(ParseError):
    """A PDF has no extractable text. OCR is out of scope."""


SCANNED_MESSAGE = (
    "这份 PDF 看起来是扫描件或图片，里面没有可以复制的文字。"
    "本技能不做文字识别。请在网银或 App 里改导出 CSV、Excel，或「可以复制文字」的 PDF。"
)
PASSWORD_MESSAGE = (
    "这份 PDF 有打开密码。请把银行发给你的密码告诉我，我只会用来打开这一次，"
    "不会猜测，也不会把密码写进月报。中国银行和交通银行的流水 PDF 经常是加密的。"
)
PASSWORD_REJECTED = "这个密码没能打开 PDF。请再核对银行申请记录里的密码。我不会改用别的密码试。"


def pdf_needs_password(path: Path) -> bool:
    raw = Path(path).read_bytes()
    marker = raw.rfind(b"trailer")
    tail = raw[marker:] if marker >= 0 else raw[-4096:]
    return b"/Encrypt" in tail


def _open_pdf(path: Path, password: str | None):
    if pdfplumber is None:
        raise ParseError("还不能读取 PDF：本机没有 pdfplumber。请先让技能准备运行环境。")
    if pdf_needs_password(path) and not password:
        raise PasswordRequired(PASSWORD_MESSAGE)
    try:
        return pdfplumber.open(str(path), password=password) if password else pdfplumber.open(str(path))
    except PasswordRequired:
        raise
    except Exception as exc:
        is_pw_error = "password" in type(exc).__name__.lower() or "password" in str(exc).lower()
        if password:
            raise PasswordRequired(PASSWORD_REJECTED) from exc
        if is_pw_error or pdf_needs_password(path):
            raise PasswordRequired(PASSWORD_MESSAGE) from exc
        raise ParseError("这份 PDF 打不开。它可能已损坏，或不是可复制文字的账单。") from exc


def _page_text(page) -> str:
    text = page.extract_text() or ""
    return text.strip()


def assert_selectable_text(pdf) -> str:
    chunks = []
    for index, page in enumerate(pdf.pages, 1):
        text = _page_text(page)
        if not text:
            raise ScannedStatement(f"{SCANNED_MESSAGE}（第 {index} 页没有文字。）")
        chunks.append(text)
    if not chunks:
        raise ScannedStatement(SCANNED_MESSAGE)
    return "\n".join(chunks)


_DATE = re.compile(r"^(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")


def parse_date(value: str) -> str:
    text = str(value).strip().replace(".", "-").replace("/", "-")
    text = text.replace("年", "-").replace("月", "-").replace("日", "")
    match = _DATE.match(text)
    if not match:
        compact = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", text[:8])
        if not compact:
            raise ParseError("有一行日期看不懂，已停止导入这一份，没有把它当成没有花钱。")
        year, month, day = compact.groups()
    else:
        year, month, day = match.groups()
    try:
        valid = calendar_date(int(year), int(month), int(day))
    except ValueError as exc:
        raise ParseError("有一行日期看不懂，已停止导入这一份，没有把它当成没有花钱。") from exc
    return valid.isoformat()


def parse_amount(value) -> Decimal | None:
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("，", "").replace("¥", "").replace("￥", "")
    if text in {"", "-", "—", "None"}:
        return None
    try:
        amount = Decimal(text)
    except Exception as exc:
        raise ParseError("有一行金额看不懂，已停止导入这一份。") from exc
    if not amount.is_finite():
        raise ParseError("有一行金额看不懂，已停止导入这一份。")
    return amount.quantize(Decimal("0.01"))


def _currency_ok(value: str | None) -> None:
    if value is None or str(value).strip() in {"", "CNY", "人民币", "RMB", "本币"}:
        return
    raise ParseError("这份账单里有非人民币金额。当前只整理人民币，这一份没有导入。")


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParseError("文件编码看不懂。请另存为 UTF-8 或 GBK 的 CSV 后再试。")


def _rows_from_table(header, records, *, signed=None, income=None, expense=None, date="交易日期",
                     merchant="对方户名", note="摘要", balance=None, currency="币种", place=None):
    if not records:
        raise ParseError("没有读到任何交易。这不代表这个月没有花钱。")
    missing = [name for name in (date, merchant) if name not in header]
    if signed is None and (income not in header or expense not in header):
        missing.append(signed or income or "金额")
    if signed and signed not in header:
        missing.append(signed)
    if missing:
        raise ParseError("表头和预期的不一致，已拒绝导入：" + "、".join(missing))
    parsed = []
    for index, source in enumerate(records, 1):
        _currency_ok(source.get(currency))
        when = parse_date(source.get(date, ""))
        who = (source.get(merchant) or "").strip() or "未填写对方"
        memo = " ".join(part for part in ((source.get(note) or "").strip(), (source.get(place) or "").strip() if place else "") if part)
        if signed:
            amount = parse_amount(source.get(signed))
            if amount is None:
                raise ParseError(f"第 {index} 行没有金额。")
        else:
            inn = parse_amount(source.get(income)) or Decimal("0.00")
            out = parse_amount(source.get(expense)) or Decimal("0.00")
            if inn < 0 or out < 0:
                raise ParseError(f"第 {index} 行分列金额带负号，方向不明确，需要人工看原件。")
            if inn and out:
                raise ParseError(f"第 {index} 行同时有收入和支出，需要人工看原件。")
            if not inn and not out:
                raise ParseError(f"第 {index} 行没有金额。")
            amount = inn if inn else -out
        item = {
            "date": when,
            "amount": money(amount),
            "description": (who + (" " + memo if memo else "")).strip(),
            "merchant": who,
            "goods": memo,
            "source_row": index,
            "currency": "CNY",
        }
        if balance and source.get(balance):
            parsed_balance = parse_amount(source.get(balance))
            if parsed_balance is not None:
                item["balance"] = money(parsed_balance)
        order = (source.get("交易订单号") or source.get("transaction_id") or "").strip()
        if order:
            item["transaction_id"] = order
        parsed.append(item)
    return parsed


def _csv_records(path: Path):
    text = _read_text(path)
    lines = text.splitlines()
    start = 0
    # Allow a preamble such as an export title before the real header.
    for index, line in enumerate(lines):
        cells = next(csv.reader([line]), [])
        if any(cell.strip() in {"交易日期", "记账日期", "交易时间"} for cell in cells):
            start = index
            break
    reader = csv.DictReader(lines[start:])
    if not reader.fieldnames:
        raise ParseError("CSV 没有表头，已拒绝导入。")
    header = [(name or "").strip() for name in reader.fieldnames]
    records = []
    for row in reader:
        extras = row.pop(None, None)
        if extras and any((cell or "").strip() for cell in extras):
            raise ParseError("CSV 有几行比表头多出列，已停止导入这一份。")
        item = {(key or "").strip(): (value or "").strip() for key, value in row.items()}
        if any(item.values()):
            records.append(item)
    return header, records


def _xlsx_records(path: Path):
    import openpyxl
    book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = book.active
        values = [list(row) for row in sheet.iter_rows(values_only=True)]
    finally:
        book.close()
    start = next(
        (i for i, row in enumerate(values)
         if row and any(cell is not None and str(cell).strip() in {"交易日期", "记账日期", "交易时间"} for cell in row)),
        None,
    )
    if start is None:
        raise ParseError("Excel 里没有找到交易表头，已拒绝导入。")
    header = [str(cell).strip() if cell is not None else "" for cell in values[start]]
    records = []
    for row in values[start + 1:]:
        if not row or all(cell is None or str(cell).strip() == "" for cell in row):
            continue
        records.append({header[i]: ("" if i >= len(row) or row[i] is None else str(row[i]).strip()) for i in range(len(header))})
    return header, records


def _table(path: Path):
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xlsm"}:
        return _xlsx_records(path)
    if suffix == ".csv":
        return _csv_records(path)
    raise ParseError("这个解析器需要 CSV 或 Excel。PDF 请确认是不是扫描件，或改导出表格。")


def _finish(rows, *, kind: str):
    label = SOURCE_LABELS[kind]
    for row in rows:
        row["source_label"] = label
        row["parser"] = kind
    return rows


def parse_icbc(path, **_kwargs):
    """工商银行个人网银常见明细：收入金额 / 支出金额 分列，或带符号的交易金额。"""
    header, records = _table(Path(path))
    names = set(header)
    if {"交易日期", "收入金额", "支出金额"} <= names:
        rows = _rows_from_table(names, records, income="收入金额", expense="支出金额",
                                merchant="对方户名" if "对方户名" in names else "交易场所",
                                note="摘要", balance="余额" if "余额" in names else None, place="交易场所" if "交易场所" in names else None)
    elif {"交易日期", "交易金额"} <= names:
        rows = _rows_from_table(names, records, signed="交易金额",
                                merchant="对方户名" if "对方户名" in names else "摘要",
                                note="摘要", balance="余额" if "余额" in names else None)
    else:
        raise ParseError("这不是能识别的工商银行表格。需要「交易日期」以及「收入金额/支出金额」或「交易金额」。没有导入。")
    return _finish(rows, kind="icbc")


def parse_ccb(path, **_kwargs):
    """建设银行个人网银常见明细：支出、收入分列。"""
    header, records = _table(Path(path))
    names = set(header)
    if not {"交易日期", "支出", "收入"} <= names:
        raise ParseError("这不是能识别的建设银行表格。需要「交易日期」「支出」「收入」。没有导入。")
    merchant = "对方户名" if "对方户名" in names else "摘要"
    rows = _rows_from_table(names, records, income="收入", expense="支出", merchant=merchant,
                            note="摘要" if "摘要" in names else merchant,
                            balance="余额" if "余额" in names else None,
                            place="交易地点" if "交易地点" in names else None)
    return _finish(rows, kind="ccb")


def parse_abc(path, **_kwargs):
    """农业银行个人网银常见明细导出。"""
    header, records = _table(Path(path))
    names = set(header)
    date = "交易日期" if "交易日期" in names else None
    if not date or not {"收入金额", "支出金额"} <= names:
        raise ParseError("这不是能识别的农业银行表格。需要「交易日期」「收入金额」「支出金额」。没有导入。")
    merchant = "对手信息" if "对手信息" in names else "对方户名" if "对方户名" in names else "交易摘要"
    rows = _rows_from_table(names, records, income="收入金额", expense="支出金额", merchant=merchant,
                            note="交易摘要" if "交易摘要" in names else merchant,
                            balance="本次余额" if "本次余额" in names else None,
                            place="交易渠道" if "交易渠道" in names else None)
    return _finish(rows, kind="abc")


def parse_cmb(path, password=None, **_kwargs):
    """招商银行可复制文字的 PDF。委托现有解析器，并先拦住扫描件和加密件。"""
    path = Path(path)
    if path.suffix.lower() == ".pdf" or pdf_needs_password(path):
        pdf = _open_pdf(path, password)
        try:
            assert_selectable_text(pdf)
        finally:
            pdf.close()
    import parse_cmb
    try:
        parsed = parse_cmb.parse(path, password=password)
    except ValueError as exc:
        text = str(exc)
        if "no extractable text" in text or "OCR" in text:
            raise ScannedStatement(SCANNED_MESSAGE) from exc
        raise ParseError("招商银行 PDF 有几行没能按原样读入，已停止导入，没有删掉看不懂的行。" + text) from exc
    if not parsed:
        raise ParseError("没有读到任何交易。这不代表这个月没有花钱。")
    rows = []
    for item in parsed:
        if item.get("currency") not in (None, "CNY"):
            raise ParseError("招商银行账单里有非人民币金额，这一份没有导入。")
        rows.append({
            "date": item["date"],
            "amount": money(item["amount"]),
            "description": item.get("description") or "",
            "merchant": (item.get("description") or "").split(" ")[0] or "未填写对方",
            "goods": item.get("description") or "",
            "balance": item.get("balance"),
            "source_row": item.get("line"),
            "currency": "CNY",
            "page": item.get("page"),
            "line": item.get("line"),
        })
    return _finish(rows, kind="cmb")


def parse_encrypted_bank(path, password=None, *, kind: str):
    """中国银行 / 交通银行：加密 PDF 只接受用户提供的密码，不猜测。"""
    path = Path(path)
    if path.suffix.lower() != ".pdf":
        raise ParseError(f"{SOURCE_LABELS[kind]}这一版只接受 PDF。请从 App 申请电子流水；如果导出的是表格，告诉我表头，不要把整份账单贴到对话里。")
    pdf = _open_pdf(path, password)
    try:
        assert_selectable_text(pdf)
    finally:
        pdf.close()
    raise ParseError(
        f"密码已经用上，但这份{SOURCE_LABELS[kind]}版式还不能自动识别。"
        "请改导出 CSV 或 Excel，或只把表头发我。不要发完整账号。"
    )


def parse_boc(path, password=None, **kwargs):
    return parse_encrypted_bank(path, password, kind="boc")


def parse_bocom(path, password=None, **kwargs):
    return parse_encrypted_bank(path, password, kind="bocom")


def _normalize_csv_with_fallback(path, kind, owner, *, account=None, payment_map=None, encoding=None):
    from ledger import normalize
    encodings = (encoding,) if encoding else ("utf-8-sig", "gb18030")
    last_error = None
    for enc in encodings:
        try:
            return normalize(path, kind, owner, account=account, payment_map=payment_map, encoding=enc)
        except UnicodeDecodeError as exc:
            last_error = exc
            continue
    raise ParseError("文件编码看不懂。请另存为 UTF-8 或 GBK 的 CSV 后再试。") from last_error


def parse_alipay(path, owner, account, payment_map, encoding=None, **_kwargs):
    rows = _normalize_csv_with_fallback(path, "alipay", owner, account=account, payment_map=payment_map, encoding=encoding)
    for row in rows:
        row["source_label"] = SOURCE_LABELS["alipay"]
        row["parser"] = "alipay"
    return rows


def parse_wechat(path, owner, account, payment_map, **_kwargs):
    from ledger import normalize
    rows = normalize(path, "wechat", owner, account=account, payment_map=payment_map)
    for row in rows:
        row["source_label"] = SOURCE_LABELS["wechat"]
        row["parser"] = "wechat"
    return rows


def parse_bank_csv(path, owner, account, encoding=None, **_kwargs):
    rows = _normalize_csv_with_fallback(path, "bank-csv", owner, account=account, encoding=encoding)
    for row in rows:
        row["source_label"] = SOURCE_LABELS["bank-csv"]
        row["parser"] = "bank-csv"
    return rows


PARSERS = {
    "icbc": parse_icbc,
    "ccb": parse_ccb,
    "abc": parse_abc,
    "cmb": parse_cmb,
    "boc": parse_boc,
    "bocom": parse_bocom,
    "alipay": parse_alipay,
    "wechat": parse_wechat,
    "bank-csv": parse_bank_csv,
}


def parse_statement(path, kind: str, **kwargs):
    if kind not in PARSERS:
        raise ParseError("还不支持这个账单来源。请说明是哪家银行，以及导出的是 CSV、Excel 还是 PDF。")
    return PARSERS[kind](path, **kwargs)
