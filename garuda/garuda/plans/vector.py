"""Vector-PDF plan extraction (direct vector extraction with PyMuPDF).

Pipeline per page:
  1. read stroke primitives (lines, rects, quads, curves) + text lines/words in one frame (x, -y)
  2. group strokes by style (colour, width) and try each style / style union: polygonize and count how
     many printed plot numbers land in exactly one plot-sized face. The best-scoring set is the plot
     outline layer (Chandigarh: heavy black strokes; GMADA: coloured outlines).
  3. plots = faces holding a plot-number label; buildable zone = hull of hatch strokes inside the plot
  4. features = large labelled faces (parks, greens, schools ...) classified by label keywords
  5. scale candidates from the standard-plot-size lattice (+ printed scale statement)
"""
from __future__ import annotations

import itertools
import logging
import re
from collections import Counter

import numpy as np
import pymupdf
import shapely
from shapely.geometry import MultiPoint, Point
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from . import textparse as tp
from .model import CHD_CATEGORIES, MOH_SIZES_SQYD, SQYD, Plan, PlanFeature, PlanPlot

log = logging.getLogger(__name__)
LABEL_RX = re.compile(r"^\d{1,4}[A-Za-z]?$")


class PageData:
    def __init__(self, path: str, pno: int = 0):
        doc = pymupdf.open(path)
        self.page = doc[pno]
        self.width, self.height = self.page.mediabox.width, self.page.mediabox.height
        self._read_strokes()
        self._read_text()

    # -- strokes ---------------------------------------------------------
    def _read_strokes(self):
        segs, styles = [], []
        sid: dict = {}
        for d in self.page.get_drawings():
            if d["type"] not in ("s", "fs"):
                continue
            col = d.get("color")
            key = (tuple(round(v, 1) for v in col) if col else None, round(d.get("width") or 0, 2))
            k = sid.setdefault(key, len(sid))
            for it in d["items"]:
                op = it[0]
                if op == "l":
                    pts = [it[1], it[2]]
                elif op == "re":
                    r = it[1]
                    pts = [pymupdf.Point(r.x0, r.y0), pymupdf.Point(r.x1, r.y0), pymupdf.Point(r.x1, r.y1),
                           pymupdf.Point(r.x0, r.y1), pymupdf.Point(r.x0, r.y0)]
                elif op == "qu":
                    q = it[1]
                    pts = [q.ul, q.ur, q.lr, q.ll, q.ul]
                elif op == "c":
                    p1, c1, c2, p2 = it[1:5]
                    pts = []
                    for t in np.linspace(0, 1, 7):
                        u = 1 - t
                        pts.append(pymupdf.Point(u ** 3 * p1.x + 3 * u * u * t * c1.x + 3 * u * t * t * c2.x + t ** 3 * p2.x,
                                                 u ** 3 * p1.y + 3 * u * u * t * c1.y + 3 * u * t * t * c2.y + t ** 3 * p2.y))
                else:
                    continue
                for a, b in zip(pts[:-1], pts[1:]):
                    if a.x != b.x or a.y != b.y:
                        segs.append((a.x, -a.y, b.x, -b.y))
                        styles.append(k)
        self.segs = np.asarray(segs, dtype="float64").reshape(-1, 4)
        self.style_id = np.asarray(styles, dtype="int32")
        self.styles = {v: k for k, v in sid.items()}

    # -- text ------------------------------------------------------------
    def _read_text(self):
        self.lines = []  # (text, cx, cy, bbox(minx,miny,maxx,maxy), size)
        for b in self.page.get_text("dict")["blocks"]:
            for l in b.get("lines", []):
                t = "".join(s["text"] for s in l["spans"]).strip()
                if not t:
                    continue
                x0, y0, x1, y1 = l["bbox"]
                size = l["spans"][0]["size"]
                self.lines.append((t, (x0 + x1) / 2, -(y0 + y1) / 2, (x0, -y1, x1, -y0), size))
        self.words = [(w[0], w[1], w[2], w[3], w[4]) for w in self.page.get_text("words")]
        self.fulltext = "\n".join(l[0] for l in self.lines)


