"""Cross-month history discovery and deduplicated aggregation.

Reads at most one batch (the highest-numbered batch containing 月度数据.json)
per stored month under <data-dir>/runs/YYYY-MM/batch-NNN/.
"""
from __future__ import annotations

import re
from pathlib import Path

from month_view import MonthView, load_month

MONTH_RE = re.compile(r"^\d{4}-(?:0[1-9]|1[0-2])$")
BATCH_RE = re.compile(r"^batch-(\d+)$")


def next_month_str(month: str) -> str:
    """Return the YYYY-MM string immediately following `month`."""
    if not MONTH_RE.fullmatch(month):
        raise ValueError(f"invalid month: {month}")
    year, num = map(int, month.split("-"))
    if num == 12:
        return f"{year + 1:04d}-01"
    return f"{year:04d}-{num + 1:02d}"


def prev_month_str(month: str) -> str:
    """Return the YYYY-MM string immediately preceding `month`."""
    if not MONTH_RE.fullmatch(month):
        raise ValueError(f"invalid month: {month}")
    year, num = map(int, month.split("-"))
    if num == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{num - 1:02d}"


def latest_batch_dir(month_dir: Path, *, require_month_data: bool = False) -> Path | None:
    """Return the highest-numbered batch-NNN directory inside `month_dir`."""
    if not month_dir.is_dir():
        return None
    batches: list[tuple[int, Path]] = []
    for child in month_dir.iterdir():
        if not child.is_dir():
            continue
        matched = BATCH_RE.fullmatch(child.name)
        if not matched:
            continue
        if require_month_data and not (child / "月度数据.json").is_file():
            continue
        batches.append((int(matched.group(1)), child))
    if not batches:
        return None
    batches.sort(key=lambda item: item[0])
    return batches[-1][1]


def stored_month_batches(data_dir: Path) -> list[tuple[str, Path]]:
    """Return sorted (YYYY-MM, latest_batch_dir) pairs for stored months with 月度数据.json."""
    runs_dir = Path(data_dir) / "runs"
    if not runs_dir.is_dir():
        return []
    found: list[tuple[str, Path]] = []
    for child in sorted(runs_dir.iterdir(), key=lambda p: p.name):
        if not child.is_dir() or not MONTH_RE.fullmatch(child.name):
            continue
        batch = latest_batch_dir(child, require_month_data=True)
        if batch is not None:
            found.append((child.name, batch))
    found.sort(key=lambda item: item[0])
    return found


def latest_stored_month(data_dir: Path) -> str | None:
    """Return the latest stored YYYY-MM that has an exported batch, or None."""
    batches = stored_month_batches(data_dir)
    return batches[-1][0] if batches else None


def previous_stored_month(data_dir: Path, before_month: str) -> tuple[str, Path] | None:
    """Return the latest stored (YYYY-MM, batch_dir) strictly earlier than `before_month`."""
    earlier = [item for item in stored_month_batches(data_dir) if item[0] < before_month]
    return earlier[-1] if earlier else None


def normalize_history(current_view: MonthView, history: list[MonthView] | None = None) -> list[MonthView]:
    """Return deduplicated MonthViews sorted ascending with months <= current_view.month.

    Guarantees exactly one MonthView per month and always uses `current_view`
    for `current_view.month`.
    """
    by_month: dict[str, MonthView] = {}
    if history:
        for item in history:
            if item.month <= current_view.month:
                by_month[item.month] = item
    by_month[current_view.month] = current_view
    return [by_month[m] for m in sorted(by_month)]


def collect_history(data_dir: Path | None, current_view: MonthView) -> list[MonthView]:
    """Collect latest-batch MonthViews for months <= current_view.month, plus current_view.

    Never double-counts a month even when a month has multiple batch-NNN directories.
    """
    loaded: list[MonthView] = []
    if data_dir is not None:
        for month_str, batch_dir in stored_month_batches(Path(data_dir)):
            if month_str >= current_view.month:
                continue
            data_path = batch_dir / "月度数据.json"
            try:
                loaded.append(load_month(data_path))
            except Exception:
                continue
    return normalize_history(current_view, loaded)
