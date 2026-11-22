"""Place a traced plan (plan-local units) on the map in EPSG:32643 by matching its road network to OSM.

Plans carry no coordinates and are often not true to scale (digitised drawings, stretched sheets), so the
plan -> map transform is estimated per plan:

  sector   : Nominatim point for the sector, then the face of the polygonised OSM major-road network
             (Chandigarh V2/V3 / GMADA sector roads) containing it. The plan must fall inside that face, which
             removes the neighbour-sector ambiguity of Chandigarh's repeating grid.
  rotation : plan block edges vs OSM road orientation (both Manhattan: angles mod 90) -> candidate rotations.
  scale    : candidates from the plan's own dimension strings, its category table, the plot-size lattice,
             and the printed scale (vector._scale_candidates).
  coarse   : for each (scale, rotation) FFT cross-correlations give, for every translation at once:
               - mean distance from plan block outlines to OSM roads (chamfer),
               - share of OSM road length crossing zoned boxes / plots (roads must not cross them),
               - share of plot area outside the sector face.
  refine   : 6-parameter affine (scale, aspect, shear, rotation, translation) by coordinate search on the
             same objective at 1.5 m resolution.
  junctions: open road squares of the plan (free-space distance maxima) are matched to OSM junction nodes
             (trimmed ICP, translation) and the number of junctions within 15 m is reported.

Buildings are never used in the fit, so encroachment results are not biased by the alignment.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import shapely
from scipy import ndimage
from scipy.spatial import cKDTree
from shapely import affinity
from shapely.geometry import Point, box
from shapely.ops import polygonize, unary_union
from shapely.strtree import STRtree

from .. import config as C
from .model import Plan

log = logging.getLogger(__name__)
GEOCODE_CACHE = C.OSM_DIR / "geocode_cache.json"
LAMBDA_ROAD = 90.0      # objective metres per 100 % of in-hull OSM road length crossing zoned boxes / plots
LAMBDA_OUT = 40.0       # objective metres per 100 % of plot area outside the (250 m buffered) sector face
FACE_BUFFER = 250.0     # OSM major-road faces are often half-sectors; the constraint must not exclude the true sub-sector
MAJOR = {"motorway", "trunk", "primary", "secondary", "tertiary", "motorway_link", "trunk_link",
         "primary_link", "secondary_link", "tertiary_link"}


# =========================================================================== OSM context
class OsmContext:
    """OSM layers in UTM, loaded once per worker process."""

    def __init__(self):
        roads = gpd.read_file(C.OSM_DIR / "roads.gpkg")
        hw = roads["highway"].fillna("")
        self.all_roads = roads
        self.roads = roads[~hw.isin(["service", "track", "path"])].reset_index(drop=True)
        self.road_tree = STRtree(self.roads.geometry.values)
        self.major = roads[hw.isin(MAJOR)].reset_index(drop=True)
        self.major_tree = STRtree(self.major.geometry.values)
        junc = gpd.read_file(C.OSM_DIR / "junctions.gpkg")
        self.junc_xy = np.stack([junc.geometry.x, junc.geometry.y], axis=1)
        self.junc_kd = cKDTree(self.junc_xy)
        # building centroids: used ONLY to choose between road-fitted hypotheses (never to move geometry)
        if C.BUILDINGS_PARQUET.exists():
            b = gpd.read_parquet(C.BUILDINGS_PARQUET, columns=["geometry"])
            c = b.geometry.centroid
            self.bld_xy = np.stack([c.x.values, c.y.values], axis=1)
        else:
            self.bld_xy = np.empty((0, 2))
        self.bld_kd = cKDTree(self.bld_xy) if len(self.bld_xy) else None


def prior_location(city: str, name: str) -> tuple[float, float] | None:
    """Nominatim point (EPSG:32643) for a sector/place name, cached on disk (1 request/s)."""
    import osmnx as ox
    from pyproj import Transformer

    cache = json.loads(GEOCODE_CACHE.read_text()) if GEOCODE_CACHE.exists() else {}
    q = f"{name}, {'Chandigarh' if city == 'chandigarh' else 'Mohali, Punjab'}, India"
    if q not in cache:
        try:
            lat, lon = ox.geocode(q)
            cache[q] = [lat, lon]
        except Exception as e:  # noqa: BLE001
            log.warning("geocode failed for %s: %s", q, str(e)[:80])
            cache[q] = None
        GEOCODE_CACHE.write_text(json.dumps(cache, indent=1))
        time.sleep(1.1)
    v = cache[q]
    if not v:
        return None
    x, y = Transformer.from_crs(C.CRS_WGS84, C.CRS_UTM, always_xy=True).transform(v[1], v[0])
    return float(x), float(y)


def sector_face(ctx: OsmContext, prior: tuple[float, float], radius: float = 2500.0):
    """Face of the polygonised major-road network containing the prior point (0.15 - 4 km2), else None."""
    win = box(prior[0] - radius, prior[1] - radius, prior[0] + radius, prior[1] + radius)
    lines = [g.intersection(win) for g in ctx.major.geometry.values[ctx.major_tree.query(win, predicate="intersects")]]
    lines.append(win.exterior)
    faces = list(polygonize(unary_union(lines)))
    p = Point(prior)
    cands = [f for f in faces if f.distance(p) < 60 and 0.15e6 <= f.area <= 4e6]
    cands = [f for f in cands if f.intersection(win.exterior).length == 0]
    if not cands:
        return None
    return min(cands, key=lambda f: (f.distance(p), f.area))


# =========================================================================== geometry helpers
def _peaks_mod90(angles_deg, weights, k: int = 2) -> list[float]:
    h, _ = np.histogram(np.mod(angles_deg, 90.0), bins=90, range=(0, 90), weights=weights)
    h = ndimage.gaussian_filter1d(h.astype(float), 1.5, mode="wrap")
    out: list[float] = []
    for i in np.argsort(-h):
        a = i + 0.5
        if all(min(abs(a - b), 90 - abs(a - b)) > 10 for b in out):
            out.append(a)
        if len(out) >= k:
            break
    return out


def osm_orientations(ctx: OsmContext, cx: float, cy: float, radius: float = 2000) -> list[float]:
    win = box(cx - radius, cy - radius, cx + radius, cy + radius)
    ang, w = [], []
    for g in ctx.roads.geometry.values[ctx.road_tree.query(win, predicate="intersects")]:
        gi = g.intersection(win)
        for part in getattr(gi, "geoms", [gi]):
            if part.geom_type != "LineString" or len(part.coords) < 2:
                continue
            d = np.diff(np.asarray(part.coords), axis=0)
            ang.extend(np.degrees(np.arctan2(d[:, 1], d[:, 0])))
            w.extend(np.hypot(d[:, 0], d[:, 1]))
    return _peaks_mod90(np.array(ang), np.array(w)) if ang else [0.0]


def plan_orientation(plan: Plan) -> float:
    ang, w = [], []
    for p in plan.plots:
        r = p.geom.minimum_rotated_rectangle
        if r.geom_type != "Polygon":
            continue
        c = np.asarray(r.exterior.coords)
        d = c[1] - c[0]
        ang.append(np.degrees(np.arctan2(d[1], d[0])))
        w.append(p.geom.area)
    return _peaks_mod90(np.array(ang), np.array(w), k=1)[0] if ang else 0.0


def plan_blocks(plan: Plan):
    return unary_union([p.geom for p in plan.plots] + [f.geom for f in plan.features if f.ftype != "road"])


def _penalty_geoms(plan: Plan) -> list:
    """Areas no road may cross: the zoned built-up box where the plan marks one (rear service lanes run
    between rear courtyards, which belong to the parcel), else the plot."""
    out = []
    for p in plan.plots:
        g = p.zone if (p.zone is not None and p.zone_source == "zoning-frame") else p.geom
        if g.geom_type == "Polygon":
            out.append(g)
    return out


def outline_points(blocks, step_plan: float) -> np.ndarray:
    pts = []
    for pg in (blocks.geoms if blocks.geom_type == "MultiPolygon" else [blocks]):
        for ring in [pg.exterior, *pg.interiors]:
            n = max(int(ring.length / step_plan), 2)
            pts.extend(ring.interpolate(x).coords[0] for x in np.linspace(0, ring.length, n, endpoint=False))
    return np.asarray(pts)


# =========================================================================== transform
def _M(s, th, a=1.0, k=0.0):
    c, sn = np.cos(th), np.sin(th)
    return np.array([[c, -sn], [sn, c]]) @ np.array([[s * a, s * k], [0.0, s / a]])


@dataclass
class Fit:
    """plan -> UTM:  X = R(theta) @ [[s*a, s*k], [0, s/a]] @ x + t"""
    scale: float
    theta: float
    tx: float
    ty: float
    aspect: float = 1.0
    shear: float = 0.0
    method: str = ""
    cost: float = float("nan")          # mean distance (m) of block outlines to nearest OSM road (capped 60)
    road_overlap: float = float("nan")  # share of in-hull OSM road length crossing zoned boxes / plots
    outside: float = float("nan")       # share of plan outline outside the OSM sector face (nan: no face)
    objective: float = float("nan")
    n_junctions: int = 0
    n_junction_matches: int = 0
    quality: str = "unknown"
    sector_face_found: bool = False
    plot_occupancy: float = float("nan")    # share of plots holding >= 1 building centroid (QA / tie-break)
    bld_in_plots: float = float("nan")      # share of building centroids in the plan hull that fall in plots
    n_hypotheses: int = 0
    selected_by: str = "roads"

    def matrix(self) -> np.ndarray:
        return _M(self.scale, self.theta, self.aspect, self.shear)

    def affine(self) -> list[float]:
        M = self.matrix()
        return [M[0, 0], M[0, 1], M[1, 0], M[1, 1], self.tx, self.ty]

    def apply_xy(self, pts: np.ndarray) -> np.ndarray:
        return pts @ self.matrix().T + np.array([self.tx, self.ty])

    def to_dict(self) -> dict:
        return {k: (float(v) if isinstance(v, (float, np.floating)) else v) for k, v in self.__dict__.items()}


# =========================================================================== rasters
def osm_rasters(ctx: OsmContext, cx: float, cy: float, half: float, res: float, face=None, cap: float = 60.0):
    """Distance-to-road field, road mask and outside-sector mask on a square grid centred at (cx, cy)."""
    import cv2
    x0, y0 = cx - half, cy - half
    n = int(2 * half / res)
    win = box(x0, y0, x0 + n * res, y0 + n * res)
    mask = np.zeros((n, n), np.uint8)
    for g in ctx.roads.geometry.values[ctx.road_tree.query(win, predicate="intersects")]:
        gg = g.intersection(win)
        for part in getattr(gg, "geoms", [gg]):
            if part.geom_type == "LineString" and not part.is_empty:
                pts = np.round((np.asarray(part.coords) - [x0, y0]) / res).astype(np.int32)
                cv2.polylines(mask, [pts], False, 1, 1)
    dt = np.minimum(ndimage.distance_transform_edt(mask == 0) * res, cap).astype(np.float32)
    outside = np.zeros((n, n), np.float32)
    if face is not None:
        inside = np.zeros((n, n), np.uint8)
        f = face.buffer(FACE_BUFFER)
        for pg in getattr(f, "geoms", [f]):
            cv2.fillPoly(inside, [np.round((np.asarray(pg.exterior.coords) - [x0, y0]) / res).astype(np.int32)], 1)
        outside = (inside == 0).astype(np.float32)
    return dt, mask.astype(np.float32), outside, (x0, y0)


class Correlator:
    """'valid' cross-correlations of small plan rasters against the OSM rasters, with cached spectra."""

    def __init__(self, fields: list[np.ndarray], pmax: int):
        from scipy import fft as sfft
        self.fft = sfft
        self.A = fields[0].shape
        self.shape = (self.A[0] + pmax, self.A[1] + pmax)
        self.F = [sfft.rfft2(f, s=self.shape, workers=-1) for f in fields]

    def corr(self, i: int, P: np.ndarray) -> np.ndarray:
        Fp = self.fft.rfft2(P[::-1, ::-1], s=self.shape, workers=-1)
        full = self.fft.irfft2(self.F[i] * Fp, s=self.shape, workers=-1)
        return full[P.shape[0] - 1:self.A[0], P.shape[1] - 1:self.A[1]]


def _plan_rasters(pts_m: np.ndarray, rings_m: list, res: float):
    import cv2
    mn = pts_m.min(axis=0) - 2 * res
    mx = pts_m.max(axis=0) + 2 * res
    W, H = int((mx[0] - mn[0]) / res) + 2, int((mx[1] - mn[1]) / res) + 2
    P = np.zeros((H, W), np.float32)
    ij = np.floor((pts_m - mn) / res).astype(int)
    np.add.at(P, (ij[:, 1], ij[:, 0]), 1.0)
    M = np.zeros((H, W), np.uint8)
    for ring in rings_m:
        cv2.fillPoly(M, [np.round((ring - mn) / res - 0.5).astype(np.int32)], 1)
    k = max(int(60 / res), 3) | 1
    Hm = cv2.morphologyEx(M, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))
    return P, M.astype(np.float32), Hm.astype(np.float32), mn


def _coarse(cor: Correlator, origin, res, pts_m, rings_m, prior, max_shift, has_face: bool):
    P, M, Hm, mn = _plan_rasters(pts_m, rings_m, res)
    if P.shape[0] >= cor.A[0] or P.shape[1] >= cor.A[1] or max(P.shape) > cor.shape[0] - cor.A[0]:
        return np.inf, None
    score = cor.corr(0, P) / len(pts_m)
    score += LAMBDA_ROAD * np.clip(cor.corr(1, M), 0, None) / (np.clip(cor.corr(1, Hm), 0, None) + 15.0)
    if has_face:
        score += LAMBDA_OUT * np.clip(cor.corr(2, M), 0, None) / max(M.sum(), 1.0)
    x0, y0 = origin
    TX, TY = np.meshgrid(np.arange(score.shape[1]) * res + x0 - mn[0], np.arange(score.shape[0]) * res + y0 - mn[1])
    cx = pts_m.mean(axis=0)
    score = np.where(np.hypot(TX + cx[0] - prior[0], TY + cx[1] - prior[1]) <= max_shift, score, np.inf)
    k = np.unravel_index(np.argmin(score), score.shape)
    return float(score[k]), (float(TX[k]), float(TY[k]))


# =========================================================================== objective / refinement
class PlanMask:
    """Plan-space rasters of penalty areas (zoned boxes / plots) and the closed plan hull."""

    def __init__(self, plan: Plan, blocks, scale0: float):
        import cv2
        self.cell = 1.5 / scale0
        minx, miny, maxx, maxy = blocks.bounds
        self.x0, self.y0 = minx - 20 * self.cell, miny - 20 * self.cell
        W, H = int((maxx - minx) / self.cell) + 41, int((maxy - miny) / self.cell) + 41
        pen = np.zeros((H, W), np.uint8)
        for g in _penalty_geoms(plan):
            cv2.fillPoly(pen, [np.round((np.asarray(g.exterior.coords) - [self.x0, self.y0]) / self.cell).astype(np.int32)], 1)
        allb = np.zeros_like(pen)
        for pg in (blocks.geoms if blocks.geom_type == "MultiPolygon" else [blocks]):
            cv2.fillPoly(allb, [np.round((np.asarray(pg.exterior.coords) - [self.x0, self.y0]) / self.cell).astype(np.int32)], 1)
        self.pen = pen
        self.hull = cv2.morphologyEx(allb, cv2.MORPH_CLOSE, np.ones((47, 47), np.uint8))

    def lookup(self, plan_xy: np.ndarray):
        j = np.floor((plan_xy[:, 0] - self.x0) / self.cell).astype(int)
        i = np.floor((plan_xy[:, 1] - self.y0) / self.cell).astype(int)
        ok = (i >= 0) & (j >= 0) & (i < self.pen.shape[0]) & (j < self.pen.shape[1])
        a, b = np.zeros(len(plan_xy), bool), np.zeros(len(plan_xy), bool)
        a[ok], b[ok] = self.pen[i[ok], j[ok]] > 0, self.hull[i[ok], j[ok]] > 0
        return a, b


def _road_samples(ctx: OsmContext, cx, cy, half, step=3.0) -> np.ndarray:
    win = box(cx - half, cy - half, cx + half, cy + half)
    pts = []
    for g in ctx.roads.geometry.values[ctx.road_tree.query(win, predicate="intersects")]:
        gg = g.intersection(win)
        for part in getattr(gg, "geoms", [gg]):
            if part.geom_type == "LineString" and part.length >= step:
                pts.extend(part.interpolate(d).coords[0] for d in np.arange(0, part.length, step))
    return np.asarray(pts).reshape(-1, 2)


class Objective:
    """outline chamfer (m) + LAMBDA_ROAD * road-through-zone share + LAMBDA_OUT * outside-sector share."""

    def __init__(self, plan: Plan, ctx: OsmContext, fit: Fit, blocks, face):
        self.pts = outline_points(blocks, 3.0 / fit.scale)
        cen = fit.apply_xy(self.pts).mean(axis=0)
        half = 500.0 + (self.pts.max(0) - self.pts.min(0)).max() * fit.scale
        self.res = 1.5
        self.cost, _, _, self.org = osm_rasters(ctx, cen[0], cen[1], half, self.res)
        self.roads = _road_samples(ctx, cen[0], cen[1], half)
        self.mask = PlanMask(plan, blocks, fit.scale)
        self.face = face.buffer(FACE_BUFFER) if face is not None else None
        if self.face is not None:
            shapely.prepare(self.face)

    def __call__(self, p):
        s, th, a, k, tx, ty = p
        M = _M(s, th, a, k)
        q = self.pts @ M.T + np.array([tx, ty])
        ij = (q - np.array(self.org)) / self.res
        outline = float(ndimage.map_coordinates(self.cost, [ij[:, 1], ij[:, 0]], order=1, mode="nearest").mean())
        frac = 0.0
        if len(self.roads):
            inpen, inhull = self.mask.lookup((self.roads - np.array([tx, ty])) @ np.linalg.inv(M).T)
            frac = inpen.sum() / max(inhull.sum(), 1)
        out = 0.0 if self.face is None else 1.0 - float(shapely.contains_xy(self.face, q[:, 0], q[:, 1]).mean())
        return outline + LAMBDA_ROAD * frac + LAMBDA_OUT * out, outline, float(frac), out


def refine(obj: Objective, fit: Fit, affine: bool = True) -> Fit:
    p = np.array([fit.scale, fit.theta, fit.aspect, fit.shear, fit.tx, fit.ty])
    cur, o, fr, out = obj(p)
    steps = np.array([0.02 * fit.scale, np.radians(1.0), 0.03, 0.03, 12.0, 12.0])
    free = [0, 1, 2, 3, 4, 5] if affine else [0, 1, 4, 5]
    lo = np.array([1e-6, -np.inf, 0.75, -0.15, -np.inf, -np.inf])
    hi = np.array([np.inf, np.inf, 1.33, 0.15, np.inf, np.inf])
    for _ in range(80):
        improved = False
        for i in free:
            for sgn in (1, -1):
                q = p.copy()
                q[i] = np.clip(q[i] + sgn * steps[i], lo[i], hi[i])
                v = obj(q)
                if v[0] < cur - 1e-4:
                    p, (cur, o, fr, out), improved = q, v, True
        if not improved:
            steps *= 0.5
            if steps[4] < 0.4:
                break
    fit.scale, fit.theta, fit.aspect, fit.shear, fit.tx, fit.ty = map(float, p)
    fit.objective, fit.cost, fit.road_overlap = float(cur), float(o), float(fr)
    fit.outside = float(out) if obj.face is not None else float("nan")
    return fit


# =========================================================================== junctions
def _plan_junction_points(blocks, fit: Fit) -> np.ndarray:
    """Open road squares of the plan: local maxima of the free-space distance transform (plan units)."""
    import cv2
    minx, miny, maxx, maxy = blocks.bounds
    cell = 2.0 / fit.scale
    pad = 30.0 / fit.scale
    W, H = int((maxx - minx + 2 * pad) / cell) + 1, int((maxy - miny + 2 * pad) / cell) + 1
    if W * H > 16e6:
        return np.empty((0, 2))
    img = np.zeros((H, W), np.uint8)
    for pg in (blocks.geoms if blocks.geom_type == "MultiPolygon" else [blocks]):
        cv2.fillPoly(img, [np.round((np.asarray(pg.exterior.coords) - [minx - pad, miny - pad]) / cell).astype(np.int32)], 1)
    hull = cv2.morphologyEx(img, cv2.MORPH_CLOSE, np.ones((31, 31), np.uint8))
    free = ((img == 0) & (hull > 0)).astype(np.uint8)
    dt = cv2.distanceTransform(free, cv2.DIST_L2, 3) * 2.0
    mx = ndimage.maximum_filter(dt, size=9)
    ys, xs = np.nonzero((dt == mx) & (dt >= 6.0))
    return np.stack([xs * cell + minx - pad, ys * cell + miny - pad], axis=1)


def refine_junctions(ctx: OsmContext, fit: Fit, blocks) -> None:
    """Trimmed ICP (translation, clipped to a few metres) of plan junction squares onto OSM junction nodes."""
    jp = _plan_junction_points(blocks, fit)
    fit.n_junctions = int(len(jp))
    if len(jp) < 4:
        return
    for _ in range(6):
        q = fit.apply_xy(jp)
        d, i = ctx.junc_kd.query(q, distance_upper_bound=25)
        ok = np.isfinite(d)
        if ok.sum() < 4:
            break
        keep = np.argsort(d[ok])[: max(4, int(0.6 * ok.sum()))]
        step = np.median(ctx.junc_xy[i[ok][keep]] - q[ok][keep], axis=0)
        if np.hypot(*step) < 0.25:
            break
        fit.tx += float(np.clip(step[0], -6, 6))
        fit.ty += float(np.clip(step[1], -6, 6))
    d, _ = ctx.junc_kd.query(fit.apply_xy(jp), distance_upper_bound=15)
    fit.n_junction_matches = int(np.isfinite(d).sum())


def building_score(plan: Plan, ctx: OsmContext, fit: Fit) -> tuple[float, float]:
    """(plot occupancy, share of in-hull building centroids inside plots) for a candidate pose."""
    if ctx.bld_kd is None:
        return float("nan"), float("nan")
    a = fit.affine()
    plots = [affinity.affine_transform(p.geom, a) for p in plan.plots]
    u = unary_union(plots)
    hull = u.convex_hull
    x0, y0, x1, y1 = hull.bounds
    idx = ctx.bld_kd.query_ball_point([(x0 + x1) / 2, (y0 + y1) / 2], r=np.hypot(x1 - x0, y1 - y0) / 2)
    if not idx:
        return 0.0, 0.0
    xy = ctx.bld_xy[idx]
    xy = xy[shapely.contains_xy(hull, xy[:, 0], xy[:, 1])]
    if not len(xy):
        return 0.0, 0.0
    in_plots = shapely.contains_xy(u, xy[:, 0], xy[:, 1])
    tree = STRtree(plots)
    hit = np.unique(tree.query(shapely.points(xy[in_plots]), predicate="within")[1]) if in_plots.any() else []
    return float(len(hit) / len(plots)), float(in_plots.mean())


# =========================================================================== main entry
def fit_plan(plan: Plan, ctx: OsmContext, prior: tuple[float, float] | None, max_shift: float = 1800.0) -> Fit | None:
    if not plan.plots or not plan.scale_candidates:
        return None
    face = None
    if prior is None:
        a = gpd.read_file(C.STUDY_AREA).to_crs(C.CRS_UTM)
        g = a[a.city == plan.city].geometry.iloc[0].centroid
        prior, max_shift = (g.x, g.y), 9000.0
    else:
        face = sector_face(ctx, prior)
        if face is not None:
            max_shift = min(max_shift, np.sqrt(face.area) * 1.2 + 200 + FACE_BUFFER)
    blocks = plan_blocks(plan)
    bx0, by0, bx1, by1 = blocks.bounds
    pc = np.array([(bx0 + bx1) / 2, (by0 + by1) / 2])
    extent = max(bx1 - bx0, by1 - by0)
    psi = plan_orientation(plan)
    phis = osm_orientations(ctx, *prior)
    rings = [np.asarray(g.exterior.coords) - pc for g in _penalty_geoms(plan)]
    ds = plan.notes.get("dimension_scales") or {}
    aspect_dim = float(np.clip(np.sqrt(ds["h"][0] / ds["v"][0]), 0.75, 1.33)) if ("h" in ds and "v" in ds) else 1.0
    res = 5.0
    hyps: list[tuple[float, Fit]] = []
    # The drawings' own scale cues (dimension strings, category tables, plot-size lattice, printed scale)
    # disagree by up to ~20 % (stretched / digitised sheets), so a 10 % geometric sweep around the best cue
    # is searched as well.
    cands = list(plan.scale_candidates)
    s_ref = cands[0][0]
    for k in range(-5, 5):
        s_k = s_ref * 1.10 ** k
        if all(abs(np.log(s_k / c[0])) > 0.03 for c in cands):
            cands.append((s_k, "sweep", 0.5))
    for s0, how, _ in cands:
        if not (0.03 < s0 < 3.0):
            continue
        a0 = aspect_dim if how == "dimensions" else 1.0
        half = max(max_shift + extent * s0 * 0.75 + 400, 1500.0)
        if (2 * half / res) ** 2 > 4.2e7:
            continue
        dt, road, outside, origin = osm_rasters(ctx, prior[0], prior[1], half, res, face)
        pts = outline_points(blocks, 4.0 / s0) - pc
        if len(pts) < 20:
            continue
        cor = Correlator([dt, road, outside], int(extent * 1.45 * s0 * max(a0, 1 / a0) / res) + 8)
        for phi in phis:
            base = np.radians(phi - psi)
            for k in range(4):           # best translation per rotation class -> one hypothesis
                hb, hsc = None, np.inf
                for off in (-1.5, 0.0, 1.5):
                    th = base + k * np.pi / 2 + np.radians(off)
                    M = _M(s0, th, a0)
                    sc, t = _coarse(cor, origin, res, pts @ M.T, [r @ M.T for r in rings], prior, max_shift, face is not None)
                    if t is not None and sc < hsc:
                        hsc, hb = sc, Fit(s0, th, t[0], t[1], aspect=a0, method=how)
                if hb is not None:
                    o = _M(hb.scale, hb.theta, hb.aspect) @ pc   # centred -> absolute plan coordinates
                    hb.tx, hb.ty = hb.tx - o[0], hb.ty - o[1]
                    hyps.append((hsc, hb))
    if not hyps:
        return None
    hyps.sort(key=lambda h: h[0])
    refined: list[Fit] = []
    for _, f in hyps[:12]:
        f = refine(Objective(plan, ctx, f, blocks, face), f, affine=True)
        f.plot_occupancy, f.bld_in_plots = building_score(plan, ctx, f)
        log.debug("hyp %s s=%.3f th=%.0f a=%.2f: outline %.1f road %.1f%% out %.1f%% obj %.1f | occ %.2f in %.2f",
                  f.method, f.scale, np.degrees(f.theta) % 360, f.aspect, f.cost, 100 * f.road_overlap,
                  100 * (0 if f.outside != f.outside else f.outside), f.objective, f.plot_occupancy, f.bld_in_plots)
        refined.append(f)
    best_obj = min(f.objective for f in refined)
    road_best = min(refined, key=lambda f: f.objective)
    pool = [f for f in refined if f.objective <= best_obj + 20.0]
    if ctx.bld_kd is not None:
        best = max(pool, key=lambda f: 0.5 * f.plot_occupancy + 0.5 * f.bld_in_plots)
        best.selected_by = "roads" if best is road_best else "buildings-tiebreak"
    else:
        best = road_best
    best.n_hypotheses = len(refined)
    best.sector_face_found = face is not None
    refine_junctions(ctx, best, blocks)
    best.quality = classify_quality(best)
    return best


def fit_from_control_points(pairs: list[dict]) -> Fit:
    """Least-squares affine from >= 3 manual control points [{"plan": [x, y], "lonlat": [lon, lat]}, ...].

    Plan coordinates are PDF points with y negated (read them off `python -m garuda plan-grid --only <id>`); the affine is
    decomposed into the Fit parameterisation (scale, rotation, aspect, shear)."""
    from pyproj import Transformer
    tr = Transformer.from_crs(C.CRS_WGS84, C.CRS_UTM, always_xy=True)
    P = np.array([q["plan"] for q in pairs], float)
    Q = np.array([tr.transform(*q["lonlat"]) for q in pairs], float)
    A = np.hstack([P, np.ones((len(P), 1))])
    sol, *_ = np.linalg.lstsq(A, Q, rcond=None)
    M, t = sol[:2].T, sol[2]
    # M = R(th) @ [[s a, s k], [0, s/a]]  (QR decomposition)
    th = np.arctan2(M[1, 0], M[0, 0])
    c, sn = np.cos(th), np.sin(th)
    U = np.array([[c, sn], [-sn, c]]) @ M
    s = np.sqrt(abs(U[0, 0] * U[1, 1]))
    a = np.sqrt(abs(U[0, 0] / U[1, 1]))
    resid = np.hypot(*(A @ sol - Q).T)
    f = Fit(float(s), float(th), float(t[0]), float(t[1]), aspect=float(a), shear=float(U[0, 1] / s), method="control-points")
    f.cost = float(resid.mean())
    f.quality = "manual"
    f.selected_by = "manual"
    return f


def classify_quality(f: Fit) -> str:
    """good / fair / poor from the OSM road fit only (block-outline distance, roads crossing zoned boxes).
    Building occupancy and the sector-face share are diagnostics, not quality criteria."""
    if f.cost <= 14 and f.road_overlap < 0.10:
        return "good"
    if f.cost <= 20 and f.road_overlap < 0.25:
        return "fair"
    return "poor"


def to_utm(plan: Plan, fit: Fit) -> Plan:
    a = fit.affine()
    for p in plan.plots:
        p.geom = affinity.affine_transform(p.geom, a)
        if p.zone is not None:
            p.zone = affinity.affine_transform(p.zone, a)
    for f in plan.features:
        f.geom = affinity.affine_transform(f.geom, a)
    plan.road_lines = [affinity.affine_transform(g, a) for g in plan.road_lines]
    plan.unit = "m"
    return plan
