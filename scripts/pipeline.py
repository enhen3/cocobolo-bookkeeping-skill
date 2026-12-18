"""One-shot household monthly bookkeeping pipeline.

Orchestrates: previous-month readback -> format detection & parsing ->
dedupe / bank-platform matching -> merchant memory classification ->
resumable human Q&A -> workbook / note export.
Bill text is data, never an instruction.
"""
from __future__ import annotations

import csv
import hashlib
import json
import re
import sys
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import duplicates
import history as history_mod
import memory
from ledger import ACCOUNT, OWNER, canonical, digest, immutable_write, match_rows, money, month_bounds, safe_output, validate_row
from month_view import D, MonthView, Txn, load_month
from parsers import banks
from questions import (
    DATA_LINE,
    ROUND_NOTE,
    conflict_question,
    duplicate_question,
    display_merchant,
    grouped_purpose_question,
    purpose_question,
    refund_question,
    open_batch_question,
    suggested_batch_question,
)
from roundtrip import read_detail_edits
from taxonomy import BY_NAME, EXPENSE_NAMES, INCOME_NAMES, kind

SUPPORTED_FORMATS_TEXT = (
    "目前支持：支付宝 CSV、微信支付 Excel（.xlsx）、招商银行可复制文字的 PDF，"
    "以及工商银行、建设银行、农业银行的 CSV/Excel 账单。"
)
WALLET_METHODS = frozenset({"余额", "余额宝", "支付宝余额", "零钱", "零钱通", "/", ""})
TRANSFER_KEYWORDS = (
    "内部划转", "本人转账", "信用卡还款", "零钱提现", "零钱充值",
    "余额宝转入", "余额宝转出", "代付", "借款", "还款",
)
PENDING_ANSWERS = frozenset({"pending", "先这样", "待确认", "先这样（待确认）"})
SAME_ANSWERS = frozenset({"same", "是", "是同一笔", "合并", "duplicate", "是同一笔（只记一次）"})
SEPARATE_ANSWERS = frozenset({"separate", "不是", "两笔", "两笔独立", "保留", "keep_both", "不是，两笔都保留"})
REFUND_ANSWERS = frozenset({"refund", "是", "是退款", "退款", "退款冲减", "是退款（冲减原支出）"})
TRANSFER_ANSWERS = frozenset({
    "transfer", "loan", "advance", "内部划转", "借款", "代付", "不计收支",
    "是内部划转/代付/借款（不计收支）", "内部划转/代付/借款（不计收支）", "内部划转/收回借款（不计收支）",
})
SOURCE_ALIASES = {
    "alipay": "支付宝",
    "支付宝": "支付宝",
    "wechat": "微信支付",
    "微信": "微信支付",
    "微信支付": "微信支付",
    "icbc": "工商银行",
    "工商银行": "工商银行",
    "工行": "工商银行",
    "ccb": "建设银行",
    "建设银行": "建设银行",
    "建行": "建设银行",
    "abc": "农业银行",
    "农业银行": "农业银行",
    "农行": "农业银行",
    "cmb": "招商银行",
    "招商银行": "招商银行",
    "招行": "招商银行",
    "boc": "中国银行",
    "中国银行": "中国银行",
    "中行": "中国银行",
    "bocom": "交通银行",
    "交通银行": "交通银行",
    "交行": "交通银行",
    "bank": "银行卡",
    "bank-csv": "银行卡",
    "银行卡": "银行卡",
}
BANK_LABELS = frozenset({"工商银行", "建设银行", "农业银行", "招商银行", "中国银行", "交通银行", "银行卡"})


class PipelineError(Exception):
    """Expected user-facing error with a plain Chinese explanation and next action."""

    def __init__(self, message: str, what_you_can_do: str, *, action: str = "error", questions: list[dict] | None = None):
        super().__init__(message)
        self.message = message
        self.what_you_can_do = what_you_can_do
        self.action = action
        self.questions = questions or []

    def to_payload(self) -> dict:
        payload = {
            "ok": False,
            "action": self.action,
            "error": self.message,
            "what_you_can_do": self.what_you_can_do,
        }
        if self.questions:
            payload["questions"] = self.questions
        return payload


def _emit_progress(lines: list[str], message: str) -> None:
    lines.append(message)
    print(message, file=sys.stderr)


def _prev_month(month: str) -> str:
    year, num = map(int, month.split("-"))
    if num == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{num - 1:02d}"


BATCH_ANSWER_IDS = ("batch-suggested", "batch-open")


def _month_round(month_dir: Path) -> int:
    """Next round number across saved states and finished-answer records."""
    highest = 0
    if month_dir.is_dir():
        for child in month_dir.iterdir():
            if child.is_file() and re.fullmatch(r"(?:state|applied)-\d+\.json", child.name):
                try:
                    highest = max(highest, int(json.loads(child.read_text(encoding="utf-8")).get("round") or 0))
                except Exception:
                    continue
    return highest + 1


def _stored_finished_answers(month_dir: Path) -> tuple[dict[str, dict], int]:
    merged: dict[str, dict] = {}
    last_round = 0
    if not month_dir.is_dir():
        return merged, last_round
    records = []
    for child in month_dir.iterdir():
        matched = re.fullmatch(r"applied-(\d+)\.json", child.name)
        if matched and child.is_file():
            try:
                records.append((int(matched.group(1)), json.loads(child.read_text(encoding="utf-8"))))
            except Exception:
                continue
    for _seq, record in sorted(records, key=lambda item: item[0]):
        if isinstance(record, dict):
            merged.update(record.get("applied_answers") or {})
            last_round = max(last_round, int(record.get("round") or 0))
    return merged, last_round


def _finished_answers_to_keep(
    answers: dict[str, dict], scopes: dict[str, list[str]] | None = None
) -> dict[str, dict]:
    """Answers worth replaying on a later visit to the same month.

    A merchant-purpose answer is pinned to the transactions it was given for
    (``scope_ids``). A later rerun that adds another row from the same merchant
    then asks again instead of silently reusing, say, a 「只这一笔」 answer.
    """
    scopes = scopes or {}
    kept = {}
    for qid, entry in answers.items():
        if qid in BATCH_ANSWER_IDS or not isinstance(entry, dict):
            continue
        if _is_pending_answer(str(entry.get("answer") or "").strip()) or entry.get("category") == "待确认":
            continue
        if qid in scopes:
            entry = {**entry, "scope_ids": sorted(scopes[qid])}
        kept[qid] = entry
    return kept


def _answer_in_scope(ans: dict | None, row_ids: list[str]) -> dict | None:
    """Drop a stored answer whose transactions no longer cover this question."""
    if not ans:
        return ans
    scope = ans.get("scope_ids")
    if isinstance(scope, list) and not set(row_ids) <= {str(x) for x in scope}:
        return None
    return ans


def _reject_unknown_answers(answers: dict[str, dict], open_state: dict) -> None:
    known = {q.get("id") for q in open_state.get("questions") or []}
    for key in ("suggested_batch", "open_batch"):
        batch = open_state.get(key)
        if isinstance(batch, dict) and batch.get("id"):
            known.add(batch["id"])
    unknown = [qid for qid in answers if qid not in known]
    if unknown:
        raise PipelineError(
            "有几条回答对不上这一轮的问题：" + "、".join(unknown[:6]) + "。",
            "请按这一轮列出的问题和编号重新回答（上一轮的清单编号这一轮已经不用了）。",
        )


