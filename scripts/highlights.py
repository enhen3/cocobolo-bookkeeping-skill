"""Monthly highlights for the 「消费洞察」 sheet and the check note.

Pure functions over confirmed transactions. Pending rows never count.
Everything here is a plain fact computed by the program: no advice, no
judgement of family members, no jokes.
"""
from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

import memory
from ledger import money
from month_view import D, MonthView, fmt
from taxonomy import kind

HIGHLIGHTS_TITLE = "消费洞察"
FIXED_TITLE = "可能每月固定扣的钱"
TRAITS_TITLE = "这个月的消费特点"

# Words that usually mean an automatic monthly charge.
SUBSCRIPTION_HINTS = (
    "会员", "自动续费", "连续包月", "包月", "包年", "订阅", "月卡", "月度", "季卡",
    "套餐", "话费", "宽带", "流量", "云盘", "网盘", "icloud", "apple", "app store",
    "视频", "音乐", "爱奇艺", "优酷", "腾讯视频", "芒果", "哔哩哔哩", "bilibili",
    "网易云", "qq音乐", "喜马拉雅", "得到", "知乎", "百度网盘", "wps", "keep",
)
HOUSING_FIXED_HINTS = ("房东", "房租", "租金", "物业", "水电", "电费", "水费", "燃气", "煤气", "暖气", "管理费")
RECURRING_TOLERANCE = Decimal("0.10")
SMALL_AMOUNT = Decimal("50.00")
WEEKDAY_NAMES = ("一", "二", "三", "四", "五", "六", "日")


def _expenses(view: MonthView):
    return [txn for txn in view.confirmed if kind(txn.category) == "expense"]


