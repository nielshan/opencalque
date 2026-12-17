#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lav_formular.py  -  egen udfyldelig PDF-formular i samme udseende som opmålingsskemaerne

Samme skrifttype, farver, tabel, gule udfyldningsfelter og "Side x af y" som skemaerne fra
lav_opmaalingsskema.py, men spørgsmålene står i en lille tekstfil, så den kan bruges til alt andet.

Brug:
    python3 lav_formular.py eksempel_formular.md          (Markdown, anbefalet - se eksempel_formular.md)
    python3 lav_formular.py eksempel_formular.json
    python3 lav_formular.py mit_skema.json --lang sv -o ud/mit_skema.pdf

Markdown-filen er forklaret i eksempel_formular.md. Billeder (PNG, JPG og SVG fra OpenCalque) sættes ind med
![Tekst under billedet](fil.svg){bredde=150}; SVG kræver:  pip install svglib
JSON-filen (UTF-8) har samme muligheder. Se eksempel_formular.json. Felter:
  title        Overskrift på forsiden og i bunden
  subtitle     Linjen under overskriften (projekt, adresse ...)
  answer_label Overskrift på svar-kolonnen (standard \"Svar\")
  help         Liste af linjer under "Sådan gør du" (valgfri)
  header_fields  true/false: felterne "Opmålt af" og "Dato" (standard true)
  rows         Liste af rækker. En række er enten
                 {"section": "Overskrift"}                       en grå overskriftsbånd
                 {"id": "q1", "label": "1", "text": "Spørgsmål", "type": "...", ...}
  type         mm      tal i mm (felt + "mm")              unit kan ændres, fx "unit": "m"
               tal     tal uden enhed (eller med "unit")
               tekst   fri tekst, højere række
               ja_nej  to afkrydsningsfelter Ja / Nej
               valg    afkrydsningsfelter, "options": ["A", "B", ...]
  comment      false fjerner kommentar-kolonnen på rækken (standard true)
  tag_color    farve til nummeret, fx "#0d40bf" (standard blå)

Hvert felt får et fast navn: s_<id> (svar), k_<id> (kommentar), t_<id> (skjult nummer), så de
udfyldte PDF'er kan læses maskinelt. Ved siden af PDF'en skrives <navn>_manifest.json.
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tekster import TEXTS  # noqa: E402
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.colors import Color, HexColor, black
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = A4
MARGIN = 12 * mm
CONTENT_W = PAGE_W - 2 * MARGIN
BLUE = Color(0.05, 0.25, 0.75)
GREY_TXT = Color(0.4, 0.4, 0.4)
FIELD_FILL = Color(1, 1, 0.88)
BAND = Color(0.9, 0.9, 0.9)
ROW_H = {"mm": 10 * mm, "tal": 10 * mm, "tekst": 20 * mm, "ja_nej": 10 * mm, "valg": 10 * mm}
TEXT_SECTION_H = 7 * mm
LANG = "da"


def T(key, **kw):
    s = TEXTS[LANG][key]
    return s.format(**kw) if kw else s


def wrap(c, text, font, size, maxw):
    lines, cur = [], ""
    for w_ in str(text).split():
        test = (cur + " " + w_).strip()
        if c.stringWidth(test, font, size) > maxw and cur:
            lines.append(cur)
            cur = w_
        else:
            cur = test
    lines.append(cur)
    return lines


def text_field(c, name, x, y, w, h, tooltip="", multiline=False, size=11, maxlen=200):
    c.acroForm.textfield(
        name=name, x=x, y=y, width=w, height=h, tooltip=tooltip,
        borderWidth=0, borderColor=None, fillColor=FIELD_FILL, textColor=black,
        fontName="Helvetica", fontSize=size, maxlen=maxlen,
        fieldFlags="multiline" if multiline else "", forceBorder=False)


def checkbox(c, name, x, y, size, tooltip=""):
    c.acroForm.checkbox(name=name, x=x, y=y, size=size, tooltip=tooltip, buttonStyle="check",
                        borderWidth=0.7, borderColor=Color(0.5, 0.5, 0.5), fillColor=FIELD_FILL,
                        textColor=black, forceBorder=True)


def footer(c, label, page_no, total):
    c.setFont("Helvetica", 8)
    c.setFillColor(GREY_TXT)
    c.drawString(MARGIN, 7 * mm, label)
    c.drawRightString(PAGE_W - MARGIN, 7 * mm, T("page_of", n=page_no, t=total))
    c.setFillColor(black)


# ----------------------------------------------------------------- billeder
_IMG_CACHE = {}


def load_image(path):
    """Returnerer (art, bredde, hoejde i punkter). art er 'svg' eller 'bitmap'."""
    if path in _IMG_CACHE:
        return _IMG_CACHE[path]
    if not os.path.exists(path):
        sys.exit(f"Fejl: billedet findes ikke: {path}")
    if path.lower().endswith(".svg"):
        try:
            from svglib.svglib import svg2rlg
        except ImportError:
            sys.exit("Fejl: SVG kræver svglib. Skriv:  pip install svglib")
        d = svg2rlg(path)
        if d is None:
            sys.exit(f"Fejl: kunne ikke læse SVG-filen {path}")
        res = ("svg", d, d.width, d.height)
    else:
        from reportlab.lib.utils import ImageReader
        ir = ImageReader(path)
        w, h = ir.getSize()
        res = ("bitmap", ir, w, h)
    _IMG_CACHE[path] = res
    return res


FRACTIONS = {"hel": 1.0, "1/1": 1.0, "halv": 0.5, "1/2": 0.5, "tredjedel": 1 / 3, "1/3": 1 / 3,
             "to-tredjedele": 2 / 3, "2/3": 2 / 3, "kvart": 0.25, "1/4": 0.25, "fjerdedel": 0.25}
GAP = 3 * mm


def as_group(r):
    """En billedrække er en liste af billeder, der står ved siden af hinanden."""
    if "images" in r:
        return r["images"]
    return [dict(r)]


def img_frac(im):
    if im.get("frac"):
        return float(im["frac"])
    if im.get("width_mm"):
        return min(1.0, im["width_mm"] * mm / CONTENT_W)
    return 1.0


def group_slots(r):
    """For hvert billede: (x-forskydning fra venstre kant, pladsens bredde i punkter)."""
    ims = as_group(r)
    fr = [img_frac(im) for im in ims]
    total = sum(fr)
    avail = CONTENT_W - GAP * (len(ims) - 1)
    widths = [min(f, 1.0) * avail / max(total, 1.0) if total > 1.0 else f * CONTENT_W - (GAP if len(ims) > 1 else 0) for f in fr]
    used = sum(widths) + GAP * (len(ims) - 1)
    x = (CONTENT_W - used) / 2
    out = []
    for w in widths:
        out.append((x, w))
        x += w + GAP
    return out


def image_size(im, slot_w):
    _, _, w, h = load_image(im["image"])
    maxh = im.get("max_height_mm", 110) * mm
    k = min(slot_w / w, maxh / h)
    return w * k, h * k


def image_row_height(r):
    ims, slots = as_group(r), group_slots(r)
    hh = max(image_size(im, sw)[1] for im, (_, sw) in zip(ims, slots))
    return hh + 4 * mm + (6 * mm if any(im.get("caption") for im in ims) else 0)


def draw_image_row(c, r, y, h):
    ims, slots = as_group(r), group_slots(r)
    has_cap = any(im.get("caption") for im in ims)
    top = y + h - 2 * mm
    for im, (dx, sw) in zip(ims, slots):
        kind, obj, w0, h0 = load_image(im["image"])
        w, hh = image_size(im, sw)
        x = MARGIN + dx + (sw - w) / 2
        yy = top - hh
        if kind == "svg":
            from reportlab.graphics import renderPDF
            import copy
            d = copy.deepcopy(obj)
            d.scale(w / w0, hh / h0)
            d.width, d.height = w, hh
            renderPDF.draw(d, c, x, yy)
        else:
            c.drawImage(obj, x, yy, width=w, height=hh, preserveAspectRatio=True, mask="auto")
        if im.get("caption"):
            c.setFont("Helvetica", 8)
            c.setFillColor(GREY_TXT)
            c.drawCentredString(MARGIN + dx + sw / 2, y + 1.6 * mm, fit_caption(c, im["caption"], sw))
            c.setFillColor(black)


def fit_caption(c, text, maxw):
    while text and c.stringWidth(text, "Helvetica", 8) > maxw:
        text = text[:-2]
    return text


# ------------------------------------------------------------------ markdown
TYPE_WORDS = {"mm": "mm", "tal": "tal", "tekst": "tekst", "ja/nej": "ja_nej", "ja_nej": "ja_nej",
              "janej": "ja_nej", "valg": "valg"}


def parse_options(inner):
    """Indholdet af [...] -> felter til rækken."""
    opts = {}
    if ":" in inner and inner.split(":", 1)[0].strip().lower() == "valg":
        head, tail = "valg", inner.split(":", 1)[1]
        parts = [x.strip() for x in tail.split("|")]
        extras = []
        # sidste del kan indeholde ekstra ord efter et semikolon
        if parts and ";" in parts[-1]:
            parts[-1], rest = parts[-1].split(";", 1)
            extras = rest.split()
            parts[-1] = parts[-1].strip()
        opts["type"] = "valg"
        opts["options"] = [x for x in parts if x]
        tokens = extras
    else:
        tokens = inner.replace(";", " ").split()
        if tokens and tokens[0].lower() in TYPE_WORDS:
            opts["type"] = TYPE_WORDS[tokens[0].lower()]
            tokens = tokens[1:]
        else:
            opts["type"] = "mm"
    for tok in tokens:
        low = tok.lower()
        if tok.startswith("#") and len(tok) > 1:
            opts["id"] = re.sub(r"[^A-Za-z0-9_]+", "_", tok[1:])
        elif low in ("ingen-kommentar", "uden-kommentar", "nocomment"):
            opts["comment"] = False
        elif low.startswith(("hoejde=", "højde=", "hoeyde=")):
            opts["height_mm"] = float(tok.split("=", 1)[1])
        elif opts.get("type") in ("mm", "tal") and "unit" not in opts and re.fullmatch(r"[A-Za-zµ°%²³/]+", tok):
            opts["unit"] = tok
        elif tok.lower().startswith("farve="):
            opts["tag_color"] = tok.split("=", 1)[1]
        else:
            sys.exit(f"Fejl: forstår ikke '{tok}' i [{inner}]")
    if opts.get("type") == "tal" and "unit" not in opts:
        opts["unit"] = ""
    return opts


def parse_markdown(path):
    base = os.path.dirname(os.path.abspath(path))
    with open(path, encoding="utf-8") as f:
        text = re.sub(r"<!--.*?-->", "", f.read(), flags=re.S)
    spec = dict(title="Formular", rows=[], help=[])
    subtitle_set = False
    n = 0
    used = set()
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            if len(m.group(1)) == 1 and spec["title"] == "Formular" and not spec["rows"]:
                spec["title"] = m.group(2).strip()
            else:
                spec["rows"].append(dict(section=m.group(2).strip()))
            continue
        m = re.match(r"^!\[(.*?)\]\((.*?)\)\s*(\{(.*?)\})?\s*$", line.strip())
        if m:
            r = dict(image=os.path.join(base, m.group(2).strip()), caption=m.group(1).strip())
            for tok in (m.group(4) or "").replace(",", " ").split():
                k, _, v = tok.partition("=")
                if k in ("bredde", "width"):
                    if v.lower() in FRACTIONS:
                        r["frac"] = FRACTIONS[v.lower()]
                    else:
                        try:
                            r["width_mm"] = float(v)
                        except ValueError:
                            sys.exit(f"Fejl: bredde '{v}' ved billedet {m.group(2)}. Brug hel, halv, tredjedel, 1/4 eller et tal i mm.")
                elif k in ("hoejde", "højde", "height"):
                    r["max_height_mm"] = float(v)
                else:
                    sys.exit(f"Fejl: forstår ikke '{tok}' ved billedet {m.group(2)}")
            last = spec["rows"][-1] if spec["rows"] else None
            if last and "images" in last and sum(img_frac(i) for i in last["images"]) + img_frac(r) <= 1.0001 \
                    and (r.get("frac") or r.get("width_mm")):
                last["images"].append(r)
            else:
                spec["rows"].append(dict(images=[r]))
            continue
        m = re.match(r"^\s*(?:(\d+)[.)]|[-*])\s+(.*)$", line)
        if m:
            n += 1
            body = m.group(2).strip()
            opts = {}
            mb = re.search(r"\[([^\]]*)\]\s*$", body)
            if mb:
                opts = parse_options(mb.group(1))
                body = body[:mb.start()].strip()
            else:
                opts = {"type": "mm"}
            rid = opts.pop("id", f"q{n}")
            if rid in used:
                sys.exit(f"Fejl: id '{rid}' bruges to gange")
            used.add(rid)
            label = m.group(1) or str(n)
            spec["rows"].append(dict(id=rid, label=label, text=body, **opts))
            continue
        # almindelig tekst: første linje = undertitel, resten = vejledning
        if spec["rows"]:
            sys.exit(f"Fejl: tekst midt i skemaet, som jeg ikke forstår: '{line.strip()}'. Skriv den før første ## eller som en overskrift.")
        if not subtitle_set:
            spec["subtitle"] = line.strip()
            subtitle_set = True
        else:
            spec["help"].append(line.strip())
    if not spec["rows"]:
        sys.exit("Fejl: formularen har ingen rækker")
    return spec


def row_height(r):
    if "section" in r:
        return TEXT_SECTION_H
    if "image" in r or "images" in r:
        return image_row_height(r)
    h = ROW_H.get(r.get("type", "mm"), 10 * mm)
    return max(h, r.get("height_mm", 0) * mm)


def paginate(rows, first_top, other_top, bottom):
    pages, cur, y = [], [], first_top
    limit = first_top
    for r in rows:
        h = row_height(r)
        if cur and y - h < bottom:
            pages.append(cur)
            cur, y = [], other_top
        cur.append(r)
        y -= h
    pages.append(cur)
    return pages


def draw_heading(c, title, subtitle, continued):
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(MARGIN, PAGE_H - MARGIN - 8 * mm, title + (" " + T("continued") if continued else ""))
    if subtitle:
        c.setFont("Helvetica", 12)
        c.drawString(MARGIN, PAGE_H - MARGIN - 15 * mm, subtitle)


def draw_help(c, lines, y):
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(MARGIN, y, T("how_to"))
    c.setFont("Helvetica", 9)
    for ln in lines:
        for part in wrap(c, ln, "Helvetica", 9, CONTENT_W):
            y -= 4.5 * mm
            c.drawString(MARGIN, y, part)
    return y


def header_fields(c, y):
    c.setFont("Helvetica", 10)
    c.setFillColor(black)
    c.drawString(MARGIN, y + 1.5 * mm, T("measured_by"))
    text_field(c, "opmaalt_af", MARGIN + 24 * mm, y - 1.5 * mm, 68 * mm, 7 * mm, T("measured_by_tip"))
    c.drawString(MARGIN + 105 * mm, y + 1.5 * mm, T("date"))
    text_field(c, "dato", MARGIN + 119 * mm, y - 1.5 * mm, 40 * mm, 7 * mm, T("date_tip"))


def draw_table(c, top, rows, title, spec_title, spec_answer="Svar"):
    cols = [14 * mm, 62 * mm, 40 * mm, CONTENT_W - 116 * mm]
    xs = [MARGIN]
    for w in cols:
        xs.append(xs[-1] + w)
    head_h = 8 * mm
    c.setFillColor(BAND)
    c.rect(MARGIN, top - head_h, CONTENT_W, head_h, stroke=0, fill=1)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 10)
    for i, h in enumerate(["Nr.", T("col_description"), spec_answer, T("col_comment")]):
        c.drawString(xs[i] + 2 * mm, top - head_h + 2.6 * mm, h)
    y = top - head_h
    lines_at = [top, top - head_h]
    for r in rows:
        h = row_height(r)
        y -= h
        lines_at.append(y)
        if "section" in r:
            c.setFillColor(Color(0.95, 0.95, 0.95))
            c.rect(MARGIN, y, CONTENT_W, h, stroke=0, fill=1)
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 10)
            c.drawString(MARGIN + 2 * mm, y + h / 2 - 1.3 * mm, r["section"])
            continue
        if "image" in r or "images" in r:
            draw_image_row(c, r, y, h)
            continue
        rid = str(r["id"])
        typ = r.get("type", "mm")
        color = HexColor(r["tag_color"]) if r.get("tag_color") else BLUE
        c.setFont("Helvetica-Bold", 14)
        c.setFillColor(color)
        c.drawCentredString((xs[0] + xs[1]) / 2, y + h / 2 - 2.2 * mm, str(r.get("label", rid)))
        c.setFillColor(black)
        c.setFont("Helvetica", 9)
        lines = wrap(c, r.get("text", ""), "Helvetica", 9, cols[1] - 4 * mm)
        maxl = max(3, int((h - 2 * mm) / 10.4))
        nl = len(lines[:maxl])
        ty = y + h / 2 + (nl - 1) * 5.2 - 3.0
        for ln in lines[:maxl]:
            c.drawString(xs[1] + 2 * mm, ty, ln)
            ty -= 10.4
        c.acroForm.textfield(name="t_" + rid, x=xs[0], y=y, width=1, height=1, value=str(r.get("label", rid)),
                             borderWidth=0, borderColor=None, fillColor=None, fieldFlags="readOnly",
                             annotationFlags="hidden", fontSize=1)
        tip = f"{spec_title} - {r.get('label', rid)}"
        if typ in ("mm", "tal"):
            unit = r.get("unit", "mm" if typ == "mm" else "")
            w = cols[2] - (11 * mm if unit else 2 * mm)
            text_field(c, "s_" + rid, xs[2] + 1 * mm, y + 1 * mm, w, h - 2 * mm, tip, size=12, maxlen=20)
            if unit:
                c.setFont("Helvetica", 9)
                c.drawRightString(xs[3] - 2 * mm, y + h / 2 - 1.5 * mm, unit)
        elif typ == "tekst":
            text_field(c, "s_" + rid, xs[2] + 1 * mm, y + 1 * mm, cols[2] - 2 * mm, h - 2 * mm, tip,
                       multiline=True, size=9, maxlen=500)
        elif typ in ("ja_nej", "valg"):
            opts = ["Ja", "Nej"] if typ == "ja_nej" else [str(o) for o in r.get("options", [])]
            if typ == "ja_nej" and LANG != "da":
                opts = ["Ja", "Nei"] if LANG == "no" else ["Ja", "Nej"]
            per_row = 2
            step = (cols[2] - 2 * mm) / per_row
            size = 4 * mm
            for i, o in enumerate(opts):
                rr, cc = divmod(i, per_row)
                bx = xs[2] + 2 * mm + cc * step
                by = y + h - 4.5 * mm - rr * 5 * mm
                checkbox(c, f"s_{rid}_{i + 1}", bx, by, size, f"{tip}: {o}")
                c.setFont("Helvetica", 9)
                c.drawString(bx + size + 1.5 * mm, by + 1.2 * mm, o)
        if r.get("comment", True):
            text_field(c, "k_" + rid, xs[3] + 1 * mm, y + 1 * mm, cols[3] - 2 * mm, h - 2 * mm,
                       f"{tip} - {T('col_comment')}", multiline=True, size=9, maxlen=500)
    c.setStrokeColor(Color(0.5, 0.5, 0.5))
    c.setLineWidth(0.5)
    for yy in lines_at:
        c.line(MARGIN, yy, MARGIN + CONTENT_W, yy)
    # lodrette streger, men ikke gennem overskriftsbåndene
    seg_top = top
    ys = [top - head_h] + lines_at[2:]
    yy_prev = top - head_h
    for xx in xs:
        c.line(xx, top, xx, top - head_h)
    yy_prev = top - head_h
    for r, yb in zip(rows, lines_at[2:]):
        if "section" not in r and "image" not in r and "images" not in r:
            for xx in xs:
                c.line(xx, yy_prev, xx, yb)
        yy_prev = yb
    for xx in (xs[0], xs[-1]):
        c.line(xx, top - head_h, xx, y)
    return y


