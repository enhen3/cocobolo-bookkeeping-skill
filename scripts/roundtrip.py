"""Read category, note and status back from 明细. Anything else is recomputed.

If the workbook structure is broken, warn and skip. Do not guess.
"""
from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from export_workbook import DETAIL_HEADERS
from taxonomy import BY_NAME, FUTURE_PHRASE, STATUSES, account, kind

EXPECTED_META = {
    "schema_version": "3",
    "detail_sheet": "明细",
    "id_column": "交易编号",
}


def _warn(reason: str) -> dict:
    return {"ok": False, "applied": False, "warning": reason, "edits": []}


def read_detail_edits(path) -> dict:
    path = Path(path)
    try:
        workbook = load_workbook(path, data_only=False)
    except Exception:
        return _warn("这份表格打不开，已跳过读回，没有猜测你改了什么。")
    try:
        meta = workbook["元数据"] if "元数据" in workbook.sheetnames else None
        if meta is None:
            return _warn("表格里没有「元数据」页，结构对不上，已跳过读回。")
        found = {}
        for row in range(2, 12):
            key = meta.cell(row, 1).value
            if key:
                found[str(key)] = str(meta.cell(row, 2).value or "")
        for key, expected in EXPECTED_META.items():
            if found.get(key) != expected:
                return _warn("表格结构和这一版月报不一致，已跳过读回，没有按行号猜测。")
        if "明细" not in workbook.sheetnames:
            return _warn("找不到「明细」页。如果你改了表名，请改回「明细」后再整理；这一次没有读回。")
        sheet = workbook["明细"]
        headers = [sheet.cell(4, col).value for col in range(1, len(DETAIL_HEADERS) + 1)]
        if headers != DETAIL_HEADERS:
            return _warn("「明细」的表头被改过，已跳过读回。请不要增删列。")
        edits = []
        skipped = []
        seen_ids = set()
        for row in range(5, sheet.max_row + 1):
            txn_id = sheet.cell(row, 1).value
            if txn_id is None or str(txn_id).strip() == "":
                continue
            txn_id = str(txn_id).strip()
            if txn_id in seen_ids:
                return _warn("「明细」里有重复的交易编号，已跳过读回，没有猜测你要用哪一行。")
            seen_ids.add(txn_id)
            category = str(sheet.cell(row, 4).value or "").strip()
            note = str(sheet.cell(row, 9).value or "").strip()
            status = str(sheet.cell(row, 10).value or "").strip()
            if category not in BY_NAME or status not in STATUSES:
                skipped.append(txn_id)
                continue
            edits.append({
                "id": txn_id,
                "category": category,
                "note": note,
                "status": status,
                "remember": FUTURE_PHRASE in note,
            })
    finally:
        workbook.close()
    warning = None
    if skipped:
        warning = "有几行的分类或状态不在列表里，这几行没有读回：" + "、".join(skipped[:8])
    return {"ok": True, "applied": False, "warning": warning, "edits": edits, "skipped": skipped}


def apply_edits(rows: list[dict], edits: dict, *, confirmed_by: str, confirmed_at: str, confirmation_ref: str) -> dict:
    """Apply a successful read-back onto normalized rows. Does not delete anything."""
    if not edits.get("ok"):
        return {"ok": False, "warning": edits.get("warning"), "rows": rows, "rules": []}
    by_id = {item["id"]: item for item in edits.get("edits", [])}
    updated = []
    rules = []
    changed = []
    for row in rows:
        current = dict(row)
        edit = by_id.get(current["id"])
        if not edit:
            updated.append(current)
            continue
        previous = (current.get("display_category"), current.get("display_note") or "", current.get("display_status"))
        current["display_category"] = edit["category"]
        current["display_note"] = edit["note"]
        current["display_status"] = edit["status"]
        current["goods"] = edit["note"]
        merchant = current.get("merchant") or ""
        current["description"] = (merchant + (" " + edit["note"] if edit["note"] else "")).strip()
        if edit["status"] == "已确认":
            current["reviewed"] = True
            current["category"] = account(edit["category"])
            current["review_basis"] = "workbook:" + confirmation_ref
            signed = current.get("display_amount")
            if signed is not None:
                from decimal import Decimal
                from ledger import money
                display = Decimal(signed)
                current["amount"] = money(display if kind(edit["category"]) == "income" else -display)
        else:
            current["reviewed"] = False
            current.pop("category", None)
            current["review_basis"] = "pending"
        if (current.get("display_category"), current.get("display_note") or "", current.get("display_status")) != previous:
            changed.append(current["id"])
        if edit["remember"] and edit["status"] == "已确认" and merchant:
            from decimal import Decimal
            from review import validate_rule
            direction = "income" if Decimal(current["amount"]) > 0 else "expense"
            rule = validate_rule({
                "schema_version": 1,
                "when": {
                    "owner": current["owner"],
                    "account": current["account"],
                    "currency": "CNY",
                    "direction": direction,
                    "merchant": merchant,
                },
                "category": account(edit["category"]),
                "confirmed_by": confirmed_by,
                "confirmed_at": confirmed_at,
                "confirmation_ref": confirmation_ref,
            })
            rules.append(rule)
        updated.append(current)
    return {"ok": True, "warning": edits.get("warning"), "rows": updated, "rules": rules, "changed": changed}
