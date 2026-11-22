"""Step 2c - local block registration.

The global plan->map transform (fitted to OSM roads) leaves local errors of several metres to ~10 m: plans are
digitised/stretched drawings and OSM centrelines are themselves approximate. That is far too coarse for
plot-line checks, so each *block* (connected group of adjoining plots from the same plan: a row or pocket) gets
its own small translation (|shift| <= MAX_SHIFT_M) chosen so that building footprints fall cleanly inside single
plots:

    score(shift) = sum over buildings of  max over plots  area(building ∩ plot shifted)

computed on a 0.5 m raster for every shift on a 1 m grid, then refined at 0.5 m. Rewarding "each building inside
one plot" aligns plot divisions with party walls and block edges with front/rear walls.

Bias, by design limited: a block of 10-40 plots moves as one rigid piece, so a single house's encroachment cannot
pull the block, but a row-wide uniform extension can be partly absorbed. A shift is applied only if it raises the
score by >= MIN_GAIN of the block's building area; every plot records its block id and shift.
"""
from __future__ import annotations

import logging

import cv2
import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely import affinity

from . import config as C

log = logging.getLogger(__name__)
RES = 0.5
MAX_SHIFT_M = 12.0
MIN_GAIN = 0.04
MIN_BLD = 3
DIST_PENALTY = 0.004   # share of the block's building area given up per metre of shift


def blocks_of(plots: gpd.GeoDataFrame) -> np.ndarray:
    """Connected components of touching plots within each plan."""
    bid = -np.ones(len(plots), int)
    geoms = plots.geometry.values
    tree = shapely.STRtree(geoms)
    plan = plots.plan_id.values
    a, b = tree.query(shapely.buffer(geoms, 0.6), predicate="intersects")
    keep = plan[a] == plan[b]
    import scipy.sparse as sp
    from scipy.sparse.csgraph import connected_components
    g = sp.coo_matrix((np.ones(keep.sum()), (a[keep], b[keep])), shape=(len(plots), len(plots)))
    _, lab = connected_components(g, directed=False)
    return lab


def _raster(geoms, ids, x0, y0, W, H):
    img = np.zeros((H, W), np.int32)
    for g, i in zip(geoms, ids):
        for pg in getattr(g, "geoms", [g]):
            if pg.geom_type != "Polygon" or pg.is_empty:
                continue
            ring = np.round((np.asarray(pg.exterior.coords) - [x0, y0]) / RES).astype(np.int32)
            cv2.fillPoly(img, [ring], int(i))
    return img


def _score(P, B, nb, npl, dx, dy):
    """sum_b max_p overlap for plot raster P shifted by (dx, dy) cells against building raster B."""
    H, W = P.shape
    ys, ye = max(0, dy), min(H, H + dy)
    xs, xe = max(0, dx), min(W, W + dx)
    Pp = P[ys - dy:ye - dy, xs - dx:xe - dx]
    Bb = B[ys:ye, xs:xe]
    m = (Bb > 0) & (Pp > 0)
    if not m.any():
        return 0.0
    key = Bb[m].astype(np.int64) * (npl + 1) + Pp[m]
    cnt = np.bincount(key, minlength=(nb + 1) * (npl + 1)).reshape(nb + 1, npl + 1)
    return float(cnt[1:, 1:].max(axis=1).sum())