def _lines_from(segs: np.ndarray):
    if len(segs) == 0:
        return np.array([], dtype=object)
    coords = np.stack([segs[:, [0, 1]], segs[:, [2, 3]]], axis=1)  # (n, 2, 2)
    return shapely.linestrings(coords)


def _polygonize(segs: np.ndarray):
    ls = _lines_from(segs)
    if len(ls) == 0:
        return []
    return list(polygonize(unary_union(ls)))


def label_points(pd_: PageData):
    out = list(getattr(pd_, "seed_labels", []) or [])
    for t, cx, cy, bb, size in pd_.lines:
        if LABEL_RX.match(t):
            area = max((bb[2] - bb[0]) * (bb[3] - bb[1]), 1e-6)
            out.append((t, Point(cx, cy), area))
    return out


def _score_polygons(polys, labels):
    """{poly_index: [label_index]} for plot-like faces: label inside, plot-sized face, one label per face."""
    if not polys or not labels:
        return {}, 0
    tree = STRtree(polys)
    pts = [l[1] for l in labels]
    idx_pts, idx_poly = tree.query(pts, predicate="within")
    best: dict[int, int] = {}
    for ip, ipoly in zip(idx_pts, idx_poly):  # smallest containing face per label
        cur = best.get(ip)
        if cur is None or polys[ipoly].area < polys[cur].area:
            best[ip] = int(ipoly)
    hit: dict[int, list] = {}
    for ip, ipoly in best.items():
        a, la = polys[ipoly].area, labels[ip][2]
        if 1.2 * la <= a <= 120 * la:
            hit.setdefault(ipoly, []).append(int(ip))
    uniq = {k: v for k, v in hit.items() if len(v) == 1}
    return uniq, len(uniq)


TITLE_RX = re.compile(r"(?i)\b(LEGEND|NOTES?|SCALE|DRAWN|CHECKED|DRG|DRAWING NO|TITLE|OFFICE OF|DEPARTMENT|PLANNER|ARCHITECT|DETAIL OF AREAS|INSET|SCHEDULE|INDEX)\b")


def title_zones(pd_: PageData) -> list:
    """Title block / notes bands: the small side of a long frame separator that holds title-block keywords.

    Returns shapely boxes (plan coords). Labels inside them (table cells, inset maps) are ignored.
    """
    from shapely.geometry import box as _box
    W, H = pd_.width, pd_.height
    anchors = np.array([(cx, cy) for t, cx, cy, _, _ in pd_.lines if TITLE_RX.search(t)]).reshape(-1, 2)
    if len(anchors) < 2 or len(pd_.segs) == 0:
        return []
    s = pd_.segs
    dx, dy = np.abs(s[:, 2] - s[:, 0]), np.abs(s[:, 3] - s[:, 1])
    zones = []
    for axis, length, span, lo, hi in ((0, dy, H, 0.0, W), (1, dx, W, -H, 0.0)):
        straight = (dx < 1.0) if axis == 0 else (dy < 1.0)
        m = straight & (length > 0.45 * span)
        coords = np.round(s[m, 0] if axis == 0 else s[m, 1])
        best = None
        for c in np.unique(coords):
            frac = (c - lo) / (hi - lo)
            if frac < 0.04 or frac > 0.96:
                continue
            a = anchors[:, axis]
            for side, small in ((a > c, frac > 0.5), (a < c, frac < 0.5)):
                if not small:
                    continue
                n = int(side.sum())
                if n >= 3 and n >= 0.5 * len(anchors) and (best is None or n > best[0] or (n == best[0] and abs(frac - 0.5) > abs(best[2] - 0.5))):
                    best = (n, c, frac)
        if best:
            _, c, frac = best
            if axis == 0:
                zones.append(_box(c, -H, W, 0) if frac > 0.5 else _box(0, -H, c, 0))
            else:
                zones.append(_box(0, c, W, 0) if frac > 0.5 else _box(0, -H, W, c))
    return zones


