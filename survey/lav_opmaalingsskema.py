#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
lav_opmaalingsskema.py  -  OpenCalque-tegning -> udfyldelige PDF-opmaalingsskemaer

Fire typer skema, hver på dansk (da), svensk (sv) og norsk (no):
  rum          Oversigt + ét rum pr. side (lag S.Room) + kontrolmål (lag S.Room_control)
  murtykkelse  Oversigt + tabel over de steder, muren skal måles (lag S.Wall)
  doervindue   Oversigt + én dør/ét vindue pr. side (lag S.Door og S.Window)
  facade       Oversigt + tabel over facademål (lag S.Elevations)

Fælles lag i alle skemaer: A.Wall, A.Wall-Strc (vægge), A.Door, A.Window (døre/vinduer),
A.Area-Otln (rumtags). Alle andre lag udelades.

Brug:
    python3 lav_opmaalingsskema.py Hus.opencalque --type rum --lang sv
    python3 lav_opmaalingsskema.py Hus.opencalque --type alle --lang alle -o ud/Hus

Filer: <præfiks>_<type>_<sprog>.pdf og en _manifest.json ved siden af hver PDF. Felterne i PDF'erne
har faste navne (se manifest), så udfyldte skemaer kan læses maskinelt. Det tegnede mål står IKKE i
PDF'erne, kun i manifestet.

