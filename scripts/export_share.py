"""Phone-long share image and a one-page PDF of the same overview.

WeChat does not render a local HTML file, so the picture and the PDF are the
share. The drawing follows the approved v3 phone layout: warm paper, one
surplus number, three supporting cards, a donut of the top categories, and
member cards. Rounded corners live here; the workbook cannot draw them.
"""
from __future__ import annotations

import io
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from insights import EMPTY_INSIGHTS_TEXT, INSIGHTS_TITLE, compute_insights
from month_view import MonthView, compared, fmt
from questions import format_pending_item
from taxonomy import color, emoji, kind

PAGE = (246, 241, 234)
PAPER = (255, 252, 247)
INK = (28, 25, 23)
MUTED = (107, 101, 96)
LINE = (232, 226, 218)
INCOME = (47, 111, 84)
INCOME_BG = (231, 243, 236)
EXPENSE = (196, 92, 62)
EXPENSE_BG = (251, 236, 234)
SURPLUS = (31, 107, 107)
SURPLUS_BG = (229, 243, 242)
PENDING = (154, 103, 0)
PENDING_BG = (251, 240, 217)
TRACK = (237, 230, 220)

WIDTH = 390
SCALE = 2
CJK_FONTS = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simhei.ttf",
)
EMOJI_FONTS = (
    "/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf",
    "/System/Library/Fonts/Apple Color Emoji.ttc",
    r"C:\Windows\Fonts\seguiemj.ttf",
)


def _font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    for path in CJK_FONTS:
        if Path(path).is_file():
            return ImageFont.truetype(path, size * SCALE)
    return ImageFont.load_default()


def _emoji(char: str, size: int) -> Image.Image | None:
    for path in EMOJI_FONTS:
        if not Path(path).is_file():
            continue
        for pixel in (109, size * SCALE):
            try:
                font = ImageFont.truetype(path, pixel)
                canvas = Image.new("RGBA", (pixel + 16, pixel + 16), (0, 0, 0, 0))
                draw = ImageDraw.Draw(canvas)
                draw.text((0, 0), char, font=font, embedded_color=True)
                bbox = canvas.getbbox()
                if not bbox:
                    continue
                cropped = canvas.crop(bbox)
                return cropped.resize((size * SCALE, size * SCALE), Image.Resampling.LANCZOS)
            except OSError:
                continue
    return None


def _wrap(value: str, font, width: float) -> list[str]:
    """Break on a punctuation mark when the next character would overflow."""
    lines = []
    current = ""
    for char in value:
        if font.getlength(current + char) <= width:
            current += char
            continue
        cut = len(current)
        for mark in ("。", "，", "、", "；"):
            pos = current.rfind(mark)
            if pos >= max(0, len(current) - 14):
                cut = pos + 1
                break
        lines.append(current[:cut])
        current = current[cut:] + char
    if current:
        lines.append(current)
    return lines or [""]


def _hex(value: str) -> tuple[int, int, int]:
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def _round(draw, box, radius, fill):
    draw.rounded_rectangle(tuple(v * SCALE for v in box), radius * SCALE, fill=fill)