def _local_score(pd_, style_set, sample, lab_xy) -> tuple[float, float]:
    """Share of sampled labels enclosed by a plot-sized face, polygonizing only a window around each label.

    Full-page polygonization of every style pair is far too slow on large sheets (100k+ segments); a window of
    ~8 label-heights around each sampled label is enough to see whether the label sits in a closed plot face.
    Returns (hit share, median face area of hits)."""
    S = pd_.segs[np.isin(pd_.style_id, style_set)]
    if len(S) < 3:
        return 0.0, 0.0
    sx0, sx1 = np.minimum(S[:, 0], S[:, 2]), np.maximum(S[:, 0], S[:, 2])
    sy0, sy1 = np.minimum(S[:, 1], S[:, 3]), np.maximum(S[:, 1], S[:, 3])
    hits, areas = 0, []
    for n_done, (_, pt, la) in enumerate(sample):
        if n_done == 20 and hits == 0:
            break                      # junk style set: stop early
        r = 8.0 * np.sqrt(la)
        x0, y0, x1, y1 = pt.x - r, pt.y - r, pt.x + r, pt.y + r
        sel = (sx1 >= x0) & (sx0 <= x1) & (sy1 >= y0) & (sy0 <= y1)
        if sel.sum() < 3:
            continue
        faces = [f for f in _polygonize(S[sel]) if f.contains(pt)]
        if not faces:
            continue
        f = min(faces, key=lambda g: g.area)
        fx0, fy0, fx1, fy1 = f.bounds
        if not (1.2 * la <= f.area <= 120 * la) or fx0 < x0 or fy0 < y0 or fx1 > x1 or fy1 > y1:
            continue
        near = (lab_xy[:, 0] >= fx0) & (lab_xy[:, 0] <= fx1) & (lab_xy[:, 1] >= fy0) & (lab_xy[:, 1] <= fy1)
        if near.sum() > 1 and shapely.contains_xy(f, lab_xy[near, 0], lab_xy[near, 1]).sum() > 1:
            continue   # face holds several plot numbers: merged parcels, not a plot
        hits += 1
        areas.append(f.area)
    return hits / max(len(sample), 1), float(np.median(areas)) if areas else 0.0


def find_plots(pd_: PageData):
    """Pick the stroke-style set that best encloses the printed plot numbers.

    Every single style and style pair is scored on ~60 sampled labels with local polygonization (GMADA plots
    only close when the block-outline style and the thin plot-division style are combined), then styles are
    added greedily. Among sets within 10 % of the best score the one with the largest median face wins, so
    styles that add labels only by cutting parcels (building lines, dimension lines) are rejected; merged
    parcels are excluded by the one-label-per-face rule. The chosen set is then polygonized once in full.
    """
    labels = label_points(pd_)
    zones = title_zones(pd_)
    pd_.title_zones = zones
    if zones:
        zu = unary_union(zones)
        labels = [l for l in labels if not zu.contains(l[1])]
    if len(labels) < 3:
        return None, labels
    rng = np.random.default_rng(0)
    sample = [labels[i] for i in rng.choice(len(labels), size=min(60, len(labels)), replace=False)]
    lab_xy = np.array([(l[1].x, l[1].y) for l in labels])
    cnt = Counter(pd_.style_id.tolist())
    pool = [k for k, n in cnt.most_common(10) if n >= 40]
    cache: dict = {}

    def run(c):
        c = tuple(sorted(c))
        if c not in cache:
            cache[c] = (*_local_score(pd_, c, sample, lab_xy), c)
            log.debug("style set %s -> local %.2f med %.1f", [pd_.styles[k] for k in c], cache[c][0], cache[c][1])
        return cache[c]

    trials = [run((k,)) for k in pool] + [run(c) for c in itertools.combinations(pool, 2)]
    if not trials:
        return None, labels
    top = max(t[0] for t in trials)
    if top == 0:
        return None, labels
    best = max((t for t in trials if t[0] >= 0.90 * top), key=lambda t: (t[1], -len(t[2])))
    for _ in range(3):
        ext = [run(best[2] + (k,)) for k in pool if k not in best[2]]
        ext = [t for t in ext if t[1] >= 0.85 * best[1]]
        cand = max(ext, key=lambda t: t[0], default=None)
        if cand is None or cand[0] <= best[0] * 1.03 + 0.01:
            break
        best = cand
    style_set = best[2]
    polys = _polygonize(pd_.segs[np.isin(pd_.style_id, style_set)])
    hit, score = _score_polygons(polys, labels)
    return (score, style_set, polys, hit), labels