HEAD_H = 8 * mm          # tabellens overskriftsrække
SUB_H = 12 * mm          # en underoverskrift med luft over og under
BOTTOM = 16 * mm + 8 * mm
OTHER_TOP = PAGE_H - MARGIN - 16 * mm


def make_blocks(rows):
    """Underoverskrifter, billeder og tabeller i den rækkefølge, de står. Spørgsmål lige efter hinanden er én tabel."""
    blocks = []
    for r in rows:
        if "section" in r:
            blocks.append(("sub", r))
        elif "image" in r or "images" in r:
            blocks.append(("img", r))
        else:
            if blocks and blocks[-1][0] == "tab":
                blocks[-1][1].append(r)
            else:
                blocks.append(("tab", [r]))
    return blocks


def render(c, spec, total):
    """Tegner hele formularen. Er total None, tælles kun siderne (tegningen kasseres)."""
    title = spec.get("title", "Formular")
    subtitle = spec.get("subtitle", "")
    help_lines = spec.get("help", [])
    answer = spec.get("answer_label", "Svar")
    blocks = make_blocks(spec["rows"])
    page = 1
    draw_heading(c, title, subtitle, False)
    y = PAGE_H - MARGIN - 24 * mm
    if spec.get("header_fields", True):
        header_fields(c, y)
        y -= 8 * mm
    if help_lines:
        y = draw_help(c, help_lines, y - 2 * mm) - 2 * mm
    y -= 2 * mm
    fresh = False     # sand lige efter et sideskift

    def new_page():
        nonlocal page, y, fresh
        footer(c, title, page, total or page)
        c.showPage()
        page += 1
        draw_heading(c, title, subtitle, True)
        y = OTHER_TOP
        fresh = True

    for bi, (kind, item) in enumerate(blocks):
        if kind == "sub":
            nxt = blocks[bi + 1] if bi + 1 < len(blocks) else None
            need = SUB_H
            if nxt:
                need += (image_row_height(nxt[1]) if nxt[0] == "img" else HEAD_H + row_height(nxt[1][0]))
            if y - need < BOTTOM and not fresh:
                new_page()
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 13)
            c.drawString(MARGIN, y - 8 * mm, item["section"])
            y -= SUB_H
            fresh = False
        elif kind == "img":
            h = image_row_height(item)
            if y - h < BOTTOM and not fresh:
                new_page()
            draw_image_row(c, item, y - h, h)
            y -= h + 1 * mm
            fresh = False
        else:
            rows = list(item)
            while rows:
                avail = y - BOTTOM - HEAD_H
                take, used = [], 0
                for r in rows:
                    h = row_height(r)
                    if used + h > avail and (take or not fresh):
                        break
                    take.append(r)
                    used += h
                if not take:
                    new_page()
                    continue
                if not rows[len(take):] or True:
                    pass
                draw_table(c, y, take, title, title, answer)
                y -= HEAD_H + used + 3 * mm
                rows = rows[len(take):]
                fresh = False
                if rows:
                    new_page()
    footer(c, title, page, total or page)
    c.showPage()
    return page