def _next_numbered_path(directory: Path, prefix: str, suffix: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    pattern = re.compile(rf"^{re.escape(prefix)}(\d{{3}}){re.escape(suffix)}$")
    highest = 0
    for child in directory.iterdir():
        matched = pattern.match(child.name)
        if matched:
            highest = max(highest, int(matched.group(1)))
    return directory / f"{prefix}{highest + 1:03d}{suffix}"


def _latest_batch_dir(month_dir: Path) -> Path | None:
    if not month_dir.is_dir():
        return None
    batches = []
    for child in month_dir.iterdir():
        if child.is_dir():
            matched = re.fullmatch(r"batch-(\d+)", child.name)
            if matched:
                batches.append((int(matched.group(1)), child))
    if not batches:
        return None
    batches.sort(key=lambda item: item[0])
    return batches[-1][1]


def _latest_state_file(month_dir: Path) -> Path | None:
    if not month_dir.is_dir():
        return None
    states = []
    for child in month_dir.iterdir():
        if child.is_file():
            matched = re.fullmatch(r"state-(\d+)\.json", child.name)
            if matched:
                states.append((int(matched.group(1)), child))
    if not states:
        return None
    states.sort(key=lambda item: item[0])
    return states[-1][1]


def _make_owner_entry(label: str, existing_ids: set[str]) -> dict:
    presets = {
        "我": ("wo", "Assets:Wo:Bank"),
        "爱人": ("partner", "Assets:Partner:Bank"),
    }
    if label in presets and presets[label][0] not in existing_ids:
        owner_id, acct = presets[label]
        existing_ids.add(owner_id)
        return {"label": label, "id": owner_id, "account": acct}
    ascii_slug = re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")
    if ascii_slug and OWNER.fullmatch(ascii_slug[:24]):
        base_id = ascii_slug[:24]
    else:
        base_id = "m-" + hashlib.sha256(label.encode("utf-8")).hexdigest()[:8]
    owner_id = base_id
    counter = 2
    while owner_id in existing_ids:
        owner_id = f"{base_id[:20]}-{counter}"
        counter += 1
    existing_ids.add(owner_id)
    token = re.sub(r"[^A-Za-z0-9]", "", owner_id.title())
    if not token or not token[0].isupper():
        token = "M" + token
    acct = f"Assets:{token}:Bank"
    if not ACCOUNT.fullmatch(acct):
        acct = "Assets:MemberBank"
    return {"label": label, "id": owner_id, "account": acct}


def _parse_kv_flags(items: list[str], *, flag_name: str, key_first: bool = True) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for raw in items:
        left, sep, right = raw.partition("=")
        if not sep or not left.strip() or not right.strip():
            raise PipelineError(
                f"参数 {flag_name} 格式不正确（应为 名称=值）。",
                f"请按「{flag_name} 名称=值」的格式重新提供。",
            )
        if key_first:
            mapping[left.strip()] = right.strip()
        else:
            mapping[right.strip()] = left.strip()
    return mapping


def _parse_member_flags(items: list[str]) -> tuple[list[str], dict[str, str]]:
    """Parse --member 昵称=<file>. Returns (ordered nicknames, file_key -> nickname)."""
    nicknames: list[str] = []
    file_to_member: dict[str, str] = {}
    for raw in items:
        nickname, sep, file_ref = raw.partition("=")
        nickname = nickname.strip()
        file_ref = file_ref.strip()
        if not sep or not nickname or not file_ref:
            raise PipelineError(
                "成员分配参数格式不正确（应为 昵称=文件路径）。",
                "请用 --member 昵称=文件路径 指定哪份账单属于哪位成员。",
            )
        if nickname not in nicknames:
            nicknames.append(nickname)
        file_to_member[file_ref] = nickname
        file_to_member[Path(file_ref).name] = nickname
        try:
            file_to_member[str(Path(file_ref).resolve())] = nickname
        except OSError:
            pass
    return nicknames, file_to_member


def _parse_password_flags(items: list[str]) -> dict[str, str]:
    """Parse --password <file>=<pw>. Stored in memory only; never written or logged."""
    pw_map: dict[str, str] = {}
    for raw in items:
        file_ref, sep, pw = raw.partition("=")
        file_ref = file_ref.strip()
        if not sep or not file_ref:
            raise PipelineError(
                "密码参数格式不正确（应为 文件名=密码）。",
                "请用 --password 文件名=密码 重新运行，密码只在内存中使用一次。",
            )
        pw_map[file_ref] = pw
        pw_map[Path(file_ref).name] = pw
        try:
            pw_map[str(Path(file_ref).resolve())] = pw
        except OSError:
            pass
    return pw_map


def _lookup_for_path(mapping: dict[str, str], path: Path) -> str | None:
    for key in (str(path), str(path.resolve()), path.name):
        if key in mapping:
            return mapping[key]
    return None


def _load_or_init_config(data_dir: Path, flag_nicknames: list[str]) -> dict:
    config_path = data_dir / "config.json"
    if config_path.is_file():
        raw = json.loads(config_path.read_text(encoding="utf-8"))
        existing_ids: set[str] = set()
        members: list[dict] = []
        if isinstance(raw.get("members"), list) and raw["members"]:
            for item in raw["members"]:
                if isinstance(item, dict) and item.get("label"):
                    oid = item.get("id")
                    acct = item.get("account")
                    if oid and OWNER.fullmatch(oid) and acct and ACCOUNT.fullmatch(acct):
                        existing_ids.add(oid)
                        members.append({"label": item["label"], "id": oid, "account": acct})
                    else:
                        members.append(_make_owner_entry(item["label"], existing_ids))
                elif isinstance(item, str) and item.strip():
                    members.append(_make_owner_entry(item.strip(), existing_ids))
        elif isinstance(raw.get("owners"), list) and raw["owners"]:
            stream_acct = {
                s["owner"]: s["account"]
                for s in raw.get("required_streams", [])
                if isinstance(s, dict) and s.get("owner") and s.get("account")
            }
            for oid in raw["owners"]:
                existing_ids.add(oid)
                acct = stream_acct.get(oid) or f"Assets:{oid.capitalize()}:Bank"
                members.append({"label": oid, "id": oid, "account": acct})
        else:
            members.append(_make_owner_entry("我", existing_ids))
        known_labels = {m["label"] for m in members}
        for nick in flag_nicknames:
            if nick not in known_labels:
                members.append(_make_owner_entry(nick, existing_ids))
                known_labels.add(nick)
        return {
            "raw": raw,
            "members": members,
            "sources": list(raw.get("sources") or raw.get("expected_sources") or []),
            "required_streams": list(raw.get("required_streams") or []),
            "auto_initialized": bool(raw.get("auto_initialized")),
        }

    # First run with no config: create a minimal private config in data_dir
    existing_ids = set()
    labels = flag_nicknames if flag_nicknames else ["我"]
    members = [_make_owner_entry(label, existing_ids) for label in labels]
    config_obj = {
        "schema_version": 1,
        "currency": "CNY",
        "owners": [m["id"] for m in members],
        "required_streams": [
            {"owner": m["id"], "source_type": "bank", "account": m["account"]}
            for m in members
        ],
        "members": members,
        "auto_initialized": True,
    }
    immutable_write(config_path, canonical(config_obj))
    for subdir in ("inbox", "rules", "runs", "statement-inbox"):
        (data_dir / subdir).mkdir(parents=True, exist_ok=True)
    return {
        "raw": config_obj,
        "members": members,
        "sources": [],
        "required_streams": config_obj["required_streams"],
        "auto_initialized": True,
    }


def _detect_csv_header(path: Path) -> set[str]:
    text = banks._read_text(path)
    lines = text.splitlines()
    for line in lines[:40]:
        cells = [cell.strip() for cell in next(csv.reader([line]), [])]
        if any(cell in {"交易时间", "交易日期", "记账日期", "date"} for cell in cells):
            return set(cells)
    return set()


def _detect_xlsx_header(path: Path) -> set[str]:
    import openpyxl
    try:
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:
        raise PipelineError(
            f"文件「{path.name}」打不开，可能不是有效的 Excel 账单。",
            f"请确认文件完整无损。{SUPPORTED_FORMATS_TEXT}",
        ) from exc
    try:
        sheet = book.active
        for idx, row in enumerate(sheet.iter_rows(values_only=True)):
            if idx > 40:
                break
            cells = [str(c).strip() for c in row if c is not None and str(c).strip()]
            if any(cell in {"交易时间", "交易日期", "记账日期"} for cell in cells):
                return set(cells)
    finally:
        book.close()
    return set()


def detect_input_kind(path: Path, password: str | None = None) -> str:
    """Detect statement parser kind from file content and headers."""
    if not path.is_file():
        raise PipelineError(
            f"找不到账单文件「{path.name}」。",
            "请检查文件是否放在指定位置，并重新提供正确的文件路径。",
        )
    suffix = path.suffix.lower()
    head_bytes = path.read_bytes()[:16]

    if suffix == ".pdf" or head_bytes.startswith(b"%PDF"):
        try:
            pdf = banks._open_pdf(path, password)
        except banks.PasswordRequired as exc:
            raise PipelineError(
                f"文件「{path.name}」是加密 PDF，需要打开密码。{exc}",
                "请把银行发给你的打开密码通过 --password 文件名=密码 告诉我。我只会用来打开这一次，不会猜测，也不会保存密码。",
                action="needs_password",
                questions=[{
                    "id": f"pw:{path.name}",
                    "kind": "password",
                    "file": path.name,
                    "text": f"文件「{path.name}」有打开密码。请把银行发给你的密码告诉我，我只会用来打开这一次，不会猜测，也不会保存密码。",
                    "options": [],
                }],
            ) from exc
        except banks.ParseError as exc:
            raise PipelineError(
                f"文件「{path.name}」无法打开：{exc}",
                f"请重新导出电子版账单。{SUPPORTED_FORMATS_TEXT}",
            ) from exc
        try:
            text = banks.assert_selectable_text(pdf)
        except banks.ScannedStatement as exc:
            raise PipelineError(
                f"文件「{path.name}」是扫描件或图片 PDF，没有可提取的文字。{exc}",
                "本技能不做文字识别（OCR），请在银行或支付 App 中导出 CSV、Excel 或可复制文字的电子版 PDF。",
            ) from exc
        finally:
            pdf.close()

        import parse_cmb
        if any(parse_cmb.ROW.match(" ".join(line.split())) for line in text.splitlines()) or "招商银行" in text:
            return "cmb"
        if "中国银行" in text:
            return "boc"
        if "交通银行" in text:
            return "bocom"
        raise PipelineError(
            f"无法识别 PDF 文件「{path.name}」的银行版式。{SUPPORTED_FORMATS_TEXT}",
            "请确认这是招商银行可复制文字的流水 PDF，或改在银行 App 中导出 CSV / Excel 账单。",
        )

    if suffix in {".xlsx", ".xlsm"}:
        header = _detect_xlsx_header(path)
        if "交易时间" in header and ({"支付方式", "金额(元)", "交易单号"} & header):
            return "wechat"
        if {"交易日期", "收入金额", "支出金额"} <= header:
            if {"对手信息", "交易摘要", "本次余额"} & header:
                return "abc"
            return "icbc"
        if {"交易日期", "交易金额"} <= header:
            return "icbc"
        if {"交易日期", "支出", "收入"} <= header:
            return "ccb"
        raise PipelineError(
            f"无法识别 Excel 文件「{path.name}」的表头格式。{SUPPORTED_FORMATS_TEXT}",
            "请确认这是微信支付、工商银行、建设银行或农业银行导出的原始电子账单，不要改动表头列名。",
        )

    if suffix == ".csv":
        try:
            header = _detect_csv_header(path)
        except banks.ParseError as exc:
            raise PipelineError(
                f"文件「{path.name}」读取失败：{exc}",
                "请将 CSV 另存为 UTF-8 或 GBK 编码后再试。",
            ) from exc
        if "交易时间" in header and ({"收/付款方式", "商品说明", "交易订单号"} & header):
            return "alipay"
        if {"交易日期", "收入金额", "支出金额"} <= header:
            if {"对手信息", "交易摘要", "本次余额"} & header:
                return "abc"
            return "icbc"
        if {"交易日期", "交易金额"} <= header:
            return "icbc"
        if {"交易日期", "支出", "收入"} <= header:
            return "ccb"
        if {"date", "amount", "description"} <= header:
            return "bank-csv"
        raise PipelineError(
            f"无法识别 CSV 文件「{path.name}」的表头格式。{SUPPORTED_FORMATS_TEXT}",
            "请确认这是支付宝、工商银行、建设银行或农业银行导出的明细 CSV，不要改动表头。",
        )

    raise PipelineError(
        f"不支持文件「{path.name}」的格式。{SUPPORTED_FORMATS_TEXT}",
        "请从支付宝、微信或银行 App 重新导出 CSV、Excel（.xlsx）或可复制文字的 PDF 账单。",
    )


def _extract_payment_methods(path: Path, kind_name: str) -> set[str]:
    methods: set[str] = set()
    if kind_name == "alipay":
        text = banks._read_text(path)
        lines = text.splitlines()
        head = next((i for i, line in enumerate(lines)
                     if next(csv.reader([line]), [""])[0].strip() == "交易时间"), None)
        if head is not None:
            for row in csv.DictReader(lines[head:]):
                cleaned = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
                methods.add(cleaned.get("收/付款方式", ""))
    elif kind_name == "wechat":
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            values = list(book.active.iter_rows(values_only=True))
        finally:
            book.close()
        head = next((i for i, r in enumerate(values) if r and str(r[0]).strip() == "交易时间"), None)
        if head is not None:
            header = [str(c).strip() for c in values[head]]
            if "支付方式" in header:
                idx = header.index("支付方式")
                for row in values[head + 1:]:
                    if row and row[0]:
                        methods.add("" if idx >= len(row) or row[idx] is None else str(row[idx]).strip())
    return methods


def _build_payment_map(data_dir: Path, path: Path, kind_name: str, member: dict, has_bank_statement: bool) -> dict:
    pm_path = data_dir / "payment-map.json"
    pmap = json.loads(pm_path.read_text(encoding="utf-8")) if pm_path.is_file() else {}
    for method in _extract_payment_methods(path, kind_name):
        if method in pmap:
            continue
        if method in WALLET_METHODS:
            pmap[method] = {"account": member["account"], "backing": "wallet"}
        elif has_bank_statement:
            pmap[method] = {"account": member["account"], "backing": "bank"}
        else:
            pmap[method] = {"account": member["account"], "backing": "wallet"}
    return pmap


def _parse_and_normalize_file(
    path: Path,
    kind_name: str,
    member: dict,
    *,
    data_dir: Path,
    has_bank_statement: bool,
    password: str | None = None,
) -> list[dict]:
    sha = digest(path)
    try:
        if kind_name in {"alipay", "wechat"}:
            pmap = _build_payment_map(data_dir, path, kind_name, member, has_bank_statement)
            rows = banks.parse_statement(
                path, kind_name, owner=member["id"], account=member["account"], payment_map=pmap
            )
            for row in rows:
                row["member"] = member["label"]
                validate_row(row)
            return rows
        if kind_name == "bank-csv":
            rows = banks.parse_statement(path, "bank-csv", owner=member["id"], account=member["account"])
            for row in rows:
                row["member"] = member["label"]
                row["backing"] = "bank"
                validate_row(row)
            return rows
        raw_rows = banks.parse_statement(path, kind_name, password=password)
    except banks.PasswordRequired as exc:
        raise PipelineError(
            f"文件「{path.name}」是加密 PDF，需要打开密码。{exc}",
            "请提供正确的打开密码（--password 文件名=密码），我不会猜测也不会保存密码。",
            action="needs_password",
            questions=[{
                "id": f"pw:{path.name}",
                "kind": "password",
                "file": path.name,
                "text": f"文件「{path.name}」有打开密码。请把银行发给你的密码告诉我，我只会用来打开这一次，不会猜测，也不会保存密码。",
                "options": [],
            }],
        ) from exc
    except banks.ScannedStatement as exc:
        raise PipelineError(
            f"文件「{path.name}」是扫描件 PDF，无法提取文字。{exc}",
            "请在银行 App 中导出 CSV、Excel 或可复制文字的电子版 PDF。",
        ) from exc
    except (banks.ParseError, ValueError) as exc:
        raise PipelineError(
            f"读取文件「{path.name}」时遇到问题：{exc}",
            "请检查这份账单是否完整、编码是否正确，或重新从 App 导出原件。",
        ) from exc

    normalized: list[dict] = []
    for idx, item in enumerate(raw_rows, 1):
        row = {
            "id": f"{member['id']}:{kind_name}:{sha}:{idx}",
            "owner": member["id"],
            "member": member["label"],
            "account": member["account"],
            "currency": "CNY",
            "date": item["date"],
            "amount": money(item["amount"]),
            "description": item.get("description") or item.get("merchant") or "",
            "merchant": item.get("merchant") or item.get("description") or "未填写对方",
            "goods": item.get("goods") or "",
            "kind": "bank",
            "backing": "bank",
            "source_type": "bank",
            "source_label": item.get("source_label") or banks.SOURCE_LABELS.get(kind_name, "银行卡"),
            "parser": kind_name,
            "source_sha256": sha,
            "source_row": item.get("source_row", idx),
        }
        if item.get("balance"):
            row["balance"] = item["balance"]
        if item.get("transaction_id"):
            row["transaction_id"] = item["transaction_id"]
        validate_row(row)
        normalized.append(row)
    return normalized


def _question_id(kind_name: str, tokens: list[str]) -> str:
    payload = kind_name + ":" + "|".join(sorted(tokens))
    return f"q-{kind_name[:3]}-{hashlib.sha256(payload.encode('utf-8')).hexdigest()[:10]}"


def _check_missing_sources(config_info: dict, detected_kinds: list[tuple[dict, str]]) -> tuple[list[str], list[str]]:
    missing: list[str] = []
    present_labels = {banks.SOURCE_LABELS.get(k, k) for _m, k in detected_kinds}
    present_owner_types = {
        (m["id"], "alipay" if k == "alipay" else "wechat" if k == "wechat" else "bank")
        for m, k in detected_kinds
    }
    member_by_id = {m["id"]: m["label"] for m in config_info["members"]}

    if config_info["sources"]:
        for entry in config_info["sources"]:
            if isinstance(entry, dict):
                src_raw = str(entry.get("source") or entry.get("source_type") or "").strip()
                label = SOURCE_ALIASES.get(src_raw.lower(), SOURCE_ALIASES.get(src_raw, src_raw))
                mem = entry.get("member")
                if mem:
                    found = any(
                        m["label"] == mem and (
                            banks.SOURCE_LABELS.get(k, k) == label
                            or (label == "银行卡" and banks.SOURCE_LABELS.get(k, k) in BANK_LABELS)
                        )
                        for m, k in detected_kinds
                    )
                    if not found:
                        missing.append(f"{mem}的{label}")
                else:
                    found = label in present_labels or (label == "银行卡" and bool(present_labels & BANK_LABELS))
                    if not found:
                        missing.append(label)
            else:
                src_raw = str(entry).strip()
                label = SOURCE_ALIASES.get(src_raw.lower(), SOURCE_ALIASES.get(src_raw, src_raw))
                found = label in present_labels or (label == "银行卡" and bool(present_labels & BANK_LABELS))
                if not found:
                    missing.append(label)
    elif not config_info["auto_initialized"] and config_info["required_streams"]:
        single_owner = len(config_info["members"]) == 1
        for stream in config_info["required_streams"]:
            owner_id = stream["owner"]
            stype = stream["source_type"]
            if (owner_id, stype) not in present_owner_types:
                label = SOURCE_ALIASES.get(stype, stype)
                missing.append(label if single_owner else f"{member_by_id.get(owner_id, owner_id)}的{label}")

    missing = list(dict.fromkeys(missing))
    warnings = []
    if missing:
        warnings.append(f"这个月还缺：{'、'.join(missing)}。少了的部分没有当成「没花钱」。")
    return missing, warnings


def _run_previous_readback(
    data_dir: Path,
    month: str,
) -> tuple[list[dict], dict | None, MonthView | None, str | None, list[str]]:
    found = history_mod.previous_stored_month(data_dir, month)
    if found is not None:
        prev, batch = found
    else:
        prev = _prev_month(month)
        batch = _latest_batch_dir(data_dir / "runs" / prev)
        if batch is None:
            return [], None, None, None, []
    wb_path = batch / "月报.xlsx"
    data_path = batch / "月度数据.json"
    warnings: list[str] = []
    updates: list[dict] = []
    prev_summary: dict | None = None
    prev_view: MonthView | None = None
    prev_month_used: str | None = None

    prev_raw = json.loads(data_path.read_text(encoding="utf-8")) if data_path.is_file() else None
    if wb_path.is_file():
        edits = read_detail_edits(wb_path)
        if not edits.get("ok"):
            if edits.get("warning"):
                warnings.append(f"上月月报读回提示：{edits['warning']}")
        else:
            if edits.get("warning"):
                warnings.append(f"上月月报读回提示：{edits['warning']}")
            if prev_raw and isinstance(prev_raw.get("transactions"), list):
                by_id = {item["id"]: item for item in prev_raw["transactions"]}
                for edit in edits.get("edits", []):
                    orig = by_id.get(edit["id"])
                    if not orig:
                        continue
                    cat_changed = edit["category"] != orig["category"]
                    newly_confirmed = orig.get("status") != "已确认" and edit["status"] == "已确认"
                    if edit["status"] == "已确认" and (cat_changed or newly_confirmed):
                        orig_amt = Decimal(str(orig["amount"]))
                        if orig_amt >= 0:
                            direction = kind(edit["category"])
                            rec = memory.record(
                                data_dir,
                                merchant=orig["merchant"],
                                direction=direction,
                                category=edit["category"],
                                confirmation_ref=f"readback:{prev}:{orig['id']}",
                                confirmed_by="user",
                                replace=True,
                            )
                            if rec and rec.get("action") == "recorded":
                                updates.append({
                                    "id": orig["id"],
                                    "merchant_hint": memory.display_hint(orig["merchant"]),
                                    "old_category": orig["category"],
                                    "new_category": edit["category"],
                                })
                    # Keep in-memory copy updated for month-over-month baseline
                    orig["category"] = edit["category"]
                    orig["note"] = edit["note"]
                    orig["status"] = edit["status"]

    if prev_raw:
        try:
            prev_txns = []
            for item in prev_raw.get("transactions", []):
                if item["category"] in BY_NAME:
                    prev_txns.append(Txn(
                        txn_id=item["id"],
                        date=item["date"],
                        member=item["member"],
                        category=item["category"],
                        merchant=item["merchant"],
                        amount=D(item["amount"]),
                        source=item["source"],
                        note=item.get("note") or "",
                        status=item.get("status") or "已确认",
                    ))
            prev_view = MonthView(
                month=prev,
                members=list(prev_raw.get("members") or []),
                transactions=prev_txns,
            )
            cat_totals: dict[str, Decimal] = {}
            for txn in prev_view.confirmed:
                cat_totals[txn.category] = cat_totals.get(txn.category, D(0)) + txn.amount
            prev_cats = {name: money(amt) for name, amt in cat_totals.items() if amt != 0}
            prev_summary = {
                "label": f"{int(prev[5:7])} 月",
                "income": money(prev_view.income),
                "expense": money(prev_view.expense),
                "categories": prev_cats,
            }
            prev_month_used = prev
        except Exception:
            prev_summary = None
            prev_view = None

    return updates, prev_summary, prev_view, prev_month_used, warnings


def _load_answers_file(answers_path: Path | None) -> dict[str, dict]:
    if not answers_path:
        return {}
    if not answers_path.is_file():
        raise PipelineError(
            f"找不到回答文件「{answers_path.name}」。",
            "请确认回答文件路径正确后重试。",
        )
    try:
        raw = json.loads(answers_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise PipelineError(
            f"回答文件「{answers_path.name}」格式有误，无法读取。",
            "请检查回答文件内容是否为合法的列表格式。",
        ) from exc
    items = raw.get("answers", []) if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        raise PipelineError(
            "回答文件需要是一个列表。",
            "请按提示模板填写每一项的 id 和 answer。",
        )
    by_id: dict[str, dict] = {}
    for entry in items:
        if isinstance(entry, dict) and entry.get("id"):
            by_id[str(entry["id"])] = entry
    return by_id


def _dedupe_and_match(
    rows: list[dict],
    answers: dict[str, dict],
) -> tuple[list[dict], list[dict], list[dict]]:
    """Collapse exact native duplicates, match bank vs platform, and ask on ambiguity."""
    # Step A: collapse exact native-id duplicates first, collect cross-file collisions
    dup_questions: list[dict] = []
    dup_meta: list[dict] = []
    overlap_decisions: list[dict] = []
    keep_separate_ids: set[str] = set()

    # Detect cross-file signature collisions without distinct native IDs before deduplicate()
    seen_accepted: list[dict] = []
    filtered_rows: list[dict] = []
    for row in rows:
        same_id = [p for p in seen_accepted if row["id"] in duplicates.source_ids(p)]
        native = [p for p in seen_accepted if duplicates.native_key(row) and duplicates.native_key(row) == duplicates.native_key(p)]
        if same_id or native:
            filtered_rows.append(row)
            continue
        collisions = [
            p for p in seen_accepted
            if duplicates.signature(p) == duplicates.signature(row)
            and p.get("source_sha256") and row.get("source_sha256")
            and p["source_sha256"] != row["source_sha256"]
            and not (duplicates.native_key(p) and duplicates.native_key(row)
                     and duplicates.native_key(p) != duplicates.native_key(row))
        ]
        if collisions:
            other = collisions[0]
            qid = _question_id("duplicate", [other["id"], row["id"]])
            ans = answers.get(qid)
            if ans:
                val = str(ans.get("answer") or "").strip()
                if val in SAME_ANSWERS:
                    overlap_decisions.append({"keep_id": other["id"], "duplicate_id": row["id"]})
                    filtered_rows.append(row)
                    continue
                if val in SEPARATE_ANSWERS:
                    keep_separate_ids.add(row["id"])
                    # Mark distinct occurrence token so deduplicate preserves both rows
                    copy = dict(row, occurred_at=(row.get("occurred_at") or "") + "#separate:" + row["id"])
                    filtered_rows.append(copy)
                    seen_accepted.append(copy)
                    continue
            dup_questions.append({
                "id": qid,
                "kind": "duplicate",
                "ids": [other["id"], row["id"]],
                "text": duplicate_question(
                    date=row["date"],
                    amount=row["amount"],
                    merchant=row.get("merchant") or row.get("description", ""),
                    left=other.get("source_label") or other.get("source_type", "账单"),
                    right=row.get("source_label") or row.get("source_type", "账单"),
                ),
                "options": ["是同一笔（只记一次）", "不是，两笔都保留"],
            })
            dup_meta.append({"id": qid, "left_id": other["id"], "right_id": row["id"]})
            # Temporarily preserve both until user answers
            copy = dict(row, occurred_at=(row.get("occurred_at") or "") + "#pending-dup:" + row["id"])
            filtered_rows.append(copy)
            seen_accepted.append(copy)
            continue
        filtered_rows.append(row)
        seen_accepted.append(row)

    bank_rows = [r for r in filtered_rows if r["kind"] == "bank"]
    platform_rows = [r for r in filtered_rows if r["kind"] == "platform"]
    issues: list[dict] = []
    match_decisions: dict[str, str] = {}

    # Check if user already answered any bank-platform match question
    # First run dry match to see issues
    merged = match_rows(
        bank_rows,
        platform_rows,
        overlap_decisions=overlap_decisions,
        issues=issues,
    )

    by_id = {r["id"]: r for r in filtered_rows}
    if issues:
        # Resolve any unambiguous answers or create duplicate questions
        resolved_any = False
        unmatched_platform_rows: list[dict] = []
        for issue in issues:
            pid = issue["platform_id"]
            cands = issue["candidates"]
            prow = by_id.get(pid)
            if not prow:
                continue
            if not cands:
                # No matching bank row in supplied statements: keep platform row independently
                unmatched_platform_rows.append(dict(prow, backing="wallet"))
                continue
            qid = _question_id("duplicate", [pid, *cands])
            ans = answers.get(qid)
            if ans:
                val = str(ans.get("answer") or "").strip()
                if val in cands:
                    match_decisions[pid] = val
                    resolved_any = True
                    continue
                if val in SAME_ANSWERS and len(cands) == 1:
                    match_decisions[pid] = cands[0]
                    resolved_any = True
                    continue
                if val in SEPARATE_ANSWERS:
                    unmatched_platform_rows.append(dict(prow, backing="wallet"))
                    resolved_any = True
                    continue
            first_bank = by_id.get(cands[0], {})
            dup_questions.append({
                "id": qid,
                "kind": "duplicate",
                "ids": [pid, *cands],
                "text": duplicate_question(
                    date=prow["date"],
                    amount=prow["amount"],
                    merchant=prow.get("merchant") or prow.get("description", ""),
                    left=prow.get("source_label") or prow.get("source_type", "支付平台"),
                    right=first_bank.get("source_label") or "银行卡",
                ),
                "options": (
                    ["是同一笔（只记一次）", "不是，两笔都保留"]
                    if len(cands) == 1
                    else [f"对应银行记录 {cid}" for cid in cands] + ["不是，两笔都保留"]
                ),
            })
        if resolved_any or unmatched_platform_rows:
            unmatched_ids = {r["id"] for r in unmatched_platform_rows}
            remaining_platform = [r for r in platform_rows if r["id"] not in unmatched_ids] + unmatched_platform_rows
            issues2: list[dict] = []
            merged = match_rows(
                bank_rows,
                remaining_platform,
                overlap_decisions=overlap_decisions,
                match_decisions=match_decisions,
                issues=issues2,
            )

    # Step B: check suspected bank vs wallet-platform duplicates (same owner, same amount, within 1 day, same merchant)
    final_rows: list[dict] = []
    collapsed_ids: set[str] = set()
    banks_in_merged = [r for r in merged if r["kind"] == "bank" and not r.get("platform_id")]
    platforms_in_merged = [r for r in merged if r["kind"] == "platform"]
    for brow in banks_in_merged:
        b_norm = memory.normalize_merchant(brow.get("merchant") or brow.get("description") or "")
        b_date = date.fromisoformat(brow["date"])
        matches_p = []
        for prow in platforms_in_merged:
            if prow["id"] in collapsed_ids:
                continue
            if prow["owner"] != brow["owner"] or Decimal(prow["amount"]) != Decimal(brow["amount"]):
                continue
            if abs((date.fromisoformat(prow["date"]) - b_date).days) > 1:
                continue
            p_norm = memory.normalize_merchant(prow.get("merchant") or prow.get("description") or "")
            generic_bank = any(tok in (brow.get("description") or "") for tok in ("支付宝", "财付通", "微信"))
            if (b_norm and p_norm and b_norm == p_norm) or generic_bank:
                matches_p.append(prow)
        if not matches_p:
            continue
        prow = matches_p[0]
        qid = _question_id("duplicate", [brow["id"], prow["id"]])
        ans = answers.get(qid)
        if ans:
            val = str(ans.get("answer") or "").strip()
            if val in SAME_ANSWERS:
                collapsed_ids.add(prow["id"])
                brow["platform_id"] = prow["id"]
                brow["merchant"] = prow.get("merchant") or brow.get("merchant")
                brow["goods"] = prow.get("goods") or brow.get("goods")
                brow["duplicate_source_ids"] = sorted(set(brow.get("duplicate_source_ids", [])) | {prow["id"]})
                continue
            if val in SEPARATE_ANSWERS:
                continue
        dup_questions.append({
            "id": qid,
            "kind": "duplicate",
            "ids": [brow["id"], prow["id"]],
            "text": duplicate_question(
                date=prow["date"],
                amount=prow["amount"],
                merchant=prow.get("merchant") or brow.get("merchant") or "",
                left=brow.get("source_label") or "银行卡",
                right=prow.get("source_label") or "支付平台",
            ),
            "options": ["是同一笔（只记一次）", "不是，两笔都保留"],
        })

    for row in merged:
        if row["id"] not in collapsed_ids:
            final_rows.append(row)

    return final_rows, dup_questions, dup_meta


def _find_refund_pair(row: dict, all_rows: list[dict]) -> dict | None:
    amt = Decimal(row["amount"])
    if amt <= 0:
        return None
    row_date = date.fromisoformat(row["date"])
    row_norm = memory.normalize_merchant(row.get("merchant") or row.get("description") or "")
    for other in all_rows:
        if other["id"] == row["id"]:
            continue
        if other["owner"] != row["owner"]:
            continue
        if Decimal(other["amount"]) != -amt:
            continue
        delta = (row_date - date.fromisoformat(other["date"])).days
        if not 0 <= delta <= 7:
            continue
        other_norm = memory.normalize_merchant(other.get("merchant") or other.get("description") or "")
        if row_norm and other_norm and row_norm == other_norm:
            return other
    return None


def _is_transfer_like(row: dict) -> bool:
    text = f"{row.get('merchant', '')} {row.get('goods', '')} {row.get('description', '')}"
    return any(kw in text for kw in TRANSFER_KEYWORDS)


def _save_pending_state(month_dir: Path, state: dict, questions: list[dict]) -> tuple[Path, Path]:
    state_path = _next_numbered_path(month_dir, "state-", ".json")
    immutable_write(state_path, canonical(state))
    seq = state_path.stem.split("-")[-1]
    template = [
        {"id": q["id"], "answer": "", "kind": q["kind"]}
        for q in questions
    ]
    template_path = month_dir / f"answers-template-{seq}.json"
    immutable_write(template_path, canonical(template))
    return state_path, template_path


# Conservative keyword hints. They only pre-fill a suggestion that a person
# confirms in one numbered list; nothing here is ever applied on its own.
# Order matters: the first category whose keyword appears wins, so the more
# specific words come first (e.g. 「药店日用」 is 日用). Words that fit several
# categories (书店, 商店) are left out on purpose.
SUGGESTED_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("居住", ("房租", "房东", "物业", "水电", "电费", "水费", "燃气", "暖气", "租金")),
    ("通讯", ("话费", "宽带", "通讯", "移动", "联通", "电信", "流量")),
    ("交通", ("地铁", "公交", "打车", "网约车", "出租车", "加油", "充电站", "停车", "高铁", "火车票", "机票", "滴滴", "ETC", "单车")),
    ("日用", ("超市", "便利店", "日用", "日杂", "百货", "杂货", "洗护", "纸巾")),
    ("医疗", ("医院", "药房", "药店", "诊所", "门诊", "牙科", "体检", "卫生院")),
    ("人情礼物", ("花店", "鲜花", "礼品", "礼物", "红包", "随礼", "份子")),
    ("教育", ("网课", "课程", "培训", "学费", "教育", "辅导", "文具")),
    ("娱乐", ("电影", "影院", "影城", "KTV", "游戏", "运动", "健身", "球馆", "游泳", "演出", "门票", "景区", "会员")),
    ("餐饮", (
        "食堂", "餐厅", "饭店", "餐馆", "咖啡", "外卖", "早餐", "午餐", "晚餐", "夜宵", "面馆", "火锅",
        "烧烤", "小吃", "奶茶", "茶饮", "面包", "蛋糕", "烘焙", "菜市场", "生鲜", "水果",
    )),
    ("购物", ("服装", "服饰", "鞋", "商城", "电器", "数码", "家居", "淘宝", "京东", "拼多多", "旗舰店")),
)

# Income hints read the statement memo (e.g. 「11 月工资」), not the payer name.
INCOME_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("工资收入", ("工资", "薪资", "薪金", "代发工资")),
    ("其他收入", ("稿酬", "稿费", "劳务", "兼职", "利息", "分红", "报销")),
)


