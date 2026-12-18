"""Family monthly workbook. Visual layout follows the approved v3 sample.

Overview numbers are written by the skill. The detail sheet is the only place
a person should edit, and only category, note and status. Summary formulas
read that sheet. Nothing uses fitToPage: scaling the page clips charts.
"""
from __future__ import annotations

import io
import re
import zipfile
from datetime import datetime
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.chart import BarChart, DoughnutChart, Reference
from openpyxl.chart.data_source import AxDataSource, NumData, NumDataSource, NumRef, NumVal, StrData, StrRef, StrVal
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.legend import Legend
from openpyxl.chart.series import DataPoint, SeriesLabel
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, TwoCellAnchor
from openpyxl.formatting.rule import DataBarRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook.defined_name import DefinedName
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.page import PageMargins
from openpyxl.worksheet.pagebreak import Break
from openpyxl.worksheet.table import Table, TableStyleInfo

from history import normalize_history
from insights import EMPTY_INSIGHTS_TEXT, INSIGHTS_TITLE, compute_insights
from month_view import MonthView, compared, fmt
from questions import format_pending_banner
from taxonomy import CATEGORIES, EXPENSE_NAMES, INCOME_NAMES, STATUSES, color, emoji, kind

PAGE = "F6F1EA"
PAPER = "FFFCF7"
INK = "1C1917"
MUTED = "6B6560"
LINE = "E8E2DA"
INCOME = "2F6F54"
INCOME_BG = "E7F3EC"
EXPENSE = "C45C3E"
EXPENSE_BG = "FBECEA"
SURPLUS = "1F6B6B"
SURPLUS_BG = "E5F3F2"
PENDING = "9A6700"
PENDING_BG = "FBF0D9"
HEADER = "3A3530"
# A4 landscape 210mm minus top 0.35in and bottom 0.30in ≈ 548 pt at 72 dpi.
LANDSCAPE_A4_USABLE_PT = 548
CHIP = "F3EDE4"
OCT_COL = "B8A99A"
NOV_COL = "C45C3E"
FONT_NAME = "Noto Sans CJK SC"
REFUND = "3730A3"

THIN = Border(
    left=Side(style="thin", color=LINE), right=Side(style="thin", color=LINE),
    top=Side(style="thin", color=LINE), bottom=Side(style="thin", color=LINE),
)
NO_BORDER = Border()
DETAIL_HEADERS = ["交易编号", "日期", "成员", "分类", "对方", "金额（元）", "方向", "来源", "说明", "状态"]
DETAIL_WIDTHS = (13.5, 10.5, 7.5, 10.5, 18.0, 11.5, 9.5, 10.5, 22.0, 9.0)