ANNOT_RX = re.compile(r"(?i)(LEGEND|INSET|NOTES?|SCHEDULE|KEY\s*PLAN|LOCATION\s*PLAN|INDEX\s*PLAN|POSTAL NUMBERS)")


def _expand_unlabelled(polys, hit: dict, med: float) -> list[int]:
    """Plot-sized rectangular faces adjoining labelled plots (GMADA prints numbers on only some plots)."""
    chosen = set(hit)
    cand = [i for i, p in enumerate(polys) if i not in chosen and 0.45 * med <= p.area <= 2.2 * med]
    cand = [i for i in cand if polys[i].area / max(polys[i].minimum_rotated_rectangle.area, 1e-9) >= 0.85]
    if not cand:
        return []
    added: list[int] = []
    tree = STRtree([polys[i] for i in cand])
    frontier = set(chosen)
    tol = 0.02 * np.sqrt(med)
    for _ in range(6):
        new = set()
        for j in frontier:
            for k in tree.query(polys[j].buffer(tol), predicate="intersects"):
                i = cand[int(k)]
                if i not in chosen and i not in new:
                    new.add(i)
        if not new:
            break
        chosen |= new
        added.extend(new)
        frontier = new
    return added


def _grow_parcels(polys, plot_faces: list[int], med: float) -> dict[int, list[int]]:
    """Chandigarh zoning plans draw the *zoned* built-up box heavy and the front open strip / rear courtyard
    as separate cells of the same width. Grow each labelled face along its depth with cells that span its full
    width and share a full edge with it (ring 1), then with cells behind those that touch no other plot
    (ring 2). Returns {plot_face: [extra faces]}; the original face becomes the plot's buildable zone."""
    plot_set = set(plot_faces)
    others = [i for i in range(len(polys)) if i not in plot_set and polys[i].area < 1.5 * max(med, 1e-9) * 3]
    if not others:
        return {}
    tol = 0.02 * np.sqrt(med)
    otree = STRtree([polys[i] for i in others])
    ptree = STRtree([polys[i] for i in plot_faces])

    def axes(g):
        c = np.asarray(g.minimum_rotated_rectangle.exterior.coords)
        e1, e2 = c[1] - c[0], c[2] - c[1]
        return [v / (np.linalg.norm(v) + 1e-12) for v in (e1, e2)]

    def span(g, u):
        x = np.asarray(g.exterior.coords) @ u
        return x.min(), x.max()

    def fits(z, f, base):
        for u in axes(z):
            a, b = span(z, u)
            w = b - a
            fa, fb = span(f, u)
            if fa >= a - 0.08 * w and fb <= b + 0.08 * w and fb - fa >= 0.6 * w:
                shared = f.boundary.intersection(base.boundary.buffer(tol)).length
                if shared >= 0.5 * w:
                    return shared
        return 0.0

    def resolve(claims):
        out = {}
        for f, cl in claims.items():
            cl.sort(key=lambda t: -t[1])
            if len(cl) == 1 or cl[1][1] < 0.8 * cl[0][1]:
                out[f] = cl[0][0]
        return out

    claims: dict[int, list] = {}
    for z in plot_faces:
        Z = polys[z]
        for k in otree.query(Z.buffer(tol), predicate="intersects"):
            f = others[int(k)]
            if polys[f].area > 1.2 * Z.area:
                continue
            sh = fits(Z, polys[f], Z)
            if sh:
                claims.setdefault(f, []).append((z, sh))
    ring1 = resolve(claims)
    claims = {}
    for f, z in ring1.items():
        for k in otree.query(polys[f].buffer(tol), predicate="intersects"):
            g = others[int(k)]
            if g in ring1 or polys[g].area > 1.2 * polys[z].area:
                continue
            touching = [plot_faces[int(t)] for t in ptree.query(polys[g].buffer(tol), predicate="intersects")]
            if any(t != z for t in touching):
                continue
            sh = fits(polys[z], polys[g], polys[f])
            if sh:
                claims.setdefault(g, []).append((z, sh))
    ring2 = resolve(claims)
    out: dict[int, list[int]] = {}
    for f, z in list(ring1.items()) + list(ring2.items()):
        out.setdefault(z, []).append(f)
    return out