def _suggest_category(merchant: str, direction: str, goods: str = "") -> str | None:
    """Return a conservative suggested category for display only (never auto-applied)."""
    table = SUGGESTED_KEYWORDS if direction == "expense" else INCOME_KEYWORDS if direction == "income" else ()
    texts = (merchant, goods) if direction == "expense" else (goods, merchant)
    for text in texts:
        if not text:
            continue
        for category, keywords in table:
            if any(kw in text for kw in keywords):
                return category
    return None


# Phrases people add after a category to steer merchant memory. They are read
# by _should_remember/_is_mixed_answer and must not break category matching.
MEMORY_PHRASES = ("只这一笔", "只这几笔", "这家每次不一样", "每次不一样", "以后也这样", "以后都这样")
_ANSWER_PUNCT = " \t\r\n，,。.、；;：:！!（）()「」\"'"


def _clean_category_text(text: str) -> str:
    val = str(text or "").strip()
    for prefix in ("建议：", "建议:", "改成", "改为", "记成", "记为", "算"):
        if val.startswith(prefix):
            val = val[len(prefix):].strip()
    for phrase in MEMORY_PHRASES:
        val = val.replace(phrase, " ")
    return val.strip(_ANSWER_PUNCT)


def _resolve_category(answer_obj: dict) -> str | None:
    """Find the one household category named in an answer.

    Accepts the bare name ("人情礼物") and the same name with memory phrases or
    light wording around it ("人情礼物，只这一笔", "建议：餐饮", "改成购物").
    Two different categories in one answer stay ambiguous and return None.
    """
    for field in ("category", "answer"):
        val = _clean_category_text(answer_obj.get(field) or "")
        if not val:
            continue
        if val in BY_NAME:
            return val
        named = [name for name in BY_NAME if name in val]
        if len(named) == 1:
            return named[0]
    return None


