"""Factual monthly insights ("这个月值得注意的 3 件事").

Pure functions producing up to 3 neutral Chinese factual observations.
No advice, no judgement words.
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP

import memory
from ledger import money
from month_view import D, MonthView, fmt
from taxonomy import kind

INSIGHTS_TITLE = "这个月值得注意的 3 件事"
EMPTY_INSIGHTS_TEXT = "这个月没有特别需要注意的变化。"

MIN_CATEGORY_INCREASE_YUAN = Decimal("100.00")
MIN_CATEGORY_INCREASE_RATIO = Decimal("0.20")
MIN_LARGE_EXPENSE_YUAN = Decimal("500.00")
LARGE_EXPENSE_MEDIAN_MULTIPLIER = Decimal("3")
RECURRING_TOLERANCE = Decimal("0.10")


def _month_index(ym: str) -> int:
    year, num = map(int, ym.split("-"))
    return year * 12 + (num - 1)


def _median(values: list[Decimal]) -> Decimal:
    ordered = sorted(values)
    n = len(ordered)
    mid = n // 2
    if n % 2 == 1:
        return ordered[mid]
    return ((ordered[mid - 1] + ordered[mid]) / Decimal("2")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _expense_map(view: MonthView) -> dict[str, Decimal]:
    return {name: amt for name, amt in view.expense_categories()}


def _category_increase_fact(
    view: MonthView,
    previous_view: MonthView | None,
) -> dict | None:
    if previous_view is not None:
        prev_label = f"{previous_view.month_number} 月"
        prev_cats = _expense_map(previous_view)
    elif view.previous_label and view.previous_categories:
        prev_label = view.previous_label
        prev_cats = {
            name: amt for name, amt in view.previous_categories.items()
            if kind(name) == "expense"
        }
    else:
        return None

    best: tuple[Decimal, str, dict] | None = None
    for cat, cur_amt in view.expense_categories():
        if cur_amt <= 0:
            continue
        prev_amt = prev_cats.get(cat, D(0))
        diff = cur_amt - prev_amt
        if diff < MIN_CATEGORY_INCREASE_YUAN:
            continue
        if prev_amt > 0:
            ratio = diff / prev_amt
            if ratio < MIN_CATEGORY_INCREASE_RATIO:
                continue
            pct = int((ratio * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            text = f"{cat}比 {prev_label}多花 {fmt(diff)} 元（+{pct}%）"
        else:
            text = f"{cat}本月支出 {fmt(cur_amt)} 元（{prev_label}为 0.00 元）"
        candidate = (diff, cat, {"kind": "category_increase", "text": text, "amount": money(diff)})
        if best is None or (candidate[0], candidate[1]) > (best[0], best[1]):
            best = candidate
    return best[2] if best else None


# 居住里常见的固定支出，不算「单笔异常大额」
FIXED_HOUSING_HINTS = ("房东", "房租", "租金", "物业", "水电", "电费", "水费", "燃气", "煤气", "暖气", "管理费")


def _similar_amount(current: Decimal, previous: Decimal) -> bool:
    if previous <= 0 or current <= 0:
        return False
    return abs(current - previous) <= previous * RECURRING_TOLERANCE


def _looks_like_housing_fixed(txn) -> bool:
    if txn.category != "居住":
        return False
    blob = f"{txn.merchant} {txn.note or ''}"
    return any(hint in blob for hint in FIXED_HOUSING_HINTS)


def _is_recurring_fixed_expense(txn, prior_views: list[MonthView]) -> bool:
    """Exclude rent/物业-style housing and same-merchant similar amounts from prior months."""
    if _looks_like_housing_fixed(txn):
        return True
    norm = memory.normalize_merchant(txn.merchant)
    if not norm:
        return False
    for prior in prior_views:
        for other in prior.confirmed:
            if kind(other.category) != "expense" or other.amount <= 0:
                continue
            if memory.normalize_merchant(other.merchant) != norm:
                continue
            if _similar_amount(txn.amount, other.amount):
                return True
    return False


def _large_expense_fact(view: MonthView, prior_views: list[MonthView] | None = None) -> dict | None:
    expenses = [
        txn for txn in view.confirmed
        if kind(txn.category) == "expense" and txn.amount > 0
    ]
    if len(expenses) < 2:
        return None
    median_amt = _median([txn.amount for txn in expenses])
    threshold = max(MIN_LARGE_EXPENSE_YUAN, median_amt * LARGE_EXPENSE_MEDIAN_MULTIPLIER)
    qualifying = [
        txn for txn in expenses
        if txn.amount >= threshold and not _is_recurring_fixed_expense(txn, prior_views or [])
    ]
    if not qualifying:
        return None
    qualifying.sort(key=lambda txn: (-txn.amount, txn.date, txn.txn_id))
    top = qualifying[0]
    text = (
        f"{top.date[5:]}「{top.merchant}」单笔支出 {fmt(top.amount)} 元"
        f"（本月单笔中位数 {fmt(median_amt)} 元）"
    )
    return {
        "kind": "large_expense",
        "text": text,
        "amount": money(top.amount),
    }


def _new_recurring_fact(
    view: MonthView,
    prior_views: list[MonthView],
) -> dict | None:
    cur_expenses = [
        txn for txn in view.confirmed
        if kind(txn.category) == "expense" and txn.amount > 0
    ]
    if not cur_expenses:
        return None

    # (c1) Cross-month: seen in current month and in an earlier month (< 2 months ago)
    # with similar amount (±10%), and NOT present 2+ months ago.
    if prior_views:
        cur_idx = _month_index(view.month)
        recent_views = [pv for pv in prior_views if 1 <= (cur_idx - _month_index(pv.month)) < 2]
        older_views = [pv for pv in prior_views if (cur_idx - _month_index(pv.month)) >= 2]

        older_merchants: set[str] = set()
        for ov in older_views:
            for txn in ov.confirmed:
                if kind(txn.category) == "expense" and txn.amount > 0:
                    norm = memory.normalize_merchant(txn.merchant)
                    if norm:
                        older_merchants.add(norm)

        recent_by_norm: dict[str, list[tuple[Decimal, str]]] = {}
        for rv in recent_views:
            rv_label = f"{rv.month_number} 月"
            for txn in rv.confirmed:
                if kind(txn.category) == "expense" and txn.amount > 0:
                    norm = memory.normalize_merchant(txn.merchant)
                    if norm:
                        recent_by_norm.setdefault(norm, []).append((txn.amount, rv_label))

        best_cross: tuple[Decimal, str, dict] | None = None
        for txn in cur_expenses:
            norm = memory.normalize_merchant(txn.merchant)
            if not norm or norm in older_merchants or norm not in recent_by_norm:
                continue
            for prev_amt, prev_label in recent_by_norm[norm]:
                if prev_amt <= 0:
                    continue
                if abs(txn.amount - prev_amt) <= prev_amt * RECURRING_TOLERANCE:
                    text = (
                        f"「{txn.merchant}」连续两个月出现，本月 {fmt(txn.amount)} 元"
                        f"（{prev_label} {fmt(prev_amt)} 元）"
                    )
                    cand = (txn.amount, norm, {
                        "kind": "new_recurring",
                        "text": text,
                        "amount": money(txn.amount),
                    })
                    if best_cross is None or (cand[0], cand[1]) > (best_cross[0], best_cross[1]):
                        best_cross = cand
                    break
        if best_cross is not None:
            return best_cross[2]

    # (c2) Within-month: merchant with >= 2 same-amount charges in the same month.
    buckets: dict[tuple[str, Decimal], list] = {}
    for txn in cur_expenses:
        norm = memory.normalize_merchant(txn.merchant)
        if not norm:
            continue
        buckets.setdefault((norm, txn.amount), []).append(txn)

    best_same: tuple[Decimal, Decimal, str, dict] | None = None
    for (norm, amt), txns in buckets.items():
        if len(txns) < 2:
            continue
        total = amt * len(txns)
        display_name = txns[0].merchant
        text = (
            f"「{display_name}」本月有 {len(txns)} 笔相同金额 {fmt(amt)} 元"
            f"（合计 {fmt(total)} 元）"
        )
        cand = (total, amt, norm, {
            "kind": "new_recurring",
            "text": text,
            "amount": money(total),
        })
        if best_same is None or cand[:3] > best_same[:3]:
            best_same = cand
    return best_same[3] if best_same else None


def compute_insights(
    view: MonthView,
    previous_view: MonthView | None = None,
    history: list[MonthView] | None = None,
) -> list[dict]:
    """Compute up to 3 factual Chinese insights for the month."""
    prior_by_month: dict[str, MonthView] = {}
    if history:
        for item in history:
            if item.month < view.month:
                prior_by_month[item.month] = item
    if previous_view is not None and previous_view.month < view.month:
        prior_by_month[previous_view.month] = previous_view
    prior_views = [prior_by_month[m] for m in sorted(prior_by_month)]

    resolved_prev = previous_view
    if resolved_prev is None and prior_views:
        resolved_prev = prior_views[-1]

    facts: list[dict] = []

    cat_fact = _category_increase_fact(view, resolved_prev)
    if cat_fact is not None:
        facts.append(cat_fact)

    large_fact = _large_expense_fact(view, prior_views)
    if large_fact is not None:
        facts.append(large_fact)

    recurring_fact = _new_recurring_fact(view, prior_views)
    if recurring_fact is not None:
        facts.append(recurring_fact)

    if len(facts) < 3 and view.pending:
        facts.append({
            "kind": "pending",
            "text": f"有 {len(view.pending)} 笔共 {fmt(view.pending_amount)} 元待确认，未计入本月净支出",
            "amount": money(view.pending_amount),
        })

    return facts[:3]