def _drop_annotation_clusters(pd_: PageData, plots: list, med: float) -> list:
    """Drop clusters of plot faces that sit next to legend/inset/notes text (title block, key plans)."""
    if not plots:
        return plots
    anchors = [Point(cx, cy) for t, cx, cy, _, _ in pd_.lines if ANNOT_RX.search(t)]
    if not anchors:
        return plots
    link = 2.5 * np.sqrt(med)
    geoms = [p.geom for p in plots]
    tree = STRtree(geoms)
    comp = -np.ones(len(geoms), int)
    c = 0
    for i in range(len(geoms)):
        if comp[i] >= 0:
            continue
        stack = [i]
        comp[i] = c
        while stack:
            j = stack.pop()
            for k in tree.query(geoms[j].buffer(link), predicate="intersects"):
                if comp[k] < 0:
                    comp[k] = c
                    stack.append(int(k))
        c += 1
    sizes = np.bincount(comp)
    biggest = sizes.argmax()
    keep = np.ones(len(geoms), bool)
    for ci in range(c):
        if ci == biggest:
            continue
        hull = unary_union([geoms[i] for i in np.nonzero(comp == ci)[0]]).convex_hull.buffer(3 * np.sqrt(med))
        if any(hull.contains(a) for a in anchors) or sizes[ci] < 2:
            keep[comp == ci] = False
    return [p for p, k in zip(plots, keep) if k]


def extract(path: str, plan_id: str, city: str, sector: str, pno: int = 0) -> Plan:
    pd_ = PageData(path, pno)
    plan = Plan(plan_id=plan_id, city=city, sector=sector, source_file=str(path), kind="vector_pdf")
    return extract_from(pd_, plan)


def extract_from(pd_, plan: Plan) -> Plan:
    """Shared plot/feature extraction for any page-like source exposing: segs (n,4), style_id, styles,
    lines [(text, cx, cy, bbox, size)], words, fulltext, width, height (vector PDF, scanned raster, CAD)."""
    city = plan.city
    if len(pd_.segs) == 0:
        plan.warnings.append("no line work")
        return plan
    best, labels = find_plots(pd_)
    if not best or best[0] < 3:
        plan.warnings.append(f"no plot faces found (labels={len(labels)})")
        return plan
    score, style_set, polys, hit = best
    plan.notes["plot_style"] = [[*(pd_.styles[k][0] or []), pd_.styles[k][1]] for k in style_set]
    areas = np.array([polys[i].area for i in hit])
    med = float(np.median(areas))
    plot_idx = [i for i in hit if 0.08 * med <= polys[i].area <= 14 * med]
    extra = _expand_unlabelled(polys, {i: hit[i] for i in plot_idx}, med)
    faces = plot_idx + extra
    grown = _grow_parcels(polys, faces, med)
    for i in faces:
        label = labels[hit[i][0]][0] if i in hit else ""
        parts = grown.get(i, [])
        pl = PlanPlot(geom=polys[i].buffer(0), label=label)
        if parts:
            parcel = unary_union([polys[i]] + [polys[j] for j in parts]).buffer(0)
            if parcel.geom_type == "Polygon" and parcel.area > 1.08 * polys[i].area:
                pl.zone, pl.zone_frac, pl.zone_source = pl.geom, float(polys[i].area / parcel.area), "zoning-frame"
                pl.geom = parcel
        plan.plots.append(pl)
    n0 = len(plan.plots)
    plan.plots = _drop_annotation_clusters(pd_, plan.plots, med)
    plan.notes.update(n_labelled=len(plot_idx), n_unlabelled=len(extra), n_dropped_annotation=n0 - len(plan.plots),
                      n_parcels_grown=sum(1 for p in plan.plots if p.zone_source == "zoning-frame"))
    _attach_zones(pd_, plan, set(style_set))
    _extract_features(pd_, plan, polys, set(plot_idx), med)
    plan.notes["scale_ft_per_in"] = tp.parse_scale(pd_.fulltext)
    plan.notes.update(tp.parse_coverage_table(pd_.fulltext))
    cat = tp.parse_category_table(pd_.words) if (city == "chandigarh" and pd_.words) else {}
    for pl in plan.plots:
        m = re.match(r"\d+", pl.label)
        if m and int(m.group()) in cat:
            pl.category, pl.category_source = cat[int(m.group())], "table"
    plan.notes["category_table_rows"] = len(cat)
    plan.notes["dimension_scales"] = dimension_scales(pd_) if getattr(pd_, "has_dimensions", True) else {}
    _scale_candidates(plan)
    return plan