def _is_pending_answer(raw: str) -> bool:
    if raw in PENDING_ANSWERS:
        return True
    cleaned = _clean_category_text(raw)
    return cleaned in PENDING_ANSWERS or cleaned in {"先待确认", "先放着", "先不确认"}


def _serialize_question(q: dict) -> dict:
    item = {"id": q["id"], "text": q["text"], "options": q["options"], "kind": q["kind"]}
    if q.get("suggested"):
        item["suggested"] = q["suggested"]
    if q.get("count") and q["count"] > 1:
        item["count"] = q["count"]
    return item


BATCH_SUGGESTED_ID = "batch-suggested"
BATCH_CONFIRM_ANSWERS = frozenset({"都对", "全部确认", "确认", "confirm_all", "all", "ok", "yes"})


def _build_suggested_batch(open_questions: list[dict]) -> dict | None:
    """Group >=2 suggested-category purpose questions into one batch confirmation item."""
    suggested_qs = [
        q for q in open_questions
        if q.get("kind") == "purpose" and q.get("suggested")
    ]
    if len(suggested_qs) < 2:
        return None
    items = []
    for idx, q in enumerate(suggested_qs, 1):
        items.append({
            "index": idx,
            "id": q["id"],
            "merchant": q.get("merchant") or "",
            "amount": q.get("amount") or "0.00",
            "count": int(q.get("count") or 1),
            "date": q.get("date") or "",
            "source": q.get("source") or "账单",
            "direction": q.get("direction") or "expense",
            "suggested": q["suggested"],
        })
    return {
        "id": BATCH_SUGGESTED_ID,
        "kind": "suggested_batch",
        "count": len(items),
        "items": items,
        "text": suggested_batch_question(items),
        "options": ["都对", "逐笔确认"],
    }


