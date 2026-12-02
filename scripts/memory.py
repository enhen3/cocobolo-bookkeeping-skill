"""Household-wide merchant memory. Remembers confirmed purposes without storing plaintext names.

Rules are stored as immutable, content-addressed JSON files under
<data-dir>/rules/merchants/<sha256>.json and retired via
<data-dir>/rules/merchants/retirements/<sha256>.json.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

from ledger import canonical, immutable_write, safe_output
from review import confirmation, object_id
from taxonomy import BY_NAME, kind

NON_REMEMBERED_EVENTS = frozenset({"transfer", "loan", "advance", "refund", "pending"})
_PAREN_BRANCH_RE = re.compile(
    r"\s*\([^()]*?(?:分店|门店|旗舰店|营业部|支行|店|store|branch)\)\s*$",
    re.IGNORECASE,
)
_SEP_BRANCH_RE = re.compile(
    r"[\s\-·_]+[^\s\-·_()]*?(?:分店|门店|店|store|branch)\s*$",
    re.IGNORECASE,
)
_DIRECT_BRANCH_RE = re.compile(r"(?:分店|门店)$")
_HEX64_RE = re.compile(r"^[a-f0-9]{64}$")


def _strip_space_and_punct(text: str) -> str:
    return "".join(
        ch for ch in text
        if not (ch.isspace() or unicodedata.category(ch)[0] in {"P", "S", "Z"})
    )


def normalize_merchant(merchant: str) -> str:
    """Normalize merchant name for household matching.

    Applies NFKC, drops trailing branch/store suffixes like '(东湖店)' or 'xx分店',
    strips spaces/punctuation, and casefolds.
    """
    text = unicodedata.normalize("NFKC", str(merchant or "")).strip()
    if not text:
        return ""
    # Strip trailing parenthesized branch/store suffixes first, e.g. "(东湖店)"
    while True:
        updated = _PAREN_BRANCH_RE.sub("", text).strip()
        if updated == text or not _strip_space_and_punct(updated):
            break
        text = updated
    # Strip separated trailing branch/store suffixes, e.g. " 东湖分店" / "-东湖店"
    updated = _SEP_BRANCH_RE.sub("", text).strip()
    if updated and _strip_space_and_punct(updated):
        text = updated
    # Strip directly attached trailing "分店" / "门店"
    updated = _DIRECT_BRANCH_RE.sub("", text).strip()
    if updated and _strip_space_and_punct(updated):
        text = updated
    return _strip_space_and_punct(text).casefold()


def merchant_hash(merchant: str) -> str:
    norm = normalize_merchant(merchant)
    if not norm:
        raise ValueError("merchant name is empty after normalization")
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()


def display_hint(merchant: str) -> str:
    norm = normalize_merchant(merchant)
    if not norm:
        return "…"
    return norm[0] + "…"


def merchants_dir(data_dir: Path) -> Path:
    return safe_output(data_dir) / "rules" / "merchants"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def validate_merchant_rule(rule: dict) -> dict:
    if not isinstance(rule, dict) or rule.get("schema_version") != 1 or rule.get("kind") != "merchant_memory":
        raise ValueError("unsupported merchant memory rule schema")
    confirmation(rule)
    mhash = rule.get("merchant_hash", "")
    if not isinstance(mhash, str) or not _HEX64_RE.fullmatch(mhash):
        raise ValueError("merchant_hash must be a 64-character lowercase sha256 hex digest")
    hint = rule.get("display_hint", "")
    if not isinstance(hint, str) or not hint.endswith("…") or len(hint) > 4:
        raise ValueError("display_hint must be a short single-character hint ending with …")
    direction = rule.get("direction")
    if direction not in {"expense", "income"}:
        raise ValueError("merchant rule direction must be expense or income")
    mixed = bool(rule.get("mixed"))
    if mixed:
        if "category" in rule and rule["category"] is not None:
            raise ValueError("mixed merchant rule must not specify a category")
    else:
        category = rule.get("category")
        if category not in BY_NAME:
            raise ValueError("merchant rule category is not in the household list")
        if kind(category) != direction:
            raise ValueError("merchant rule category does not match direction")
    return rule


def load_rules(data_dir: Path) -> list[dict]:
    root = merchants_dir(data_dir)
    if not root.exists():
        return []
    retired: set[str] = set()
    retirements_dir = root / "retirements"
    if retirements_dir.is_dir():
        for path in sorted(retirements_dir.glob("*.json")):
            receipt = json.loads(path.read_text(encoding="utf-8"))
            confirmation(receipt)
            if path.stem != object_id(receipt):
                raise ValueError("merchant retirement record changed in place")
            retired.update(receipt.get("rule_ids", []))
    rules: list[dict] = []
    for path in sorted(root.glob("*.json")):
        rule = validate_merchant_rule(json.loads(path.read_text(encoding="utf-8")))
        if path.stem != object_id(rule):
            raise ValueError("merchant memory rule changed in place; create a confirmed replacement")
        if path.stem not in retired:
            rules.append(dict(rule, rule_id=path.stem))
    return rules


def lookup_in_rules(rules: list[dict], merchant: str, direction: str) -> dict:
    """Look up a merchant against a pre-loaded list of active rules."""
    if direction not in {"expense", "income"}:
        return {"status": "none"}
    norm = normalize_merchant(merchant)
    if not norm:
        return {"status": "none"}
    mhash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    matched = [
        rule for rule in rules
        if rule["merchant_hash"] == mhash and rule["direction"] == direction
    ]
    if not matched:
        return {"status": "none", "merchant_hash": mhash}
    rule_ids = [r["rule_id"] for r in matched]
    if any(r.get("mixed") for r in matched):
        return {"status": "mixed", "merchant_hash": mhash, "rule_ids": rule_ids}
    categories = sorted({r["category"] for r in matched if r.get("category")})
    if len(categories) == 1:
        return {
            "status": "match",
            "category": categories[0],
            "merchant_hash": mhash,
            "rule_ids": rule_ids,
        }
    if len(categories) > 1:
        return {
            "status": "conflict",
            "categories": categories,
            "merchant_hash": mhash,
            "rule_ids": rule_ids,
        }
    return {"status": "none", "merchant_hash": mhash}


def lookup(data_dir: Path, merchant: str, direction: str) -> dict:
    """Look up a merchant household-wide for expense or income."""
    if direction not in {"expense", "income"}:
        return {"status": "none"}
    norm = normalize_merchant(merchant)
    if not norm:
        return {"status": "none"}
    return lookup_in_rules(load_rules(data_dir), merchant, direction)


def _retire(
    root: Path,
    rule_ids: list[str],
    *,
    confirmed_by: str,
    confirmed_at: str,
    confirmation_ref: str,
) -> str | None:
    unique_ids = sorted(set(rule_ids))
    if not unique_ids:
        return None
    receipt = {
        "schema_version": 1,
        "rule_ids": unique_ids,
        "confirmed_by": confirmed_by,
        "confirmed_at": confirmed_at,
        "confirmation_ref": confirmation_ref,
    }
    confirmation(receipt)
    rid = object_id(receipt)
    immutable_write(root / "retirements" / f"{rid}.json", canonical(receipt))
    return rid


def record(
    data_dir: Path,
    *,
    merchant: str,
    direction: str,
    category: str,
    confirmation_ref: str,
    confirmed_by: str = "user",
    confirmed_at: str | None = None,
    replace: bool = False,
    is_refund: bool = False,
    event_type: str | None = None,
) -> dict | None:
    """Remember a confirmed merchant purpose. Never remembers refunds, transfers, loans, advances or pending."""
    if is_refund or (event_type and event_type in NON_REMEMBERED_EVENTS):
        return None
    if direction not in {"expense", "income"}:
        return None
    if category not in BY_NAME or kind(category) != direction:
        return None
    norm = normalize_merchant(merchant)
    if not norm:
        return None
    mhash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    root = merchants_dir(data_dir)
    ts = confirmed_at or now_iso()

    existing = [
        rule for rule in load_rules(data_dir)
        if rule["merchant_hash"] == mhash and rule["direction"] == direction
    ]
    if not replace:
        if any(r.get("mixed") for r in existing):
            return {"action": "skipped_mixed", "merchant_hash": mhash}
        existing_cats = {r.get("category") for r in existing if r.get("category")}
        if existing_cats == {category}:
            return {"action": "unchanged", "merchant_hash": mhash, "category": category}
        # If existing_cats contains a different category, keep existing active so
        # both confirmations remain visible as a conflict (never silently overwrite).
    else:
        existing_cats = {r.get("category") for r in existing if r.get("category")}
        if existing and not any(r.get("mixed") for r in existing) and existing_cats == {category}:
            return {"action": "unchanged", "merchant_hash": mhash, "category": category}
        _retire(
            root,
            [r["rule_id"] for r in existing],
            confirmed_by=confirmed_by,
            confirmed_at=ts,
            confirmation_ref=confirmation_ref,
        )

    rule = validate_merchant_rule({
        "schema_version": 1,
        "kind": "merchant_memory",
        "merchant_hash": mhash,
        "display_hint": display_hint(merchant),
        "direction": direction,
        "mixed": False,
        "category": category,
        "confirmed_by": confirmed_by,
        "confirmed_at": ts,
        "confirmation_ref": confirmation_ref,
    })
    rule_id = object_id(rule)
    immutable_write(root / f"{rule_id}.json", canonical(rule))
    state = lookup(data_dir, merchant, direction)
    return {
        "action": "recorded",
        "rule_id": rule_id,
        "merchant_hash": mhash,
        "category": category,
        "status": state["status"],
    }


def mark_mixed(
    data_dir: Path,
    *,
    merchant: str,
    direction: str,
    confirmation_ref: str,
    confirmed_by: str = "user",
    confirmed_at: str | None = None,
) -> dict | None:
    """Mark a merchant as mixed ('这家每次不一样') so future runs always ask."""
    if direction not in {"expense", "income"}:
        return None
    norm = normalize_merchant(merchant)
    if not norm:
        return None
    mhash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    root = merchants_dir(data_dir)
    ts = confirmed_at or now_iso()
    existing = [
        rule for rule in load_rules(data_dir)
        if rule["merchant_hash"] == mhash and rule["direction"] == direction
    ]
    if existing and all(r.get("mixed") for r in existing):
        return {"action": "unchanged", "merchant_hash": mhash, "status": "mixed"}
    _retire(
        root,
        [r["rule_id"] for r in existing],
        confirmed_by=confirmed_by,
        confirmed_at=ts,
        confirmation_ref=confirmation_ref,
    )
    rule = validate_merchant_rule({
        "schema_version": 1,
        "kind": "merchant_memory",
        "merchant_hash": mhash,
        "display_hint": display_hint(merchant),
        "direction": direction,
        "mixed": True,
        "confirmed_by": confirmed_by,
        "confirmed_at": ts,
        "confirmation_ref": confirmation_ref,
    })
    rule_id = object_id(rule)
    immutable_write(root / f"{rule_id}.json", canonical(rule))
    return {"action": "marked_mixed", "rule_id": rule_id, "merchant_hash": mhash, "status": "mixed"}


def forget(
    data_dir: Path,
    merchant: str,
    *,
    direction: str | None = None,
    confirmed_by: str = "user",
    confirmed_at: str | None = None,
    confirmation_ref: str = "user-forget",
) -> dict:
    """Retire all active household memory rules for a merchant."""
    norm = normalize_merchant(merchant)
    if not norm:
        raise ValueError("商户名称不能为空。")
    mhash = hashlib.sha256(norm.encode("utf-8")).hexdigest()
    root = merchants_dir(data_dir)
    matching = [
        rule for rule in load_rules(data_dir)
        if rule["merchant_hash"] == mhash and (direction is None or rule["direction"] == direction)
    ]
    hint = display_hint(merchant)
    if not matching:
        return {
            "ok": True,
            "merchant_hint": hint,
            "retired_count": 0,
            "retired_rule_ids": [],
            "message": "目前没有记住这家商户的规则。",
        }
    ids = [r["rule_id"] for r in matching]
    ts = confirmed_at or now_iso()
    retirement_id = _retire(
        root,
        ids,
        confirmed_by=confirmed_by,
        confirmed_at=ts,
        confirmation_ref=confirmation_ref,
    )
    return {
        "ok": True,
        "merchant_hint": hint,
        "retired_count": len(ids),
        "retired_rule_ids": ids,
        "retirement_id": retirement_id,
        "message": f"已忘记这家商户的 {len(ids)} 条记忆规则，下次遇到会重新问你。",
    }
