#!/usr/bin/env python3
"""China supplier orders: the sheet as a file (Excel, PDF or image).

Run by china_http in its own process:

    venv-imaging/bin/python china_export.py sheet.json out.xlsx xlsx

A pure renderer. It reads one sheet model (china_lib.sheet plus photo_dir),
never the database, so it can only ever print what the page already shows.
It lives in venv-imaging because that is the one environment with Pillow;
the server itself runs on the system Python, which has neither library.

Text in the model includes what the supplier typed, so nothing here is
trusted: every Excel cell is forced to plain text (a note beginning with "="
must not become a formula) and photo names are re-checked before any open().
"""
import io
import json
import os
import re
import sys

from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
_PHOTO_RE = re.compile(r"^[LH]\d+-[A-Za-z0-9_-]{6,16}\.(jpg|png|webp)$")

INK, BODY, MUTED = (25, 25, 24), (63, 63, 60), (119, 118, 111)
RULE, HEAD_BG, WHITE = (150, 148, 141), (244, 244, 242), (255, 255, 255)
RED, RED_BG = (194, 58, 43), (251, 233, 230)
GOLD, GOLD_BG = (122, 84, 22), (247, 241, 230)
GREEN, GREEN_BG = (24, 131, 81), (231, 244, 238)

W, PAD = 1500, 50
PAGE_H = 2121                       # A4 at this width
STATUS = {"sent": "Sent", "shipped": "Shipped", "received": "Received",
          "cancelled": "CANCELLED", "draft": "Draft"}


def font(size, bold=False):
    return ImageFont.truetype(BOLD if bold else FONT, size)


F = {"h1": font(40, True), "meta": font(22), "th": font(18, True), "b": font(22, True),
     "t": font(21), "s": font(18), "q": font(44, True), "sb": font(18, True)}


def cols(her):
    names = ["Type", "No.", "Photo", "Size", "Details", "Qty"]
    widths = [230, 60, 330, 110, 560, 110]
    if her:
        names += ["Unit price $", "Total $"]
        widths = [185, 55, 245, 95, 420, 100, 140, 160]
    return names, widths


def wrap(draw, text, fnt, width):
    out = []
    for para in str(text).split("\n"):
        line = ""
        for word in para.split(" "):
            trial = (line + " " + word).strip()
            if draw.textlength(trial, font=fnt) <= width or not line:
                line = trial
            else:
                out.append(line)
                line = word
        # a single unbroken run wider than the column is cut, never overflowed
        while draw.textlength(line, font=fnt) > width and len(line) > 1:
            cut = len(line)
            while cut > 1 and draw.textlength(line[:cut], font=fnt) > width:
                cut -= 1
            out.append(line[:cut])
            line = line[cut:]
        out.append(line)
    return out


def load_photos(model, names):
    out = []
    for name in names:
        if not _PHOTO_RE.fullmatch(str(name)):
            continue
        try:
            im = Image.open(os.path.join(model["photo_dir"], name))
            im.load()
            out.append(im.convert("RGB"))
        except Exception:
            continue
    return out