def _attach_zones(pd_: PageData, plan: Plan, plot_styles: set):
    thin = ~np.isin(pd_.style_id, list(plot_styles))
    if not thin.any():
        return
    w = np.array([pd_.styles[k][1] for k in pd_.style_id[thin]])
    segs = pd_.segs[thin][w < 0.5]
    if len(segs) < 50:
        return
    mid = np.stack([(segs[:, 0] + segs[:, 2]) / 2, (segs[:, 1] + segs[:, 3]) / 2], axis=1)
    for pl in plan.plots:
        if pl.zone is not None:
            continue
        x0, y0, x1, y1 = pl.geom.bounds
        m = (mid[:, 0] >= x0) & (mid[:, 0] <= x1) & (mid[:, 1] >= y0) & (mid[:, 1] <= y1)
        if m.sum() < 8:
            continue
        s = segs[m][shapely.contains_xy(pl.geom, mid[m, 0], mid[m, 1])]
        if len(s) < 8:
            continue
        pts = np.concatenate([s[:, :2], s[:, 2:]])
        pts = pts[shapely.contains_xy(pl.geom.buffer(0.3), pts[:, 0], pts[:, 1])]
        if len(pts) < 6:
            continue
        zone = MultiPoint(pts).convex_hull.intersection(pl.geom)
        if zone.geom_type == "Polygon" and zone.area > 0.05 * pl.geom.area:
            if zone.area < 0.97 * pl.geom.area:   # a hatch filling the whole plot marks no extra restriction
                pl.zone, pl.zone_frac, pl.zone_source = zone, float(zone.area / pl.geom.area), "hatch"


def _extract_features(pd_: PageData, plan: Plan, polys, plot_idx: set, med_plot: float):
    big = [p for i, p in enumerate(polys) if i not in plot_idx and p.area > 3 * med_plot]
    if not big:
        return
    tree = STRtree(big)
    grouped: dict[int, list[str]] = {}
    for t, cx, cy, _, _ in pd_.lines:
        if LABEL_RX.match(t) or len(t) <= 3:
            continue
        for j in tree.query(Point(cx, cy), predicate="within"):
            grouped.setdefault(int(j), []).append(t)
    seen = set()
    for j, tl in grouped.items():
        label = " ".join(tl)[:120]
        ft = tp.classify_label(label)
        g = big[j]
        if ft is None or g.area > 0.6 * pd_.width * pd_.height:
            continue
        key = round(g.area, 1)
        if key in seen:
            continue
        seen.add(key)
        plan.features.append(PlanFeature(geom=g.buffer(0), ftype=ft, label=label))


FT_RX = re.compile(r"^(\d{1,4})\s*['’]\s*(?:-?\s*(\d{1,2})(?:\s*(\d)/(\d))?\s*[\"”]?)?$")