def build(spec, out):
    import io
    title = spec.get("title", "Formular")
    rows = spec["rows"]
    ids = [str(r["id"]) for r in rows if "id" in r]
    if len(set(ids)) != len(ids):
        sys.exit("Fejl: to rækker har samme id")
    if not ids:
        sys.exit("Fejl: formularen har ingen sp\u00f8rgsm\u00e5l")
    total = render(canvas.Canvas(io.BytesIO(), pagesize=A4), spec, None)
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle(title)
    c.setAuthor("OpenCalque opm\u00e5lingsskema")
    render(c, spec, total)
    c.save()
    man = dict(source=spec.get("_source"), lang=LANG, pages=total,
               rows=[dict(id=str(r["id"]), label=str(r.get("label", r["id"])), text=r.get("text", ""),
                          type=r.get("type", "mm"), field_answer="s_" + str(r["id"]),
                          field_comment="k_" + str(r["id"]) if r.get("comment", True) else None)
                     for r in rows if "id" in r])
    with open(os.path.splitext(out)[0] + "_manifest.json", "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=2)
    return total


def main():
    global LANG
    ap = argparse.ArgumentParser(description="Lav en udfyldelig PDF-formular i skemaernes udseende")
    ap.add_argument("spec", help="Markdown-fil (.md) eller JSON-fil med spørgsmålene (se eksempel_formular.md)")
    ap.add_argument("--lang", choices=["da", "sv", "no"], help="sprog til faste tekster (Side x af y osv.)")
    ap.add_argument("-o", "--ud", help="navn på PDF-filen (standard: <spec>.pdf)")
    a = ap.parse_args()
    if a.spec.lower().endswith((".md", ".markdown", ".txt")):
        spec = parse_markdown(a.spec)
    else:
        with open(a.spec, encoding="utf-8") as f:
            spec = json.load(f)
        base = os.path.dirname(os.path.abspath(a.spec))
        for r in spec.get("rows", []):
            if "image" in r and not os.path.isabs(r["image"]):
                r["image"] = os.path.join(base, r["image"])
    spec["_source"] = os.path.basename(a.spec)
    LANG = a.lang or spec.get("lang", "da")
    out = a.ud or os.path.splitext(a.spec)[0] + ".pdf"
    n = build(spec, out)
    print(f"Skrev {out} ({n} sider)")


if __name__ == "__main__":
    main()