def render_share(
    view: MonthView,
    *,
    insights: list[dict] | None = None,
    history: list[MonthView] | None = None,
) -> Image.Image:
    facts = compute_insights(view, history=history) if insights is None else list(insights)[:3]
    # Height is settled after a measure pass into an oversized canvas, then cropped.
    est_height = max(2400, 1600 + len(view.expense_categories()) * 45 + len(view.members) * 80)
    image = Image.new("RGB", (WIDTH * SCALE, est_height * SCALE), PAGE)
    draw = ImageDraw.Draw(image)
    title = _font(32, True)
    body = _font(13)
    small = _font(12)
    tiny = _font(11)
    micro = _font(10)
    hero_font = _font(40, True)
    metric_font = _font(16, True)
    section = _font(16, True)
    y = 28

    def text(x, yy, value, font, fill=INK):
        draw.text((x * SCALE, yy * SCALE), value, font=font, fill=fill)

    text(20, y, "家庭月报", small, MUTED)
    y += 18
    text(20, y, view.title, title, INK)
    y += 40
    note = view.title_note or ("虚构演示数据，不是真实账单。成员：" + "、".join(view.members) + "。" if view.fictional else "整理结果，不是银行对账单。")
    for chunk in _wrap(note, tiny, 340 * SCALE):
        text(20, y, chunk, tiny, MUTED)
        y += 16
    y += 8

    surplus_hint = compared(view.surplus, view.previous_surplus(), view.previous_label)
    hint = "不含待确认金额" if not surplus_hint else surplus_hint + " · 不含待确认金额"
    _round(draw, (20, y, 370, y + 108), 20, SURPLUS_BG)
    text(36, y + 14, "本月结余", small, SURPLUS)
    text(36, y + 34, fmt(view.surplus), hero_font, SURPLUS)
    text(36, y + 82, hint, tiny, MUTED)
    y += 120

    def compact(current, previous):
        if previous is None or not view.previous_label:
            return "已确认"
        diff = current - previous
        tag = view.previous_label.replace(" ", "")
        if diff > 0:
            return f"较{tag}+{fmt(diff)}"
        if diff < 0:
            return f"较{tag}-{fmt(-diff)}"
        return f"与{tag}相同"

    cards = [
        (INCOME_BG, INCOME, "本月收入", fmt(view.income), compact(view.income, view.previous_income)),
        (EXPENSE_BG, EXPENSE, "本月净支出", fmt(view.expense), compact(view.expense, view.previous_expense)),
        (PENDING_BG, PENDING, "待确认", fmt(view.pending_amount), f"{len(view.pending)}笔未计入"),
    ]
    gap = 8
    card_w = (350 - 2 * gap) / 3
    for index, (bg, fg, label, value, sub) in enumerate(cards):
        left = 20 + index * (card_w + gap)
        _round(draw, (left, y, left + card_w, y + 78), 16, bg)
        text(left + 8, y + 8, label, micro, MUTED)
        text(left + 8, y + 26, value, metric_font, fg)
        text(left + 8, y + 52, sub, _font(8), MUTED)
    y += 90

    if view.pending:
        txn = view.pending[0]
        _round(draw, (20, y, 370, y + 64), 16, PENDING_BG)
        pending_title = "待确认 · 未计入净支出" if len(view.pending) == 1 else f"待确认 · 未计入净支出（共 {len(view.pending)} 笔）"
        text(32, y + 8, pending_title, tiny, PENDING)
        item = format_pending_item(
            date=txn.date, source=txn.source, amount=txn.amount, member=txn.member, merchant=txn.merchant,
        )
        text(32, y + 26, item, body, INK)
        extra = f"另有 {len(view.pending) - 1} 笔" if len(view.pending) > 1 else "未计入本月净支出"
        text(32, y + 44, extra, micro, MUTED)
        y += 76

    # Insights card: 这个月值得注意的 3 件事
    wrapped_facts: list[tuple[list[str], tuple[int, int, int]]] = []
    if facts:
        for idx, fact in enumerate(facts, 1):
            wrapped_facts.append((_wrap(f"{idx}. {fact['text']}", tiny, 318 * SCALE), INK))
    else:
        wrapped_facts.append((_wrap(EMPTY_INSIGHTS_TEXT, tiny, 318 * SCALE), MUTED))
    total_lines = sum(len(chunks) for chunks, _c in wrapped_facts)
    insights_h = 46 + total_lines * 16 + max(0, len(wrapped_facts) - 1) * 4 + 10
    _round(draw, (20, y, 370, y + insights_h), 20, PAPER)
    text(36, y + 14, INSIGHTS_TITLE, section, INK)
    iy = y + 40
    for chunks, color_rgb in wrapped_facts:
        for chunk in chunks:
            text(36, iy, chunk, tiny, color_rgb)
            iy += 16
        iy += 4
    y += insights_h + 12

    categories = view.expense_categories()
    block_h = 230 + max(len(categories), 1) * 40
    _round(draw, (20, y, 370, y + block_h), 20, PAPER)
    text(36, y + 14, "钱花在哪里", section, INK)
    text(36, y + 36, f"已确认净支出 {fmt(view.expense)} 元，按金额从高到低。", micro, MUTED)
    _donut(draw, 36 + 74, y + 128, 68, categories)
    text(110 - 18, y + 116, "净支出", micro, MUTED)
    text(78, y + 132, fmt(view.expense), small, INK)
    legend = categories[:6]
    other = sum((amount for _name, amount in categories[6:]), Decimal("0.00"))
    if categories[6:]:
        legend = legend + [("其他", other)]
    ly = y + 58
    for name, amount in legend:
        swatch = _hex(color(name))
        draw.rounded_rectangle((168 * SCALE, (ly + 4) * SCALE, 176 * SCALE, (ly + 12) * SCALE), 2 * SCALE, fill=swatch)
        text(182, ly, name, tiny, INK)
        text(300, ly, fmt(amount), tiny, MUTED)
        ly += 18
    row_y = y + 210
    top_amount = categories[0][1] if categories else Decimal("1")
    for name, amount in categories:
        swatch = _hex(color(name))
        draw.rounded_rectangle((36 * SCALE, (row_y + 8) * SCALE, 44 * SCALE, (row_y + 16) * SCALE), 2 * SCALE, fill=swatch)
        icon = _emoji(emoji(name), 16)
        if icon:
            image.paste(icon, (50 * SCALE, row_y * SCALE), icon)
        text(74, row_y, name, body, INK)
        text(210, row_y, fmt(amount), body, INK)
        before = view.previous_categories.get(name)
        if before is None or not view.previous_label:
            mom, mom_color = "—", MUTED
        else:
            diff = amount - before
            if diff > 0:
                mom, mom_color = f"多 {fmt(diff)}", EXPENSE
            elif diff < 0:
                mom, mom_color = f"少 {fmt(-diff)}", INCOME
            else:
                mom, mom_color = "相同", MUTED
        share = (amount / view.expense) if view.expense else Decimal("0")
        text(300, row_y, f"{float(share):.1%}", micro, MUTED)
        text(300, row_y + 14, mom, micro, mom_color)
        bar_w = 150
        draw.rounded_rectangle((74 * SCALE, (row_y + 22) * SCALE, (74 + bar_w) * SCALE, (row_y + 28) * SCALE), 4 * SCALE, fill=TRACK)
        filled = int(bar_w * float(amount / top_amount)) if top_amount else 0
        if filled:
            draw.rounded_rectangle((74 * SCALE, (row_y + 22) * SCALE, (74 + filled) * SCALE, (row_y + 28) * SCALE), 4 * SCALE, fill=swatch)
        row_y += 40
    y = row_y + 16

    _round(draw, (20, y, 370, y + 174), 20, PAPER)
    text(36, y + 14, "和 " + (view.previous_label or "上月") + "比一比" if view.previous_label else "这个月", section, INK)
    bars = [("收入", view.previous_income or Decimal("0"), view.income),
            ("净支出", view.previous_expense or Decimal("0"), view.expense),
            ("结余", view.previous_surplus() or Decimal("0"), view.surplus)]
    peak = max((max(abs(a), abs(b)) for _n, a, b in bars), default=Decimal("1")) or Decimal("1")
    bar_val_font = _font(8)
    baseline = y + 136
    for index, (label, before, current) in enumerate(bars):
        left = 42 + index * 110
        text(left, y + 40, label, tiny, MUTED)
        h_before = _bar(draw, left, baseline, before, peak, (184, 169, 154), max_height=58, width=18)
        h_current = _bar(draw, left + 32, baseline, current, peak, EXPENSE, max_height=58, width=18)
        _bar_label(draw, left + 9, baseline - h_before - 12, before, bar_val_font, MUTED)
        _bar_label(draw, left + 41, baseline - h_current - 12, current, bar_val_font, EXPENSE)
    prev_tag = (view.previous_label or "上月").replace(" ", "")
    curr_tag = f"{view.month_number}月"
    legend_y = y + 148
    draw.rounded_rectangle((36 * SCALE, (legend_y + 3) * SCALE, 43 * SCALE, (legend_y + 10) * SCALE), 2, fill=(184, 169, 154))
    text(47, legend_y, prev_tag, micro, MUTED)
    prev_w = micro.getlength(prev_tag) / SCALE
    swatch2_x = int(47 + prev_w + 18)
    draw.rounded_rectangle((swatch2_x * SCALE, (legend_y + 3) * SCALE, (swatch2_x + 7) * SCALE, (legend_y + 10) * SCALE), 2, fill=EXPENSE)
    text(swatch2_x + 11, legend_y, curr_tag, micro, MUTED)
    y += 190

    members = view.member_expenses()
    member_rows = max(1, (len(members) + 1) // 2)
    member_box_h = 48 + member_rows * 72
    _round(draw, (20, y, 370, y + member_box_h), 20, PAPER)
    text(36, y + 14, "成员净支出", section, INK)
    total = sum((amount for _m, amount in members), Decimal("0")) or Decimal("1")
    card_w = 160
    for index, (member, amount) in enumerate(members):
        row_idx, col_idx = divmod(index, 2)
        left = 32 + col_idx * (card_w + 8)
        top = y + 40 + row_idx * 72
        _round(draw, (left, top, left + card_w, top + 64), 14, PAGE)
        text(left + 10, top + 8, member, tiny, MUTED)
        text(left + 10, top + 26, fmt(amount), metric_font, INK)
        share = amount / total if view.expense else Decimal("0")
        text(left + 10, top + 48, f"占净支出 {float(share):.1%}", micro, MUTED)
    y += member_box_h + 16
    footer = "手机上看表格里的图可能不全。发给家人请用这张长图或同目录的 PDF。待确认金额没有算进结余。"
    for chunk in _wrap(footer, micro, 350 * SCALE):
        text(20, y, chunk, micro, MUTED)
        y += 16
    y += 24
    cropped = image.crop((0, 0, WIDTH * SCALE, y * SCALE))
    return cropped


def _bar(draw, x, baseline, value: Decimal, peak: Decimal, fill, *, max_height: int = 70, width: int = 16) -> int:
    height = int(max_height * float(value / peak)) if peak else 0
    if height <= 0:
        return 0
    draw.rounded_rectangle((x * SCALE, (baseline - height) * SCALE, (x + width) * SCALE, baseline * SCALE), 4 * SCALE, fill=fill)
    return height


def _compact_amount(value: Decimal) -> str:
    sign = "-" if value < 0 else ""
    amt = abs(value)
    if amt >= Decimal("10000"):
        wan = f"{amt / Decimal('10000'):.2f}".rstrip("0").rstrip(".")
        return f"{sign}{wan}万"
    return f"{sign}{int(amt.quantize(Decimal('1'))):,}"


def _bar_label(draw, cx: float, top_y: float, value: Decimal, font, fill) -> None:
    label = _compact_amount(value)
    w = font.getlength(label) / SCALE
    draw.text(((cx - w / 2) * SCALE, top_y * SCALE), label, font=font, fill=fill)


def _donut(draw, cx, cy, radius, categories):
    items = categories[:6]
    other = sum((amount for _n, amount in categories[6:]), Decimal("0.00"))
    if other:
        items = items + [("其他", other)]
    total = sum((amount for _n, amount in items), Decimal("0"))
    if total <= 0:
        draw.ellipse(((cx - radius) * SCALE, (cy - radius) * SCALE, (cx + radius) * SCALE, (cy + radius) * SCALE), fill=TRACK)
    else:
        start = -90.0
        for name, amount in items:
            sweep = 360.0 * float(amount / total)
            draw.pieslice(
                ((cx - radius) * SCALE, (cy - radius) * SCALE, (cx + radius) * SCALE, (cy + radius) * SCALE),
                start, start + sweep, fill=_hex(color(name)),
            )
            start += sweep
    hole = int(radius * 0.62)
    draw.ellipse(((cx - hole) * SCALE, (cy - hole) * SCALE, (cx + hole) * SCALE, (cy + hole) * SCALE), fill=PAPER)


def png_bytes(
    view: MonthView,
    *,
    insights: list[dict] | None = None,
    history: list[MonthView] | None = None,
) -> bytes:
    image = render_share(view, insights=insights, history=history)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=False)
    return buffer.getvalue()


def pdf_bytes(
    view: MonthView,
    *,
    insights: list[dict] | None = None,
    history: list[MonthView] | None = None,
) -> bytes:
    image = render_share(view, insights=insights, history=history).convert("RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PDF", resolution=144.0)
    # Pillow stamps the current time. Pin it so a repeat export is the same file.
    return _pin_pdf_dates(buffer.getvalue())


def _pin_pdf_dates(raw: bytes) -> bytes:
    import re
    return re.sub(br"D:\d{14}", b"D:20010101000000", raw)