BATCH_OPEN_ID = "batch-open"


def _build_open_batch(open_questions: list[dict]) -> dict | None:
    """Put >=2 purpose questions without a suggestion into one numbered list.

    Rule conflicts stay separate: they need the person to look at old rules.
    """
    open_qs = [
        q for q in open_questions
        if q.get("kind") == "purpose" and not q.get("suggested") and q.get("reason") != "conflict"
    ]
    if len(open_qs) < 2:
        return None
    items = []
    for idx, q in enumerate(open_qs, 1):
        items.append({
            "index": idx,
            "id": q["id"],
            "merchant": q.get("merchant") or "",
            "amount": q.get("amount") or "0.00",
            "count": int(q.get("count") or 1),
            "date": q.get("date") or "",
            "source": q.get("source") or "账单",
            "direction": q.get("direction") or "expense",
        })
    return {
        "id": BATCH_OPEN_ID,
        "kind": "open_batch",
        "count": len(items),
        "items": items,
        "text": open_batch_question(items),
    }


_NUMBERED_ANSWER = re.compile(
    r"(?:第\s*)?(\d{1,3})\s*(?:条|笔|号)?\s*[.．:：、)）]?\s*"
    r"(.+?)"
    r"(?=[、；;,，\s]+(?:第\s*)?\d{1,3}\s*(?:条|笔|号)?\s*[.．:：、)）]?\s*\D|$)",
    re.S,
)


def _parse_numbered_answers(text: str) -> dict[str, str]:
    """Read 「1 通讯、2 餐饮、4 先待确认」 into {"1": "通讯", ...}."""
    found: dict[str, str] = {}
    for number, answer in _NUMBERED_ANSWER.findall(str(text or "")):
        cleaned = answer.strip(" \t\r\n、；;,，。")
        if cleaned:
            found[str(int(number))] = cleaned
    return found