def _pct(part: Decimal, whole: Decimal) -> int:
    if whole <= 0:
        return 0
    return int((part / whole * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _text_blob(txn) -> str:
    return f"{txn.merchant} {txn.note or ''}".casefold()


def fixed_charges(view: MonthView, history: list[MonthView] | None = None) -> list[dict]:
    """Charges that look like they repeat every month.

    A charge is listed when its name looks like a membership, plan or rent, or
    when the same merchant charged a similar amount in an earlier stored month.
    """
    prior = [item for item in (history or []) if item.month < view.month]
    seen_before: dict[str, list[tuple[str, Decimal]]] = {}
    for item in prior:
        for txn in _expenses(item):
            norm = memory.normalize_merchant(txn.merchant)
            if norm and txn.amount > 0:
                seen_before.setdefault(norm, []).append((item.month, txn.amount))
    found: dict[str, dict] = {}
    for txn in _expenses(view):
        if txn.amount <= 0:
            continue
        norm = memory.normalize_merchant(txn.merchant) or txn.merchant
        blob = _text_blob(txn)
        reason = None
        months = sorted({month for month, amount in seen_before.get(norm, [])
                         if abs(amount - txn.amount) <= amount * RECURRING_TOLERANCE})
        if months:
            reason = f"连续 {len(months) + 1} 个月金额相近"
        elif txn.category == "居住" and any(hint in blob for hint in HOUSING_FIXED_HINTS):
            reason = "房租、物业或水电"
        elif any(hint in blob for hint in SUBSCRIPTION_HINTS):
            reason = "名称像会员、套餐或订阅"
        if reason is None:
            continue
        entry = found.get(norm)
        if entry is None:
            found[norm] = {
                "merchant": txn.merchant,
                "category": txn.category,
                "monthly": txn.amount,
                "count": 1,
                "reason": reason,
            }
        else:
            entry["monthly"] += txn.amount
            entry["count"] += 1
    items = sorted(found.values(), key=lambda item: (-item["monthly"], item["merchant"]))
    return [
        {
            "merchant": item["merchant"],
            "category": item["category"],
            "monthly": money(item["monthly"]),
            "yearly": money(item["monthly"] * 12),
            "count": item["count"],
            "reason": item["reason"],
        }
        for item in items
    ]


def top_merchants(view: MonthView, limit: int = 5) -> dict:
    """Top merchants by net amount and by number of payments (refunds net out)."""
    groups: dict[str, dict] = {}
    for txn in _expenses(view):
        norm = memory.normalize_merchant(txn.merchant)
        if not norm:
            continue
        group = groups.setdefault(norm, {"merchant": txn.merchant, "amount": D(0), "count": 0, "category": txn.category})
        group["amount"] += txn.amount
        if txn.amount > 0:
            group["count"] += 1
    rows = [item for item in groups.values() if item["amount"] > 0]
    by_amount = sorted(rows, key=lambda item: (-item["amount"], -item["count"], item["merchant"]))[:limit]
    by_count = sorted(rows, key=lambda item: (-item["count"], -item["amount"], item["merchant"]))
    by_count = [item for item in by_count if item["count"] >= 2][:limit]

    def shape(item):
        return {"merchant": item["merchant"], "category": item["category"], "amount": money(item["amount"]), "count": item["count"]}

    return {"by_amount": [shape(item) for item in by_amount], "by_count": [shape(item) for item in by_count]}


def daily_totals(view: MonthView, *, skip_housing: bool = False) -> dict[str, Decimal]:
    year, month = view.year, view.month_number
    days = calendar.monthrange(year, month)[1]
    totals = {f"{view.month}-{day:02d}": D(0) for day in range(1, days + 1)}
    for txn in _expenses(view):
        if skip_housing and txn.category == "居住":
            continue
        if txn.date in totals:
            totals[txn.date] += txn.amount
    return totals


def week_split(view: MonthView) -> dict:
    """Weekday vs weekend, leaving out 居住 so a rent day does not tip the scale."""
    totals = daily_totals(view, skip_housing=True)
    weekday_total = weekend_total = D(0)
    weekday_days = weekend_days = 0
    for day, amount in totals.items():
        if date.fromisoformat(day).weekday() >= 5:
            weekend_total += amount
            weekend_days += 1
        else:
            weekday_total += amount
            weekday_days += 1
    weekday_avg = (weekday_total / weekday_days).quantize(Decimal("0.01")) if weekday_days else D(0)
    weekend_avg = (weekend_total / weekend_days).quantize(Decimal("0.01")) if weekend_days else D(0)
    return {
        "weekday_total": money(weekday_total),
        "weekend_total": money(weekend_total),
        "weekday_days": weekday_days,
        "weekend_days": weekend_days,
        "weekday_daily": money(weekday_avg),
        "weekend_daily": money(weekend_avg),
    }


def traits(view: MonthView) -> list[dict]:
    """Up to 3 plain descriptions of how the month's spending looks."""
    expense = view.expense
    if expense <= 0:
        return []
    out: list[dict] = []
    cats = view.expense_categories()
    if cats:
        name, amount = cats[0]
        out.append({"label": f"最大开销是{name}", "detail": f"{fmt(amount)} 元，占净支出 {_pct(amount, expense)}%"})
    split = week_split(view)
    weekday_daily, weekend_daily = D(split["weekday_daily"]), D(split["weekend_daily"])
    detail = f"不算居住，周末日均 {fmt(weekend_daily)} 元，工作日日均 {fmt(weekday_daily)} 元"
    if weekday_daily > 0 and weekend_daily >= weekday_daily * Decimal("1.3"):
        out.append({"label": "周末花得更多", "detail": detail})
    elif weekend_daily > 0 and weekday_daily >= weekend_daily * Decimal("1.3"):
        out.append({"label": "工作日花得更多", "detail": detail})
    else:
        out.append({"label": "工作日和周末差不多", "detail": detail})
    positives = [txn.amount for txn in _expenses(view) if txn.amount > 0]
    small = [amount for amount in positives if amount <= SMALL_AMOUNT]
    biggest = sorted(positives, reverse=True)[:3]
    top3_share = _pct(sum(biggest, D(0)), expense)
    if positives and len(small) * 10 >= len(positives) * 3:
        out.append({"label": "小额支出多", "detail": f"50 元以下 {len(small)} 笔，共 {fmt(sum(small, D(0)))} 元"})
    elif len(positives) >= 4 and top3_share >= 40:
        out.append({"label": "大额比较集中", "detail": f"最大的 3 笔占净支出 {top3_share}%"})
    return out[:3]


def compute_highlights(view: MonthView, history: list[MonthView] | None = None) -> dict:
    fixed = fixed_charges(view, history)
    monthly_fixed = sum((D(item["monthly"]) for item in fixed), D(0))
    return {
        "traits": traits(view),
        "fixed_charges": fixed,
        "fixed_monthly_total": money(monthly_fixed),
        "fixed_yearly_total": money(monthly_fixed * 12),
        "top_merchants": top_merchants(view),
        "week_split": week_split(view),
        "daily": {day: money(amount) for day, amount in daily_totals(view, skip_housing=True).items()},
    }


def note_lines(highlights: dict) -> list[str]:
    """Short plain-text block for 核对说明.txt."""
    lines = [f"\n{TRAITS_TITLE}："]
    if highlights["traits"]:
        lines += [f"- {item['label']}：{item['detail']}" for item in highlights["traits"]]
    else:
        lines.append("- 这个月还没有已确认的支出。")
    lines.append(f"\n{FIXED_TITLE}（程序按名称和历史月份推测，请自己看一眼）：")
    if highlights["fixed_charges"]:
        for item in highlights["fixed_charges"]:
            lines.append(f"- {item['merchant']}：每月 {fmt(D(item['monthly']))} 元，一年约 {fmt(D(item['yearly']))} 元（{item['reason']}）")
        lines.append(
            f"- 合计每月 {fmt(D(highlights['fixed_monthly_total']))} 元，一年约 {fmt(D(highlights['fixed_yearly_total']))} 元"
        )
    else:
        lines.append("- 这个月没有找到。")
    by_amount = highlights["top_merchants"]["by_amount"]
    if by_amount:
        lines.append("\n花得最多的商户：")
        lines += [f"- {item['merchant']}：{fmt(D(item['amount']))} 元，{item['count']} 笔" for item in by_amount]
    return lines