def _wrapped_lines(text: str, col_width: float) -> int:
    if not text:
        return 1
    usable = max(col_width - 1.5, 4.0)
    total = 0
    for segment in str(text).splitlines() or [""]:
        units = sum(1.8 if ord(ch) > 127 else 0.9 for ch in segment)
        total += max(1, int((units - 0.01) // usable) + 1) if units > 0 else 1
    return max(1, total)


def _detail_row_height(merchant: str, note: str) -> int:
    lines = max(_wrapped_lines(merchant, DETAIL_WIDTHS[4]), _wrapped_lines(note, DETAIL_WIDTHS[8]))
    return 18 if lines <= 1 else max(18, lines * 14 + 4)


def font(size=11, bold=False, color=INK):
    return Font(name=FONT_NAME, size=size, bold=bold, color=color)


def fill(hex_color: str) -> PatternFill:
    return PatternFill("solid", fgColor=hex_color)


def paint(ws, rows, cols, color=PAGE):
    body = font(11)
    painted = fill(color)
    for row in range(1, rows + 1):
        for col in range(1, cols + 1):
            cell = ws.cell(row, col)
            cell.fill = painted
            cell.font = body
            cell.border = NO_BORDER


def _str_cats(formula, values):
    cache = StrData(ptCount=len(values))
    cache.pt = [StrVal(idx=i, v=str(v)) for i, v in enumerate(values)]
    return AxDataSource(strRef=StrRef(f=formula, strCache=cache))


def _num_vals(formula, values):
    cache = NumData(ptCount=len(values))
    cache.pt = [NumVal(idx=i, v=str(v)) for i, v in enumerate(values)]
    return NumDataSource(numRef=NumRef(f=formula, numCache=cache))


def no_line() -> GraphicalProperties:
    return GraphicalProperties(ln=LineProperties(noFill=True))


def _disable_fit(ws):
    ws.page_setup.fitToPage = False
    ws.page_setup.fitToWidth = 0
    ws.page_setup.fitToHeight = 0
    ws.page_setup.scale = 100
    ws.sheet_properties.pageSetUpPr.fitToPage = False

def _row_height(ws, row: int) -> float:
    value = ws.row_dimensions[row].height
    return float(value) if value else 15.0


def _rows_height(ws, start: int, end: int) -> float:
    return sum(_row_height(ws, row) for row in range(start, end + 1))


def _fit_cumulative_to_pages(ws, cat_start: int) -> None:
    """Keep the category table on one page, or start it on a new page with titles repeated.

    Never uses fitToPage. Rows 1-4 are already sheet-local print titles.
    """
    last = ws.max_row
    if ws.print_area:
        # A1:L42 style
        try:
            last = int("".join(ch for ch in ws.print_area.split(":")[-1] if ch.isdigit()) or last)
        except ValueError:
            pass
    total = _rows_height(ws, 1, last)
    if total <= LANDSCAPE_A4_USABLE_PT:
        return
    # Break just before the category section so page 2 starts with repeated
    # year titles (rows 1-4) plus the full category table and its own header.
    title_h = _rows_height(ws, 1, 4)
    table_h = _rows_height(ws, cat_start, last)
    if title_h + table_h <= LANDSCAPE_A4_USABLE_PT and cat_start > 5:
        # openpyxl Break id is the last row of the preceding page
        ws.row_breaks.append(Break(id=cat_start - 1))



def _direction_formula(row: int) -> str:
    checks = ",".join(f'D{row}="{name}"' for name in INCOME_NAMES)
    return f'=IF(OR({checks}),"收入",IF(F{row}<0,"退款冲减","支出"))'


def workbook_bytes(
    view: MonthView,
    *,
    history: list[MonthView] | None = None,
    insights: list[dict] | None = None,
    highlights: dict | None = None,
) -> bytes:
    raw = io.BytesIO()
    build_workbook(view, history=history, insights=insights, highlights=highlights).save(raw)
    source = zipfile.ZipFile(io.BytesIO(raw.getvalue()))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                payload = re.sub(
                    br"<dcterms:modified[^>]*>[^<]*</dcterms:modified>",
                    b'<dcterms:modified xsi:type="dcterms:W3CDTF">2001-01-01T00:00:00Z</dcterms:modified>',
                    payload,
                )
            replaced = zipfile.ZipInfo(info.filename, date_time=(2001, 1, 1, 0, 0, 0))
            replaced.compress_type = zipfile.ZIP_DEFLATED
            replaced.external_attr = info.external_attr
            archive.writestr(replaced, payload)
    return out.getvalue()


def build_workbook(
    view: MonthView,
    *,
    history: list[MonthView] | None = None,
    insights: list[dict] | None = None,
    highlights: dict | None = None,
) -> Workbook:
    hist = normalize_history(view, history)
    facts = compute_insights(view, history=hist) if insights is None else list(insights)[:3]
    wb = Workbook()
    fixed = datetime(2001, 1, 1, 0, 0, 0)
    wb.properties.created = fixed
    wb.properties.modified = fixed
    wb.properties.title = view.title + "家庭月报"

    cats = wb.active
    cats.title = "分类"
    cats["A1"], cats["B1"], cats["C1"], cats["E1"], cats["G1"] = "分类", "图标", "类型", "成员", "状态"
    for index, (name, icon, flow, _account, _color) in enumerate(CATEGORIES, 2):
        cats.cell(index, 1, name)
        cats.cell(index, 2, icon)
        cats.cell(index, 3, "收入" if flow == "income" else "支出")
    for index, member in enumerate(view.members, 2):
        cats.cell(index, 5, member)
    for index, status in enumerate(STATUSES, 2):
        cats.cell(index, 7, status)
    cats.sheet_state = "hidden"
    last_cat_row = 1 + len(CATEGORIES)
    last_member_row = 1 + len(view.members)
    wb.defined_names.add(DefinedName(name="分类列表", attr_text=f"分类!$A$2:$A${last_cat_row}"))
    wb.defined_names.add(DefinedName(name="成员列表", attr_text=f"分类!$E$2:$E${last_member_row}"))
    wb.defined_names.add(DefinedName(name="状态列表", attr_text="分类!$G$2:$G$3"))

    exp_items = view.expense_categories()
    total_exp = view.expense if view.expense != 0 else Decimal("1.00")
    top = exp_items[:6]
    rest = exp_items[6:]
    other_amt = sum((amount for _name, amount in rest), Decimal("0.00"))
    donut_items = [(name, amount, color(name)) for name, amount in top]
    if rest:
        donut_items.append(("其他", other_amt, color("其他")))
    if not donut_items:
        donut_items = [("其他", Decimal("0.00"), color("其他"))]

    hs = wb.create_sheet("图表数据")
    hs["A1"], hs["B1"] = "分类", "金额"
    for index, (name, amount, _col) in enumerate(donut_items, 2):
        hs.cell(index, 1, name)
        hs.cell(index, 2, float(amount)).number_format = "#,##0.00"
    donut_last = 1 + len(donut_items)
    hs["D1"], hs["E1"], hs["F1"] = "对比项", view.previous_label or "上月", "本月"
    previous_income = view.previous_income or Decimal("0.00")
    previous_expense = view.previous_expense or Decimal("0.00")
    previous_surplus = view.previous_surplus() or Decimal("0.00")
    for index, (label, before, current) in enumerate(
        (("收入", previous_income, view.income), ("净支出", previous_expense, view.expense), ("结余", previous_surplus, view.surplus)),
        2,
    ):
        hs.cell(index, 4, label)
        hs.cell(index, 5, float(before)).number_format = "#,##0.00"
        hs.cell(index, 6, float(current)).number_format = "#,##0.00"
    hs.sheet_state = "hidden"

    meta = wb.create_sheet("元数据")
    meta["A1"], meta["B1"] = "键", "值"
    for index, (key, value) in enumerate((
        ("schema_version", "3"),
        ("month", view.month),
        ("currency", "CNY"),
        ("detail_sheet", "明细"),
        ("id_column", "交易编号"),
        ("editable_columns", "分类,说明,状态"),
        ("do_not_edit", "交易编号,日期,金额,对方,来源,方向"),
        ("fictional", "1" if view.fictional else "0"),
    ), 2):
        meta.cell(index, 1, key)
        meta.cell(index, 2, value)
    meta.sheet_state = "hidden"

    ws = wb.create_sheet("总览", 0)
    paint(ws, 100, 13, PAGE)
    ws.sheet_view.showGridLines = False
    ws.sheet_properties.tabColor = SURPLUS
    for col, width in {1: 2.0, 2: 2.2, 3: 3.8, 4: 10.5, 5: 8.5, 6: 11, 7: 7, 8: 9, 9: 1.5, 10: 10.2, 11: 10.2, 12: 10.2, 13: 2.0}.items():
        ws.column_dimensions[get_column_letter(col)].width = width

    def merge_fill(r1, c1, r2, c2, color, fnt=None, val=None, fmt_code=None, align="left"):
        if r2 > r1 or c2 > c1:
            ws.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
        for row in range(r1, r2 + 1):
            for col in range(c1, c2 + 1):
                ws.cell(row, col).fill = fill(color)
                ws.cell(row, col).border = NO_BORDER
        cell = ws.cell(r1, c1)
        if val is not None:
            cell.value = val
        if fnt:
            cell.font = fnt
        if fmt_code:
            cell.number_format = fmt_code
        cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
        return cell

    members = "、".join(view.members)
    sources = "、".join(dict.fromkeys(txn.source for txn in view.transactions))
    if view.fictional:
        banner = view.title_note or f"虚构演示数据，不是真实账单。成员：{members}。来源示例：{sources}。"
    else:
        banner = f"整理结果，不是银行对账单。成员：{members}。待确认的金额没有算进结余。"
    ws.row_dimensions[1].height = 10
    merge_fill(2, 2, 2, 12, PAGE, font(10, color=MUTED), "家庭月报")
    ws.row_dimensions[2].height = 16
    merge_fill(3, 2, 3, 12, PAGE, font(26, True, INK), view.title)
    ws.row_dimensions[3].height = 32
    merge_fill(4, 2, 4, 12, PAGE, font(9, color=MUTED), banner)
    ws.row_dimensions[4].height = 16
    ws.row_dimensions[5].height = 8

    for row in range(6, 10):
        for col in range(2, 13):
            ws.cell(row, col).fill = fill(SURPLUS_BG)
    ws.row_dimensions[6].height = 10
    merge_fill(7, 2, 7, 12, SURPLUS_BG, font(10, color=SURPLUS), "  本月结余（元）")
    ws.row_dimensions[7].height = 16
    merge_fill(8, 2, 8, 12, SURPLUS_BG, font(28, True, SURPLUS), float(view.surplus), "#,##0.00")
    ws["B8"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws.row_dimensions[8].height = 32
    surplus_hint = compared(view.surplus, view.previous_surplus(), view.previous_label)
    surplus_text = "  不含待确认金额" if not surplus_hint else f"  {surplus_hint} · 不含待确认金额"
    merge_fill(9, 2, 9, 12, SURPLUS_BG, font(9, color=MUTED), surplus_text)
    ws.row_dimensions[9].height = 16
    ws.row_dimensions[10].height = 8

    income_hint = compared(view.income, view.previous_income, view.previous_label) or "已确认收入"
    expense_hint = compared(view.expense, view.previous_expense, view.previous_label) or "已确认净支出"
    cards = [
        (2, 5, "本月收入（元）", float(view.income), INCOME, INCOME_BG, income_hint),
        (6, 9, "本月净支出（元）", float(view.expense), EXPENSE, EXPENSE_BG, expense_hint),
        (10, 12, "待确认（元）", float(view.pending_amount), PENDING, PENDING_BG, f"{len(view.pending)} 笔，未计入净支出"),
    ]
    for c1, c2, label, val, fg, bg, hint in cards:
        merge_fill(11, c1, 11, c2, bg)
        merge_fill(12, c1, 12, c2, bg, font(9, color=fg), "  " + label)
        merge_fill(13, c1, 13, c2, bg, font(18, True, fg), val, "#,##0.00")
        ws.cell(13, c1).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        merge_fill(14, c1, 14, c2, bg, font(8, color=MUTED), "  " + hint)
    ws.row_dimensions[11].height = 8
    ws.row_dimensions[12].height = 14
    ws.row_dimensions[13].height = 24
    ws.row_dimensions[14].height = 16
    ws.row_dimensions[15].height = 8

    if view.pending:
        callout = "  " + format_pending_banner(view.pending)
    else:
        callout = "  没有待确认的账单。"
    merge_fill(16, 2, 16, 12, PENDING_BG, font(9, color=PENDING), callout)
    ws.row_dimensions[16].height = 22
    ws.row_dimensions[17].height = 8

    # Insights card: 这个月值得注意的 3 件事
    insights_title_row = 18
    merge_fill(insights_title_row, 2, insights_title_row, 12, PAPER, font(11, True, INK), "  " + INSIGHTS_TITLE)
    ws.row_dimensions[insights_title_row].height = 20
    ins_row = insights_title_row + 1
    if facts:
        for idx, fact in enumerate(facts, 1):
            line = f"  {idx}. {fact['text']}"
            merge_fill(ins_row, 2, ins_row, 12, PAPER, font(9, color=INK), line)
            ws.row_dimensions[ins_row].height = max(17, _wrapped_lines(line, 92.0) * 14 + 3)
            ins_row += 1
    else:
        merge_fill(ins_row, 2, ins_row, 12, PAPER, font(9, color=MUTED), "  " + EMPTY_INSIGHTS_TEXT)
        ws.row_dimensions[ins_row].height = 18
        ins_row += 1
    ws.row_dimensions[ins_row].height = 8

    cat_section_row = ins_row + 1
    merge_fill(cat_section_row, 2, cat_section_row, 8, PAGE, font(14, True, INK), "钱花在哪里")
    merge_fill(cat_section_row, 10, cat_section_row, 12, PAGE, font(14, True, INK), "分类占比")
    ws.row_dimensions[cat_section_row].height = 20
    merge_fill(cat_section_row + 1, 2, cat_section_row + 1, 8, PAGE, font(8, color=MUTED), "已确认净支出，按金额从高到低。色块与右侧环形图对应。")
    merge_fill(cat_section_row + 1, 10, cat_section_row + 1, 12, PAGE, font(8, color=MUTED), "前 6 类 + 其他")
    ws.row_dimensions[cat_section_row + 1].height = 14
    cat_header_row = cat_section_row + 2
    for c1, c2, header in ((4, 4, "分类"), (5, 5, "分布"), (6, 6, "金额（元）"), (7, 7, "占比"), (8, 8, "比上月")):
        merge_fill(cat_header_row, c1, cat_header_row, c2, CHIP, font(8, True, MUTED), header, align="center" if c1 >= 5 else "left")
    ws.row_dimensions[cat_header_row].height = 14

    first_cat = cat_header_row + 1
    shown = exp_items or [("（还没有已确认支出）", Decimal("0.00"))]
    for index, (name, amount) in enumerate(shown):
        row = first_cat + index
        bg = PAPER if index % 2 == 0 else CHIP
        known = name in dict((item[0], item) for item in CATEGORIES)
        if known and view.previous_label:
            before = view.previous_categories.get(name, Decimal("0.00"))
            diff = amount - before
            if diff > 0:
                mom, mom_color = f"多 {fmt(diff)}", EXPENSE
            elif diff < 0:
                mom, mom_color = f"少 {fmt(-diff)}", INCOME
            else:
                mom, mom_color = "相同", MUTED
        else:
            mom, mom_color = "—", MUTED
        chip = color(name) if known else "E8E2DA"
        icon = emoji(name) if known else ""
        merge_fill(row, 2, row, 2, chip)
        merge_fill(row, 3, row, 3, bg, font(12), icon, align="center")
        merge_fill(row, 4, row, 4, bg, font(9, color=INK), name)
        merge_fill(row, 5, row, 5, bg)
        ws.cell(row, 5).value = float(amount)
        ws.cell(row, 5).number_format = "#,##0.00"
        ws.cell(row, 5).font = font(1, color=bg)
        share = float(amount / total_exp) if known and view.expense != 0 else 0
        merge_fill(row, 6, row, 6, bg, font(9, color=INK), float(amount), "#,##0.00", "right")
        merge_fill(row, 7, row, 7, bg, font(9, color=MUTED), share, "0.0%", "right")
        merge_fill(row, 8, row, 8, bg, font(8, color=mom_color), mom, align="right")
        ws.row_dimensions[row].height = 18
    last_cat = first_cat + len(shown) - 1
    if exp_items:
        ws.conditional_formatting.add(
            f"E{first_cat}:E{last_cat}",
            DataBarRule(start_type="num", start_value=0, end_type="max", color=EXPENSE, showValue=False, minLength=0, maxLength=100),
        )

    donut = DoughnutChart()
    donut.holeSize = 62
    donut.title = None
    donut.legend = None
    donut.add_data(Reference(hs, min_col=2, min_row=1, max_row=donut_last), titles_from_data=True)
    donut.set_categories(Reference(hs, min_col=1, min_row=2, max_row=donut_last))
    donut.series[0].cat = _str_cats(f"'图表数据'!$A$2:$A${donut_last}", [name for name, _v, _c in donut_items])
    donut.series[0].val = _num_vals(f"'图表数据'!$B$2:$B${donut_last}", [float(amount) for _n, amount, _c in donut_items])
    points = []
    for index, (_name, _amount, swatch) in enumerate(donut_items):
        point = DataPoint(idx=index)
        point.graphicalProperties = GraphicalProperties(solidFill=swatch, ln=LineProperties(solidFill="FFFFFF", w=8000))
        points.append(point)
    donut.series[0].data_points = points
    donut.graphical_properties = no_line()
    donut.layout = Layout(manualLayout=ManualLayout(xMode="edge", yMode="edge", x=0.10, y=0.06, w=0.80, h=0.88))
    donut.anchor = TwoCellAnchor(
        editAs="twoCell",
        _from=AnchorMarker(col=9, colOff=0, row=cat_header_row - 1, rowOff=0),
        to=AnchorMarker(col=12, colOff=0, row=max(last_cat, first_cat + 9), rowOff=0),
    )
    ws.add_chart(donut)
    caption_row = last_cat + 1
    merge_fill(caption_row, 10, caption_row, 12, PAGE, font(8, color=MUTED), f"净支出  {fmt(view.expense)}  元", align="center")
    ws.row_dimensions[caption_row].height = 14

    section_row = max(last_cat + 3, first_cat + 13)
    if view.previous_label:
        merge_fill(section_row, 2, section_row, 8, PAGE, font(14, True, INK), f"和 {view.previous_label}比一比")
    else:
        merge_fill(section_row, 2, section_row, 8, PAGE, font(14, True, INK), "这个月")
    merge_fill(section_row, 10, section_row, 12, PAGE, font(14, True, INK), "成员净支出")
    ws.row_dimensions[section_row].height = 20

    member_rows = view.member_expenses()
    total_members = sum((amount for _name, amount in member_rows), Decimal("0.00")) or Decimal("1.00")
    cursor = section_row + 1
    for index, (member, amount) in enumerate(member_rows):
        if index:
            ws.row_dimensions[cursor].height = 6
            cursor += 1
        merge_fill(cursor, 10, cursor, 12, PAPER)
        ws.row_dimensions[cursor].height = 8
        cursor += 1
        merge_fill(cursor, 10, cursor, 12, PAPER, font(9, color=MUTED), "  " + member)
        ws.row_dimensions[cursor].height = 14
        cursor += 1
        merge_fill(cursor, 10, cursor, 12, PAPER, font(16, True, INK), float(amount), "#,##0.00")
        ws.cell(cursor, 10).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        ws.row_dimensions[cursor].height = 22
        cursor += 1
        share = amount / total_members if view.expense != 0 else Decimal("0")
        merge_fill(cursor, 10, cursor, 12, PAPER, font(8, color=MUTED), f"  占净支出  {float(share):.1%}")
        ws.row_dimensions[cursor].height = 14
        cursor += 1

    if view.previous_label:
        chart = BarChart()
        chart.type = "col"
        chart.style = 10
        chart.title = None
        chart.y_axis.title = None
        chart.y_axis.majorGridlines = None
        chart.legend = Legend()
        chart.legend.position = "b"
        chart.add_data(Reference(hs, min_col=5, min_row=1, max_col=6, max_row=4), titles_from_data=True)
        chart.set_categories(Reference(hs, min_col=4, min_row=2, max_row=4))
        chart.gapWidth = 70
        labels = ["收入", "净支出", "结余"]
        before = [float(previous_income), float(previous_expense), float(previous_surplus)]
        current = [float(view.income), float(view.expense), float(view.surplus)]
        chart.series[0].cat = _str_cats("'图表数据'!$D$2:$D$4", labels)
        chart.series[0].val = _num_vals("'图表数据'!$E$2:$E$4", before)
        chart.series[0].graphicalProperties = GraphicalProperties(solidFill=OCT_COL, ln=LineProperties(noFill=True))
        chart.series[0].tx = SeriesLabel(v=view.previous_label.replace(" ", ""))
        chart.series[1].cat = _str_cats("'图表数据'!$D$2:$D$4", labels)
        chart.series[1].val = _num_vals("'图表数据'!$F$2:$F$4", current)
        chart.series[1].graphicalProperties = GraphicalProperties(solidFill=NOV_COL, ln=LineProperties(noFill=True))
        chart.series[1].tx = SeriesLabel(v=f"{view.month_number}月")
        chart.x_axis.tickLblSkip = 1
        chart.graphical_properties = no_line()
        chart.height = 6.0
        chart.width = 10.6
        ws.add_chart(chart, f"B{section_row + 1}")

    footer = max(section_row + 17, cursor + 2)
    for row in range(section_row + 1, footer):
        if ws.row_dimensions[row].height is None:
            ws.row_dimensions[row].height = 12
        for col in range(2, 9):
            if ws.cell(row, col).value is None:
                ws.cell(row, col).fill = fill(PAGE)
    ws.row_dimensions[footer - 1].height = 8
    merge_fill(
        footer, 2, footer, 12, PAGE, font(8, color=MUTED),
        "请在「明细」用下拉改分类、说明、状态，不要改交易编号和金额。总览与分类汇总下次整理时按明细重算。"
        "手机上看图表可能不全，建议在电脑上打开看图表。",
    )
    ws.row_dimensions[footer].height = 24
    ws.page_setup.orientation = "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.horizontalCentered = True
    ws.print_options.horizontalCentered = True
    ws.page_margins = PageMargins(left=0.35, right=0.35, top=0.32, bottom=0.28, header=0, footer=0)
    ws.print_area = f"A1:M{footer + 1}"
    _disable_fit(ws)

    detail = wb.create_sheet("明细", 1)
    detail.sheet_view.showGridLines = False
    detail.sheet_properties.tabColor = EXPENSE
    paint(detail, max(50, 6 + len(view.transactions)), 12, PAPER)
    detail.merge_cells("A1:J1")
    detail["A1"] = view.title + "逐笔明细"
    detail["A1"].font = font(16, True, INK)
    detail["A1"].alignment = Alignment(vertical="center")
    detail.row_dimensions[1].height = 24
    detail.merge_cells("A2:J2")
    detail["A2"] = "可改：分类（下拉）、说明、状态。请勿改交易编号、日期、金额、对方、来源。方向由分类和金额自动判断。待确认行会标黄。"
    if view.fictional:
        detail["A2"] = "虚构演示，不是真实账单。" + detail["A2"].value
    detail["A2"].font = font(9, color=PENDING)
    detail["A2"].alignment = Alignment(vertical="center", wrap_text=True)
    for col in range(1, 11):
        detail.cell(1, col).fill = fill(PAPER)
        detail.cell(2, col).fill = fill(PENDING_BG)
    detail.row_dimensions[2].height = 28
    detail.row_dimensions[3].height = 6
    for index, header in enumerate(DETAIL_HEADERS, 1):
        cell = detail.cell(4, index, header)
        cell.font = font(9, True, "FFFFFF")
        cell.fill = fill(HEADER)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    detail.row_dimensions[4].height = 20
    first = 5
    ordered = sorted(view.transactions, key=lambda txn: (txn.date, txn.txn_id))
    for offset, txn in enumerate(ordered):
        row = first + offset
        bg = PAPER if offset % 2 == 0 else CHIP
        values = [txn.txn_id, txn.date, txn.member, txn.category, txn.merchant, float(txn.amount),
                  _direction_formula(row), txn.source, txn.note, txn.status]
        for col, value in enumerate(values, 1):
            cell = detail.cell(row, col, value)
            cell.font = font(9, color=INK if col != 1 else MUTED)
            cell.fill = fill(bg)
            cell.border = THIN
            cell.alignment = Alignment(vertical="center", wrap_text=(col in (5, 9)))
        detail.cell(row, 6).number_format = "#,##0.00"
        detail.row_dimensions[row].height = _detail_row_height(txn.merchant, txn.note)
    last = first + len(ordered) - 1 if ordered else first
    range_end = max(200, last + 50)
    if ordered:
        table = Table(displayName="Details", ref=f"A4:J{last}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=False, showColumnStripes=False)
        detail.add_table(table)
    detail.freeze_panes = "A5"
    for formula, target in (("=分类列表", f"D{first}:D{range_end}"), ("=成员列表", f"C{first}:C{range_end}"), ("=状态列表", f"J{first}:J{range_end}")):
        check = DataValidation(type="list", formula1=formula, allow_blank=False, showDropDown=False)
        check.showErrorMessage = True
        check.error = "请从列表中选择。"
        check.errorTitle = "不在列表中"
        check.add(target)
        detail.add_data_validation(check)
    detail.conditional_formatting.add(f"A{first}:J{range_end}", FormulaRule(formula=[f'$J{first}="待确认"'], fill=fill(PENDING_BG), font=font(9, color=INK)))
    detail.conditional_formatting.add(f"F{first}:F{range_end}", FormulaRule(formula=[f'$G{first}="收入"'], font=font(9, color=INCOME)))
    detail.conditional_formatting.add(f"F{first}:F{range_end}", FormulaRule(formula=[f'$G{first}="退款冲减"'], font=font(9, color=REFUND)))
    detail.conditional_formatting.add(f"F{first}:F{range_end}", FormulaRule(formula=[f'$G{first}="支出"'], font=font(9, color=EXPENSE)))
    detail.conditional_formatting.add(f"J{first}:J{range_end}", FormulaRule(formula=[f'$J{first}="待确认"'], font=font(9, True, PENDING), fill=fill(PENDING_BG)))
    for index, width in enumerate(DETAIL_WIDTHS, 1):
        detail.column_dimensions[get_column_letter(index)].width = width
    detail.page_setup.orientation = "landscape"
    detail.page_setup.paperSize = detail.PAPERSIZE_A4
    detail.page_setup.horizontalCentered = True
    detail.print_options.horizontalCentered = True
    detail.page_margins = PageMargins(left=0.30, right=0.30, top=0.35, bottom=0.30, header=0, footer=0)
    detail.print_title_rows = "1:4"
    detail.print_area = f"A1:J{last}"
    _disable_fit(detail)

    summary = wb.create_sheet("分类汇总", 2)
    summary.sheet_view.showGridLines = False
    summary.sheet_properties.tabColor = INCOME
    paint(summary, 40, 10, PAGE)

    def sm_fill(r1, c1, r2, c2, color, fnt=None, val=None, fmt_code=None, align="left"):
        if r2 > r1 or c2 > c1:
            summary.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
        for row in range(r1, r2 + 1):
            for col in range(c1, c2 + 1):
                summary.cell(row, col).fill = fill(color)
                summary.cell(row, col).border = NO_BORDER
        cell = summary.cell(r1, c1)
        if val is not None:
            cell.value = val
        if fnt:
            cell.font = fnt
        if fmt_code:
            cell.number_format = fmt_code
        cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
        return cell

    sm_fill(1, 1, 1, 8, PAGE, font(16, True), "分类汇总")
    summary.row_dimensions[1].height = 24
    sm_fill(2, 1, 2, 8, PAGE, font(9, color=MUTED), "公式引用「明细」。改分类后请让 WPS / Excel 重新计算。上月金额由技能写入。请不要改表名。")
    summary.row_dimensions[2].height = 18
    summary.row_dimensions[3].height = 8
    previous_header = (view.previous_label or "上月") + "金额（元）"
    for index, header in enumerate(["", "分类", "类型", "本月金额（元）", "分布", "占净支出", previous_header, "比上月（元）"], 1):
        cell = summary.cell(4, index, header)
        cell.font = font(8, True, "FFFFFF")
        cell.fill = fill(HEADER)
        cell.alignment = Alignment(horizontal="center" if index >= 3 else "left", vertical="center")
    summary.row_dimensions[4].height = 18
    present = {name for name, _amount in exp_items}
    ordered_names = [name for name, _amount in exp_items]
    ordered_names += [name for name in EXPENSE_NAMES if name not in present]
    ordered_names += list(INCOME_NAMES)
    for offset, name in enumerate(ordered_names):
        row = 5 + offset
        flow = "收入" if kind(name) == "income" else "支出"
        bg = PAPER if offset % 2 == 0 else CHIP
        summary.cell(row, 1, emoji(name)).font = font(12)
        summary.cell(row, 1).alignment = Alignment(horizontal="center", vertical="center")
        summary.cell(row, 2, name).font = font(9)
        summary.cell(row, 3, flow).font = font(9, color=INCOME if flow == "收入" else EXPENSE)
        summary.cell(row, 3).alignment = Alignment(horizontal="center")
        amount_cell = summary.cell(row, 4, f'=SUMIFS(明细!F:F,明细!D:D,B{row},明细!J:J,"已确认")')
        amount_cell.number_format = "#,##0.00"
        amount_cell.font = font(9)
        bar = summary.cell(row, 5, f"=D{row}")
        bar.number_format = "#,##0.00"
        bar.font = font(1, color=bg)
        if flow == "支出":
            share = summary.cell(row, 6, f'=IF(SUMIF(C:C,"支出",D:D)=0,0,D{row}/SUMIF(C:C,"支出",D:D))')
            share.number_format = "0.0%"
        else:
            share = summary.cell(row, 6, "—")
            share.alignment = Alignment(horizontal="center")
        share.font = font(9, color=MUTED)
        before = summary.cell(row, 7, float(view.previous_categories.get(name, Decimal("0.00"))))
        before.number_format = "#,##0.00"
        before.font = font(9)
        diff = summary.cell(row, 8, f"=D{row}-G{row}")
        diff.number_format = "#,##0.00"
        diff.font = font(9)
        for col in range(1, 9):
            summary.cell(row, col).fill = fill(bg)
            summary.cell(row, col).border = THIN
        summary.row_dimensions[row].height = 18
    end = 4 + len(ordered_names)
    last_expense_row = 4 + sum(1 for name in ordered_names if kind(name) != "income")
    summary.conditional_formatting.add(
        f"E5:E{last_expense_row}",
        DataBarRule(start_type="num", start_value=0, end_type="max", color=EXPENSE, showValue=False, minLength=0, maxLength=100),
    )
    sm_fill(end + 2, 1, end + 2, 3, PAGE, font(10, True), "已确认收入合计")
    summary.cell(end + 2, 4, '=SUMIF(C:C,"收入",D:D)').number_format = "#,##0.00"
    summary.cell(end + 2, 4).font = font(10, True, INCOME)
    sm_fill(end + 3, 1, end + 3, 3, PAGE, font(10, True), "已确认净支出合计")
    summary.cell(end + 3, 4, '=SUMIF(C:C,"支出",D:D)').number_format = "#,##0.00"
    summary.cell(end + 3, 4).font = font(10, True, EXPENSE)
    sm_fill(end + 4, 1, end + 4, 3, SURPLUS_BG, font(10, True, SURPLUS), "结余")
    summary.cell(end + 4, 4, f"=D{end + 2}-D{end + 3}").number_format = "#,##0.00"
    summary.cell(end + 4, 4).font = font(10, True, SURPLUS)
    summary.cell(end + 4, 4).fill = fill(SURPLUS_BG)
    sm_fill(end + 6, 1, end + 6, 3, PENDING_BG, font(9, color=PENDING), "待确认金额（未计入上方合计）")
    summary.cell(end + 6, 4, '=SUMIF(明细!J:J,"待确认",明细!F:F)').number_format = "#,##0.00"
    summary.cell(end + 6, 4).font = font(9, color=PENDING)
    summary.cell(end + 6, 4).fill = fill(PENDING_BG)
    for index, width in enumerate([5, 14, 10, 16, 14, 12, 16, 14], 1):
        summary.column_dimensions[get_column_letter(index)].width = width
    summary.freeze_panes = "A5"
    summary.page_setup.orientation = "landscape"
    summary.page_setup.paperSize = summary.PAPERSIZE_A4
    summary.page_setup.horizontalCentered = True
    summary.print_options.horizontalCentered = True
    summary.page_margins = PageMargins(left=0.4, right=0.4, top=0.4, bottom=0.35, header=0, footer=0)
    summary.print_area = f"A1:H{end + 6}"
    _disable_fit(summary)
    cum = _build_cumulative_sheet(wb, view, hist)
    if highlights is None:
        from highlights import compute_highlights
        highlights = compute_highlights(view, hist)
    looks = _build_highlights_sheet(wb, view, highlights)
    wb._sheets = [ws, detail, summary, cum, looks, cats, hs, meta]
    return wb


def _build_cumulative_sheet(wb: Workbook, view: MonthView, hist: list[MonthView]):
    cum = wb.create_sheet("累计", 3)
    cum.sheet_view.showGridLines = False
    cum.sheet_properties.tabColor = SURPLUS

    def c_fill(r1, c1, r2, c2, bg_color, fnt=None, val=None, fmt_code=None, align="left"):
        if r2 > r1 or c2 > c1:
            cum.merge_cells(start_row=r1, start_column=c1, end_row=r2, end_column=c2)
        for row in range(r1, r2 + 1):
            for col in range(c1, c2 + 1):
                cum.cell(row, col).fill = fill(bg_color)
                cum.cell(row, col).border = NO_BORDER
        cell = cum.cell(r1, c1)
        if val is not None:
            cell.value = val
        if fnt:
            cell.font = fnt
        if fmt_code:
            cell.number_format = fmt_code
        cell.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
        return cell

    if len(hist) <= 1:
        paint(cum, 12, 10, PAGE)
        for col, width in {1: 2.0, 2: 14, 3: 14, 4: 14, 5: 14, 6: 14, 7: 14, 8: 2.0}.items():
            cum.column_dimensions[get_column_letter(col)].width = width
        cum.row_dimensions[1].height = 10
        c_fill(2, 2, 2, 7, PAGE, font(10, color=MUTED), "跨月累计")
        cum.row_dimensions[2].height = 16
        c_fill(3, 2, 3, 7, PAGE, font(22, True, INK), f"{view.year} 年累计")
        cum.row_dimensions[3].height = 30
        cum.row_dimensions[4].height = 8
        c_fill(5, 2, 5, 7, PAPER, font(11, color=MUTED), "  从下个月起，这里会显示每月变化")
        cum.row_dimensions[5].height = 32
        cum.freeze_panes = "A4"
        cum.page_setup.orientation = "landscape"
        cum.page_setup.paperSize = cum.PAPERSIZE_A4
        cum.page_setup.horizontalCentered = True
        cum.print_options.horizontalCentered = True
        cum.page_margins = PageMargins(left=0.35, right=0.35, top=0.35, bottom=0.30, header=0, footer=0)
        cum.print_area = "A1:H7"
        _disable_fit(cum)
        return cum

    year_hist = [m for m in hist if m.year == view.year] or [view]
    ytd_income = sum((m.income for m in year_hist), Decimal("0.00"))
    ytd_expense = sum((m.expense for m in year_hist), Decimal("0.00"))
    ytd_surplus = ytd_income - ytd_expense
    ytd_months = len(year_hist)

    tot_col = 4 + len(hist)
    max_content_col = max(12, tot_col)
    paint(cum, max(60, 42 + len(hist)), max_content_col + 2, PAGE)

    cum.column_dimensions["A"].width = 2.0
    cum.column_dimensions["B"].width = 11.5
    cum.column_dimensions["C"].width = 13.0
    for col in range(4, max_content_col + 1):
        cum.column_dimensions[get_column_letter(col)].width = 12.0 if col <= 7 else 11.0
    cum.column_dimensions[get_column_letter(max_content_col + 1)].width = 2.0

    # Header (rows 1-4, repeated as sheet-local print titles)
    cum.row_dimensions[1].height = 10
    c_fill(2, 2, 2, max_content_col, PAGE, font(10, color=MUTED), "跨月累计")
    cum.row_dimensions[2].height = 16
    c_fill(3, 2, 3, max_content_col, PAGE, font(22, True, INK), f"{view.year} 年累计")
    cum.row_dimensions[3].height = 30
    subtitle = f"已整理 {len(hist)} 个月（{hist[0].month} 至 {hist[-1].month}）。本页由程序按各月已确认数据自动汇总，请勿直接修改。"
    c_fill(4, 2, 4, max_content_col, PAGE, font(9, color=MUTED), subtitle)
    cum.row_dimensions[4].height = 18
    cum.row_dimensions[5].height = 8

    # 4 KPI cards (rows 6-9)
    month_hint = f"累计共 {len(hist)} 个月" if len(hist) != ytd_months else f"{year_hist[0].month_number}–{year_hist[-1].month_number} 月"
    kpi_cards = [
        (2, 4, "今年收入合计（元）", float(ytd_income), "#,##0.00", INCOME, INCOME_BG, f"{view.year} 年已确认收入"),
        (5, 7, "今年净支出合计（元）", float(ytd_expense), "#,##0.00", EXPENSE, EXPENSE_BG, f"{view.year} 年已确认净支出"),
        (8, 10, "今年结余合计（元）", float(ytd_surplus), "#,##0.00", SURPLUS, SURPLUS_BG, "不含待确认金额"),
        (11, 12, "已整理月数", ytd_months, '0" 个月"', PENDING, PENDING_BG, month_hint),
    ]
    for c1, c2, label, val, num_fmt, fg, bg, hint in kpi_cards:
        c_fill(6, c1, 6, c2, bg)
        c_fill(7, c1, 7, c2, bg, font(9, color=fg), "  " + label)
        c_fill(8, c1, 8, c2, bg, font(18, True, fg), val, num_fmt)
        cum.cell(8, c1).alignment = Alignment(horizontal="left", vertical="center", indent=1)
        c_fill(9, c1, 9, c2, bg, font(8, color=MUTED), "  " + hint)
    cum.row_dimensions[6].height = 8
    cum.row_dimensions[7].height = 15
    cum.row_dimensions[8].height = 24
    cum.row_dimensions[9].height = 16
    cum.row_dimensions[10].height = 10

    # Section 1: Monthly table (cols B-F) + Native chart (cols H-L)
    c_fill(11, 2, 11, 6, PAGE, font(13, True, INK), "各月收支变化")
    c_fill(11, 8, 11, 12, PAGE, font(13, True, INK), "收入与净支出走势")
    cum.row_dimensions[11].height = 20

    m_headers = ["月份", "收入（元）", "净支出（元）", "结余（元）", "待确认笔数"]
    for idx, text in enumerate(m_headers, 2):
        cell = cum.cell(12, idx, text)
        cell.font = font(9, True, "FFFFFF")
        cell.fill = fill(HEADER)
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = THIN
    cum.row_dimensions[12].height = 20

    m_first = 13
    for offset, mv in enumerate(hist):
        row = m_first + offset
        bg = PAPER if offset % 2 == 0 else CHIP
        row_vals = [
            (mv.month, None, INK, "center"),
            (float(mv.income), "#,##0.00", INCOME, "right"),
            (float(mv.expense), "#,##0.00", EXPENSE, "right"),
            (float(mv.surplus), "#,##0.00", SURPLUS, "right"),
            (len(mv.pending), "0", PENDING if mv.pending else MUTED, "right"),
        ]
        for col_idx, (val, num_fmt, fg, align) in enumerate(row_vals, 2):
            cell = cum.cell(row, col_idx, val)
            cell.font = font(9, color=fg)
            cell.fill = fill(bg)
            cell.border = THIN
            cell.alignment = Alignment(horizontal=align, vertical="center")
            if num_fmt:
                cell.number_format = num_fmt
        cum.row_dimensions[row].height = 19
    m_last = m_first + len(hist) - 1

    m_total_row = m_last + 1
    tot_income_all = sum((m.income for m in hist), Decimal("0.00"))
    tot_expense_all = sum((m.expense for m in hist), Decimal("0.00"))
    tot_surplus_all = tot_income_all - tot_expense_all
    tot_pending_all = sum(len(m.pending) for m in hist)
    total_vals = [
        ("合计", None, INK, "center"),
        (float(tot_income_all), "#,##0.00", INCOME, "right"),
        (float(tot_expense_all), "#,##0.00", EXPENSE, "right"),
        (float(tot_surplus_all), "#,##0.00", SURPLUS, "right"),
        (tot_pending_all, "0", PENDING if tot_pending_all else MUTED, "right"),
    ]
    for col_idx, (val, num_fmt, fg, align) in enumerate(total_vals, 2):
        cell = cum.cell(m_total_row, col_idx, val)
        cell.font = font(9, True, fg)
        cell.fill = fill(SURPLUS_BG)
        cell.border = THIN
        cell.alignment = Alignment(horizontal=align, vertical="center")
        if num_fmt:
            cell.number_format = num_fmt
    cum.row_dimensions[m_total_row].height = 20

    # Native clustered column chart of 收入 / 净支出 by month
    trend = BarChart()
    trend.type = "col"
    trend.style = 10
    trend.title = None
    trend.y_axis.title = None
    trend.y_axis.majorGridlines = None
    trend.legend = Legend()
    trend.legend.position = "b"
    trend.add_data(Reference(cum, min_col=3, min_row=12, max_col=4, max_row=m_last), titles_from_data=True)
    trend.set_categories(Reference(cum, min_col=2, min_row=m_first, max_row=m_last))
    trend.gapWidth = 70
    month_labels = [m.month for m in hist]
    trend.series[0].cat = _str_cats(f"'累计'!$B${m_first}:$B${m_last}", month_labels)
    trend.series[0].val = _num_vals(f"'累计'!$C${m_first}:$C${m_last}", [float(m.income) for m in hist])
    trend.series[0].graphicalProperties = GraphicalProperties(solidFill=INCOME, ln=LineProperties(noFill=True))
    trend.series[0].tx = SeriesLabel(v="收入")
    trend.series[1].cat = _str_cats(f"'累计'!$B${m_first}:$B${m_last}", month_labels)
    trend.series[1].val = _num_vals(f"'累计'!$D${m_first}:$D${m_last}", [float(m.expense) for m in hist])
    trend.series[1].graphicalProperties = GraphicalProperties(solidFill=EXPENSE, ln=LineProperties(noFill=True))
    trend.series[1].tx = SeriesLabel(v="净支出")
    trend.x_axis.tickLblSkip = 1
    trend.graphical_properties = no_line()
    # Keep the chart only as tall as the monthly table (plus a short minimum),
    # so the category table can stay on the same landscape page when history is short.
    chart_bottom = max(m_total_row, 17)
    trend.anchor = TwoCellAnchor(
        editAs="twoCell",
        _from=AnchorMarker(col=7, colOff=0, row=11, rowOff=0),
        to=AnchorMarker(col=12, colOff=0, row=chart_bottom, rowOff=0),
    )
    cum.add_chart(trend)
    for r in range(m_total_row + 1, chart_bottom + 1):
        if cum.row_dimensions[r].height is None:
            cum.row_dimensions[r].height = 16

    # Section 2: Category-by-month table (expense categories with emoji + months + 合计)
    cat_start = chart_bottom + 1
    c_fill(cat_start, 2, cat_start, max_content_col, PAGE, font(13, True, INK), "各月分类支出（元）")
    cum.row_dimensions[cat_start].height = 20

    cat_hdr_row = cat_start + 1
    cat_headers = ["", "分类"] + [m.month for m in hist] + ["合计"]
    for idx, text in enumerate(cat_headers, 2):
        cell = cum.cell(cat_hdr_row, idx, text)
        cell.font = font(9, True, "FFFFFF")
        cell.fill = fill(HEADER)
        cell.alignment = Alignment(horizontal="center" if idx != 3 else "left", vertical="center")
        cell.border = THIN
    cum.row_dimensions[cat_hdr_row].height = 20

    month_exp_maps = [dict(m.expense_categories()) for m in hist]
    cat_rows_data = []
    for order_idx, name in enumerate(EXPENSE_NAMES):
        per_month = [emap.get(name, Decimal("0.00")) for emap in month_exp_maps]
        cat_total = sum(per_month, Decimal("0.00"))
        cat_rows_data.append((name, per_month, cat_total, order_idx))
    cat_rows_data.sort(key=lambda item: (-item[2], item[3]))

    cat_first = cat_hdr_row + 1
    for offset, (name, per_month, cat_total, _order) in enumerate(cat_rows_data):
        row = cat_first + offset
        bg = PAPER if offset % 2 == 0 else CHIP
        icon_cell = cum.cell(row, 2, emoji(name))
        icon_cell.font = font(12)
        icon_cell.fill = fill(bg)
        icon_cell.border = THIN
        icon_cell.alignment = Alignment(horizontal="center", vertical="center")

        name_cell = cum.cell(row, 3, name)
        name_cell.font = font(9, color=INK)
        name_cell.fill = fill(bg)
        name_cell.border = THIN
        name_cell.alignment = Alignment(horizontal="left", vertical="center")

        for m_offset, val in enumerate(per_month):
            cell = cum.cell(row, 4 + m_offset, float(val))
            cell.font = font(9, color=INK if val != 0 else MUTED)
            cell.fill = fill(bg)
            cell.border = THIN
            cell.number_format = "#,##0.00"
            cell.alignment = Alignment(horizontal="right", vertical="center")

        sum_cell = cum.cell(row, tot_col, float(cat_total))
        sum_cell.font = font(9, True, INK)
        sum_cell.fill = fill(bg)
        sum_cell.border = THIN
        sum_cell.number_format = "#,##0.00"
        sum_cell.alignment = Alignment(horizontal="right", vertical="center")
        cum.row_dimensions[row].height = 18

    cat_last = cat_first + len(cat_rows_data) - 1
    cat_total_row = cat_last + 1
    cum.cell(cat_total_row, 2, "").fill = fill(EXPENSE_BG)
    cum.cell(cat_total_row, 2).border = THIN
    lbl_cell = cum.cell(cat_total_row, 3, "合计")
    lbl_cell.font = font(9, True, EXPENSE)
    lbl_cell.fill = fill(EXPENSE_BG)
    lbl_cell.border = THIN
    lbl_cell.alignment = Alignment(horizontal="left", vertical="center")
    for m_offset, mv in enumerate(hist):
        cell = cum.cell(cat_total_row, 4 + m_offset, float(mv.expense))
        cell.font = font(9, True, EXPENSE)
        cell.fill = fill(EXPENSE_BG)
        cell.border = THIN
        cell.number_format = "#,##0.00"
        cell.alignment = Alignment(horizontal="right", vertical="center")
    grand_cell = cum.cell(cat_total_row, tot_col, float(tot_expense_all))
    grand_cell.font = font(9, True, EXPENSE)
    grand_cell.fill = fill(EXPENSE_BG)
    grand_cell.border = THIN
    grand_cell.number_format = "#,##0.00"
    grand_cell.alignment = Alignment(horizontal="right", vertical="center")
    cum.row_dimensions[cat_total_row].height = 20

    tot_letter = get_column_letter(tot_col)
    cum.conditional_formatting.add(
        f"{tot_letter}{cat_first}:{tot_letter}{cat_last}",
        DataBarRule(start_type="num", start_value=0, end_type="max", color=EXPENSE, showValue=True, minLength=0, maxLength=100),
    )

    cum.freeze_panes = "A5"
    cum.print_title_rows = "1:4"
    cum.page_setup.orientation = "landscape"
    cum.page_setup.paperSize = cum.PAPERSIZE_A4
    cum.page_setup.horizontalCentered = True
    cum.print_options.horizontalCentered = True
    cum.page_margins = PageMargins(left=0.35, right=0.35, top=0.35, bottom=0.30, header=0, footer=0)
    cum.print_area = f"A1:{get_column_letter(max_content_col + 1)}{cat_total_row + 1}"
    _disable_fit(cum)
    _fit_cumulative_to_pages(cum, cat_start)
    return cum


def _build_highlights_sheet(wb: Workbook, view: MonthView, highlights: dict):
    """「消费洞察」: plain facts computed by the program, never read back."""
    from highlights import FIXED_TITLE, HIGHLIGHTS_TITLE, TRAITS_TITLE

    sheet = wb.create_sheet(HIGHLIGHTS_TITLE, 4)
    sheet.sheet_view.showGridLines = False
    sheet.sheet_properties.tabColor = PENDING
    paint(sheet, 80, 9, PAGE)
    widths = [12, 12, 12, 12, 12, 12, 12, 2, 2]
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width

    def band(row, text, size=11, bold=True, color=INK, bg=PAGE, height=20):
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        cell = sheet.cell(row, 1, text)
        cell.font = font(size, bold, color)
        cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
        for col in range(1, 8):
            sheet.cell(row, col).fill = fill(bg)
        sheet.row_dimensions[row].height = height

    def header(row, labels, spans):
        col = 1
        for label, span in zip(labels, spans):
            if span > 1:
                sheet.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + span - 1)
            cell = sheet.cell(row, col, label)
            cell.font = font(8, True, "FFFFFF")
            cell.alignment = Alignment(horizontal="left" if col == 1 else "center", vertical="center")
            for c in range(col, col + span):
                sheet.cell(row, c).fill = fill(HEADER)
            col += span
        sheet.row_dimensions[row].height = 18

    def line(row, values, spans, *, bg, money_cols=(), bold=False, color=INK):
        col = 1
        for index, (value, span) in enumerate(zip(values, spans)):
            if span > 1:
                sheet.merge_cells(start_row=row, start_column=col, end_row=row, end_column=col + span - 1)
            cell = sheet.cell(row, col, value)
            cell.font = font(9, bold, color)
            if index in money_cols:
                cell.number_format = "#,##0.00"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            elif isinstance(value, int):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
            for c in range(col, col + span):
                sheet.cell(row, c).fill = fill(bg)
                sheet.cell(row, c).border = THIN
            col += span
        sheet.row_dimensions[row].height = 18

    band(1, HIGHLIGHTS_TITLE, 16, height=26)
    band(2, "下面都由程序按已确认的交易算出，待确认的没有算进来。固定扣款是按名称和历史月份推测的，请自己看一眼。这一页改了不会被读回。",
         9, False, MUTED, height=30)
    row = 4

    band(row, TRAITS_TITLE)
    row += 1
    traits = highlights.get("traits") or []
    if traits:
        for offset, item in enumerate(traits):
            line(row, [item["label"], item["detail"]], [2, 5], bg=PAPER if offset % 2 == 0 else CHIP, bold=False)
            sheet.cell(row, 1).font = font(9, True, INK)
            row += 1
    else:
        line(row, ["这个月还没有已确认的支出。"], [7], bg=PAPER)
        row += 1
    row += 1

    band(row, FIXED_TITLE)
    row += 1
    header(row, ["对方", "分类", "每月（元）", "一年约（元）", "为什么列出来"], [2, 1, 1, 1, 2])
    row += 1
    fixed = highlights.get("fixed_charges") or []
    if fixed:
        for offset, item in enumerate(fixed):
            line(row, [item["merchant"], item["category"], float(item["monthly"]), float(item["yearly"]), item["reason"]],
                 [2, 1, 1, 1, 2], bg=PAPER if offset % 2 == 0 else CHIP, money_cols=(2, 3))
            row += 1
        line(row, ["合计", "", float(highlights["fixed_monthly_total"]), float(highlights["fixed_yearly_total"]), ""],
             [2, 1, 1, 1, 2], bg=PENDING_BG, money_cols=(2, 3), bold=True, color=PENDING)
        row += 1
    else:
        line(row, ["这个月没有找到。"], [7], bg=PAPER)
        row += 1
    row += 1

    tops = highlights.get("top_merchants") or {}
    for title, key in (("花得最多的商户（按金额）", "by_amount"), ("去得最多的商户（按次数，2 次以上）", "by_count")):
        band(row, title)
        row += 1
        header(row, ["对方", "分类", "金额（元）", "笔数"], [3, 2, 1, 1])
        row += 1
        items = tops.get(key) or []
        if items:
            for offset, item in enumerate(items):
                line(row, [item["merchant"], item["category"], float(item["amount"]), item["count"]],
                     [3, 2, 1, 1], bg=PAPER if offset % 2 == 0 else CHIP, money_cols=(2,))
                row += 1
        else:
            line(row, ["这个月没有。"], [7], bg=PAPER)
            row += 1
        row += 1

    split = highlights.get("week_split") or {}
    band(row, "工作日和周末（不算居住）")
    row += 1
    header(row, ["", "天数", "合计（元）", "日均（元）"], [3, 2, 1, 1])
    row += 1
    for offset, (label, days, total, daily) in enumerate((
        ("工作日（周一到周五）", split.get("weekday_days", 0), split.get("weekday_total", "0"), split.get("weekday_daily", "0")),
        ("周末（周六、周日）", split.get("weekend_days", 0), split.get("weekend_total", "0"), split.get("weekend_daily", "0")),
    )):
        line(row, [label, days, float(total), float(daily)], [3, 2, 1, 1], bg=PAPER if offset % 2 == 0 else CHIP, money_cols=(2, 3))
        row += 1
    row += 1

    sheet.row_breaks.append(Break(id=row - 1))
    band(row, "每天花了多少（不算居住，颜色越深花得越多）")
    row += 1
    for index, name in enumerate(("一", "二", "三", "四", "五", "六", "日"), 1):
        cell = sheet.cell(row, index, "周" + name)
        cell.font = font(8, True, "FFFFFF")
        cell.fill = fill(HEADER)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    sheet.row_dimensions[row].height = 18
    row += 1
    daily = highlights.get("daily") or {}
    days = sorted(daily)
    first_amount_row = None
    last_amount_row = row
    if days:
        start_col = datetime.strptime(days[0], "%Y-%m-%d").weekday()
        position = start_col
        week_row = row
        for day in days:
            col = position % 7 + 1
            if position and position % 7 == 0:
                week_row += 2
            label_cell = sheet.cell(week_row, col, f"{int(day[5:7])}/{int(day[8:10])}")
            label_cell.font = font(7, color=MUTED)
            label_cell.fill = fill(PAPER)
            label_cell.alignment = Alignment(horizontal="center", vertical="bottom")
            amount_cell = sheet.cell(week_row + 1, col, float(daily[day]))
            amount_cell.number_format = '#,##0;-#,##0;"·"'
            amount_cell.font = font(9, color=INK)
            amount_cell.alignment = Alignment(horizontal="center", vertical="center")
            amount_cell.border = THIN
            if first_amount_row is None:
                first_amount_row = week_row + 1
            last_amount_row = week_row + 1
            position += 1
        for r in range(row, last_amount_row + 1):
            sheet.row_dimensions[r].height = 14 if (r - row) % 2 == 0 else 24
        from openpyxl.formatting.rule import ColorScaleRule
        sheet.conditional_formatting.add(
            f"A{first_amount_row}:G{last_amount_row}",
            ColorScaleRule(start_type="num", start_value=0, start_color="FFFCF7", end_type="max", end_color=EXPENSE),
        )
    end_row = last_amount_row
    sheet.page_setup.orientation = "portrait"
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4
    sheet.print_options.horizontalCentered = True
    sheet.page_margins = PageMargins(left=0.4, right=0.4, top=0.4, bottom=0.35, header=0, footer=0)
    sheet.print_area = f"A1:G{end_row}"
    _disable_fit(sheet)
    return sheet