def photo_strip(photos, width, big=150, small=104, gap=8):
    """All of a line's photos as one picture that fits the photo column."""
    if not photos:
        return None
    size = big if len(photos) <= 2 and 2 * big + gap <= width else small
    if len(photos) == 1:
        size = min(width, 180)
    per = max(1, (width + gap) // (size + gap))
    rows = (len(photos) + per - 1) // per
    used = min(len(photos), per)
    strip = Image.new("RGB", (used * size + (used - 1) * gap,
                              rows * size + (rows - 1) * gap), WHITE)
    for i, im in enumerate(photos):
        im = im.copy()
        side = min(im.size)
        left, top = (im.width - side) // 2, (im.height - side) // 2
        im = im.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS)
        strip.paste(im, ((i % per) * (size + gap), (i // per) * (size + gap)))
    return strip


def detail_blocks(line, her):
    """[(kind, label, text)] for the details cell, top to bottom."""
    out = [("not" if flag == "not" else "row", label, text)
           for label, text, flag in line["rows"]]
    if line.get("note"):
        out.append(("plain", "", "Note: " + line["note"]))
    change = line.get("change")
    if change:
        out.append(("gold", "", f"Changed in version {change['v']}. " + "; ".join(change["d"])))
    elif (line.get("added") or 1) > 1:
        out.append(("gold", "", f"New in version {line['added']}."))
    if her and line.get("her_note"):
        out.append(("green", "", "Supplier note: " + line["her_note"]))
    return out


def cell_text(draw, x, y, w, h, lines, fnt, fill=INK, lead=1.3, align="c"):
    size = fnt.size * lead
    top = y + (h - size * len(lines)) / 2
    for i, text in enumerate(lines):
        tw = draw.textlength(text, font=fnt)
        tx = x + (w - tw) / 2 if align == "c" else x
        draw.text((tx, top + i * size), text, font=fnt, fill=fill)


def row_strip(model, line, widths, her):
    """One table row as its own image, so a page break can fall between rows."""
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    inner = [w - 24 for w in widths]
    strip = photo_strip(load_photos(model, list(line.get("photos") or []) +
                                    list(line.get("her_photos") or []) if her
                                    else list(line.get("photos") or [])), inner[2])
    blocks, text_h = [], 0
    label_w = 118
    for kind, label, text in detail_blocks(line, her):
        if kind in ("row", "not"):
            lines = ["NOT INCLUDED"] if kind == "not" else wrap(probe, text, F["b"], inner[4] - label_w)
            height = len(lines) * 29 + 4
        else:
            lines = wrap(probe, text, F["s"], inner[4] - 16)
            height = len(lines) * 24 + 14
        blocks.append((kind, label, lines, height))
        text_h += height + 4
    type_lines = wrap(probe, line["type"], F["b"], inner[0])
    height = max(text_h + 26, (strip.height if strip else 0) + 28, len(type_lines) * 29 + 60, 130)
    im = Image.new("RGB", (sum(widths), height), WHITE)
    d = ImageDraw.Draw(im)
    xs = [sum(widths[:i]) for i in range(len(widths) + 1)]
    for x in xs:
        d.line([(min(x, im.width - 1), 0), (min(x, im.width - 1), height)], fill=RULE, width=2)
    d.line([(0, height - 1), (im.width, height - 1)], fill=RULE, width=2)
    # type + our reference
    ty = (height - (len(type_lines) * 29 + 26)) / 2
    for i, text in enumerate(type_lines):
        tw = d.textlength(text, font=F["b"])
        d.text((xs[0] + (widths[0] - tw) / 2, ty + i * 29), text, font=F["b"], fill=INK)
    ref = line.get("ref") or ""
    d.text((xs[0] + (widths[0] - d.textlength(ref, font=F["s"])) / 2,
            ty + len(type_lines) * 29 + 2), ref, font=F["s"], fill=MUTED)
    cell_text(d, xs[1], 0, widths[1], height, [str(line["no"])], F["t"])
    if strip:
        im.paste(strip, (xs[2] + (widths[2] - strip.width) // 2, (height - strip.height) // 2))
    cell_text(d, xs[3], 0, widths[3], height, wrap(d, line.get("size") or "", F["t"], inner[3]), F["t"])
    y = (height - text_h) / 2
    x0 = xs[4] + 12
    for kind, label, lines, block_h in blocks:
        if kind in ("row", "not"):
            d.text((x0, y + 3), label, font=F["s"], fill=MUTED)
            for i, text in enumerate(lines):
                if kind == "not":
                    tw = d.textlength(text, font=F["sb"])
                    d.rounded_rectangle([x0 + label_w - 6, y, x0 + label_w + tw + 6, y + 27],
                                        5, fill=RED_BG)
                    d.text((x0 + label_w, y + 3), text, font=F["sb"], fill=RED)
                else:
                    d.text((x0 + label_w, y + i * 29), text, font=F["b"], fill=INK)
        else:
            fill, bg = {"gold": (GOLD, GOLD_BG), "green": (GREEN, GREEN_BG),
                        "plain": (BODY, None)}[kind]
            if bg:
                d.rounded_rectangle([x0 - 4, y + 2, xs[5] - 10, y + block_h - 2], 6, fill=bg)
            for i, text in enumerate(lines):
                d.text((x0 + 4, y + 7 + i * 24), text, font=F["s"], fill=fill)
        y += block_h + 4
    qty = line.get("her_qty") if her else line["qty"]
    qty_lines = [str(qty)]
    if her and qty != line["qty"]:
        cell_text(d, xs[5], 0, widths[5], height - 30, qty_lines, F["q"])
        cell_text(d, xs[5], height / 2 + 14, widths[5], 30, [f"ordered {line['qty']}"], F["s"], GOLD)
    else:
        cell_text(d, xs[5], 0, widths[5], height, qty_lines, F["q"])
    if her:
        cell_text(d, xs[6], 0, widths[6], height, [line.get("price") or ""], F["t"])
        cell_text(d, xs[7], 0, widths[7], height, [line.get("total") or ""], F["t"])
    return im


def extra_strip(row, widths):
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    type_lines = wrap(probe, row.get("type") or "", F["b"], widths[0] - 24)
    det_lines = wrap(probe, row.get("details") or "", F["t"], widths[4] - 24)
    height = max(len(type_lines) * 29 + 40, len(det_lines) * 28 + 30, 84)
    im = Image.new("RGB", (sum(widths), height), GOLD_BG)
    d = ImageDraw.Draw(im)
    xs = [sum(widths[:i]) for i in range(len(widths) + 1)]
    for x in xs:
        d.line([(min(x, im.width - 1), 0), (min(x, im.width - 1), height)], fill=RULE, width=2)
    d.line([(0, height - 1), (im.width, height - 1)], fill=RULE, width=2)
    cell_text(d, xs[0], 0, widths[0], height, type_lines, F["b"])
    cell_text(d, xs[1], 0, widths[1], height, [str(row["no"])], F["t"])
    cell_text(d, xs[4] + 12, 0, widths[4], height, det_lines, F["t"], align="l")
    cell_text(d, xs[5], 0, widths[5], height, [str(row["qty"]) if row.get("qty") else ""], F["q"])
    cell_text(d, xs[6], 0, widths[6], height, [row.get("price") or ""], F["t"])
    cell_text(d, xs[7], 0, widths[7], height, [row.get("total") or ""], F["t"])
    return im


def bar(widths, cells, height=54, fnt=None, bg=HEAD_BG, fill=MUTED):
    im = Image.new("RGB", (sum(widths), height), bg)
    d = ImageDraw.Draw(im)
    x = 0
    for width, text in zip(widths, cells):
        d.line([(x, 0), (x, height)], fill=RULE, width=2)
        cell_text(d, x, 0, width, height, [text], fnt or F["th"], fill)
        x += width
    d.rectangle([0, 0, im.width - 1, height - 1], outline=RULE, width=2)
    return im


def header(model, her):
    im = Image.new("RGB", (W, 150), WHITE)
    d = ImageDraw.Draw(im)
    d.text((PAD, 36), f"Order {model['code']}", font=F["h1"], fill=INK)
    state = STATUS.get(model["status"], "")
    right = f"Version {model['version']}  ·  {len(model['lines'])} lines  ·  {model['pieces']} pieces"
    d.text((W - PAD - d.textlength(right, font=F["meta"]), 48), right, font=F["meta"], fill=BODY)
    sub = f"From Timelabs Co.  {model.get('date') or ''}.  Ship to our India address."
    if model["status"] == "cancelled":
        sub = "CANCELLED by Timelabs Co. Do not make this order."
    d.text((PAD, 96), sub, font=F["meta"], fill=RED if model["status"] == "cancelled" else MUTED)
    if her and state and model["status"] != "cancelled":
        text = f"Supplier sheet  ·  {state}" + (f"  ·  Tracking {model['tracking']}" if model.get("tracking") else "")
        d.text((W - PAD - d.textlength(text, font=F["meta"]), 96), text[:90], font=F["meta"], fill=MUTED)
    return im


def parts(model):
    her = model.get("view") == "her"
    names, widths = cols(her)
    rows = [row_strip(model, line, widths, her) for line in model["lines"]]
    if her:
        rows += [extra_strip(row, widths) for row in model.get("extra") or []]
        cost = model.get("cost") or ""
        foot = bar([sum(widths[:5]), widths[5], widths[6] + widths[7]],
                   ["Total pieces", str(model["her_pieces"]),
                    f"Product cost  {cost}" if cost else "Product cost"],
                   height=64, fnt=F["b"], fill=INK)
    else:
        foot = bar([sum(widths[:5]), widths[5]], ["Total pieces", str(model["pieces"])],
                   height=64, fnt=F["b"], fill=INK)
    return (header(model, her),
            bar(widths, [n.upper() for n in names], fnt=font(16, True) if her else None),
            rows, foot)


def stack(pieces_, height=None):
    total = sum(p.height for p in pieces_) + PAD
    page = Image.new("RGB", (W, max(total, height or 0)), WHITE)
    y = 0
    for piece in pieces_:
        page.paste(piece, (0 if piece.width == W else PAD, y))
        y += piece.height
    return page


def render_png(model, out):
    head, thead, rows, foot = parts(model)
    stack([head, thead] + rows + [foot]).save(out, "PNG", optimize=True)


def render_pdf(model, out):
    head, thead, rows, foot = parts(model)
    pages, current, used = [], [head, thead], head.height + thead.height
    for row in rows + [foot]:
        if used + row.height > PAGE_H - PAD and len(current) > 2:
            pages.append(stack(current, PAGE_H))
            current, used = [Image.new("RGB", (W, PAD), WHITE), thead], PAD + thead.height
        current.append(row)
        used += row.height
    pages.append(stack(current, PAGE_H))
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=180)


def render_xlsx(model, out):
    from openpyxl import Workbook
    from openpyxl.cell.rich_text import CellRichText, TextBlock
    from openpyxl.cell.text import InlineFont
    from openpyxl.drawing.image import Image as XImage
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    her = model.get("view") == "her"
    names, _ = cols(her)
    wb = Workbook()
    ws = wb.active
    ws.title = model["code"]
    thin = Side(style="thin", color="969490")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    centre = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)

    def put(row, col, value, bold=False, align=centre, fill=None, number=None):
        cell = ws.cell(row=row, column=col)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"            # never a formula, whatever it starts with
        cell.font = Font(bold=bold, size=11)
        cell.alignment = align
        cell.border = box
        if fill:
            cell.fill = PatternFill("solid", fgColor=fill)
        if number:
            cell.number_format = number
        return cell

    def money(text):
        try:
            return float(text) if text else None
        except ValueError:
            return None

    widths = [22, 6, 30, 12, 48, 9] + ([14, 14] if her else [])
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[chr(64 + i)].width = width
    title = f"Order {model['code']}  -  Version {model['version']}  -  {model.get('date') or ''}"
    put(1, 1, title, bold=True, align=left).border = Border()
    ws.cell(row=1, column=1).font = Font(bold=True, size=14)
    note = ("CANCELLED by Timelabs Co. Do not make this order." if model["status"] == "cancelled"
            else "From Timelabs Co. Ship to our India address. Parts marked NOT INCLUDED must be left out.")
    put(2, 1, note, align=left).border = Border()
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(names))
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(names))
    for i, name in enumerate(names, 1):
        put(4, i, name, bold=True, fill="F4F4F2")
    ws.row_dimensions[4].height = 24
    ws.freeze_panes = "A5"
    red = InlineFont(b=True, color="C23A2B")
    bold = InlineFont(b=True)
    r = 5
    for line in model["lines"]:
        put(r, 1, f"{line['type']}\n{line.get('ref') or ''}", bold=True)
        put(r, 2, line["no"])
        put(r, 3, "")
        put(r, 4, line.get("size") or "")
        rich = CellRichText()
        blocks = detail_blocks(line, her)
        for n, (kind, label, text) in enumerate(blocks):
            tail = "\n" if n < len(blocks) - 1 else ""
            if kind == "not":
                rich.append(f"{label}: ")
                rich.append(TextBlock(red, "NOT INCLUDED" + tail))
            elif kind == "row":
                rich.append(f"{label}: ")
                rich.append(TextBlock(bold, text + tail))
            else:
                rich.append(text + tail)
        cell = put(r, 5, "", align=left)
        cell.value = rich
        qty = line.get("her_qty") if her else line["qty"]
        put(r, 6, qty, bold=True)
        if her:
            put(r, 7, money(line.get("price")), number="0.00")
            put(r, 8, money(line.get("total")), number="0.00")
        names_ = list(line.get("photos") or []) + (list(line.get("her_photos") or []) if her else [])
        strip = photo_strip(load_photos(model, names_), 200, big=96, small=64, gap=4)
        height = max(96, 17 * (len(blocks) + 1))
        if strip:
            buf = io.BytesIO()
            strip.save(buf, "PNG")
            buf.seek(0)
            picture = XImage(buf)
            ws.add_image(picture, f"C{r}")
            height = max(height, strip.height * 0.75 + 8)
        ws.row_dimensions[r].height = height
        r += 1
    if her:
        for row in model.get("extra") or []:
            put(r, 1, row.get("type") or "", bold=True, fill="F7F1E6")
            put(r, 2, row["no"], fill="F7F1E6")
            put(r, 3, "", fill="F7F1E6")
            put(r, 4, "", fill="F7F1E6")
            put(r, 5, row.get("details") or "", align=left, fill="F7F1E6")
            put(r, 6, row.get("qty") or "", bold=True, fill="F7F1E6")
            put(r, 7, money(row.get("price")), number="0.00", fill="F7F1E6")
            put(r, 8, money(row.get("total")), number="0.00", fill="F7F1E6")
            ws.row_dimensions[r].height = 30
            r += 1
    for col in range(1, len(names) + 1):
        put(r, col, "", fill="F4F4F2")
    put(r, 5, "Total pieces", bold=True, align=Alignment(horizontal="right", vertical="center"),
        fill="F4F4F2")
    put(r, 6, model["her_pieces"] if her else model["pieces"], bold=True, fill="F4F4F2")
    if her:
        put(r, 7, "Product cost", bold=True, fill="F4F4F2")
        put(r, 8, money(model.get("cost")), bold=True, number="0.00", fill="F4F4F2")
    ws.row_dimensions[r].height = 26
    ws.page_setup.orientation = "portrait"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    if ws.sheet_properties.pageSetUpPr is not None:
        ws.sheet_properties.pageSetUpPr.fitToPage = True
    wb.save(out)


def main(argv):
    src, out, fmt = argv[1:4]
    with open(src) as f:
        model = json.load(f)
    {"png": render_png, "pdf": render_pdf, "xlsx": render_xlsx}[fmt](model, out)


if __name__ == "__main__":
    main(sys.argv)