Dørtegning og hængsel er antaget: hængsel "Left" = åbningens startende (indsætningspunktet), og
dørbladet svinger mod højre side af retningen (flip=true: mod venstre). Passer det ikke, så brug
--sving-omvendt og/eller --haengsel-omvendt.
"""
import argparse
import json
import math
import os
import re
import sys
import unicodedata
from datetime import datetime

import numpy as np
from scipy import ndimage
import contourpy
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from tekster import TEXTS, LANGUAGES  # noqa: E402
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.colors import Color, HexColor, black, white
from reportlab.pdfgen import canvas

PAGE_W, PAGE_H = A4
MARGIN = 12 * mm
CONTENT_W = PAGE_W - 2 * MARGIN

BLUE = Color(0.05, 0.25, 0.75)
ORANGE = Color(0.9, 0.4, 0.0)
GREY_WALL = Color(0.72, 0.72, 0.72)
GREY_TXT = Color(0.4, 0.4, 0.4)
FIELD_FILL = Color(1, 1, 0.88)
ROOM_TINTS = [Color(0.88, 0.93, 1), Color(0.93, 1, 0.9), Color(1, 0.95, 0.85),
              Color(0.96, 0.9, 1), Color(0.9, 1, 1), Color(1, 0.9, 0.9)]

STD_SCALES = [10, 20, 25, 30, 40, 50, 75, 100, 125, 150, 200, 250, 300, 400,
              500, 750, 1000, 1500, 2000]
ROWS_PER_PAGE = 11
ROW_H = 10 * mm
FRAME_WIDTH = 50.0       # mm, karm i arch.door.framed
LEAF_THICKNESS = 40.0    # mm, dørplade i arch.door.framed
LABEL_LETTERS = [c for c in "ABCDEFGHJKLMNPQRSTUVWXYZ"]  # uden I og O

# Indstillinger der kan ændres fra kommandolinjen
OPTS = dict(sving_omvendt=False, haengsel_omvendt=False, maaleside="modsat")

# Lag (sammenlignes uden forskel på store/små bogstaver og tegnsætning)
LAYER_WALLS = ["A.Wall", "A.Wall-Strc"]
LAYER_OPENINGS = ["A.Door", "A.Window"]
LAYER_ROOMS = ["A.Area-Otln"]
LAYER_DOORWIN = ["S.Door", "S.Window"]   # dimensioner: hvad der skal måles på døre og vinduer
TYPES = {
    "rum": dict(layers=["S.Room", "S.Room_control"]),
    "murtykkelse": dict(layers=["S.Wall"]),
    "doervindue": dict(layers=LAYER_DOORWIN),
    "facade": dict(layers=["S.Elevations"]),
}
LANG = "da"


def set_lang(lang):
    global LANG
    LANG = lang


def T(key, **kw):
    s = TEXTS[LANG][key]
    return s.format(**kw) if kw else s


def warn(msg):
    print("  Advarsel: " + msg, file=sys.stderr)


# ----------------------------------------------------------------- læsning
def norm(s):
    s = (s or "").casefold()
    s = s.replace("æ", "ae").replace("ø", "oe").replace("å", "aa")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def natural_key(s):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def load_drawing(path):
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    nodes = doc["nodes"]
    pages = sorted([n for n in nodes.values() if n["type"] == "page"],
                   key=lambda n: n.get("order", ""))
    if not pages:
        sys.exit("Ingen side (page) i tegningen")
    page = pages[0]
    children = {}
    for n in nodes.values():
        children.setdefault(n.get("parent"), []).append(n)

    def descendants(pid):
        out = []
        for c in sorted(children.get(pid, []), key=lambda n: n.get("order", "")):
            out.append(c)
            out.extend(descendants(c["id"]))
        return out

    return doc, page, descendants(page["id"])


def layer_ids(doc, wanted):
    w = norm(wanted)
    return {lid for lid, l in (doc.get("layers") or {}).items() if norm(l.get("name", "")) == w}


def layer_ids_any(doc, names):
    out = set()
    for n in names:
        out |= layer_ids(doc, n)
    return out


def layer_names(doc):
    return [l.get("name", "") for l in (doc.get("layers") or {}).values()]


# ------------------------------------------------------- vægge -> polygoner
def _rn(v):
    return (-v[1], v[0])


def _line_isect(p1, d1, p2, d2):
    den = d1[0] * d2[1] - d1[1] * d2[0]
    if abs(den) < 1e-9:
        return None
    t = ((p2[0] - p1[0]) * d2[1] - (p2[1] - p1[1]) * d2[0]) / den
    return (p1[0] + d1[0] * t, p1[1] + d1[1] * t)


def _dist_pt_seg(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0 if L2 == 0 else max(0, min(1, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def build_walls(walls, tol=1.0):
    """Liste af dicts (id, a, b, u, t, lo, hi, quad) med geringsskårne hjørner (mm)."""
    info = []
    for w in walls:
        a = (w["a"]["x"], w["a"]["y"])
        b = (w["b"]["x"], w["b"]["y"])
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L < 1e-6:
            continue
        u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        t = float(w.get("thickness", 100))
        lo, hi = {"left": (0, t), "right": (-t, 0)}.get(w.get("justify"), (-t / 2, t / 2))
        if w.get("bulge"):
            warn(f"væg {w['id']} er buet - tegnes lige")
        info.append(dict(id=w["id"], a=a, b=b, u=u, t=t, lo=lo, hi=hi, L=L))

    ends = []
    for i, wi in enumerate(info):
        ends.append((i, "a", wi["a"]))
        ends.append((i, "b", wi["b"]))
    clusters = []
    for e in ends:
        for c in clusters:
            if math.hypot(c[0][2][0] - e[2][0], c[0][2][1] - e[2][1]) <= tol:
                c.append(e)
                break
        else:
            clusters.append([e])

    def away(i, end):
        u = info[i]["u"]
        return u if end == "a" else (-u[0], -u[1])

    def offs(i, end):
        wi = info[i]
        return (wi["lo"], wi["hi"]) if end == "a" else (-wi["hi"], -wi["lo"])

    corner = {}
    for c in clusters:
        if len(c) == 2 and c[0][0] != c[1][0]:
            (i1, e1, P), (i2, e2, _) = c
            v1, v2 = away(i1, e1), away(i2, e2)
            (l1, h1), (l2, h2) = offs(i1, e1), offs(i2, e2)
            if abs(v1[0] * v2[1] - v1[1] * v2[0]) < 1e-3:
                continue

            def pt(v, off):
                n = _rn(v)
                return (P[0] + n[0] * off, P[1] + n[1] * off)

            p_hl = _line_isect(pt(v1, h1), v1, pt(v2, l2), v2)
            p_lh = _line_isect(pt(v1, l1), v1, pt(v2, h2), v2)
            if p_hl is None or p_lh is None:
                continue
            maxd = 6 * max(info[i1]["t"], info[i2]["t"])
            if math.hypot(p_hl[0] - P[0], p_hl[1] - P[1]) > maxd or \
               math.hypot(p_lh[0] - P[0], p_lh[1] - P[1]) > maxd:
                continue
            corner[(i1, e1)] = (p_lh, p_hl)
            corner[(i2, e2)] = (p_hl, p_lh)

    for i, wi in enumerate(info):
        pts = {}
        for end in ("a", "b"):
            if (i, end) in corner:
                pts[end] = corner[(i, end)]
                continue
            P = wi["a"] if end == "a" else wi["b"]
            v = away(i, end)
            ext = 0.0
            best = None
            for k, wk in enumerate(info):
                if k == i:
                    continue
                n = _rn(wk["u"])
                sh = (wk["lo"] + wk["hi"]) / 2
                ca = (wk["a"][0] + n[0] * sh, wk["a"][1] + n[1] * sh)
                cb = (wk["b"][0] + n[0] * sh, wk["b"][1] + n[1] * sh)
                d = _dist_pt_seg(P, ca, cb)
                if d <= wk["t"] / 2 + 2.0 and (best is None or d < best[0]):
                    best = (d, wk)
            if best:
                wk = best[1]
                dot_par = abs(v[0] * wk["u"][0] + v[1] * wk["u"][1])
                dot_nrm = abs(v[0] * _rn(wk["u"])[0] + v[1] * _rn(wk["u"])[1])
                tan_t = min(5.0, dot_par / max(dot_nrm, 1e-6))
                ext = (wi["t"] / 2) * tan_t + 1.0
            Pe = (P[0] - v[0] * ext, P[1] - v[1] * ext)
            l, h = offs(i, end)
            n = _rn(v)
            pts[end] = ((Pe[0] + n[0] * l, Pe[1] + n[1] * l),
                        (Pe[0] + n[0] * h, Pe[1] + n[1] * h))
        a_low, a_high = pts["a"]
        b_low, b_high = pts["b"]
        wi["quad"] = [a_low, a_high, b_low, b_high]
    return info


def ray_quad(O, d, quad):
    """Afstand langs strålen O + t*d til den rammer firkanten (0 hvis O er inde), ellers None."""
    cx = sum(p[0] for p in quad) / 4
    cy = sum(p[1] for p in quad) / 4
    pts = sorted(quad, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
    area = sum(pts[i][0] * pts[(i + 1) % 4][1] - pts[(i + 1) % 4][0] * pts[i][1] for i in range(4))
    sgn = 1 if area > 0 else -1
    t_in, t_out = -1e18, 1e18
    for i in range(4):
        p, q = pts[i], pts[(i + 1) % 4]
        ex, ey = q[0] - p[0], q[1] - p[1]
        nx, ny = (ey, -ex) if sgn > 0 else (-ey, ex)
        denom = nx * d[0] + ny * d[1]
        num = nx * (p[0] - O[0]) + ny * (p[1] - O[1])
        if abs(denom) < 1e-12:
            if num < 0:
                return None
            continue
        t = num / denom
        if denom > 0:
            t_out = min(t_out, t)
        else:
            t_in = max(t_in, t)
    if t_in > t_out or t_out < 0:
        return None
    return max(t_in, 0.0)


# ---------------------------------------------------------------- raster
class Grid:
    def __init__(self, quads, points, cell=10.0, pad=1500.0):
        xs = [p[0] for q in quads for p in q] + [p[0] for p in points]
        ys = [p[1] for q in quads for p in q] + [p[1] for p in points]
        self.cell = max(cell, (max(xs) - min(xs)) / 4000.0, (max(ys) - min(ys)) / 4000.0)
        self.x0 = min(xs) - pad
        self.y0 = min(ys) - pad
        self.nx = int((max(xs) + pad - self.x0) / self.cell) + 1
        self.ny = int((max(ys) + pad - self.y0) / self.cell) + 1
        wall = np.zeros((self.ny, self.nx), bool)
        for q in quads:
            self._fill_quad(wall, q)
        self.wall = wall
        self.lab, self.n = ndimage.label(~wall)

    def _fill_quad(self, mask, q):
        xs = [p[0] for p in q]
        ys = [p[1] for p in q]
        i0 = max(0, int((min(xs) - self.x0) / self.cell) - 1)
        i1 = min(self.nx, int((max(xs) - self.x0) / self.cell) + 2)
        j0 = max(0, int((min(ys) - self.y0) / self.cell) - 1)
        j1 = min(self.ny, int((max(ys) - self.y0) / self.cell) + 2)
        if i1 <= i0 or j1 <= j0:
            return
        gx = self.x0 + (np.arange(i0, i1) + 0.5) * self.cell
        gy = self.y0 + (np.arange(j0, j1) + 0.5) * self.cell
        X, Y = np.meshgrid(gx, gy)
        cx, cy = sum(xs) / 4, sum(ys) / 4
        pts = sorted(q, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))
        inside = np.ones_like(X, bool)
        for k in range(4):
            p, r = pts[k], pts[(k + 1) % 4]
            cr = (r[0] - p[0]) * (Y - p[1]) - (r[1] - p[1]) * (X - p[0])
            inside &= cr >= -1e-9
        mask[j0:j1, i0:i1] |= inside

    def label_at(self, x, y):
        i = int((x - self.x0) / self.cell)
        j = int((y - self.y0) / self.cell)
        if 0 <= i < self.nx and 0 <= j < self.ny:
            return int(self.lab[j, i])
        return 0

    def region_polys(self, label):
        mask = (self.lab == label).astype(float)
        gen = contourpy.contour_generator(z=np.pad(mask, 1))
        out = []
        for line in gen.lines(0.5):
            out.append([(self.x0 + (cx - 1 + 0.5) * self.cell, self.y0 + (cy - 1 + 0.5) * self.cell)
                        for cx, cy in line])
        return out

    def touches_border(self, label):
        m = self.lab == label
        return bool(m[0, :].any() or m[-1, :].any() or m[:, 0].any() or m[:, -1].any())


def point_in_poly(x, y, ring):
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1:
            inside = not inside
    return inside


# ------------------------------------------------------------------- rum
class Room:
    def __init__(self, node, name, polys, contains, leaked=False):
        self.node = node
        self.id = node["id"]
        self.name = name
        self.polys = polys
        self.contains = contains
        self.leaked = leaked
        self.measures = []
        self.point = (node.get("x"), node.get("y"))
        pts = [p for poly in polys for p in poly]
        self.bbox = (min(p[0] for p in pts), min(p[1] for p in pts),
                     max(p[0] for p in pts), max(p[1] for p in pts)) if pts else None


def make_rooms(world, room_nodes, poly_nodes):
    grid = world.grid
    rooms = []
    for r in room_nodes:
        name = r.get("name") or T("unnamed_room")
        lab = grid.label_at(r["x"], r["y"])
        if lab == 0:
            warn(f"rum '{name}' ligger i en væg")
            continue
        if grid.touches_border(lab):
            warn(f"rum '{name}' er ikke lukket af vægge")
            rooms.append(Room(r, name, [], lambda x, y: False, leaked=True))
            continue
        rooms.append(Room(r, name, grid.region_polys(lab),
                          (lambda L: (lambda x, y: grid.label_at(x, y) == L))(lab)))
    for p in poly_nodes:
        if p["type"] == "polyline":
            ring = [(q["x"], q["y"]) for q in p["points"]]
        else:  # rect
            a = math.radians(p.get("rotation", 0) or 0)
            ca, sa = math.cos(a), math.sin(a)
            w, h = p["width"], p["height"]
            ring = [(p["x"] + dx * ca - dy * sa, p["y"] + dx * sa + dy * ca)
                    for dx, dy in ((0, 0), (w, 0), (w, h), (0, h))]
        cx = sum(q[0] for q in ring) / len(ring)
        cy = sum(q[1] for q in ring) / len(ring)
        node = dict(p, x=cx, y=cy)
        rooms.append(Room(node, p["name"], [ring],
                          (lambda R: (lambda x, y: point_in_poly(x, y, R)))(ring)))
    rooms.sort(key=lambda r: natural_key(r.name))
    ok = [r for r in rooms if r.point[0] is not None]
    return route_sorted(ok, room_pos) + [r for r in rooms if r.point[0] is None]


def route_order(pts):
    """Rækkefølge (indeks) der følger en naturlig rute: start i hjørnet øverst til venstre,
    gå altid til nærmeste næste punkt, og ret derefter lange spring ud (2-opt)."""
    n = len(pts)
    if n < 3:
        return list(range(n))
    d = lambda i, j: math.hypot(pts[i][0] - pts[j][0], pts[i][1] - pts[j][1])
    start = min(range(n), key=lambda i: pts[i][0] + pts[i][1])
    order, left = [start], set(range(n)) - {start}
    while left:
        nxt = min(left, key=lambda j: d(order[-1], j))
        order.append(nxt)
        left.discard(nxt)
    improved, rounds = True, 0
    while improved and rounds < 50:
        improved, rounds = False, rounds + 1
        for i in range(1, n - 1):
            for j in range(i + 1, n):
                a, b = order[i - 1], order[i]
                c = order[j]
                e = order[j + 1] if j + 1 < n else None
                old = d(a, b) + (d(c, e) if e is not None else 0)
                new = d(a, c) + (d(b, e) if e is not None else 0)
                if new < old - 1e-6:
                    order[i:j + 1] = reversed(order[i:j + 1])
                    improved = True
    return order


def route_sorted(items, pos):
    return [items[i] for i in route_order([pos(o) for o in items])]


def room_pos(r):
    if r.bbox:
        return ((r.bbox[0] + r.bbox[2]) / 2, (r.bbox[1] + r.bbox[3]) / 2)
    return r.point


def next_label(k):
    base = len(LABEL_LETTERS)
    s = ""
    while True:
        s = LABEL_LETTERS[k % base] + s
        k = k // base - 1
        if k < 0:
            break
    return s


def dim_geometry(d):
    a = (d["a"]["x"], d["a"]["y"])
    b = (d["b"]["x"], d["b"]["y"])
    L = math.hypot(b[0] - a[0], b[1] - a[1])
    u = ((b[0] - a[0]) / L, (b[1] - a[1]) / L) if L else (1, 0)
    n = _rn(u)
    off = float(d.get("offset", 0))
    a2 = (a[0] + n[0] * off, a[1] + n[1] * off)
    b2 = (b[0] + n[0] * off, b[1] + n[1] * off)
    return a, b, a2, b2, L, u


def auto_description(m, bbox):
    ux, uy = m["u"]
    ang = abs(math.degrees(math.atan2(uy, ux))) % 180
    mx = (m["a2"][0] + m["b2"][0]) / 2
    my = (m["a2"][1] + m["b2"][1]) / 2
    w = max(bbox[2] - bbox[0], 1)
    h = max(bbox[3] - bbox[1], 1)
    fx = (mx - bbox[0]) / w
    fy = (my - bbox[1]) / h
    horiz = T("pos_left") if fx < 0.33 else T("pos_right") if fx > 0.67 else T("pos_middle")
    vert = T("pos_top") if fy < 0.33 else T("pos_bottom") if fy > 0.67 else T("pos_middle")
    if ang < 5 or ang > 175:
        return T("auto_h", pos=vert)
    if 85 < ang < 95:
        return T("auto_v", pos=horiz)
    return T("auto_d", pos=horiz)


def assign_dimensions(rooms, dims):
    by_key = {}
    for r in rooms:
        by_key[r.id] = r
        by_key[norm(r.name)] = r
    unassigned = []
    for d in dims:
        a, b, a2, b2, L, u = dim_geometry(d)
        meta = d.get("meta") or {}
        room = by_key.get(meta.get("room")) or by_key.get(norm(str(meta.get("room", ""))))
        if room is None:
            votes = {}
            for t in (0.1, 0.3, 0.5, 0.7, 0.9):
                x = a2[0] + (b2[0] - a2[0]) * t
                y = a2[1] + (b2[1] - a2[1]) * t
                for r in rooms:
                    if not r.leaked and r.contains(x, y):
                        votes[r.id] = votes.get(r.id, 0) + 1
            if votes:
                room = by_key[max(votes, key=votes.get)]
        m = dict(node=d, id=d["id"], length=L, a=a, b=b, a2=a2, b2=b2, u=u,
                 label=own_tag(d, meta), desc=meta.get("description"))
        (room.measures if room else unassigned).append(m)
    for r in rooms:
        r.measures.sort(key=lambda m: m["node"].get("order", ""))
        used = {m["label"] for m in r.measures if m["label"]}
        k = 0
        for m in r.measures:
            if not m["label"]:
                while next_label(k) in used:
                    k += 1
                m["label"] = next_label(k)
                used.add(m["label"])
                k += 1
        for m in r.measures:
            if not m["desc"]:
                bbox = r.bbox or (m["a"][0], m["a"][1], m["b"][0], m["b"][1])
                m["desc"] = auto_description(m, bbox)
    k = 0
    for m in unassigned:
        m["label"] = m["label"] or next_label(k)
        k += 1
        m["desc"] = m["desc"] or T("no_room_dim")
    return unassigned


# ------------------------------------------------------------ døre/vinduer
def find_host(P, u, winfos):
    best = None
    for w in winfos:
        if abs(w["u"][0] * u[1] - w["u"][1] * u[0]) > 0.05:
            continue
        n = _rn(w["u"])
        sh = (w["lo"] + w["hi"]) / 2
        a = (w["a"][0] + n[0] * sh, w["a"][1] + n[1] * sh)
        b = (w["b"][0] + n[0] * sh, w["b"][1] + n[1] * sh)
        d = _dist_pt_seg(P, a, b)
        if d <= w["t"] / 2 + 3 and (best is None or d < best[0]):
            best = (d, w)
    return best[1] if best else None


def build_openings(items, winfos):
    out = []
    for n in items:
        k0 = str(n.get("kind") or "")
        if n.get("type") != "parametric" or not (k0.startswith("arch.door") or k0 == "arch.window"):
            continue
        kind = "arch.window" if k0 == "arch.window" else "arch.door"   # også arch.door.framed
        props = n.get("props") or {}
        w = float(props.get("width", 900 if kind == "arch.door" else 1200))
        h = float(props.get("height", 2040 if kind == "arch.door" else 1250))
        rot = math.radians(float(n.get("rotation", 0) or 0))
        u = (math.cos(rot), math.sin(rot))
        P = (float(n["x"]), float(n["y"]))
        host = find_host(P, u, winfos)
        typ = str(props.get("type") or ("Single" if kind == "arch.door" else "Casement"))
        swing = -1 if props.get("flip") else 1
        if OPTS["sving_omvendt"]:
            swing = -swing
        hinge_left = (str(props.get("hinge") or "Left") == "Left") != OPTS["haengsel_omvendt"]
        framed = k0 == "arch.door.framed"
        frame = FRAME_WIDTH if framed else 0.0
        clear = max(w - 2 * frame, 1.0)
        first = float(props.get("firstLeaf", 0) or 0)
        if typ == "Double":
            la = first if (framed and 0 < first < clear) else clear / 2
            lb = clear - la
        else:
            la = lb = clear
        out.append(dict(node=n, id=n["id"], kind=kind, props=props, width=w, height=h,
                        framed=framed, frame=frame, leaf_a=la, leaf_b=lb,
                        leaf_t=LEAF_THICKNESS if framed else 44.0,
                        u=u, rn=_rn(u), E0=P, E1=(P[0] + u[0] * w, P[1] + u[1] * w),
                        host=host, t=host["t"] if host else 100.0, layer=n.get("layer"),
                        type=typ, swing=swing, hinge_left=hinge_left,
                        angle=float(props.get("angle", 90))))
    return out


def door_swings(o):
    """Dørblade, der drejer om en hængsel: liste af (hængselspunkt, lukket retning, længde)."""
    E0, E1, u, f = o["E0"], o["E1"], o["u"], o["frame"]
    p0 = (E0[0] + u[0] * f, E0[1] + u[1] * f)
    p1 = (E1[0] - u[0] * f, E1[1] - u[1] * f)
    if o["type"] == "Double":
        return [(p0, u, o["leaf_a"]), (p1, (-u[0], -u[1]), o["leaf_b"])]
    if o["type"] == "Single":
        return [(p0, u, o["leaf_a"])] if o["hinge_left"] else [(p1, (-u[0], -u[1]), o["leaf_a"])]
    return []


def leaf_shapes(o):
    """Geometri for dørbladet åbnet 'angle' grader: hængsel, retning, spids og svingbue."""
    out = []
    th = math.radians(max(0.0, min(180.0, o["angle"])))
    ns = (o["rn"][0] * o["swing"], o["rn"][1] * o["swing"])
    for H, dc, L in door_swings(o):
        d = (dc[0] * math.cos(th) + ns[0] * math.sin(th), dc[1] * math.cos(th) + ns[1] * math.sin(th))
        steps = max(2, int(math.degrees(th) / 6))
        arc = []
        for i in range(steps + 1):
            f = th * i / steps
            dd = (dc[0] * math.cos(f) + ns[0] * math.sin(f), dc[1] * math.cos(f) + ns[1] * math.sin(f))
            arc.append((H[0] + dd[0] * L, H[1] + dd[1] * L))
        out.append(dict(H=H, d=d, L=L, tip=(H[0] + d[0] * L, H[1] + d[1] * L), arc=arc))
    return out


def own_tag(d, meta):
    """Tag skrevet på målet i OpenCalque (Survey > Tag) har forrang; ellers meta.label; ellers laver scriptet et."""
    return str(d.get("surveyTag") or d.get("tag") or "").strip() or meta.get("label")


def clean_tag(n):
    meta = n.get("meta") or {}
    tag = str(meta.get("tag") or "").strip()
    if not tag:
        nm = str(n.get("name") or "").strip()
        if norm(nm) not in ("", "door", "dor", "doer", "arch door", "window", "vindue", "vindu",
                            "fonster", "arch window"):
            tag = nm
    return tag


def assign_tags(items, prefix):
    """Sætter o['tag'] på døre/vinduer. Returnerer de åbninger, der fik automatisk tag."""
    used = set()
    for o in items:
        o["tag"] = clean_tag(o["node"])
    for o in items:
        if o["tag"]:
            base, k = o["tag"], 2
            while o["tag"] in used:
                warn(f"tag '{base}' bruges flere gange - {o['id']} får '{base}-{k}'")
                o["tag"] = f"{base}-{k}"
                k += 1
            used.add(o["tag"])
    auto = []
    missing = [o for o in items if not o["tag"]]
    missing = route_sorted(missing, lambda o: ((o["E0"][0] + o["E1"][0]) / 2, (o["E0"][1] + o["E1"][1]) / 2))
    k = 1
    for o in missing:
        while f"{prefix}{k}" in used:
            k += 1
        o["tag"] = f"{prefix}{k}"
        used.add(o["tag"])
        auto.append(o)
    return auto


def side_room_name(rooms, x, y):
    for r in rooms:
        if not r.leaked and r.contains(x, y):
            return r.name
    return None


def compute_door(o, world, rooms):
    """Beregner målepunkter for en dør. Udfylder o['names'], o['side'] og o['geo']."""
    u, rn, t = o["u"], o["rn"], o["t"]
    W = o["width"]
    E0, E1 = o["E0"], o["E1"]
    mid = ((E0[0] + E1[0]) / 2, (E0[1] + E1[1]) / 2)
    o["names"] = {s: side_room_name(rooms, mid[0] + rn[0] * s * (t / 2 + 400),
                                    mid[1] + rn[1] * s * (t / 2 + 400)) for s in (1, -1)}
    swing = o["swing"]
    s_meas = swing if OPTS["maaleside"] == "sving" else -swing
    if o["kind"] == "arch.window":      # vinduer måles helst indefra, dvs. fra siden med et rum
        a_, b_ = o["names"].get(1), o["names"].get(-1)
        if a_ and not b_:
            s_meas = 1
        elif b_ and not a_:
            s_meas = -1
    is_window = o["kind"] == "arch.window"
    o["side"] = s_meas
    host = o["host"]
    if host is None:
        o["geo"] = None
        return
    n = (rn[0] * s_meas, rn[1] * s_meas)
    face = lambda E, n=n, t=t: (E[0] + n[0] * t / 2, E[1] + n[1] * t / 2)
    side_pts = sorted(host["quad"], key=lambda p: -((p[0] - E0[0]) * n[0] + (p[1] - E0[1]) * n[1]))[:2]
    coords = [((p[0] - E0[0]) * u[0] + (p[1] - E0[1]) * u[1]) for p in side_pts]
    end_minus = max(0.0, 0.0 - min(coords))   # fra E0 til facens ende i -u
    end_plus = max(0.0, max(coords) - W)      # fra E1 til facens ende i +u
    eps = 5.0

    def hit(E, d):
        O = (E[0] + n[0] * (t / 2 + eps), E[1] + n[1] * (t / 2 + eps))
        best = None
        for w in world.winfos:
            if w["id"] == host["id"]:
                continue
            if abs(w["u"][0] * u[1] - w["u"][1] * u[0]) < 0.05:
                continue
            tt = ray_quad(O, d, w["quad"])
            if tt is not None and tt <= 30000 and (best is None or tt < best):
                best = tt
        return best
    h_minus, h_plus = hit(E0, (-u[0], -u[1])), hit(E1, (u[0], u[1]))
    d_minus = min(end_minus, h_minus) if h_minus is not None else end_minus
    d_plus = min(end_plus, h_plus) if h_plus is not None else end_plus
    edges = []
    for name, E, d, dist in (("E0", E0, (-u[0], -u[1]), d_minus), ("E1", E1, (u[0], u[1]), d_plus)):
        is_hinge = is_window or (o["type"] == "Double") or ((name == "E0") == o["hinge_left"])
        if is_hinge:
            # venstre/højre set fra den side, der måles fra (stående og kigge mod væggen)
            left = (name == "E0") == (s_meas == 1)
            fr = 0.0 if is_window else o["frame"]      # målt fra dørpladens kant (karmen er ikke med)
            pt = (E[0] - d[0] * fr, E[1] - d[1] * fr)
            edges.append(dict(name=name, pt=pt, dir=d, d=dist + fr, pos="venstre" if left else "højre"))
    edges.sort(key=lambda e: 0 if e["pos"] == "venstre" else 1)
    swings = (not is_window) and o["type"] in ("Single", "Double")
    offset = (W + 350.0) if (swings and s_meas == swing) else 350.0
    o["geo"] = dict(s=s_meas, n=n, face=face, edges=edges, offset=offset)


def assign_dims_to_openings(dims, openings):
    """Hver dimension hører til den dør/det vindue, som en af dens ender er nærmest (højst 1,5 m væk)."""
    for d in dims:
        di = dim_item(d)
        # kun målets ender tæller: midten af et langt mål kan ligge midt i en anden dør og stjæle målet
        pts = [di["a"], di["b"]]
        best = None
        for o in openings:
            dist = min(_dist_pt_seg(p, o["E0"], o["E1"]) for p in pts)
            if best is None or dist < best[0]:
                best = (dist, o)
        if best and best[0] <= 1500:
            best[1]["dims"].append(di)
        else:
            warn(f"dimension {d['id']} ligger ikke ved nogen dør/vindue (nærmeste: {0 if not best else round(best[0])} mm) - springes over")


def set_measure_side(o):
    """Siden, målene er tegnet på: bestemmes af den første dimension."""
    d = o["dims"][0]
    mid = ((d["a2"][0] + d["b2"][0]) / 2, (d["a2"][1] + d["b2"][1]) / 2)
    cm = ((o["E0"][0] + o["E1"][0]) / 2, (o["E0"][1] + o["E1"][1]) / 2)
    o["side"] = 1 if ((mid[0] - cm[0]) * o["rn"][0] + (mid[1] - cm[1]) * o["rn"][1]) > 0 else -1


def door_measures(o):
    """Rækker i tabellen + mållinjer: de dimensioner, der er tegnet på S.Door / S.Window."""
    win = o["kind"] == "arch.window"
    nid = o["id"]
    u, rn = o["u"], o["rn"]
    E0, E1 = o["E0"], o["E1"]
    mid = ((E0[0] + E1[0]) / 2, (E0[1] + E1[1]) / 2)
    side = o["side"]
    from_name = o["names"].get(side)
    ref = T("ref_from", room=from_name) if from_name else T("ref_unknown")
    labels = iter(LABEL_LETTERS)
    rows, lines = [], []
    near = o["t"] / 2 + 300
    leaves = [("door_w_left", o["leaf_a"]), ("door_w_right", o["leaf_b"])] if (o["framed"] and o["type"] == "Double") \
        else [("door_w_one", o["leaf_a"] if o["framed"] else o["width"])]
    for d in o["dims"]:
        label = next(labels)
        L = d["length"]
        mpos = (((d["a"][0] + d["b"][0]) / 2 - mid[0]) * u[0] + ((d["a"][1] + d["b"][1]) / 2 - mid[1]) * u[1])
        desc = None
        ta = (d["a"][0] - E0[0]) * u[0] + (d["a"][1] - E0[1]) * u[1]
        tb = (d["b"][0] - E0[0]) * u[0] + (d["b"][1] - E0[1]) * u[1]
        spans_opening = abs(min(ta, tb)) <= 200 and abs(max(ta, tb) - o["width"]) <= 200
        if win and (spans_opening or abs(L - o["width"]) <= max(30, 0.03 * o["width"])):
            desc = T("win_w")
        elif not win:
            hits = [k for k, w in leaves if abs(L - w) <= max(30, 0.03 * w)]
            if len(hits) == 2:
                hits = [hits[0] if mpos < 0 else hits[1]]
            if hits:
                desc = T(hits[0])
        if desc is None and not win and spans_opening:
            desc = T("door_w_all") if (o["type"] == "Double" and not o["framed"]) else T("door_w_one")
        if desc is None:
            ends = [("E0", E0), ("E1", E1)]
            dist, name = min((math.hypot(p[0] - E[0], p[1] - E[1]), nm) for p in (d["a"], d["b"]) for nm, E in ends)
            if dist <= near:
                left = (name == "E0") == (side == 1)
                pos = T("edge_left" if left else "edge_right")
                desc = T("win_edge", side=pos, ref=ref) if win else T("hinge_row", side=", " + pos if o["type"] == "Double" else "", ref=ref)
        if desc is None:
            desc = T("dim_" + orient_key(d["u"]))
        rows.append(dict(code="dim_" + d["id"], label=label, desc=desc, planned=L,
                         m=f"m_{d['id']}", k=f"k_{d['id']}", id=nid))
        lines.append(dict(label=label, id=d["id"], a=d["a"], b=d["b"], a2=d["a2"], b2=d["b2"]))
    if not OPTS.get("uden_hoejde"):
        extra = [("hoejde", T("win_h") if win else T("door_h"), o["height"])]
        if win:
            pr = o["props"]
            sill = next((pr[k] for k in ("sill", "sillHeight", "sill_height", "elevation", "bottom")
                         if pr.get(k) is not None), None)
            extra.append(("braestning", T("win_sill"), None if sill is None else float(sill)))
        for code, desc, planned in extra:
            rows.append(dict(code=code, label=next(labels), desc=desc, planned=planned,
                             m=f"d_{nid}_{code}", k=f"dk_{nid}_{code}", id=nid))
    return rows, lines


class World:
    pass


def build_world(items, wall_ids=None, opening_ids=None):
    w = World()
    w.items = items
    walls = [n for n in items if n["type"] == "wall" and n.get("visible", True)
             and (wall_ids is None or n.get("layer") in wall_ids)]
    if not walls:
        sys.exit("Ingen vægge i tegningen (lag A.Wall / A.Wall-Strc)")
    w.winfos = build_walls(walls)
    w.quads = [x["quad"] for x in w.winfos]
    room_pts = [(n["x"], n["y"]) for n in items if n["type"] == "room"]
    w.grid = Grid(w.quads, room_pts)
    w.openings = [o for o in build_openings(items, w.winfos)
                  if opening_ids is None or o["layer"] in opening_ids]
    return w


# ------------------------------------------------------------- tegning
class View:
    def __init__(self, bbox, box, scale=None, margin=350.0, min_size=None):
        """box = (x, y_bund, w, h) i pt. bbox i mm."""
        self.box = box
        bx, by, bw, bh = box
        x0, y0, x1, y1 = bbox
        x0 -= margin; y0 -= margin; x1 += margin; y1 += margin
        if min_size:
            cx0, cy0 = (x0 + x1) / 2, (y0 + y1) / 2
            w, h = max(x1 - x0, min_size[0]), max(y1 - y0, min_size[1])
            x0, x1, y0, y1 = cx0 - w / 2, cx0 + w / 2, cy0 - h / 2, cy0 + h / 2
        need = max((x1 - x0) / (bw / mm), (y1 - y0) / (bh / mm))
        if scale is None:
            scale = next((s for s in STD_SCALES if s >= need), STD_SCALES[-1])
        self.scale = scale
        self.cx, self.cy = (x0 + x1) / 2, (y0 + y1) / 2
        self.k = mm / scale

    def pt(self, x, y):
        bx, by, bw, bh = self.box
        return (bx + bw / 2 + (x - self.cx) * self.k,
                by + bh / 2 - (y - self.cy) * self.k)


def clip_to(c, box):
    p = c.beginPath()
    p.rect(*box)
    c.clipPath(p, stroke=0, fill=0)


def draw_polys_even_odd(c, view, polys, fill_col=None):
    p = c.beginPath()
    for poly in polys:
        for i, (x, y) in enumerate(poly):
            X, Y = view.pt(x, y)
            (p.moveTo if i == 0 else p.lineTo)(X, Y)
        p.close()
    c.setFillColor(fill_col)
    c.drawPath(p, stroke=0, fill=1, fillMode=0)


def draw_walls(c, view, quads):
    # 1) sorte omrids (dobbelt streg), 2) grå fyld over -> kun ydre kontur bliver sort
    for fill, stroke in ((black, 1), (GREY_WALL, 0)):
        c.setStrokeColor(black)
        c.setLineWidth(1.4)
        c.setFillColor(fill)
        for q in quads:
            p = c.beginPath()
            for i, (x, y) in enumerate(q):
                X, Y = view.pt(x, y)
                (p.moveTo if i == 0 else p.lineTo)(X, Y)
            p.close()
            c.drawPath(p, stroke=stroke, fill=1)


def draw_openings(c, view, openings, highlight=()):
    """Døre og vinduer som åbninger i væggen. Døre får dørblad og svingbue; fremhævede i orange."""
    def path(points, close=False):
        p = c.beginPath()
        for i, (x, y) in enumerate(points):
            X, Y = view.pt(x, y)
            (p.moveTo if i == 0 else p.lineTo)(X, Y)
        if close:
            p.close()
        return p

    for o in openings:
        if not o["host"]:
            continue
        hl = o["id"] in highlight
        E0, E1, rn, t = o["E0"], o["E1"], o["rn"], o["t"]
        h = t / 2 + 1.5
        poly = [(E0[0] + rn[0] * h, E0[1] + rn[1] * h), (E1[0] + rn[0] * h, E1[1] + rn[1] * h),
                (E1[0] - rn[0] * h, E1[1] - rn[1] * h), (E0[0] - rn[0] * h, E0[1] - rn[1] * h)]
        c.setFillColor(white)
        c.drawPath(path(poly, True), stroke=0, fill=1)
        c.setStrokeColor(black)
        c.setLineWidth(0.8)
        for E in (E0, E1):
            c.line(*view.pt(E[0] - rn[0] * t / 2, E[1] - rn[1] * t / 2),
                   *view.pt(E[0] + rn[0] * t / 2, E[1] + rn[1] * t / 2))
        if o["kind"] == "arch.window":
            c.setStrokeColor(black)
            c.setLineWidth(0.5)
            for k in (-1, 1):
                dx, dy = rn[0] * k * t / 6, rn[1] * k * t / 6
                c.line(*view.pt(E0[0] + dx, E0[1] + dy), *view.pt(E1[0] + dx, E1[1] + dy))
            continue
        col = ORANGE if hl else black
        if o["framed"]:          # karm: to bånd i murens tykkelse
            c.setFillColor(white)
            c.setStrokeColor(black)
            c.setLineWidth(0.8)
            for Pk, sgn in ((E0, 1), (E1, -1)):
                Q = (Pk[0] + o["u"][0] * o["frame"] * sgn, Pk[1] + o["u"][1] * o["frame"] * sgn)
                c.drawPath(path([(Pk[0] + rn[0] * t / 2, Pk[1] + rn[1] * t / 2),
                                 (Q[0] + rn[0] * t / 2, Q[1] + rn[1] * t / 2),
                                 (Q[0] - rn[0] * t / 2, Q[1] - rn[1] * t / 2),
                                 (Pk[0] - rn[0] * t / 2, Pk[1] - rn[1] * t / 2)], True), stroke=1, fill=1)
        shapes = leaf_shapes(o)
        if shapes:
            for sh in shapes:
                c.setStrokeColor(ORANGE if hl else GREY_TXT)
                c.setLineWidth(0.6)
                c.setDash(2, 2)
                c.drawPath(path(sh["arc"]), stroke=1, fill=0)
                c.setDash()
                H, d, tip = sh["H"], sh["d"], sh["tip"]
                nx, ny = -d[1] * o["leaf_t"] / 2, d[0] * o["leaf_t"] / 2     # dørbladets halve tykkelse
                leaf = [(H[0] + nx, H[1] + ny), (tip[0] + nx, tip[1] + ny),
                        (tip[0] - nx, tip[1] - ny), (H[0] - nx, H[1] - ny)]
                c.setFillColor(Color(1, 0.86, 0.68) if hl else white)
                c.setStrokeColor(col)
                c.setLineWidth(1.0)
                c.drawPath(path(leaf, True), stroke=1, fill=1)
                hx, hy = view.pt(*H)
                c.setFillColor(col)
                c.circle(hx, hy, 0.9 * mm, stroke=0, fill=1)
        elif o["type"] != "Opening only":
            # skydedør o.l.: et tyndt blad i åbningen
            nx, ny = rn[0] * 15, rn[1] * 15
            leaf = [(E0[0] + nx, E0[1] + ny), (E1[0] + nx, E1[1] + ny),
                    (E1[0] - nx, E1[1] - ny), (E0[0] - nx, E0[1] - ny)]
            c.setFillColor(Color(1, 0.86, 0.68) if hl else white)
            c.setStrokeColor(col)
            c.setLineWidth(1.0)
            c.drawPath(path(leaf, True), stroke=1, fill=1)


DIM_ANY = {}      # lagets mållinjefarve, bruges når en enkelt dimension ikke kan tegnes alene (fx gruppemål)


def dim_color(dim_id):
    if DIM_ANY.get("force") is not None:
        return readable(DIM_ANY["force"])
    info = DIM_SVG.get(dim_id) if OPTS.get("svg") else None
    if info is not None and info["elems"]:
        return readable(info["color"])
    if OPTS.get("svg") and DIM_ANY.get("color") is not None:
        return readable(DIM_ANY["color"])
    return BLUE


def group_color(group):
    if DIM_ANY.get("force") is not None:
        return readable(DIM_ANY["force"])
    if OPTS.get("svg") and DIM_ANY.get("color") is not None:
        return readable(DIM_ANY["color"])
    for m in group:
        info = DIM_SVG.get(m["id"]) if OPTS.get("svg") else None
        if info is not None and info["elems"]:
            return readable(info["color"])
    return dim_color(group[0]["id"])


def readable(col):
    """Lyse farver (fx gul) gøres mørkere, så mærket kan læses på hvidt."""
    lum = 0.299 * col.red + 0.587 * col.green + 0.114 * col.blue
    if lum <= 0.5:
        return col
    f = 0.5 / lum
    return Color(col.red * f, col.green * f, col.blue * f)


def draw_dimension(c, view, m, color=None):
    if color is None:
        color = dim_color(m.get("id"))
    info = DIM_SVG.get(m.get("id")) if OPTS.get("svg") else None
    if info is not None and info["elems"]:      # tomt = laget er skjult i OpenCalque: så tegnes mållinjen her
        lc = DIM_ANY.get("force") if m.get("group") else None
        elems = info["elems"]
        if lc is not None:            # alle mål tegnes i lagets farve, også gruppemål
            elems = [dict(e, stroke=(lc if e.get("stroke") is not None else None),
                          fill=(lc if e.get("fill") is not None else None)) for e in elems]
        draw_svg(c, view, elems)
        if info["text"]:
            x, y, size = info["text"]
            X, Y = view.pt(x, y - size * 0.35)
        else:
            X, Y = view.pt((m["a2"][0] + m["b2"][0]) / 2, (m["a2"][1] + m["b2"][1]) / 2)
        col = lc if lc is not None else info["color"]
        c.setFont("Helvetica-Bold", 10)
        w = c.stringWidth(m["label"], "Helvetica-Bold", 10) + 1.2 * mm
        c.setFillColor(white)                      # skjuler hjælpelinjen bag mærket, uden ramme
        c.rect(X - w / 2, Y - 2.2 * mm, w, 4.4 * mm, stroke=0, fill=1)
        c.setFillColor(readable(col))
        c.drawCentredString(X, Y - 3.3, m["label"])
        return
    a, b, a2, b2 = m["a"], m["b"], m["a2"], m["b2"]
    pa, pb = view.pt(*a), view.pt(*b)
    pa2, pb2 = view.pt(*a2), view.pt(*b2)
    c.setStrokeColor(color)
    c.setFillColor(color)
    c.setLineWidth(0.5)

    def unit(p, q):
        dx, dy = q[0] - p[0], q[1] - p[1]
        L = math.hypot(dx, dy)
        return (dx / L, dy / L) if L else (0, 0)

    gap, over = 1.0 * mm, 1.5 * mm
    for p0, p1 in ((pa, pa2), (pb, pb2)):
        e = unit(p0, p1)
        if e == (0, 0):
            continue
        c.line(p0[0] + e[0] * gap, p0[1] + e[1] * gap, p1[0] + e[0] * over, p1[1] + e[1] * over)
    c.line(*pa2, *pb2)
    d = unit(pa2, pb2)
    if d != (0, 0):
        size, half = 2.4 * mm, 0.8 * mm
        for tip, dirv in ((pa2, (-d[0], -d[1])), (pb2, d)):
            bxp = (tip[0] - dirv[0] * size, tip[1] - dirv[1] * size)
            nx, ny = -dirv[1], dirv[0]
            p = c.beginPath()
            p.moveTo(*tip)
            p.lineTo(bxp[0] + nx * half, bxp[1] + ny * half)
            p.lineTo(bxp[0] - nx * half, bxp[1] - ny * half)
            p.close()
            c.drawPath(p, stroke=0, fill=1)
    mx, my = (pa2[0] + pb2[0]) / 2, (pa2[1] + pb2[1]) / 2
    c.setFont("Helvetica-Bold", 10)
    w, h = max(6 * mm, c.stringWidth(m["label"], "Helvetica-Bold", 10) + 3 * mm), 5 * mm
    c.setFillColor(white)
    c.setStrokeColor(color)
    c.setLineWidth(0.8)
    c.rect(mx - w / 2, my - h / 2, w, h, stroke=0, fill=1)
    c.setFillColor(color)
    c.setFont("Helvetica-Bold", 10)
    c.drawCentredString(mx, my - 3.5, m["label"])


def draw_tag(c, x, y, text, size=9):
    c.setFont("Helvetica-Bold", size)
    w = c.stringWidth(text, "Helvetica-Bold", size) + 3 * mm
    h = size + 4
    c.setFillColor(ORANGE)
    c.setStrokeColor(ORANGE)
    c.roundRect(x - w / 2, y - h / 2, w, h, 1.2 * mm, stroke=0, fill=1)
    c.setFillColor(white)
    c.drawCentredString(x, y - size * 0.35, text)


def draw_scalebar(c, view, x_right, y):
    length = 100
    for cand in (5000, 2000, 1000, 500, 200, 100):
        length = cand
        if cand * view.k <= 30 * mm:
            break
    wpt = length * view.k
    txt = f"{length / 1000:g} m".replace(".", ",")
    c.setFont("Helvetica", 8)
    x = x_right - wpt - 2 * mm - c.stringWidth(txt, "Helvetica", 8)
    c.setStrokeColor(black)
    c.setFillColor(black)
    c.setLineWidth(0.8)
    c.line(x, y, x + wpt, y)
    c.line(x, y - 1.2 * mm, x, y + 1.2 * mm)
    c.line(x + wpt, y - 1.2 * mm, x + wpt, y + 1.2 * mm)
    c.drawString(x + wpt + 2 * mm, y - 2.5, txt)


def box_frame(c, box):
    c.setStrokeColor(Color(0.8, 0.8, 0.8))
    c.setLineWidth(0.5)
    c.rect(*box)


def caption(c, view, box):
    """Ingen målestok i skemaerne (de bruges på skærm og er ikke trykt i fast målestok)."""
    return


# ----------------------------------------------------------- PDF-dele

# ======================================================= OPENCALQUE-GRAFIK (SVG)
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from html import unescape

OPTS.update(svg=True, streg=1.0, drawing_path=None)
PX_PT = 0.75        # en skærm-pixel (SVG-stregtykkelse) i PDF-punkter
_NUM = re.compile(r"[MLZ]|[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def _col(value, opacity=1.0):
    if not value or value == "none" or value.startswith("url("):
        return None
    try:
        from reportlab.lib.colors import toColor
        col = toColor(value)
        return Color(col.red, col.green, col.blue, alpha=opacity)
    except Exception:
        return None


def parse_svg(text):
    """Læser den SVG, OpenCalque tegner (stier, ellipser, tekst, klip) til en liste af figurer."""
    root = ET.fromstring(text)
    strip = lambda t: t.split("}")[-1]
    clips = {}
    for el in root.iter():
        if strip(el.tag) == "clipPath":
            poly = next((p for p in el if strip(p.tag) == "polygon"), None)
            if poly is not None:
                pts = [tuple(map(float, q.split(","))) for q in poly.get("points", "").split()]
                clips[el.get("id")] = pts
    out, skipped = [], set()

    def walk(node, clip_stack):
        for el in node:
            tag = strip(el.tag)
            if tag in ("defs", "clipPath"):
                continue
            if tag == "g":
                ref = re.search(r"#([^)]+)", el.get("clip-path", ""))
                walk(el, clip_stack + ([clips[ref.group(1)]] if ref and ref.group(1) in clips else []))
                continue
            a = el.attrib
            item = dict(kind=tag, clips=clip_stack,
                        fill=_col(a.get("fill"), float(a.get("fill-opacity", 1))),
                        stroke=_col(a.get("stroke"), float(a.get("stroke-opacity", 1))),
                        sw=float(a.get("stroke-width", 1)),
                        dash=[float(x) for x in a["stroke-dasharray"].split()] if a.get("stroke-dasharray") else None)
            if a.get("fill", "").startswith("url("):
                skipped.add("mønsterfyld")
            if tag == "path":
                subs, cur = [], None
                toks = _NUM.findall(a.get("d", ""))
                i = 0
                while i < len(toks):
                    t = toks[i]
                    if t == "M":
                        cur = dict(pts=[(float(toks[i + 1]), float(toks[i + 2]))], closed=False)
                        subs.append(cur)
                        i += 3
                    elif t == "L":
                        cur["pts"].append((float(toks[i + 1]), float(toks[i + 2])))
                        i += 3
                    elif t == "Z":
                        cur["closed"] = True
                        i += 1
                    else:
                        i += 1
                item.update(subs=subs)
            elif tag == "ellipse":
                cx, cy, rx, ry = (float(a[k]) for k in ("cx", "cy", "rx", "ry"))
                rot = re.search(r"rotate\(([-\d.]+) ([-\d.]+) ([-\d.]+)\)", a.get("transform", ""))
                ang = math.radians(float(rot.group(1))) if rot else 0.0
                pts = []
                for k in range(48):
                    t = 2 * math.pi * k / 48
                    x, y = rx * math.cos(t), ry * math.sin(t)
                    pts.append((cx + x * math.cos(ang) - y * math.sin(ang), cy + x * math.sin(ang) + y * math.cos(ang)))
                item.update(kind="path", subs=[dict(pts=pts, closed=True)])
            elif tag == "text":
                rot = re.search(r"rotate\(([-\d.]+)", a.get("transform", ""))
                body = unescape(re.sub(r"<[^>]+>", "", ET.tostring(el, encoding="unicode").split(">", 1)[1].rsplit("<", 1)[0]))
                item.update(x=float(a["x"]), y=float(a["y"]), size=float(a.get("font-size", 100)), text=body.strip(),
                            anchor=a.get("text-anchor", "start"), bold=a.get("font-weight") == "bold",
                            rot=float(rot.group(1)) if rot else 0.0)
            elif tag == "rect":
                continue          # hvid baggrund
            else:
                if tag == "image":
                    skipped.add("billeder")
                continue
            out.append(item)

    walk(root, [])
    for s in skipped:
        warn(f"SVG indeholder {s}, som ikke tegnes i PDF'en")
    for it in out:
        pts = [p for s in it["subs"] for p in s["pts"]] if "subs" in it else [(it["x"], it["y"])]
        it["bbox"] = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))
    return out


_svg_cache = {}


DIM_SVG = {}     # dimension-id -> dict(elems=[...], text=(x, y, size) eller None, color=Color)


def _dim_info(elems):
    texts = [e for e in elems if e["kind"] == "text"]
    line = next((e["stroke"] for e in elems if e["kind"] == "path" and e["stroke"] is not None), None)
    return dict(elems=[e for e in elems if e["kind"] != "text"],
                text=(texts[0]["x"], texts[0]["y"], texts[0]["size"]) if texts else None,
                color=line or black)


def load_svg(layers, dim_ids=()):
    """Beder OpenCalque selv tegne planen og hver dimension som SVG (survey-svg.ts) og læser resultatet."""
    key = (tuple(layers), tuple(dim_ids))
    if key in _svg_cache:
        return _svg_cache[key]
    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    tsx = os.path.join(root, "node_modules", ".bin", "tsx")
    script = os.path.join(root, "packages", "cli", "src", "survey-svg.ts")
    result = None
    if not os.path.exists(script) or not os.path.exists(tsx):
        warn("survey-svg.ts eller tsx findes ikke - bruger den enkle tegning i stedet for OpenCalques grafik")
    else:
        with tempfile.TemporaryDirectory() as tmp:
            req = os.path.join(tmp, "req.json")
            jobs = [dict(name="plan")] + [dict(name=f"dim{i}", only=[d]) for i, d in enumerate(dim_ids)]
            if dim_ids:
                jobs.append(dict(name="alldims", only=list(dim_ids)))
            with open(req, "w", encoding="utf-8") as f:
                json.dump(dict(layers=list(layers), jobs=jobs), f)
            try:
                p = subprocess.run([tsx, script, os.path.abspath(OPTS["drawing_path"]), req, tmp],
                                   cwd=root, capture_output=True, text=True, timeout=1800)
                if p.returncode != 0:
                    warn("OpenCalque kunne ikke tegne SVG: " + (p.stderr.strip().splitlines() or ["?"])[-1])
                else:
                    for ln in p.stderr.strip().splitlines():
                        warn(ln)
                    with open(os.path.join(tmp, "plan.svg"), encoding="utf-8") as f:
                        result = parse_svg(f.read())
                    fa = os.path.join(tmp, "alldims.svg")
                    if os.path.exists(fa):
                        with open(fa, encoding="utf-8") as f:
                            DIM_ANY["color"] = _dim_info(parse_svg(f.read()))["color"]
                    for i, d in enumerate(dim_ids):
                        fn = os.path.join(tmp, f"dim{i}.svg")
                        if os.path.exists(fn):
                            with open(fn, encoding="utf-8") as f:
                                DIM_SVG[d] = _dim_info(parse_svg(f.read()))
                    cols = {}
                    for d in dim_ids:      # lagets farve = den hyppigste farve blandt de mål, OpenCalque kan tegne alene
                        inf = DIM_SVG.get(d)
                        if inf is not None and inf["elems"]:
                            k = (inf["color"].red, inf["color"].green, inf["color"].blue)
                            cols[k] = cols.get(k, 0) + 1
                    if cols:
                        r_, g_, b_ = max(cols, key=cols.get)
                        DIM_ANY["color"] = Color(r_, g_, b_)
            except Exception as e:      # noqa: BLE001
                warn(f"OpenCalque-grafik mislykkedes ({e}) - bruger den enkle tegning")
    _svg_cache[key] = result
    return result


def draw_svg(c, view, elems):
    bx, by, bw, bh = view.box
    hw, hh = bw / 2 / view.k, bh / 2 / view.k
    vx0, vx1, vy0, vy1 = view.cx - hw, view.cx + hw, view.cy - hh, view.cy + hh
    k = view.k
    lw = 0.5 if view.scale >= 150 else 0.6 if view.scale >= 100 else 0.8 if view.scale >= 75 else 1.0
    for it in elems:
        x0, y0, x1, y1 = it["bbox"]
        if x1 < vx0 or x0 > vx1 or y1 < vy0 or y0 > vy1:
            continue
        c.saveState()
        for poly in it["clips"]:
            p = c.beginPath()
            for i, (x, y) in enumerate(poly):
                (p.moveTo if i == 0 else p.lineTo)(*view.pt(x, y))
            p.close()
            c.clipPath(p, stroke=0, fill=0)
        if it["kind"] == "path":
            p = c.beginPath()
            for s in it["subs"]:
                for i, (x, y) in enumerate(s["pts"]):
                    (p.moveTo if i == 0 else p.lineTo)(*view.pt(x, y))
                if s["closed"]:
                    p.close()
            doing_fill = it["fill"] is not None
            doing_stroke = it["stroke"] is not None
            if doing_fill:
                c.setFillColor(it["fill"])
            if doing_stroke:
                c.setStrokeColor(it["stroke"])
                c.setLineWidth(max(0.05, it["sw"] * PX_PT * OPTS["streg"] * lw))
                if it["dash"]:
                    c.setDash([max(0.2, d * PX_PT) for d in it["dash"]])
                c.setLineJoin(1)
            if doing_fill or doing_stroke:
                c.drawPath(p, stroke=int(doing_stroke), fill=int(doing_fill), fillMode=1)
        elif it["kind"] == "text" and it["text"]:
            X, Y = view.pt(it["x"], it["y"])
            c.translate(X, Y)
            if it["rot"]:
                c.rotate(-it["rot"])
            font = "Helvetica-Bold" if it["bold"] else "Helvetica"
            size = it["size"] * k
            c.setFillColor(it["fill"] or black)
            c.setFont(font, size)
            {"middle": c.drawCentredString, "end": c.drawRightString}.get(it["anchor"], c.drawString)(0, 0, it["text"])
        c.restoreState()


SVG_LAYERS = LAYER_WALLS + LAYER_OPENINGS + LAYER_ROOMS


def draw_plan(c, view, world, rooms, room_tint=None, room_polys=None, highlight=(), names=True):
    """Selve plantegningen: OpenCalques egen grafik, ellers den enkle tegning."""
    if getattr(world, "svg", None):
        draw_svg(c, view, world.svg)
    else:
        for i, r in enumerate(rooms):
            if room_polys is None and r.polys and not r.leaked:
                draw_polys_even_odd(c, view, r.polys, ROOM_TINTS[i % len(ROOM_TINTS)])
        if room_polys is not None and room_tint is not None:
            draw_polys_even_odd(c, view, room_polys, room_tint)
        draw_walls(c, view, world.quads)
        draw_openings(c, view, world.openings)
        if names:
            draw_room_names(c, view, rooms)
    for o in world.openings:
        if o["id"] in highlight and o["host"]:
            t = o["t"] / 2 + 60
            E0, E1, rn = o["E0"], o["E1"], o["rn"]
            p = c.beginPath()
            for i, (x, y) in enumerate([(E0[0] + rn[0] * t, E0[1] + rn[1] * t), (E1[0] + rn[0] * t, E1[1] + rn[1] * t),
                                         (E1[0] - rn[0] * t, E1[1] - rn[1] * t), (E0[0] - rn[0] * t, E0[1] - rn[1] * t)]):
                (p.moveTo if i == 0 else p.lineTo)(*view.pt(x, y))
            p.close()
            c.setStrokeColor(ORANGE)
            c.setLineWidth(1.6)
            c.drawPath(p, stroke=1, fill=0)


def footer(c, label, page_no, total):
    c.setFont("Helvetica", 8)
    c.setFillColor(GREY_TXT)
    c.drawString(MARGIN, 7 * mm, label)
    c.drawRightString(PAGE_W - MARGIN, 7 * mm, T("page_of", n=page_no, t=total))
    c.setFillColor(black)


def text_field(c, name, x, y, w, h, tooltip="", multiline=False, size=11, maxlen=200):
    c.acroForm.textfield(
        name=name, x=x, y=y, width=w, height=h, tooltip=tooltip,
        borderWidth=0, borderColor=None, fillColor=FIELD_FILL, textColor=black,
        fontName="Helvetica", fontSize=size, maxlen=maxlen,
        fieldFlags="multiline" if multiline else "", forceBorder=False)


def fit_text(c, text, font, size, maxw):
    if c.stringWidth(text, font, size) <= maxw:
        return text
    while text and c.stringWidth(text + "...", font, size) > maxw:
        text = text[:-1]
    return text + "..."


def wrap(c, text, font, size, maxw):
    lines, cur = [], ""
    for w_ in text.split():
        test = (cur + " " + w_).strip()
        if c.stringWidth(test, font, size) > maxw and cur:
            lines.append(cur)
            cur = w_
        else:
            cur = test
    lines.append(cur)
    return lines


def draw_table(c, top, rows, row_h, tip_name):
    """rows: dict(label, desc, m, k). Returnerer y for tabellens bund."""
    cols = [14 * mm, 62 * mm, 34 * mm, CONTENT_W - 110 * mm]
    xs = [MARGIN]
    for w in cols:
        xs.append(xs[-1] + w)
    head_h = 8 * mm
    c.setFillColor(Color(0.9, 0.9, 0.9))
    c.rect(MARGIN, top - head_h, CONTENT_W, head_h, stroke=0, fill=1)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 10)
    for i, h in enumerate([T("col_measure"), T("col_description"), T("col_measured"), T("col_comment")]):
        c.drawString(xs[i] + 2 * mm, top - head_h + 2.6 * mm, h)
    y = top - head_h
    for r in rows:
        y -= row_h
        c.setFont("Helvetica-Bold", 14)
        c.setFillColor(dim_color(r["m"][2:]) if r["m"].startswith("m_") else BLUE)
        c.drawCentredString((xs[0] + xs[1]) / 2, y + row_h / 2 - 2.2 * mm, r["label"])
        c.setFillColor(black)
        c.setFont("Helvetica", 9)
        lines = wrap(c, r["desc"], "Helvetica", 9, cols[1] - 4 * mm)
        nl = len(lines[:3])
        ty = y + row_h / 2 + (nl - 1) * 5.2 - 3.0
        for ln in lines[:3]:
            c.drawString(xs[1] + 2 * mm, ty, ln)
            ty -= 10.4
        c.drawRightString(xs[3] - 2 * mm, y + row_h / 2 - 1.5 * mm, "mm")
        # skjult felt med målets tag, så indlæsningen kan skrive tagget tilbage i OpenCalque-filen
        c.acroForm.textfield(name="t_" + r["m"][2:], x=xs[0], y=y, width=1, height=1, value=str(r["label"]),
                             borderWidth=0, borderColor=None, fillColor=None, fieldFlags="readOnly",
                             annotationFlags="hidden", fontSize=1)
        text_field(c, r["m"], xs[2] + 1 * mm, y + 1 * mm, cols[2] - 11 * mm, row_h - 2 * mm,
                   f"{tip_name} - {r['label']} (mm)", size=12, maxlen=20)
        text_field(c, r["k"], xs[3] + 1 * mm, y + 1 * mm, cols[3] - 2 * mm, row_h - 2 * mm,
                   f"{tip_name} - {T('col_comment')} {r['label']}", multiline=True, size=9, maxlen=500)
    c.setStrokeColor(Color(0.5, 0.5, 0.5))
    c.setLineWidth(0.5)
    for yy in [top, top - head_h] + [top - head_h - row_h * (i + 1) for i in range(len(rows))]:
        c.line(MARGIN, yy, MARGIN + CONTENT_W, yy)
    for xx in xs:
        c.line(xx, top, xx, y)
    return y


def title_block_fields(c, y):
    c.setFont("Helvetica", 10)
    c.setFillColor(black)
    c.drawString(MARGIN, y + 1.5 * mm, T("measured_by"))
    text_field(c, "opmaalt_af", MARGIN + 24 * mm, y - 1.5 * mm, 68 * mm, 7 * mm, T("measured_by_tip"))
    c.drawString(MARGIN + 105 * mm, y + 1.5 * mm, T("date"))
    text_field(c, "dato", MARGIN + 119 * mm, y - 1.5 * mm, 40 * mm, 7 * mm, T("date_tip"))


def plan_bbox(world):
    xs = [p[0] for q in world.quads for p in q]
    ys = [p[1] for q in world.quads for p in q]
    return (min(xs), min(ys), max(xs), max(ys))


def chunks(lst, n):
    return [lst[i:i + n] for i in range(0, len(lst), n)] or [[]]


def heading(c, kind, title):
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(MARGIN, PAGE_H - MARGIN - 8 * mm, T("title_" + kind))
    c.setFont("Helvetica", 12)
    c.drawString(MARGIN, PAGE_H - MARGIN - 15 * mm, title)


def help_block(c, kind, y):
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(MARGIN, y, T("how_to"))
    c.setFont("Helvetica", 9)
    lines = list(TEXTS[LANG]["help_" + kind])
    if kind == "doervindue" and not OPTS.get("uden_hoejde"):
        lines[-1] += " " + T("help_height")
    if kind == "rum" and OPTS.get("has_heights"):
        lines.append(T("help_heights"))
    for ln in lines:
        for part in wrap(c, ln, "Helvetica", 9, CONTENT_W):
            y -= 4.5 * mm
            c.drawString(MARGIN, y, part)
    return y


def draw_room_names(c, view, rooms):
    c.setFont("Helvetica", 8)
    c.setFillColor(GREY_TXT)
    for r in rooms:
        if r.point[0] is not None and not r.leaked:
            c.drawCentredString(*view.pt(*r.point), r.name)


def overview_box(c, world, rooms, box, ms=(), tint=True, openings_hl=(), tags=(), names=True, draw_dims=True, group_tags=()):
    pts = [(plan_bbox(world)[:2]), plan_bbox(world)[2:]]
    for m in ms:
        pts += [m["a"], m["b"], m["a2"], m["b2"]]
    view = View((min(p[0] for p in pts), min(p[1] for p in pts),
                 max(p[0] for p in pts), max(p[1] for p in pts)), box, margin=200)
    c.saveState()
    clip_to(c, box)
    draw_plan(c, view, world, rooms, highlight=openings_hl, names=names)
    if draw_dims:
        for m in ms:
            draw_dimension(c, view, m)
    for g in group_tags:
        m0 = g[0]
        ux, uy = m0["u"]
        X, Y = view.pt(m0["a2"][0] - ux * 450, m0["a2"][1] - uy * 450)
        letter = m0["group"]
        c.setStrokeColor(group_color(g))
        c.setLineWidth(0.5)
        c.setDash(1.5, 1.5)
        c.line(X, Y, *view.pt(*m0["a"]))       # stiplet henvisning til gruppens fælles nulpunkt
        c.setDash()
        c.setFont("Helvetica-Bold", 12)
        w = c.stringWidth(letter, "Helvetica-Bold", 12) + 1.6 * mm
        c.setFillColor(white)
        c.rect(X - w / 2, Y - 3 * mm, w, 6 * mm, stroke=0, fill=1)
        c.setFillColor(group_color(g))
        c.drawCentredString(X, Y - 4.2, letter)
    for o in tags:
        mid = ((o["E0"][0] + o["E1"][0]) / 2, (o["E0"][1] + o["E1"][1]) / 2)
        ns = (o["rn"][0] * o["swing"], o["rn"][1] * o["swing"])
        draw_tag(c, *view.pt(mid[0] - ns[0] * (o["t"] / 2 + 380), mid[1] - ns[1] * (o["t"] / 2 + 380)),
                 o["tag"], size=8)
    c.restoreState()
    box_frame(c, box)
    caption(c, view, box)
    return view


# ============================================================ RUM-PDF
def page_plan_rum(c, title, world, rooms, page_of_room, total, ctrl_page):
    heading(c, "rum", title)
    box_h = 140 * mm
    box = (MARGIN, PAGE_H - MARGIN - 22 * mm - box_h, CONTENT_W, box_h)
    view = overview_box(c, world, rooms, box, names=False)   # rumnavne med sidehenvisning tegnes herunder
    if not getattr(world, "svg", None):
        c.saveState()
        clip_to(c, box)
        for r in rooms:
            x, y = view.pt(*r.point)
            c.setFillColor(black)
            c.setFont("Helvetica-Bold", 10)
            c.drawCentredString(x, y + 2, r.name)
            c.setFont("Helvetica", 8)
            pg = page_of_room.get(r.id)
            if pg:
                c.drawCentredString(x, y - 9, T("room_page", n=pg))
        c.restoreState()
    y = help_block(c, "rum", box[1] - 14 * mm)
    title_block_fields(c, y - 10 * mm)
    if getattr(world, "svg", None):
        y -= 22 * mm
        c.setFont("Helvetica-Bold", 10)
        c.setFillColor(black)
        c.drawString(MARGIN, y, T("rooms_heading"))
        c.setFont("Helvetica", 8)
        listed = [r for r in rooms if page_of_room.get(r.id)]
        colw = CONTENT_W / 3
        per_col = max(1, int((y - MARGIN - 6 * mm) / (4.2 * mm)))
        for i, r in enumerate(listed[:per_col * 3]):
            col, row = divmod(i, per_col)
            yy = y - 5 * mm - row * 4.2 * mm
            c.drawString(MARGIN + col * colw, yy, fit_text(c, r.name, "Helvetica", 8, colw - 16 * mm))
            c.drawRightString(MARGIN + (col + 1) * colw - 4 * mm, yy, T("pg", n=page_of_room[r.id]))
    footer(c, f"{T('title_rum')} - {title}", 1, total)
    c.showPage()


def page_room(c, title, world, room, rooms, tint, measures, page_no, total, continued):
    name = room.name if room else T("other_measures")
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(MARGIN, PAGE_H - MARGIN - 8 * mm, name + (" " + T("continued") if continued else ""))
    box_h = 125 * mm
    box = (MARGIN, PAGE_H - MARGIN - 14 * mm - box_h, CONTENT_W, box_h)
    allm = room.measures if room else measures
    pts = [p for m in allm for p in (m["a"], m["b"], m["a2"], m["b2"])]
    if room and room.bbox:
        pts += [room.bbox[:2], room.bbox[2:]]
    view = View((min(p[0] for p in pts), min(p[1] for p in pts),
                 max(p[0] for p in pts), max(p[1] for p in pts)), box, margin=450)
    c.saveState()
    clip_to(c, box)
    draw_plan(c, view, world, rooms, room_tint=tint, room_polys=(room.polys if room and room.polys and not room.leaked else None))
    for m in allm:
        if m.get("kind") == "height":
            draw_height(c, view, m)
        else:
            draw_dimension(c, view, m)
    c.restoreState()
    box_frame(c, box)
    caption(c, view, box)
    rows = [dict(label=m["label"], desc=m["desc"], m="m_" + m["id"], k="k_" + m["id"]) for m in measures]
    draw_table(c, box[1] - 10 * mm, rows, ROW_H, name)
    footer(c, f"{T('title_rum')} - {title}", page_no, total)
    c.showPage()


def page_control(c, title, world, rooms, allctl, measures, page_no, total, continued):
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(MARGIN, PAGE_H - MARGIN - 8 * mm, T("control_title") + (" " + T("continued") if continued else ""))
    box_h = 125 * mm
    box = (MARGIN, PAGE_H - MARGIN - 14 * mm - box_h, CONTENT_W, box_h)
    overview_box(c, world, rooms, box, ms=allctl)
    rows = [dict(label=m["label"], desc=m["desc"], m="m_" + m["id"], k="k_" + m["id"]) for m in measures]
    draw_table(c, box[1] - 10 * mm, rows, ROW_H, T("control_title"))
    footer(c, f"{T('title_rum')} - {title}", page_no, total)
    c.showPage()


# ------------------------------------------------------------ højdepunkter (survey.height)
HEIGHT_KIND = "survey.height"


def height_points(doc, items):
    """Mærker af typen survey.height (Height point, survey), uanset lag."""
    out = []
    for n in items:
        if n.get("type") != "parametric" or n.get("kind") != HEIGHT_KIND:
            continue
        p = (float(n.get("x", 0)), float(n.get("y", 0)))
        props = n.get("props") or {}
        col = ((doc.get("layers") or {}).get(n.get("layer")) or {}).get("color")
        out.append(dict(node=n, id=n["id"], kind="height", length=0.0, a=p, b=p, a2=p, b2=p, u=(1.0, 0.0),
                        label=(str(props.get("tag") or "").strip() or None), desc=None, color=col, group=None))
    out.sort(key=lambda m: m["node"].get("order", ""))
    return out


def height_position(m, bbox):
    if not bbox:
        return T("hpos_mid") + " " + T("in_room")
    w = max(bbox[2] - bbox[0], 1)
    h = max(bbox[3] - bbox[1], 1)
    fx = (m["a"][0] - bbox[0]) / w
    fy = (m["a"][1] - bbox[1]) / h
    parts = []
    if fy < 0.33:
        parts.append(T("hpos_top"))
    elif fy > 0.67:
        parts.append(T("hpos_bottom"))
    if fx < 0.33:
        parts.append(T("hpos_left"))
    elif fx > 0.67:
        parts.append(T("hpos_right"))
    return " ".join(parts or [T("hpos_mid")]) + " " + T("in_room")


def assign_heights(rooms, heights, unassigned):
    """Lægger hvert højdepunkt i det rum, det ligger i. Tag: eget tag, ellers H1, H2 ..."""
    placed = {}
    for m in heights:
        room = next((r for r in rooms if not r.leaked and r.contains(*m["a"])), None)
        (room.measures if room else unassigned).append(m)
        placed.setdefault(room.id if room else None, (room, []))[1].append(m)
    for room, ms in placed.values():
        pool = room.measures if room else unassigned
        used = {x["label"] for x in pool if x["label"]}
        k = 1
        for m in ms:
            if not m["label"]:
                while f"H{k}" in used:
                    k += 1
                m["label"] = f"H{k}"
                used.add(m["label"])
            m["desc"] = T("height_desc", pos=height_position(m, room.bbox if room else None)) if room else T("no_room_dim")


def draw_height(c, view, m):
    """Mærket tegnes som i OpenCalque (cirkel med to sorte kvarte); tagget står ved siden af."""
    X, Y = view.pt(*m["a"])
    r = 2.4 * mm
    dark = HexColor("#1f1f1f")
    c.saveState()
    c.setStrokeColor(dark)
    c.setFillColor(white)
    c.setLineWidth(0.5)
    c.circle(X, Y, r, stroke=1, fill=1)
    c.setFillColor(dark)
    for a0 in (0, 180):
        p = c.beginPath()
        p.moveTo(X, Y)
        p.arcTo(X - r, Y - r, X + r, Y + r, startAng=a0, extent=90)
        p.close()
        c.drawPath(p, stroke=0, fill=1)
    try:
        color = readable(HexColor(m["color"])) if m.get("color") else BLUE
    except Exception:
        color = BLUE
    tag = m["label"] or ""
    w = c.stringWidth(tag, "Helvetica-Bold", 10) + 1.6 * mm
    c.setFillColor(white)
    c.rect(X + r + 0.8 * mm, Y - 1.4 * mm, w, 4.6 * mm, stroke=0, fill=1)
    c.setFillColor(color)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(X + r + 1.6 * mm, Y - 0.2 * mm, tag)
    c.restoreState()


def make_rum_pdf(out, title, world, rooms, unassigned, controls, source):
    sections = [(r, chunks(r.measures, ROWS_PER_PAGE)) for r in rooms if r.measures]
    if unassigned:
        sections.append((None, chunks(unassigned, ROWS_PER_PAGE)))
    page_of_room, n = {}, 2
    for r, ch in sections:
        if r:
            page_of_room[r.id] = n
        n += len(ch)
    ctrl_chunks = chunks(controls, ROWS_PER_PAGE) if controls else []
    ctrl_page = n if controls else None
    total = n - 1 + len(ctrl_chunks)
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle(f"{T('title_rum')} - {title}")
    c.setAuthor("OpenCalque opmålingsskema")
    page_plan_rum(c, title, world, rooms, page_of_room, total, ctrl_page)
    no = 2
    for r, ch in sections:
        for ci, chunk in enumerate(ch):
            tint = ROOM_TINTS[rooms.index(r) % len(ROOM_TINTS)] if r else None
            page_room(c, title, world, r, rooms, tint, chunk, no, total, ci > 0)
            no += 1
    for ci, chunk in enumerate(ctrl_chunks):
        page_control(c, title, world, rooms, controls, chunk, no, total, ci > 0)
        no += 1
    c.save()
    man = dict(source=source, type="rum", lang=LANG, generated=datetime.now().isoformat(timespec="seconds"),
               rooms=[], control=[])
    mrow = lambda m: dict(dimension_id=m["id"], label=m["label"], description=m["desc"],
                          field_measure="m_" + m["id"], field_comment="k_" + m["id"],
                          **(dict(kind="height") if m.get("kind") == "height" else dict(planned_mm=round(m["length"], 1))))
    for r, ch in sections:
        meas = r.measures if r else unassigned
        man["rooms"].append(dict(room_id=r.id if r else None, name=r.name if r else T("other_measures"),
                                 page=page_of_room.get(r.id) if r else None, measures=[mrow(m) for m in meas]))
    man["control"] = [mrow(m) for m in controls]
    return total, man


# ============================================== LISTE-PDF (murtykkelse, facade)
def group_key(m):
    """Mål i samme OpenCalque-gruppe hører sammen; ellers mål med samme startpunkt (baseline)."""
    return ("g", m["ogroup"]) if m.get("ogroup") else (round(m["a"][0]), round(m["a"][1]))


def list_groups(kind, ms):
    """Facade: mål i samme OpenCalque-gruppe (eller med samme startpunkt) er en gruppe og står på samme side."""
    key = group_key
    cnt = {}
    for m in ms:
        cnt[key(m)] = cnt.get(key(m), 0) + 1
    out, seen = [], set()
    for m in ms:
        if kind == "facade" and cnt[key(m)] > 1:
            if key(m) in seen:
                continue
            seen.add(key(m))
            out.append([x for x in ms if key(x) == key(m)])
        else:
            out.append([m])
    return out


def page_list_overview(c, kind, title, world, rooms, ms, total, page_of):
    heading(c, kind, title)
    box_h = 140 * mm
    box = (MARGIN, PAGE_H - MARGIN - 22 * mm - box_h, CONTENT_W, box_h)
    groups = list_groups(kind, ms)
    fac = kind == "facade"
    overview_box(c, world, rooms, box, ms=ms, draw_dims=not fac, group_tags=groups if fac else ())
    y = help_block(c, kind, box[1] - 12 * mm)
    title_block_fields(c, y - 10 * mm)
    y -= 22 * mm
    c.setFont("Helvetica-Bold", 10)
    c.setFillColor(black)
    c.drawString(MARGIN, y, T("measures_heading") + "  (" + T("count_measures", n=len(groups) if fac else len(ms)) + ")")
    c.setFont("Helvetica", 8)
    colw = CONTENT_W / 2
    per_col = max(1, int((y - MARGIN - 6 * mm) / (4.2 * mm)))
    entries = [(g[0]["group"] if fac else g[0]["label"],
                g[0]["desc"] + (f" ({len(g)})" if fac and len(g) > 1 else ""), page_of[g[0]["id"]])
               for g in (groups if fac else [[m] for m in ms])]
    for i, (lab, desc, pgn) in enumerate(entries[:per_col * 2]):
        col, row = divmod(i, per_col)
        yy = y - 5 * mm - row * 4.2 * mm
        c.drawString(MARGIN + col * colw, yy, fit_text(c, f"{lab}  {desc}", "Helvetica", 8, colw - 18 * mm))
        c.drawRightString(MARGIN + (col + 1) * colw - 6 * mm, yy, T("pg", n=pgn))
    if len(entries) > per_col * 2:
        c.drawString(MARGIN, MARGIN + 1 * mm, T("more_items", n=len(entries) - per_col * 2))
    footer(c, f"{T('title_' + kind)} - {title}", 1, total)
    c.showPage()


def page_list_detail(c, kind, title, world, rooms, group, chunk, page_no, total, continued):
    a, b = group[0]["label"], group[-1]["label"]
    if kind == "facade":
        head = T("measure_one", a=group[0]["group"])
    else:
        head = T("measure_one", a=a) if len(group) == 1 else T("measure_range", a=a, b=b)
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", 22)
    c.drawString(MARGIN, PAGE_H - MARGIN - 8 * mm, head + (" " + T("continued") if continued else ""))
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY_TXT)
    c.drawString(MARGIN, PAGE_H - MARGIN - 13.5 * mm, f"{T('title_' + kind)} - {group[0]['desc'] if len(group) == 1 else T('count_measures', n=len(group))}")
    box_h = 125 * mm
    box = (MARGIN, PAGE_H - MARGIN - 16 * mm - box_h, CONTENT_W, box_h)
    pts = [p for m in group for p in (m["a"], m["b"], m["a2"], m["b2"])]
    view = View((min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts)),
                box, margin=450, min_size=(3000, 2000))
    c.saveState()
    clip_to(c, box)
    draw_plan(c, view, world, rooms)
    for m in group:
        draw_dimension(c, view, m)
    c.restoreState()
    box_frame(c, box)
    rows = [dict(label=m["label"], desc=m["desc"], m="m_" + m["id"], k="k_" + m["id"]) for m in chunk]
    draw_table(c, box[1] - 10 * mm, rows, ROW_H, head)
    footer(c, f"{T('title_' + kind)} - {title}", page_no, total)
    c.showPage()


def make_list_pdf(out, kind, title, world, rooms, ms, source):
    groups = list_groups(kind, ms)
    DIM_ANY["force"] = None
    if kind == "facade" and OPTS.get("svg"):      # lagets farve = farven på de mål, der står alene (ikke baseline-grupper)
        for g in groups:
            inf = DIM_SVG.get(g[0]["id"]) if len(g) == 1 else None
            if inf is not None and inf["elems"]:
                DIM_ANY["force"] = inf["color"]
                break
    page_of, n = {}, 2
    for g in groups:
        for m in g:
            page_of[m["id"]] = n
        n += len(chunks(g, ROWS_PER_PAGE))
    total = n - 1
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle(f"{T('title_' + kind)} - {title}")
    c.setAuthor("OpenCalque opmålingsskema")
    page_list_overview(c, kind, title, world, rooms, ms, total, page_of)
    no = 2
    for g in groups:
        for ci, chunk in enumerate(chunks(g, ROWS_PER_PAGE)):
            page_list_detail(c, kind, title, world, rooms, g, chunk, no, total, ci > 0)
            no += 1
    c.save()
    man = dict(source=source, type=kind, lang=LANG, generated=datetime.now().isoformat(timespec="seconds"),
               measures=[dict(dimension_id=m["id"], label=m["label"], description=m["desc"], page=page_of[m["id"]],
                              field_measure="m_" + m["id"], field_comment="k_" + m["id"],
                              planned_mm=round(m["length"], 1)) for m in ms])
    return total, man


# =========================================== DØRE OG VINDUER
def opening_block(c, world, rooms, o, top, box_h, row_h, compact, gap_after):
    win = o["kind"] == "arch.window"
    head = 16 if compact else 22
    c.setFillColor(black)
    c.setFont("Helvetica-Bold", head)
    c.drawString(MARGIN, top - (7 if compact else 8) * mm,
                 T("window_title" if win else "door_title", tag=o["tag"]))
    a, b = o["names"].get(1), o["names"].get(-1)
    parts = []
    if a or b:
        parts.append(T("between", b=b or T("unknown_room"), a=a or T("unknown_room")))
    parts.append(T("type_lbl", t={"Single": T("type_single"), "Double": T("type_double")}.get(o["type"], o["type"])))
    if not win and o["type"] in ("Single", "Double"):
        parts.append(T("hinge_note"))
    c.setFont("Helvetica", 9)
    c.setFillColor(GREY_TXT)
    c.drawString(MARGIN, top - (12 if compact else 13.5) * mm, "   |   ".join(parts))
    c.setFillColor(black)
    box = (MARGIN, top - 16 * mm - box_h, CONTENT_W, box_h)
    rows, lines = door_measures(o)
    g = o["geo"]
    E0, E1 = o["E0"], o["E1"]
    mid = ((E0[0] + E1[0]) / 2, (E0[1] + E1[1]) / 2)
    pts = [E0, E1]
    for ln in lines:
        pts += [ln["a"], ln["b"], ln["a2"], ln["b2"]]
    for sh in leaf_shapes(o):
        pts += sh["arc"]
    if not lines:
        pts += [(mid[0] - 1500, mid[1] - 1500), (mid[0] + 1500, mid[1] + 1500)]
    view = View((min(p[0] for p in pts), min(p[1] for p in pts),
                 max(p[0] for p in pts), max(p[1] for p in pts)), box,
                margin=450, min_size=(3600, 2400))
    c.saveState()
    clip_to(c, box)
    draw_plan(c, view, world, rooms, highlight={o["id"]})
    for ln in lines:
        draw_dimension(c, view, ln)
    draw_tag(c, box[0] + 11 * mm, box[1] + box_h - 6 * mm, o["tag"], size=11)
    c.restoreState()
    box_frame(c, box)
    caption(c, view, box)
    if not g and not lines:
        c.setFillColor(ORANGE)
        c.setFont("Helvetica-Bold", 8)
        c.drawString(MARGIN + 22 * mm, box[1] + box_h - 7 * mm,
                     T("not_on_wall_window" if win else "not_on_wall_door"))
    return draw_table(c, box[1] - gap_after, rows, row_h, T("window_title" if win else "door_title", tag=o["tag"]))


def page_plan_items(c, title, world, rooms, items, page_of, total):
    heading(c, "doervindue", title)
    box_h = 112 * mm
    box = (MARGIN, PAGE_H - MARGIN - 22 * mm - box_h, CONTENT_W, box_h)
    overview_box(c, world, rooms, box, openings_hl={o["id"] for o in items}, tags=items)
    y = help_block(c, "doervindue", box[1] - 12 * mm)
    y -= 9 * mm
    title_block_fields(c, y)
    y -= 9 * mm
    c.setFont("Helvetica-Bold", 10)
    c.drawString(MARGIN, y, T("items_heading"))
    c.setFont("Helvetica", 8)
    colw = CONTENT_W / 3
    per_col = max(1, int((y - MARGIN - 6 * mm) / (4.2 * mm)))
    for i, o in enumerate(items[:per_col * 3]):
        col, row = divmod(i, per_col)
        names = [x for x in (o["names"].get(-1), o["names"].get(1)) if x]
        txt = fit_text(c, f"{o['tag']}  {' / '.join(names)}", "Helvetica", 8, colw - 16 * mm)
        yy = y - 5 * mm - row * 4.2 * mm
        c.drawString(MARGIN + col * colw, yy, txt)
        c.drawRightString(MARGIN + (col + 1) * colw - 4 * mm, yy, T("pg", n=page_of[o["id"]]))
    if len(items) > per_col * 3:
        c.drawString(MARGIN, MARGIN + 1 * mm, T("more_items", n=len(items) - per_col * 3))
    footer(c, f"{T('title_doervindue')} - {title}", 1, total)
    c.showPage()


def make_items_pdf(out, title, world, rooms, items, per_page, source):
    n_pages = 1 + math.ceil(len(items) / per_page)
    page_of = {o["id"]: 2 + i // per_page for i, o in enumerate(items)}
    c = canvas.Canvas(out, pagesize=A4)
    c.setTitle(f"{T('title_doervindue')} - {title}")
    c.setAuthor("OpenCalque opmålingsskema")
    page_plan_items(c, title, world, rooms, items, page_of, n_pages)
    for pi in range(n_pages - 1):
        group = items[pi * per_page:(pi + 1) * per_page]
        for k, o in enumerate(group):
            if per_page == 1:
                opening_block(c, world, rooms, o, PAGE_H - MARGIN, 125 * mm, ROW_H, False, 10 * mm)
            else:
                top = PAGE_H - MARGIN - k * 136 * mm
                opening_block(c, world, rooms, o, top, 66 * mm, 9 * mm, True, 8 * mm)
                if k == 0 and len(group) > 1:
                    c.setStrokeColor(Color(0.6, 0.6, 0.6))
                    c.setDash(3, 3)
                    c.line(MARGIN, top - 134.5 * mm, PAGE_W - MARGIN, top - 134.5 * mm)
                    c.setDash()
        footer(c, f"{T('title_doervindue')} - {title}", pi + 2, n_pages)
        c.showPage()
    c.save()
    man = dict(source=source, type="doervindue", lang=LANG,
               generated=datetime.now().isoformat(timespec="seconds"), items=[])
    for o in items:
        rows, _ = door_measures(o)
        man["items"].append(dict(
            id=o["id"], kind=o["kind"], tag=o["tag"], page=page_of[o["id"]],
            host_wall=o["host"]["id"] if o["host"] else None,
            rooms=dict(plus_side=o["names"].get(1), minus_side=o["names"].get(-1)),
            measured_from=o["names"].get(o["side"]), opening_type=o["type"],
            framed=o["framed"], hinge=("left" if o["hinge_left"] else "right"), swing_side=o["swing"],
            measures=[dict(code=r["code"], label=r["label"], description=r["desc"],
                           field_measure=r["m"], field_comment=r["k"],
                           planned_mm=None if r["planned"] is None else round(r["planned"], 1))
                      for r in rows]))
    return n_pages, man


# ================================================== MÅL-OPSAMLING
def dims_in(items, ids):
    ds = [n for n in items if n["type"] == "dimension" and n.get("layer") in ids]
    ds.sort(key=lambda n: n.get("order", ""))
    return ds


def top_group(nodes, node):
    """Det øverste OpenCalque-gruppe-id, målet ligger i (undergrupper regnes med), ellers None."""
    top, cur, guard = None, node.get("parent"), 0
    while cur and guard < 50:
        p = nodes.get(cur)
        if not p or p.get("type") != "group":
            break
        top, cur, guard = cur, p.get("parent"), guard + 1
    return top


def dim_item(d):
    a, b, a2, b2, L, u = dim_geometry(d)
    meta = d.get("meta") or {}
    return dict(node=d, id=d["id"], length=L, a=a, b=b, a2=a2, b2=b2, u=u,
                label=own_tag(d, meta), desc=meta.get("description"))


def orient_key(u):
    ang = abs(math.degrees(math.atan2(u[1], u[0]))) % 180
    return "h" if (ang < 5 or ang > 175) else "v" if 85 < ang < 95 else "d"


def rooms_at(rooms, x, y):
    return [r.name for r in rooms if not r.leaked and r.contains(x, y)]


def number_list(ms, kind, rooms, prefix=""):
    """Nummererer mål 1,2,... (evt. med præfiks) og skriver beskrivelser. Mål med fælles start grupperes."""
    gkey = group_key if kind == "facade" else (lambda m: (round(m["a"][0]), round(m["a"][1])))
    bkey = lambda m: (round(m["a"][0]), round(m["a"][1]))
    counts = {}
    for m in ms:
        counts[gkey(m)] = counts.get(gkey(m), 0) + 1
    ordered, seen = [], set()
    for m in ms:
        k = gkey(m)
        if counts[k] > 1 and kind in ("facade", "control"):
            if k in seen:
                continue
            seen.add(k)
            members = [x for x in ms if gkey(x) == k]
            first = {}
            for x in members:
                first.setdefault(bkey(x), len(first))
            members.sort(key=lambda x: first[bkey(x)])   # mål fra samme nulpunkt står samlet
            ordered += members
        else:
            ordered.append(m)
    bcounts = {}
    for m in ms:
        bcounts[bkey(m)] = bcounts.get(bkey(m), 0) + 1
    groups = {}
    for m in ordered:
        k = bkey(m)
        if bcounts[k] > 1 and kind in ("facade", "control") and k not in groups:
            groups[k] = f"N{len(groups) + 1}"
    if kind == "facade":
        letters = lambda n: chr(65 + n % 26) * (n // 26 + 1)
        gi, done = 0, {}
        for m in ordered:
            k = gkey(m)
            if k not in done:
                done[k] = [letters(gi), 0]
                gi += 1
            done[k][1] += 1
            m["group"] = done[k][0]
            m["label"] = m["label"] or (done[k][0] + (str(done[k][1]) if counts[k] > 1 else ""))
    for i, m in enumerate(ordered, 1):
        m["label"] = m["label"] or f"{prefix}{i}"
        if m["desc"]:
            continue
        o = orient_key(m["u"])
        if kind == "facade":
            d = T("fac_" + o)
            if bkey(m) in groups:
                d += " (" + T("zero_group", g=groups[bkey(m)]) + ")"
        elif kind == "control":
            d = T("control_" + o)
            names, L = [], m["length"]
            for s in range(0, 21):
                x = m["a"][0] + (m["b"][0] - m["a"][0]) * s / 20
                y = m["a"][1] + (m["b"][1] - m["a"][1]) * s / 20
                for nm in rooms_at(rooms, x, y):
                    if nm not in names:
                        names.append(nm)
            if names:
                d += " - " + T("control_through", rooms=", ".join(names))
        else:   # murtykkelse
            mx, my = (m["a"][0] + m["b"][0]) / 2, (m["a"][1] + m["b"][1]) / 2
            off = m["length"] / 2 + 250
            s1 = rooms_at(rooms, mx + m["u"][0] * off, my + m["u"][1] * off)
            s2 = rooms_at(rooms, mx - m["u"][0] * off, my - m["u"][1] * off)
            if s1 and s2 and s1[0] != s2[0]:
                d = T("wall_between", a=s2[0], b=s1[0])
            elif s1 or s2:
                d = T("wall_at", room=(s1 or s2)[0])
            else:
                d = T("wall_plain")
        m["desc"] = d
    return ordered


# ================================================================= main
def save_manifest(path, man):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(man, f, ensure_ascii=False, indent=2)


def run_type(kind, lang, doc, items, args, prefix, base_world_cache):
    set_lang(lang)
    title = (doc.get("info") or {}).get("project") or doc.get("name") or "Opmåling"
    wall_ids = layer_ids_any(doc, LAYER_WALLS)
    if not wall_ids:
        warn(f"lagene {', '.join(LAYER_WALLS)} findes ikke (lag: {', '.join(layer_names(doc))}) - bruger alle vægge")
        wall_ids = None
    op_ids = layer_ids_any(doc, LAYER_OPENINGS)
    s_ids = layer_ids_any(doc, TYPES[kind]["layers"])
    ckey = (kind == "doervindue", tuple(sorted(op_ids)))
    world = base_world_cache.get(ckey)
    if world is None:
        world = build_world(items, wall_ids, op_ids if op_ids else set())
        world.svg = None
        if OPTS["svg"]:
            lay = [n for n in SVG_LAYERS if layer_ids(doc, n)]      # kun lag, der findes i tegningen
            s_all = layer_ids_any(doc, [n for t in TYPES.values() for n in t["layers"]])
            dim_ids = [n["id"] for n in items if n["type"] == "dimension" and n.get("layer") in s_all]
            world.svg = load_svg(lay, dim_ids)
        base_world_cache[ckey] = world

    # rum (A.Area-Otln)
    room_ids = layer_ids_any(doc, LAYER_ROOMS)
    sel = (lambda n: n.get("layer") in room_ids) if room_ids else (lambda n: True)
    if not room_ids:
        warn(f"laget A.Area-Otln findes ikke - bruger alle rum")
    room_nodes = [n for n in items if n["type"] == "room" and sel(n)]
    poly_nodes = [n for n in items if room_ids and sel(n) and n.get("name") and
                  ((n["type"] == "polyline" and n.get("closed")) or n["type"] == "rect")]
    rooms = make_rooms(world, room_nodes, poly_nodes)
    out = f"{prefix}_{kind}_{lang}.pdf"

    if kind == "doervindue":
        ddims = dims_in(items, layer_ids_any(doc, ["S.Door"]))
        wdims = dims_in(items, layer_ids_any(doc, ["S.Window"]))
        if not ddims and not wdims:
            warn("ingen dimensioner i lagene S.Door / S.Window - springer over")
            return None
        doors = [o for o in world.openings if o["kind"] == "arch.door"]
        wins = [o for o in world.openings if o["kind"] == "arch.window"]
        for o in doors + wins:
            o["dims"] = []
        assign_dims_to_openings(ddims, doors)
        assign_dims_to_openings(wdims, wins)
        doors = [o for o in doors if o["dims"]]
        wins = [o for o in wins if o["dims"]]
        auto = assign_tags(doors, T("tag_door")) + assign_tags(wins, T("tag_window"))
        if auto:
            warn(T("warn_untagged", n=len(auto), tags=", ".join(o["tag"] for o in auto)))
        mid = lambda o: ((o["E0"][0] + o["E1"][0]) / 2, (o["E0"][1] + o["E1"][1]) / 2)
        items_all = route_sorted(doors, mid) + route_sorted(wins, mid)
        for o in items_all:
            compute_door(o, world, rooms)
            set_measure_side(o)
            if o["host"] is None:
                warn(f"{o['tag']} ({o['id']}) sidder ikke på en væg")
        total, man = make_items_pdf(out, title, world, rooms, items_all, args.doere_pr_side, args.tegning)
        if args.gem_tags and auto:
            with open(args.tegning, encoding="utf-8") as f:
                raw = json.load(f)
            for o in auto:
                raw["nodes"][o["id"]]["name"] = o["tag"]
            outp = prefix + "_med_tags.opencalque"
            with open(outp, "w", encoding="utf-8") as f:
                json.dump(raw, f, ensure_ascii=False, indent=2)
            print("  Skrev " + outp)
    elif kind == "rum":
        room_dim_ids = layer_ids_any(doc, ["S.Room"])
        ctrl_ids = layer_ids_any(doc, ["S.Room_control"])
        dims = dims_in(items, room_dim_ids)
        ctl = dims_in(items, ctrl_ids)
        heights = height_points(doc, items)
        OPTS["has_heights"] = bool(heights)
        if not dims and not ctl and not heights:
            warn("ingen dimensioner i S.Room / S.Room_control og ingen højdepunkter - springer rum-skemaet over")
            return None
        unassigned = assign_dimensions(rooms, dims) if dims else []
        if heights:
            assign_heights(rooms, heights, unassigned)
        controls = number_list([dim_item(d) for d in ctl], "control", rooms, prefix="K")
        total, man = make_rum_pdf(out, title, world, rooms, unassigned, controls, args.tegning)
    else:
        dims = dims_in(items, s_ids)
        if not dims:
            warn(f"ingen dimensioner i laget {TYPES[kind]['layers'][0]} - springer {kind} over")
            return None
        ms = [dim_item(d) for d in dims]
        if kind == "facade":
            for m in ms:
                m["ogroup"] = top_group(doc.get("nodes") or {}, m["node"])
        ms = number_list(ms, kind, rooms)
        total, man = make_list_pdf(out, kind, title, world, rooms, ms, args.tegning)
    save_manifest(out[:-4] + "_manifest.json", man)
    return f"{out} ({total} sider)"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tegning")
    ap.add_argument("-o", "--output", default=None,
                    help="filnavn-præfiks, giver <præfiks>_<type>_<sprog>.pdf")
    ap.add_argument("--type", choices=list(TYPES) + ["alle"], default="alle")
    ap.add_argument("--lang", choices=LANGUAGES + ["alle"], default="da")
    ap.add_argument("--doere-pr-side", type=int, choices=[1, 2], default=1)
    ap.add_argument("--maaleside", choices=["modsat", "sving"], default="modsat",
                    help="mållinjer på siden modsat dørens svingretning (standard) eller på svingsiden")
    ap.add_argument("--sving-omvendt", action="store_true",
                    help="vend antagelsen om, hvilken side dørbladet svinger til")
    ap.add_argument("--haengsel-omvendt", action="store_true",
                    help="vend antagelsen om, hvilken ende af åbningen hængslet sidder i")
    ap.add_argument("--med-hoejde", action="store_true",
                    help="døre/vinduer: tag højde (og brystningshøjde) med i tabellen (standard: uden)")
    ap.add_argument("--grafik", choices=["opencalque", "enkel"], default="opencalque",
                    help="opencalque: plantegningen tegnes af OpenCalque selv (kræver survey-svg.ts); enkel: egen tegning")
    ap.add_argument("--streg", type=float, default=1.0, help="faktor på stregtykkelser (standard 1)")
    ap.add_argument("--gem-tags", action="store_true",
                    help="skriv automatiske tags som navn på døre/vinduer i en kopi af tegningen")
    args = ap.parse_args()
    OPTS.update(sving_omvendt=args.sving_omvendt, haengsel_omvendt=args.haengsel_omvendt,
                maaleside=args.maaleside, svg=args.grafik == "opencalque", streg=args.streg,
                uden_hoejde=not args.med_hoejde,
                drawing_path=args.tegning)
    doc, page, items = load_drawing(args.tegning)
    stem = os.path.splitext(os.path.basename(args.tegning))[0]
    prefix = args.output or f"Opmaaling_{stem}"
    os.makedirs(os.path.dirname(os.path.abspath(prefix)), exist_ok=True)
    kinds = list(TYPES) if args.type == "alle" else [args.type]
    langs = LANGUAGES if args.lang == "alle" else [args.lang]
    cache, results = {}, []
    for kind in kinds:
        for lang in langs:
            print(f"== {kind} ({lang})")
            r = run_type(kind, lang, doc, items, args, prefix, cache)
            if r:
                results.append(r)
    print("Skrev:\n  " + "\n  ".join(results) if results else "Intet skrevet")


if __name__ == "__main__":
    main()