def dimension_scales(pd_: PageData) -> dict:
    """Calibrate from feet-inch dimension strings: span between the dimension-line segments that end at the
    text box, per page axis. Returns {'h': (median m/pt, n, iqr_ratio), 'v': ...} in plan coords."""
    S = pd_.segs
    hor = S[np.abs(S[:, 1] - S[:, 3]) < 0.3]
    ver = S[np.abs(S[:, 0] - S[:, 2]) < 0.3]
    out = {"h": [], "v": []}
    for t, cx, cy, bb, _ in pd_.lines:
        m = FT_RX.match(t)
        if not m:
            continue
        ft = int(m.group(1)) + (int(m.group(2)) if m.group(2) else 0) / 12
        if ft < 5:
            continue
        x0, y0, x1, y1 = bb
        w, h = x1 - x0, y1 - y0
        if w >= h:   # horizontal text on a horizontal dimension line
            c = hor[np.abs(hor[:, 1] - cy) < h * 0.7]
            lo, hi = np.minimum(c[:, 0], c[:, 2]), np.maximum(c[:, 0], c[:, 2])
            L, R = c[(hi >= x0 - 4) & (hi <= x0 + 1.5)], c[(lo >= x1 - 1.5) & (lo <= x1 + 4)]
            if len(L) and len(R):
                out["h"].append(ft * 0.3048 / (np.maximum(R[:, 0], R[:, 2]).max() - np.minimum(L[:, 0], L[:, 2]).min()))
        else:
            c = ver[np.abs(ver[:, 0] - cx) < w * 0.7]
            lo, hi = np.minimum(c[:, 1], c[:, 3]), np.maximum(c[:, 1], c[:, 3])
            L, R = c[(hi >= y0 - 4) & (hi <= y0 + 1.5)], c[(lo >= y1 - 1.5) & (lo <= y1 + 4)]
            if len(L) and len(R):
                out["v"].append(ft * 0.3048 / (np.maximum(R[:, 1], R[:, 3]).max() - np.minimum(L[:, 1], L[:, 3]).min()))
    res = {}
    for k, v in out.items():
        v = np.asarray(v)
        if len(v) >= 8:
            q1, med, q3 = np.percentile(v, [25, 50, 75])
            res[k] = (float(med), int(len(v)), float(q3 / q1))
    return res


def _scale_candidates(plan: Plan):
    areas = np.array([p.geom.area for p in plan.plots])
    if len(areas) < 5:
        return
    std = np.array(sorted(CHD_CATEGORIES.values())) if plan.city == "chandigarh" else np.array([s * SQYD for s in MOH_SIZES_SQYD])
    grid = np.exp(np.linspace(np.log(0.05), np.log(2.0), 1500))
    la, ls = np.log(areas), np.log(std)
    sc = np.empty(len(grid))
    for k, s in enumerate(grid):
        d = np.abs((la[:, None] + 2 * np.log(s)) - ls[None, :]).min(axis=1)
        sc[k] = np.mean(np.exp(-(d / 0.05) ** 2))
    cands: list[tuple[float, str, float]] = []
    # anchored estimate: plots whose category is known from the plan's own table
    known = [(CHD_CATEGORIES[p.category], p.geom.area) for p in plan.plots
             if p.category_source == "table" and p.category in CHD_CATEGORIES]
    if len(known) >= 10:
        r = np.sqrt(np.array([k[0] / k[1] for k in known]))
        s_tab = float(np.median(r))
        agree = float(np.mean(np.abs(np.log(r / s_tab)) < 0.08))
        if agree >= 0.5:
            cands.append((s_tab, "category-table", 1.0))
    for k in np.argsort(-sc):
        if sc[k] < 0.25:
            break
        if all(abs(np.log(grid[k] / c[0])) > 0.12 for c in cands):
            cands.append((float(grid[k]), "size-lattice", float(sc[k])))
        if len(cands) >= 4 + (cands[0][1] == "category-table" if cands else 0):
            break
    ds = plan.notes.get("dimension_scales") or {}
    good = [v for v in ds.values() if v[1] >= 15 and v[2] < 1.35]
    if good:
        s_dim = float(np.exp(np.mean([np.log(v[0]) for v in good])))
        if all(abs(np.log(s_dim / c[0])) > 0.05 for c in cands):
            cands.insert(0 if not cands or cands[0][1] != "category-table" else 1, (s_dim, "dimensions", 0.95))
    ft = plan.notes.get("scale_ft_per_in")
    if ft:
        cands.append((ft * 0.3048 / 72.0, "printed-scale@1:1", 0.2))
    plan.scale_candidates = cands