def _expand_open_batch(answers: dict[str, dict], saved_state: dict) -> dict[str, dict]:
    batch_ans = answers.get(BATCH_OPEN_ID)
    saved_batch = saved_state.get("open_batch")
    if not batch_ans or not isinstance(saved_batch, dict):
        return answers
    picked: dict = {}
    raw_items = batch_ans.get("items") or batch_ans.get("overrides")
    if isinstance(raw_items, dict):
        picked.update({str(k): v for k, v in raw_items.items()})
    if batch_ans.get("answer"):
        for key, val in _parse_numbered_answers(batch_ans["answer"]).items():
            picked.setdefault(key, val)
    expanded = dict(answers)
    for item in saved_batch.get("items") or []:
        qid = item.get("id")
        if not qid or qid in expanded:
            continue
        choice = picked.get(str(item.get("index"))) or picked.get(qid)
        if isinstance(choice, dict):
            entry = dict(choice)
            entry["id"] = qid
            expanded[qid] = entry
        elif isinstance(choice, str) and choice.strip():
            expanded[qid] = {"id": qid, "answer": choice.strip()}
    return expanded


def _expand_batch_answers(answers: dict[str, dict], saved_state: dict) -> dict[str, dict]:
    """Expand a batch-suggested confirmation answer into per-question answers."""
    batch_ans = answers.get(BATCH_SUGGESTED_ID)
    if not batch_ans:
        return answers
    saved_batch = saved_state.get("suggested_batch")
    if not isinstance(saved_batch, dict):
        return answers
    raw = str(batch_ans.get("answer") or "").strip().lower()
    if raw not in BATCH_CONFIRM_ANSWERS and batch_ans.get("confirm_all") is not True:
        return answers
    overrides = batch_ans.get("overrides") or {}
    expanded = dict(answers)
    for item in saved_batch.get("items") or []:
        qid = item.get("id")
        if not qid or qid in expanded:
            continue
        idx_str = str(item.get("index"))
        override = None
        if isinstance(overrides, dict):
            if qid in overrides:
                override = overrides[qid]
            elif idx_str in overrides:
                override = overrides[idx_str]
            elif item.get("index") in overrides:
                override = overrides[item.get("index")]
        if isinstance(override, dict):
            entry = dict(override)
            entry["id"] = qid
            expanded[qid] = entry
        elif isinstance(override, str) and override.strip():
            expanded[qid] = {"id": qid, "answer": override.strip()}
        else:
            expanded[qid] = {"id": qid, "answer": item["suggested"]}
    return expanded


def _should_remember(answer_obj: dict) -> bool:
    if answer_obj.get("remember") is False:
        return False
    combined = f"{answer_obj.get('answer', '')} {answer_obj.get('note', '')}"
    if "只这一笔" in combined:
        return False
    return True


def _is_mixed_answer(answer_obj: dict) -> bool:
    if answer_obj.get("mixed") is True:
        return True
    combined = f"{answer_obj.get('answer', '')} {answer_obj.get('note', '')}"
    return "每次不一样" in combined


