"""「问账本」: answer plain questions from stored months, with numbers the program computes.

The assistant turns a family question ("这个月外卖花了多少", "爱人上个月花了多少")
into filters and calls `run_month.py ask`. It relays `answer_text` and must not
add or recompute numbers itself. Pending rows are reported separately and never
added to totals.
"""
from __future__ import annotations

from decimal import Decimal
from pathlib import Path

from history import stored_month_batches
from ledger import money
from month_view import D, MonthView, fmt, load_month
from taxonomy import BY_NAME, CATEGORIES, kind

MAX_LISTED = 10


class AskError(ValueError):
    pass


def _label(month: str) -> str:
    return f"{int(month[:4])} 年 {int(month[5:7])} 月"


def load_views(data_dir: Path | None, months: list[str], year: str | None, files: list[Path]) -> list[MonthView]:
    if files:
        views = [load_month(path) for path in files]
    else:
        if data_dir is None:
            raise AskError("需要账单文件夹，或者直接给出月度数据文件")
        stored = stored_month_batches(Path(data_dir))
        if not stored:
            raise AskError("这个文件夹里还没有整理好的月份，先整理一个月再来问")
        if months:
            wanted = set(months)
            picked = [(m, b) for m, b in stored if m in wanted]
            missing = sorted(wanted - {m for m, _b in picked})
            if missing:
                raise AskError("还没有整理过：" + "、".join(_label(m) for m in missing))
        elif year:
            picked = [(m, b) for m, b in stored if m.startswith(f"{year}-")]
            if not picked:
                raise AskError(f"{year} 年还没有整理过的月份")
        else:
            picked = stored[-1:]
        views = [load_month(batch / "月度数据.json") for _m, batch in picked]
    views.sort(key=lambda view: view.month)
    return views


def _matches(txn, *, category, merchant, member) -> bool:
    if category and txn.category != category:
        return False
    if member and txn.member != member:
        return False
    if merchant:
        blob = f"{txn.merchant} {txn.note or ''}".casefold()
        if merchant.casefold() not in blob:
            return False
    return True


def _flow(category: str | None) -> str:
    return "income" if category and kind(category) == "income" else "expense"


def _sum_month(view: MonthView, *, category, merchant, member) -> dict:
    flow = _flow(category)
    hits = [txn for txn in view.confirmed if kind(txn.category) == flow and _matches(txn, category=category, merchant=merchant, member=member)]
    waiting = [txn for txn in view.pending if _matches(txn, category=category, merchant=merchant, member=member)]
    return {
        "month": view.month,
        "total": sum((txn.amount for txn in hits), D(0)),
        "count": sum(1 for txn in hits if txn.amount > 0),
        "hits": hits,
        "pending_count": len(waiting),
        "pending_amount": sum((txn.amount for txn in waiting), D(0)),
    }


def _describe(category, merchant, member) -> str:
    what = category or "支出"
    prefix = (member or "") + (f"在「{merchant}」" if merchant else "")
    return f"{prefix}的{what}" if prefix else what


def answer(
    *,
    data_dir: Path | None = None,
    months: list[str] | None = None,
    year: str | None = None,
    files: list[Path] | None = None,
    category: str | None = None,
    merchant: str | None = None,
    member: str | None = None,
    compare: bool = True,
) -> dict:
    if category is not None and category not in BY_NAME:
        raise AskError("没有这个分类。能用的分类：" + "、".join(row[0] for row in CATEGORIES))
    views = load_views(data_dir, months or [], year, files or [])
    if member and not any(member in view.members for view in views):
        known = sorted({name for view in views for name in view.members})
        raise AskError("账里没有这位成员。账里的成员：" + "、".join(known))
    filters = {"category": category, "merchant": merchant, "member": member}
    per_month = [_sum_month(view, **filters) for view in views]
    total = sum((item["total"] for item in per_month), D(0))
    count = sum(item["count"] for item in per_month)
    pending_count = sum(item["pending_count"] for item in per_month)
    pending_amount = sum((item["pending_amount"] for item in per_month), D(0))
    hits = [txn for item in per_month for txn in item["hits"]]
    hits.sort(key=lambda txn: (-txn.amount, txn.date, txn.txn_id))

    subject = _describe(category, merchant, member)
    if len(views) == 1:
        span = _label(views[0].month)
    else:
        span = f"{_label(views[0].month)}到{_label(views[-1].month)}（{len(views)} 个月）"
    text = f"{span}，{subject}共 {fmt(total)} 元，{count} 笔。"

    previous = None
    if compare and len(views) == 1 and data_dir is not None and not files:
        earlier = [(m, b) for m, b in stored_month_batches(Path(data_dir)) if m < views[0].month]
        if earlier:
            prev_view = load_month(earlier[-1][1] / "月度数据.json")
            prev = _sum_month(prev_view, **filters)
            diff = total - prev["total"]
            previous = {"month": prev_view.month, "total": money(prev["total"]), "count": prev["count"], "difference": money(diff)}
            prev_name = f"{int(prev_view.month[5:7])} 月"
            if diff > 0:
                text += f"比 {prev_name}多 {fmt(diff)} 元。"
            elif diff < 0:
                text += f"比 {prev_name}少 {fmt(-diff)} 元。"
            else:
                text += f"和 {prev_name}一样。"
    if len(views) > 1:
        text += "每月：" + "，".join(f"{int(item['month'][5:7])} 月 {fmt(item['total'])} 元" for item in per_month) + "。"
    if hits and count:
        top = hits[0]
        text += f"最大一笔是 {top.date[5:]}「{top.merchant}」{fmt(top.amount)} 元。"
    if pending_count:
        text += f"另有 {pending_count} 笔共 {fmt(pending_amount)} 元还没确认用途，没算进去。"
    if not count and not pending_count:
        text = f"{span}，没有找到{subject}。"

    return {
        "ok": True,
        "action": "answer",
        "answer_text": text,
        "filters": filters,
        "months": [view.month for view in views],
        "total": money(total),
        "count": count,
        "by_month": [{"month": item["month"], "total": money(item["total"]), "count": item["count"]} for item in per_month],
        "previous": previous,
        "pending_count": pending_count,
        "pending_amount": money(pending_amount),
        "transactions": [
            {"date": txn.date, "member": txn.member, "merchant": txn.merchant, "category": txn.category,
             "amount": money(txn.amount), "note": txn.note}
            for txn in hits[:MAX_LISTED]
        ],
        "relay_rule": "只转述 answer_text 和 transactions 里的数字，不要自己加减或估算。",
    }