def register_block(plot_geoms, bld_geoms) -> tuple[float, float, float, float]:
    """Return (dx, dy, base score share, best score share) in metres / fractions of building area."""
    pad = MAX_SHIFT_M + 2
    x0, y0, x1, y1 = shapely.total_bounds(np.concatenate([plot_geoms, bld_geoms]))
    x0, y0 = x0 - pad, y0 - pad
    W, H = int((x1 + pad - x0) / RES) + 1, int((y1 + pad - y0) / RES) + 1
    if W * H > 6e6:
        return 0.0, 0.0, 0.0, 0.0
    P = _raster(plot_geoms, range(1, len(plot_geoms) + 1), x0, y0, W, H)
    B = _raster(bld_geoms, range(1, len(bld_geoms) + 1), x0, y0, W, H)
    total = float((B > 0).sum())
    if total == 0:
        return 0.0, 0.0, 0.0, 0.0
    nb, npl = len(bld_geoms), len(plot_geoms)
    # Rows of identical plots score (almost) the same when slid by one plot width; a small distance penalty
    # resolves that aliasing to the nearest solution.
    pen = DIST_PENALTY * total * RES   # per cell of shift

    def eff(dx, dy):
        s = _score(P, B, nb, npl, dx, dy)
        return s - pen * np.hypot(dx, dy), s

    base = _score(P, B, nb, npl, 0, 0)
    best_e, best, bxy = base, base, (0, 0)
    step = int(1.0 / RES)
    r = int(MAX_SHIFT_M / RES)
    for dy in range(-r, r + 1, step):
        for dx in range(-r, r + 1, step):
            if dx * dx + dy * dy > r * r:
                continue
            e, s = eff(dx, dy)
            if e > best_e:
                best_e, best, bxy = e, s, (dx, dy)
    cx, cy = bxy
    for dy in range(cy - step, cy + step + 1):
        for dx in range(cx - step, cx + step + 1):
            e, s = eff(dx, dy)
            if e > best_e:
                best_e, best, bxy = e, s, (dx, dy)
    return bxy[0] * RES, bxy[1] * RES, base / total, best / total


def run(plots: gpd.GeoDataFrame | None = None) -> gpd.GeoDataFrame:
    plots = plots if plots is not None else gpd.read_parquet(C.PLOTS_PARQUET)
    if "geometry_planfit_wkb" in plots:      # idempotent: always start from the plan fit
        plots["geometry"] = shapely.from_wkb(plots["geometry_planfit_wkb"].values)
        plots = gpd.GeoDataFrame(plots, geometry="geometry", crs=C.CRS_UTM)
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET, columns=["bld_id", "geometry"])
    btree = shapely.STRtree(blds.geometry.values)
    plots = plots.reset_index(drop=True)
    plots["geometry_planfit_wkb"] = shapely.to_wkb(plots.geometry.values)
    plots["block_id"] = blocks_of(plots)
    shifts = np.zeros((len(plots), 2))
    gains = np.full(len(plots), np.nan)
    status = np.array(["not-refined"] * len(plots), dtype=object)
    zones = plots["zone_wkb"].to_numpy(dtype=object, copy=True) if "zone_wkb" in plots else None
    n_blocks = n_moved = 0
    for bid, idx in plots.groupby("block_id").indices.items():
        pg = plots.geometry.values[idx]
        hull = shapely.union_all(pg).buffer(MAX_SHIFT_M)
        bi = btree.query(hull, predicate="intersects")
        if len(bi) < MIN_BLD:
            status[idx] = "too-few-buildings"
            continue
        n_blocks += 1
        dx, dy, base, best = register_block(pg, blds.geometry.values[bi])
        gains[idx] = best - base
        if best - base >= MIN_GAIN and (dx or dy):
            shifts[idx] = (dx, dy)
            status[idx] = "shifted"
            n_moved += 1
        else:
            status[idx] = "kept"
    moved = np.nonzero(status == "shifted")[0]
    geoms = plots.geometry.values.copy()
    for i in moved:
        geoms[i] = affinity.translate(geoms[i], *shifts[i])
        if zones is not None and zones[i] is not None:
            zones[i] = affinity.translate(shapely.from_wkb(zones[i]), *shifts[i]).wkb
    plots["geometry"] = geoms
    if zones is not None:
        plots["zone_wkb"] = zones
    plots["block_shift_x_m"], plots["block_shift_y_m"] = shifts[:, 0], shifts[:, 1]
    plots["block_shift_m"] = np.hypot(shifts[:, 0], shifts[:, 1]).round(2)
    plots["block_fit_gain"] = np.round(gains, 3)
    plots["block_registration"] = status
    plots = gpd.GeoDataFrame(plots, geometry="geometry", crs=C.CRS_UTM)
    plots.to_parquet(C.PLOTS_PARQUET)
    log.info("block registration: %d blocks evaluated, %d shifted (median shift %.1f m)", n_blocks, n_moved,
             float(np.median(plots.block_shift_m[plots.block_registration == "shifted"])) if n_moved else 0.0)
    return plots