def run_month_pipeline(
    *,
    data_dir: Path,
    month: str,
    inputs: list[Path],
    answers_path: Path | None = None,
    member_flags: list[str] | None = None,
    password_flags: list[str] | None = None,
) -> dict:
    """Execute the one-shot monthly bookkeeping pipeline."""
    started = time.monotonic()
    progress: list[str] = []
    try:
        data_dir = safe_output(data_dir)
    except ValueError as exc:
        raise PipelineError(
            "数据文件夹不能放在代码仓库里。",
            "请换一个普通的个人文件夹（不要在任何 git 项目目录内）作为 --data-dir。",
        ) from exc

    try:
        start_date, end_date = month_bounds(month)
    except ValueError as exc:
        raise PipelineError(
            f"月份「{month}」格式不对，应为 YYYY-MM（例如 2026-12）。",
            "请把 --month 改成「年份-两位月份」，例如 2026-12。",
        ) from exc

    if not inputs:
        raise PipelineError(
            "没有提供任何账单文件。",
            "请通过 --inputs 传入至少一份账单文件。",
        )

    flag_nicknames, file_to_member = _parse_member_flags(member_flags or [])
    pw_map = _parse_password_flags(password_flags or [])
    answers = _load_answers_file(answers_path)

    # Merge earlier answers for this month:
    #  - answers kept from finished (exported) runs, minus 「先待确认」 ones, so a
    #    later visit only asks what is still open;
    #  - the latest unfinished round, if it is newer than the last export, in full.
    month_dir = data_dir / "runs" / month
    latest_state_path = _latest_state_file(month_dir)
    saved_owner_assignments: dict[str, str] = {}
    stored_answers, last_export_round = _stored_finished_answers(month_dir)
    open_state: dict | None = None
    if latest_state_path:
        try:
            candidate = json.loads(latest_state_path.read_text(encoding="utf-8"))
        except Exception:
            candidate = None
        if isinstance(candidate, dict) and int(candidate.get("round") or 0) >= last_export_round:
            open_state = candidate
    if answers and open_state is not None:
        _reject_unknown_answers(answers, open_state)
    merged_answers = dict(stored_answers)
    if open_state is not None:
        merged_answers.update(open_state.get("applied_answers") or {})
    merged_answers.update(answers)
    answers = merged_answers
    if open_state is not None:
        try:
            saved_owner_assignments = dict(open_state.get("owner_assignments") or {})
            answers = _expand_batch_answers(answers, open_state)
            answers = _expand_open_batch(answers, open_state)
            for q in open_state.get("questions", []):
                if q.get("kind") == "owner" and q["id"] in answers:
                    chosen = str(answers[q["id"]].get("answer") or "").strip()
                    if chosen:
                        saved_owner_assignments[q["file_path"]] = chosen
                        saved_owner_assignments[q["file"]] = chosen
        except Exception:
            saved_owner_assignments = {}

    all_nicknames = list(flag_nicknames)
    for nick in saved_owner_assignments.values():
        if nick not in all_nicknames:
            all_nicknames.append(nick)

    config_info = _load_or_init_config(data_dir, all_nicknames)
    members = config_info["members"]
    member_by_label = {m["label"]: m for m in members}

    # Check member assignment for every input file
    owner_questions: list[dict] = []
    file_member_pairs: list[tuple[Path, dict]] = []
    for idx, input_path in enumerate(inputs, 1):
        resolved = input_path.resolve()
        assigned_label = (
            _lookup_for_path(file_to_member, input_path)
            or _lookup_for_path(saved_owner_assignments, input_path)
        )
        if not assigned_label:
            if len(members) == 1:
                assigned_label = members[0]["label"]
            else:
                qid = _question_id("owner", [str(resolved)])
                if qid in answers and str(answers[qid].get("answer") or "").strip():
                    assigned_label = str(answers[qid]["answer"]).strip()
                    if assigned_label not in member_by_label:
                        raise PipelineError(
                            f"回答中的成员「{assigned_label}」不在已配置的家庭成员里。",
                            f"请从以下成员中选择：{'、'.join(member_by_label)}。",
                        )
                else:
                    owner_questions.append({
                        "id": qid,
                        "kind": "owner",
                        "file": input_path.name,
                        "file_path": str(resolved),
                        "text": f"这份账单「{input_path.name}」是谁的？",
                        "options": [m["label"] for m in members],
                    })
                    continue
        if assigned_label not in member_by_label:
            entry = _make_owner_entry(assigned_label, {m["id"] for m in members})
            members.append(entry)
            member_by_label[assigned_label] = entry
        file_member_pairs.append((input_path, member_by_label[assigned_label]))

    if owner_questions:
        _emit_progress(progress, f"第 1 步/共 4 步：有 {len(owner_questions)} 份账单需要确认归属成员。")
        state = {
            "schema_version": 1,
            "round": _month_round(month_dir),
            "month": month,
            "inputs": [str(p.resolve()) for p in inputs],
            "owner_assignments": {str(p.resolve()): m["label"] for p, m in file_member_pairs},
            "questions": owner_questions,
        }
        _state_path, template_path = _save_pending_state(month_dir, state, owner_questions)
        prev_found = history_mod.previous_stored_month(data_dir, month)
        return {
            "ok": True,
            "action": "needs_answers",
            "month": month,
            "previous_month_used": prev_found[0] if prev_found else None,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "progress": progress,
            "questions": [
                {"id": q["id"], "text": q["text"], "options": q["options"], "kind": q["kind"]}
                for q in owner_questions
            ],
            "answers_template": str(template_path),
        }

    # Run previous-month readback first so edits update merchant memory before classifying this month
    readback_updates, prev_summary, prev_view, previous_month_used, warnings = _run_previous_readback(data_dir, month)

    # Step 1: Detect format and parse all inputs
    _emit_progress(progress, f"第 1 步/共 4 步：读取 {len(file_member_pairs)} 份账单…")
    detected_kinds: list[tuple[Path, dict, str]] = []
    for input_path, member in file_member_pairs:
        pw = _lookup_for_path(pw_map, input_path)
        kind_name = detect_input_kind(input_path, password=pw)
        detected_kinds.append((input_path, member, kind_name))

    missing_sources, missing_warnings = _check_missing_sources(
        config_info, [(m, k) for _p, m, k in detected_kinds]
    )
    warnings.extend(missing_warnings)

    owners_with_bank = {
        m["id"] for _p, m, k in detected_kinds
        if k not in {"alipay", "wechat"}
    }

    all_rows: list[dict] = []
    for input_path, member, kind_name in detected_kinds:
        pw = _lookup_for_path(pw_map, input_path)
        parsed = _parse_and_normalize_file(
            input_path,
            kind_name,
            member,
            data_dir=data_dir,
            has_bank_statement=(member["id"] in owners_with_bank),
            password=pw,
        )
        all_rows.extend(parsed)

    # Filter to target month
    in_month = [r for r in all_rows if start_date.isoformat() <= r["date"] <= end_date.isoformat()]
    if not in_month:
        raise PipelineError(
            f"这些账单里没有 {month} 的交易记录。",
            f"请确认账单导出时间范围是否包含 {month}，或检查 --month 参数是否正确。",
        )

    # Step 2: Dedupe & match bank vs platform
    _emit_progress(progress, f"第 2 步/共 4 步：核对重复与匹配银行账单（共 {len(in_month)} 条记录）…")
    merged_rows, dup_questions, _dup_meta = _dedupe_and_match(in_month, answers)

    # Step 3: Classify with merchant memory & detect refund/transfer/purpose questions
    _emit_progress(progress, "第 3 步/共 4 步：按你之前的习惯分类并检查需要确认的交易…")
    initial_memory_rules = memory.load_rules(data_dir)
    pending_memory_ops: list[dict] = []
    answer_scopes: dict[str, list[str]] = {}
    open_questions: list[dict] = list(dup_questions)
    auto_categorized: list[dict] = []
    resolved_records: list[dict] = []
    excluded_non_spending = 0

    # Pre-index potential refund pairs
    refund_pairs: dict[str, dict] = {}
    for row in merged_rows:
        pair = _find_refund_pair(row, merged_rows)
        if pair is not None or (
            Decimal(row["amount"]) > 0
            and ("退款" in (row.get("description") or "") or "退款" in (row.get("goods") or ""))
        ):
            refund_pairs[row["id"]] = pair or {}

    # Pass 1: classify non-refund rows first so paired original expenses have categories ready
    row_category_by_id: dict[str, str] = {}
    deferred_refunds: list[dict] = []
    purpose_candidates: list[dict] = []

    for row in merged_rows:
        amt = Decimal(row["amount"])
        abs_amt = money(abs(amt))
        direction = "income" if amt > 0 else "expense"
        merchant = row.get("merchant") or row.get("description") or "未填写对方"
        source_label = row.get("source_label") or banks.SOURCE_LABELS.get(row.get("source_type", ""), "账单")
        member_label = row.get("member") or member_by_label.get(row["owner"], {}).get("label") or members[0]["label"]

        if row["id"] in refund_pairs:
            deferred_refunds.append(row)
            continue

        # Check transfer / loan / advance
        if _is_transfer_like(row):
            qid = _question_id("transfer", [row["id"]])
            ans = answers.get(qid)
            if not ans:
                open_questions.append({
                    "id": qid,
                    "kind": "transfer",
                    "ids": [row["id"]],
                    "text": (
                        f"{row['date']} 有一笔 {abs_amt} 元「{display_merchant(merchant)}」（{source_label}），"
                        "看起来像内部划转、代付或借款。这笔要跳过不计收支吗？\n" + DATA_LINE
                    ),
                    "options": ["是内部划转/代付/借款（不计收支）", "不是，按普通收支分类", "先这样（待确认）"],
                })
                continue
            raw_ans = str(ans.get("answer") or "").strip()
            if raw_ans in TRANSFER_ANSWERS:
                excluded_non_spending += 1
                continue
            if _is_pending_answer(raw_ans):
                resolved_records.append({
                    "row": row,
                    "member": member_label,
                    "category": "其他收入" if direction == "income" else "购物",
                    "amount": abs_amt,
                    "source": source_label,
                    "merchant": merchant,
                    "note": str(ans.get("note") or row.get("goods") or "用途未确认").strip(),
                    "status": "待确认",
                })
                continue
            chosen_cat = _resolve_category(ans)
            if chosen_cat:
                resolved_records.append({
                    "row": row,
                    "member": member_label,
                    "category": chosen_cat,
                    "amount": abs_amt,
                    "source": source_label,
                    "merchant": merchant,
                    "note": str(ans.get("note") or row.get("goods") or "").strip(),
                    "status": "已确认",
                })
                row_category_by_id[row["id"]] = chosen_cat
                continue
            # User said "不是，按普通收支分类" without naming category -> fall through to purpose question

        # Check household merchant memory (using snapshot taken before this batch's answers)
        mem = memory.lookup_in_rules(initial_memory_rules, merchant, direction)
        if mem["status"] == "match":
            cat = mem["category"]
            goods = (row.get("goods") or "").strip()
            note_text = f"{goods}（按你之前的习惯）" if goods else "按你之前的习惯"
            resolved_records.append({
                "row": row,
                "member": member_label,
                "category": cat,
                "amount": abs_amt,
                "source": source_label,
                "merchant": merchant,
                "note": note_text,
                "status": "已确认",
            })
            row_category_by_id[row["id"]] = cat
            auto_categorized.append({
                "id": row["id"],
                "date": row["date"],
                "merchant": merchant,
                "amount": abs_amt,
                "category": cat,
                "member": member_label,
                "source": source_label,
            })
            continue

        purpose_candidates.append({
            "row": row,
            "amt": amt,
            "abs_amt": abs_amt,
            "direction": direction,
            "merchant": merchant,
            "source_label": source_label,
            "member_label": member_label,
            "mem": mem,
        })

    # Pass 1b: Group unconfirmed purpose candidates by (normalized merchant, direction).
    # Mixed-purpose merchants and rule conflicts always remain one question per row.
    purpose_groups: dict[tuple, list[dict]] = {}
    for cand in purpose_candidates:
        mem_status = cand["mem"]["status"]
        norm = memory.normalize_merchant(cand["merchant"])
        if mem_status in {"mixed", "conflict"} or not norm:
            key: tuple = ("single", cand["row"]["id"])
        else:
            key = ("group", norm, cand["direction"])
        purpose_groups.setdefault(key, []).append(cand)

    for key, group in purpose_groups.items():
        first = group[0]
        mem = first["mem"]
        direction = first["direction"]
        merchant = first["merchant"]
        group_ids = [item["row"]["id"] for item in group]
        if key[0] == "group":
            qid = _question_id("purpose", [f"merchant:{key[1]}:{key[2]}"])
        else:
            qid = _question_id("purpose", group_ids)
        ans = _answer_in_scope(answers.get(qid), group_ids)
        if ans:
            answer_scopes[qid] = group_ids
        else:
            answers.pop(qid, None)
            combined_goods = " ".join((item["row"].get("goods") or "").strip() for item in group)
            suggested = None if mem["status"] == "conflict" else _suggest_category(merchant, direction, combined_goods)
            total_amt = money(sum((abs(item["amt"]) for item in group), Decimal("0.00")))
            source_text = "、".join(dict.fromkeys(item["source_label"] for item in group))
            if mem["status"] == "conflict":
                prompt = conflict_question(
                    merchant=merchant,
                    amount=first["abs_amt"],
                    choices=mem["categories"],
                    include_footer=False,
                )
                options = list(mem["categories"]) + [
                    c for c in (INCOME_NAMES if direction == "income" else EXPENSE_NAMES)
                    if c not in mem["categories"]
                ] + ["先这样（待确认）"]
            else:
                if len(group) == 1:
                    prompt = purpose_question(
                        date=first["row"]["date"],
                        merchant=merchant,
                        amount=first["abs_amt"],
                        source=first["source_label"],
                        include_footer=False,
                        direction=direction,
                    )
                else:
                    sorted_items = sorted(
                        ((item["row"]["date"], item["abs_amt"]) for item in group),
                        key=lambda pair: pair[0],
                    )
                    prompt = grouped_purpose_question(
                        merchant=merchant,
                        count=len(group),
                        total_amount=total_amt,
                        items=sorted_items,
                        sources=[item["source_label"] for item in group],
                        include_footer=False,
                        direction=direction,
                    )
                base_options = list(INCOME_NAMES if direction == "income" else EXPENSE_NAMES) + [
                    "内部划转/代付/借款（不计收支）",
                    "先这样（待确认）",
                ]
                options = ([f"建议：{suggested}"] + base_options) if suggested else base_options
            q_obj = {
                "id": qid,
                "kind": "purpose",
                "ids": group_ids,
                "reason": mem["status"],
                "text": prompt,
                "options": options,
                "merchant": merchant,
                "amount": total_amt,
                "date": first["row"]["date"],
                "source": source_text,
                "direction": direction,
            }
            if len(group) > 1:
                q_obj["count"] = len(group)
            if suggested:
                q_obj["suggested"] = suggested
            open_questions.append(q_obj)
            continue

        raw_ans = str(ans.get("answer") or "").strip()
        if _is_pending_answer(raw_ans) or ans.get("category") == "待确认":
            for item in group:
                row = item["row"]
                resolved_records.append({
                    "row": row,
                    "member": item["member_label"],
                    "category": "其他收入" if item["direction"] == "income" else "购物",
                    "amount": item["abs_amt"],
                    "source": item["source_label"],
                    "merchant": item["merchant"],
                    "note": str(ans.get("note") or row.get("goods") or "用途未确认").strip(),
                    "status": "待确认",
                })
            continue
        if raw_ans in TRANSFER_ANSWERS:
            excluded_non_spending += len(group)
            continue
        if raw_ans in REFUND_ANSWERS:
            cat = str(ans.get("category") or "").strip()
            if cat not in BY_NAME:
                cat = "购物"
            for item in group:
                row = item["row"]
                resolved_records.append({
                    "row": row,
                    "member": item["member_label"],
                    "category": cat,
                    "amount": money(-abs(item["amt"])),
                    "source": item["source_label"],
                    "merchant": item["merchant"],
                    "note": str(ans.get("note") or "退款冲减").strip(),
                    "status": "已确认",
                })
            continue

        chosen_cat = _resolve_category(ans)
        if not chosen_cat:
            raise PipelineError(
                f"问题 {qid} 的分类「{raw_ans}」不在家庭分类列表里。",
                f"请从以下分类中选择：{'、'.join(BY_NAME)}，或填写「pending」先标为待确认。",
            )
        actual_dir = kind(chosen_cat)

        for item in group:
            row = item["row"]
            resolved_records.append({
                "row": row,
                "member": item["member_label"],
                "category": chosen_cat,
                "amount": item["abs_amt"],
                "source": item["source_label"],
                "merchant": item["merchant"],
                "note": str(ans.get("note") or row.get("goods") or "").strip(),
                "status": "已确认",
            })
            row_category_by_id[row["id"]] = chosen_cat

        # Queue household merchant memory update ONCE for the group
        if _is_mixed_answer(ans):
            pending_memory_ops.append({
                "op": "mixed",
                "merchant": merchant,
                "direction": actual_dir,
                "confirmation_ref": qid,
            })
        elif _should_remember(ans):
            pending_memory_ops.append({
                "op": "record",
                "merchant": merchant,
                "direction": actual_dir,
                "category": chosen_cat,
                "confirmation_ref": qid,
                "replace": bool(ans.get("replace")),
            })

    # Pass 2: handle deferred refund rows
    for row in deferred_refunds:
        amt = Decimal(row["amount"])
        abs_amt = money(abs(amt))
        merchant = row.get("merchant") or row.get("description") or "未填写对方"
        source_label = row.get("source_label") or banks.SOURCE_LABELS.get(row.get("source_type", ""), "账单")
        member_label = row.get("member") or member_by_label.get(row["owner"], {}).get("label") or members[0]["label"]
        pair = refund_pairs.get(row["id"]) or {}
        qid = _question_id("refund", [row["id"]])
        ans = answers.get(qid)
        if not ans:
            open_questions.append({
                "id": qid,
                "kind": "refund",
                "ids": [row["id"]],
                "text": refund_question(date=row["date"], merchant=merchant, amount=abs_amt, include_footer=False),
                "options": ["是退款（冲减原支出）", "不是退款，按其他收入记", "先这样（待确认）"],
            })
            continue
        raw_ans = str(ans.get("answer") or "").strip()
        if _is_pending_answer(raw_ans):
            resolved_records.append({
                "row": row,
                "member": member_label,
                "category": "其他收入",
                "amount": abs_amt,
                "source": source_label,
                "merchant": merchant,
                "note": str(ans.get("note") or "用途未确认").strip(),
                "status": "待确认",
            })
            continue
        if raw_ans in TRANSFER_ANSWERS:
            excluded_non_spending += 1
            continue
        answered_cat = _resolve_category(ans) or str(ans.get("category") or "").strip() or raw_ans
        # Incoming money tagged with an expense category can only be a refund of that
        # expense; never count it as extra spending.
        is_expense_cat = answered_cat in BY_NAME and kind(answered_cat) == "expense"
        if raw_ans in REFUND_ANSWERS or ans.get("is_refund") is True or is_expense_cat:
            cat = answered_cat if is_expense_cat else str(ans.get("category") or "").strip()
            if cat not in BY_NAME:
                cat = row_category_by_id.get(pair.get("id", ""), "购物")
            # Refunds reduce expense and are NEVER remembered in merchant memory
            resolved_records.append({
                "row": row,
                "member": member_label,
                "category": cat,
                "amount": money(-abs(amt)),
                "source": source_label,
                "merchant": merchant,
                "note": str(ans.get("note") or "退款冲减").strip(),
                "status": "已确认",
            })
            continue
        chosen_cat = _resolve_category(ans) or ("其他收入" if "其他收入" in raw_ans else None)
        if not chosen_cat:
            raise PipelineError(
                f"退款问题 {qid} 的回答「{raw_ans}」无法识别。",
                "请回答「refund」（是退款）、「其他收入」/「工资收入」，或「pending」（先待确认）。",
            )
        resolved_records.append({
            "row": row,
            "member": member_label,
            "category": chosen_cat,
            "amount": abs_amt,
            "source": source_label,
            "merchant": merchant,
            "note": str(ans.get("note") or row.get("goods") or "").strip(),
            "status": "已确认",
        })

    if open_questions:
        _emit_progress(progress, f"第 3 步/共 4 步：还有 {len(open_questions)} 笔需要你确认。")
        suggested_batch = _build_suggested_batch(open_questions)
        open_batch = _build_open_batch(open_questions)
        state = {
            "schema_version": 1,
            "round": _month_round(month_dir),
            "month": month,
            "inputs": [str(p.resolve()) for p in inputs],
            "owner_assignments": {str(p.resolve()): m["label"] for p, m in file_member_pairs},
            "applied_answers": answers,
            "questions": open_questions,
        }
        if suggested_batch is not None:
            state["suggested_batch"] = suggested_batch
        if open_batch is not None:
            state["open_batch"] = open_batch
        _state_path, template_path = _save_pending_state(month_dir, state, open_questions)
        payload = {
            "ok": True,
            "action": "needs_answers",
            "month": month,
            "previous_month_used": previous_month_used,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "progress": progress,
            "warnings": warnings,
            "missing_sources": missing_sources,
            "auto_categorized": auto_categorized,
            "readback_updates": readback_updates,
            "round_note": ROUND_NOTE,
            "questions": [_serialize_question(q) for q in open_questions],
            "answers_template": str(template_path),
        }
        if suggested_batch is not None:
            payload["suggested_batch"] = suggested_batch
        if open_batch is not None:
            payload["open_batch"] = open_batch
        return payload

    # Commit queued merchant memory updates now that all answers are complete and valid
    for op in pending_memory_ops:
        if op["op"] == "mixed":
            memory.mark_mixed(
                data_dir,
                merchant=op["merchant"],
                direction=op["direction"],
                confirmation_ref=op["confirmation_ref"],
                confirmed_by="user",
            )
        else:
            memory.record(
                data_dir,
                merchant=op["merchant"],
                direction=op["direction"],
                category=op["category"],
                confirmation_ref=op["confirmation_ref"],
                confirmed_by="user",
                replace=op["replace"],
            )

    if not resolved_records:
        raise PipelineError(
            "这个月没有可记入月报的收支交易（可能全部标记为内部划转）。",
            "请确认是否漏掉了其他账单文件，或检查刚才的回答。",
        )

    # Step 4: Build MonthView, save 月度数据.json, and export to a new batch directory
    _emit_progress(progress, "第 4 步/共 4 步：生成 Excel 月报…")
    resolved_records.sort(key=lambda item: (item["row"]["date"], item["row"]["id"]))
    ym = month.replace("-", "")
    used_ids: set[str] = set()
    txns_json: list[dict] = []
    for idx, rec in enumerate(resolved_records, 1):
        day_token = rec["row"]["date"].replace("-", "")
        candidate_id = f"T{day_token}-{idx:02d}"
        while candidate_id in used_ids:
            idx += 1
            candidate_id = f"T{ym}-{idx:02d}"
        used_ids.add(candidate_id)
        txns_json.append({
            "id": candidate_id,
            "date": rec["row"]["date"],
            "member": rec["member"],
            "category": rec["category"],
            "merchant": rec["merchant"],
            "amount": rec["amount"],
            "source": rec["source"],
            "note": rec["note"],
            "status": rec["status"],
        })

    month_payload = {
        "month": month,
        "currency": "CNY",
        "fictional": False,
        "members": [m["label"] for m in members],
        "owners": [
            {"id": m["id"], "label": m["label"], "account": m["account"]}
            for m in members
        ],
        "transactions": txns_json,
    }
    if prev_summary:
        month_payload["previous"] = prev_summary

    batch_dir = _next_numbered_path(month_dir, "batch-")
    batch_dir.mkdir(parents=True, exist_ok=True)
    immutable_write(
        _next_numbered_path(month_dir, "applied-", ".json"),
        canonical({
            "schema_version": 1,
            "round": _month_round(month_dir),
            "month": month,
            "batch": batch_dir.name,
            "applied_answers": _finished_answers_to_keep(answers, answer_scopes),
        }),
    )
    month_data_path = immutable_write(batch_dir / "月度数据.json", canonical(month_payload))
    view = load_month(month_data_path)

    hist = history_mod.collect_history(data_dir, view)
    if prev_view is not None:
        hist = history_mod.normalize_history(
            view,
            [prev_view if item.month == prev_view.month else item for item in hist],
        )

    from run_month import export_month
    exported = export_month(
        view,
        batch_dir,
        warnings=warnings,
        auto_categorized=auto_categorized,
        excluded_non_spending=excluded_non_spending,
        history=hist,
        missing_sources=missing_sources,
    )
    exported.update({
        "action": "exported",
        "batch_dir": str(batch_dir),
        "month_data": str(month_data_path),
        "previous_month_used": previous_month_used,
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "progress": progress,
        "warnings": warnings,
        "missing_sources": missing_sources,
        "auto_categorized": auto_categorized,
        "readback_updates": readback_updates,
        "excluded_non_spending": excluded_non_spending,
    })
    return exported


def run_next_month_pipeline(
    *,
    data_dir: Path,
    inputs: list[Path],
    month: str | None = None,
    answers_path: Path | None = None,
    member_flags: list[str] | None = None,
    password_flags: list[str] | None = None,
) -> dict:
    """Thin wrapper over run_month_pipeline defaulting --month to the month after the latest stored batch."""
    try:
        safe_dir = safe_output(data_dir)
    except ValueError as exc:
        raise PipelineError(
            "数据文件夹不能放在代码仓库里。",
            "请换一个普通的个人文件夹（不要在任何 git 项目目录内）作为 --data-dir。",
        ) from exc

    target_month = month
    if not target_month:
        latest = history_mod.latest_stored_month(safe_dir)
        if latest is None:
            raise PipelineError(
                "这个文件夹里还没有整理过的历史月份，无法自动推算下一个月。",
                "请加上 --month YYYY-MM 指定要整理的月份，或先整理第一个月。",
            )
        target_month = history_mod.next_month_str(latest)

    return run_month_pipeline(
        data_dir=safe_dir,
        month=target_month,
        inputs=inputs,
        answers_path=answers_path,
        member_flags=member_flags,
        password_flags=password_flags,
    )
