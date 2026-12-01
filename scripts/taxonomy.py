"""Chinese household categories. Beancount accounts stay inside the ledger."""
from __future__ import annotations

# name, emoji, kind, beancount account, chart color
CATEGORIES = (
    ("餐饮", "🍜", "expense", "Expenses:Food", "C45C3E"),
    ("居住", "🏠", "expense", "Expenses:Housing", "2A6F6A"),
    ("购物", "🛒", "expense", "Expenses:Shopping", "6D5AE6"),
    ("日用", "🧴", "expense", "Expenses:Daily", "C4922A"),
    ("人情礼物", "🎁", "expense", "Expenses:Gifts", "C44A7A"),
    ("交通", "🚌", "expense", "Expenses:Transport", "3D6BB3"),
    ("娱乐", "🎬", "expense", "Expenses:Fun", "2F6FA8"),
    ("教育", "📚", "expense", "Expenses:Education", "4F7D32"),
    ("通讯", "📱", "expense", "Expenses:Telecom", "6B6560"),
    ("医疗", "💊", "expense", "Expenses:Health", "C46A2A"),
    ("工资收入", "💰", "income", "Income:Salary", "2F6F54"),
    ("其他收入", "🌸", "income", "Income:Other", "2F6F54"),
)

OTHER_COLOR = "B8A99A"
BY_NAME = {row[0]: row for row in CATEGORIES}
INCOME_NAMES = tuple(row[0] for row in CATEGORIES if row[2] == "income")
EXPENSE_NAMES = tuple(row[0] for row in CATEGORIES if row[2] == "expense")
STATUSES = ("已确认", "待确认")
FUTURE_PHRASE = "以后也这样"


def kind(name: str) -> str:
    row = BY_NAME.get(name)
    if row is None:
        raise ValueError("unknown category")
    return row[2]


def emoji(name: str) -> str:
    return BY_NAME[name][1]


def account(name: str) -> str:
    return BY_NAME[name][3]


def color(name: str) -> str:
    if name == "其他":
        return OTHER_COLOR
    return BY_NAME[name][4]
