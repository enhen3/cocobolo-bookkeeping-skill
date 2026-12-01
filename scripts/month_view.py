"""Month view shared by the workbook, the share image and the hidden ledger."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from ledger import money
from taxonomy import BY_NAME, account, kind


def D(value) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"))


def fmt(value: Decimal) -> str:
    sign = "-" if value < 0 else ""
    whole, frac = f"{abs(value):.2f}".split(".")
    return sign + f"{int(whole):,}" + "." + frac


@dataclass
class Txn:
    txn_id: str
    date: str
    member: str
    category: str
    merchant: str
    amount: Decimal
    source: str
    note: str = ""
    status: str = "已确认"

    @property
    def confirmed(self) -> bool:
        return self.status == "已确认"


@dataclass
class MonthView:
    month: str
    members: list[str]
    transactions: list[Txn]
    fictional: bool = False
    title_note: str = ""
    previous_label: str | None = None
    previous_income: Decimal | None = None
    previous_expense: Decimal | None = None
    previous_categories: dict[str, Decimal] = field(default_factory=dict)
    owner_map: dict[str, dict] = field(default_factory=dict)

    @property
    def year(self) -> int:
        return int(self.month[:4])

    @property
    def month_number(self) -> int:
        return int(self.month[5:7])

    @property
    def title(self) -> str:
        return f"{self.year} 年 {self.month_number} 月"

    @property
    def confirmed(self) -> list[Txn]:
        return [txn for txn in self.transactions if txn.confirmed and txn.category in BY_NAME]

    @property
    def income(self) -> Decimal:
        return sum((txn.amount for txn in self.confirmed if kind(txn.category) == "income"), D(0))

    @property
    def expense(self) -> Decimal:
        return sum((txn.amount for txn in self.confirmed if kind(txn.category) == "expense"), D(0))

    @property
    def surplus(self) -> Decimal:
        return self.income - self.expense

    @property
    def pending(self) -> list[Txn]:
        return [txn for txn in self.transactions if not txn.confirmed]

    @property
    def pending_amount(self) -> Decimal:
        return sum((txn.amount for txn in self.pending), D(0))

    def expense_categories(self) -> list[tuple[str, Decimal]]:
        totals: dict[str, Decimal] = {}
        for txn in self.confirmed:
            if kind(txn.category) != "expense":
                continue
            totals[txn.category] = totals.get(txn.category, D(0)) + txn.amount
        ranked = [(name, totals[name]) for name in totals if totals[name] != 0]
        ranked.sort(key=lambda item: (-item[1], item[0]))
        return ranked

    def member_expenses(self) -> list[tuple[str, Decimal]]:
        totals = {member: D(0) for member in self.members}
        for txn in self.confirmed:
            if kind(txn.category) != "expense":
                continue
            totals[txn.member] = totals.get(txn.member, D(0)) + txn.amount
        return [(member, totals.get(member, D(0))) for member in self.members]

    def previous_surplus(self) -> Decimal | None:
        if self.previous_income is None or self.previous_expense is None:
            return None
        return self.previous_income - self.previous_expense


def compared(current: Decimal, previous: Decimal | None, label: str | None) -> str | None:
    if previous is None or not label:
        return None
    diff = current - previous
    if diff > 0:
        return f"较 {label}增加 {fmt(diff)} 元"
    if diff < 0:
        return f"较 {label}减少 {fmt(-diff)} 元"
    return f"与 {label}相同"


def load_month(path: Path) -> MonthView:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if raw.get("currency") not in (None, "CNY"):
        raise ValueError("only CNY months are supported")
    previous = raw.get("previous") or {}
    categories = {name: D(value) for name, value in (previous.get("categories") or {}).items()}
    txns = []
    for item in raw["transactions"]:
        if item["category"] not in BY_NAME:
            raise ValueError("fixture category is not in the household list")
        txns.append(Txn(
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
    owners = raw.get("owners") or []
    owner_map = {item["label"]: {"id": item["id"], "account": item["account"]} for item in owners}
    return MonthView(
        month=raw["month"],
        members=list(raw.get("members") or [item["label"] for item in owners]),
        transactions=txns,
        fictional=bool(raw.get("fictional")),
        title_note=raw.get("title_note") or "",
        previous_label=previous.get("label"),
        previous_income=D(previous["income"]) if previous.get("income") is not None else None,
        previous_expense=D(previous["expense"]) if previous.get("expense") is not None else None,
        previous_categories=categories,
        owner_map=owner_map,
    )


def ledger_rows(view: MonthView) -> list[dict]:
    """Convert display amounts into Beancount postings. Pending rows stay in suspense."""
    rows = []
    for txn in view.transactions:
        owner = view.owner_map.get(txn.member)
        if not owner:
            raise ValueError("member has no ledger owner")
        account_name = owner["account"]
        bankish = txn.source not in {"支付宝", "微信支付"}
        if txn.confirmed:
            if kind(txn.category) == "income":
                signed = txn.amount
            else:
                signed = -txn.amount
            category = account(txn.category)
            reviewed = True
        else:
            signed = -txn.amount
            category = None
            reviewed = False
        row = {
            "id": txn.txn_id,
            "transaction_id": txn.txn_id,
            "date": txn.date,
            "amount": money(signed),
            "description": (txn.merchant + (" " + txn.note if txn.note else "")).strip(),
            "merchant": txn.merchant,
            "goods": txn.note,
            "account": account_name,
            "owner": owner["id"],
            "currency": "CNY",
            "kind": "bank" if bankish else "platform",
            "source_type": "alipay" if txn.source == "支付宝" else "wechat" if txn.source == "微信支付" else "bank",
            "source_label": txn.source,
            "display_category": txn.category,
            "display_amount": money(txn.amount),
            "display_status": txn.status,
            "display_note": txn.note,
            "member_label": txn.member,
        }
        if bankish:
            row["backing"] = "bank"
        else:
            row["backing"] = "wallet"
        if reviewed:
            row.update(reviewed=True, category=category, review_basis="household-confirmation")
        else:
            row.update(reviewed=False, review_basis="pending")
        rows.append(row)
    return rows


def ledger_config(view: MonthView) -> dict:
    owners = []
    streams = []
    seen = set()
    for label in view.members:
        owner = view.owner_map[label]
        if owner["id"] in seen:
            continue
        seen.add(owner["id"])
        owners.append(owner["id"])
        streams.append({"owner": owner["id"], "source_type": "bank", "account": owner["account"]})
    return {"schema_version": 1, "owners": owners, "currency": "CNY", "required_streams": streams}
