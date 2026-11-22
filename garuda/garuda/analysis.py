"""Steps 4-7: join buildings to plots, measure, and flag.

Join
  Every building that touches a plot is cut along plot lines (merged row houses become one piece per plot).
  A building piece inside plot P counts toward P's covered area. The part of a building that lies outside all
  plots is attributed to the plot holding most of that building (its owner) as "outside the plot line".

Metrics per plot (all areas m2, EPSG:32643)
  covered_area_m2             building area inside the plot line
  coverage_pct_of_prescribed  covered / prescribed plot area (layout plan)
  max_covered_m2              prescribed area x permitted coverage for the plot's category (rules.json)
  coverage_vs_permitted       covered / max_covered
  outside_zone_m2             (zoning plans) built area inside the plot but outside the marked buildable zone
  outside_plot_m2             owned building area beyond the plot line
  encroach_road_m2 / encroach_green_m2 / encroach_other_m2   that outside area split by what it sits on
  n_structures                separate buildings (>= 4 m2 inside the plot)
  setback_front_m / rear / side_min   min distance from the plot's buildings to each plot edge
  height_median_m, est_storeys          from the 2.5D temporal data (median height / 3.2 m)

Flags: coverage, encroachment, height, setbacks -> "high" | "possible" | "within limits" | "no data".
"""
from __future__ import annotations

import json
import logging

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
from shapely import wkb
from shapely.ops import unary_union

from . import config as C
from . import rules as R

log = logging.getLogger(__name__)

# registration margin by placement quality (m): how far plot lines may be off on the ground
GEOREF_MARGIN = {"manual": 1.0, "good": 1.5, "fair": 3.0, "poor": 5.0}
LEVELS = ["within limits", "possible", "high"]


# =========================================================================== join
def join(plots: gpd.GeoDataFrame, blds: gpd.GeoDataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Return (pieces inside plots, outside parts attributed to owner plots)."""
    pidx, bidx = plots.sindex.query(blds.geometry, predicate="intersects")[::-1]
    # note: query(blds) returns (bld_i, plot_i); reversed above to (plot_i, bld_i)
    pairs = pd.DataFrame({"pi": pidx, "bi": bidx})
    pg = plots.geometry.values[pairs.pi.values]
    bg = blds.geometry.values[pairs.bi.values]
    inter = shapely.intersection(pg, bg)
    pairs["piece"] = inter
    pairs["piece_m2"] = shapely.area(inter)
    pairs = pairs[pairs.piece_m2 > 0.5]
    pairs["bld_m2"] = shapely.area(blds.geometry.values[pairs.bi.values])
    # owner = plot with largest share of the building
    owner = pairs.sort_values("piece_m2", ascending=False).drop_duplicates("bi").set_index("bi")["pi"]
    # outside part of each touched building
    touched = pairs.bi.unique()
    plot_union = {}
    out_rows = []
    grp = pairs.groupby("bi")["pi"].apply(list)
    for bi in touched:
        g = blds.geometry.values[bi]
        pis = grp[bi]
        u = unary_union(plots.geometry.values[pis]) if len(pis) > 1 else plots.geometry.values[pis[0]]
        # also subtract neighbouring plots the building does not touch? not needed: it doesn't touch them
        outside = g.difference(u)
        if not outside.is_empty and outside.area > 0.5:
            out_rows.append({"bi": bi, "pi": owner[bi], "outside": outside, "outside_m2": outside.area})
    outside = pd.DataFrame(out_rows, columns=["bi", "pi", "outside", "outside_m2"])
    # buildings fully outside every plot are ignored here (no plot to attribute them to)
    return pairs, outside


# =========================================================================== setbacks
def _edges(poly):
    r = poly.minimum_rotated_rectangle
    c = np.asarray(r.exterior.coords)
    return [shapely.LineString([c[i], c[i + 1]]) for i in range(4)]


def setbacks(plot_geom, bld_geom, road_tree, road_geoms) -> dict:
    """Approximate front / rear / side setbacks: front = edge nearest an OSM road, rear = opposite edge."""
    if bld_geom is None or bld_geom.is_empty:
        return {}
    E = _edges(plot_geom)
    dist_road = []
    for e in E:
        m = e.interpolate(0.5, normalized=True)
        idx = road_tree.query(m.buffer(60))
        dist_road.append(min((road_geoms[i].distance(m) for i in idx), default=1e9))
    f = int(np.argmin(dist_road))
    rear = (f + 2) % 4
    sides = [(f + 1) % 4, (f + 3) % 4]
    d = [bld_geom.distance(e) for e in E]
    return {"setback_front_m": round(d[f], 2), "setback_rear_m": round(d[rear], 2),
            "setback_side_min_m": round(min(d[s] for s in sides), 2)}


# =========================================================================== flags
def _level(value, possible_at, high_at) -> str:
    if value is None or (isinstance(value, float) and np.isnan(value)):
        return "no data"
    if value >= high_at:
        return "high"
    if value >= possible_at:
        return "possible"
    return "within limits"


def _cap(level: str, cap_reasons: list[str]) -> str:
    if level == "high" and cap_reasons:
        return "possible"
    return level


def flag_plot(m: dict, rule: dict, quality: str) -> list[dict]:
    flags = []
    caps = []
    if quality == "poor":
        caps.append("plan placement quality is poor")
    margin = GEOREF_MARGIN.get(quality, 3.0)
    proj = rule.get("projection_m", 0.91) or 0.91
    perim = m.get("bld_perimeter_m", 0.0)
    rule_caps = caps + (["rule is assumed"] if rule.get("confidence") == "assumed" else [])

    # --- coverage ------------------------------------------------------------------------------------
    if rule.get("evaluate_coverage") and m["max_covered_m2"]:
        # tolerance: eaves/chhajjas captured in the footprint (half the allowed projection on half the
        # perimeter) + 5 % for footprint-tracing error
        tol = 0.25 * proj * perim + 0.05 * m["max_covered_m2"]
        excess = m["covered_area_m2"] - m["max_covered_m2"]
        lvl = _level(excess, tol, tol + 0.15 * m["max_covered_m2"])
        flags.append(dict(check="coverage", level=_cap(lvl, rule_caps), rule_id=rule["rule_id"],
                          measured=round(m["covered_area_m2"], 1), permitted=round(m["max_covered_m2"], 1), unit="m2",
                          measured_pct=round(m["coverage_pct_of_prescribed"], 1), permitted_pct=round(rule["max_coverage_pct"], 1),
                          tolerance=round(tol, 1), note="; ".join(rule_caps) or None))
    # --- encroachment -------------------------------------------------------------------------------------
    exc = m.get("outside_plot_beyond_tol_m2", 0.0)
    lvl = _level(exc, 3.0, 10.0)
    if lvl == "high" and exc < 0.05 * max(m["covered_area_m2"], 1):
        lvl = "possible"
    flags.append(dict(check="encroachment", level=_cap(lvl, caps), rule_id="PLOT-LINE",
                      measured=round(exc, 1), permitted=0.0, unit="m2",
                      detail={"road_m2": round(m["encroach_road_m2"], 1), "green_m2": round(m["encroach_green_m2"], 1),
                              "other_public_m2": round(m["encroach_other_m2"], 1)},
                      tolerance=f"{proj + margin:.1f} m band (projection {proj} m + plan registration {margin} m)",
                      note="; ".join(caps) or None))
    # --- height -----------------------------------------------------------------------------------------
    if rule.get("max_height_m"):
        h = m.get("height_median_m")
        if h is None or (isinstance(h, float) and np.isnan(h)):
            flags.append(dict(check="height", level="no data", rule_id=rule["rule_id"], measured=None,
                              permitted=rule["max_height_m"], unit="m", note="no 2.5D height for this plot"))
        else:
            # +2.75 m: mumty/stair cabin allowed above the height limit (PB-BR-2021 row 15); +1.5 m data error
            over = h - rule["max_height_m"]
            lvl = _level(over, 1.5, 2.75 + 1.5)
            if lvl == "high" and m.get("est_storeys", 0) <= rule["max_storeys"]:
                lvl = "possible"
            flags.append(dict(check="height", level=_cap(lvl, caps), rule_id=rule["rule_id"], measured=round(h, 1),
                              permitted=rule["max_height_m"], unit="m", measured_storeys=m.get("est_storeys"),
                              permitted_storeys=rule["max_storeys"], tolerance="1.5 m possible / 4.25 m high (mumty + data error)",
                              note="; ".join(caps) or None))
    # --- setbacks ---------------------------------------------------------------------------------------
    sb = (rule.get("setbacks") or {})
    if m.get("has_zone"):
        v = m["outside_zone_beyond_tol_m2"]
        lvl = _level(v, 3.0, 10.0)
        if lvl == "high" and v < 0.08 * max(m["covered_area_m2"], 1):
            lvl = "possible"
        flags.append(dict(check="setbacks", level=_cap(lvl, caps), rule_id=rule.get("rule_id", "") + "/zoned-area",
                          measured=round(v, 1), permitted=0.0, unit="m2 outside buildable zone",
                          tolerance=f"{proj + margin:.1f} m band", note="; ".join(caps) or None))
    elif sb.get("front_m") and m.get("setback_front_m") is not None:
        short = sb["front_m"] - m["setback_front_m"] - margin
        lvl = _level(short, 0.5, 1.5)
        cap = caps + (["setback values are assumed"] if sb.get("confidence") == "assumed" else [])
        flags.append(dict(check="setbacks", level=_cap(lvl, cap), rule_id=rule["rule_id"] + "/front-setback",
                          measured=m["setback_front_m"], permitted=sb["front_m"], unit="m",
                          tolerance=f"{margin} m registration", note="; ".join(cap) or None))
    else:
        flags.append(dict(check="setbacks", level="no data", rule_id=None, measured=None, permitted=None, unit=None,
                          note="no buildable zone on plan and no documented setback for this category"))
    return flags


# =========================================================================== main
def run() -> gpd.GeoDataFrame:
    plots = gpd.read_parquet(C.PLOTS_PARQUET)
    feats = gpd.read_parquet(C.FEATURES_PARQUET) if C.FEATURES_PARQUET.exists() else gpd.GeoDataFrame(geometry=[], crs=C.CRS_UTM)
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET)
    heights = pd.read_parquet(C.HEIGHTS_PARQUET) if C.HEIGHTS_PARQUET.exists() else None
    rules = R.load()
    roads = gpd.read_file(C.OSM_DIR / "roads.gpkg")
    roads = roads[~roads["highway"].fillna("").isin(["service", "track", "path"])]
    road_geoms = roads.geometry.values
    road_tree = shapely.STRtree(road_geoms)
    # OSM carriageway approximation for splitting encroachment (half-widths by class, m); looked up locally
    hw_half = {"trunk": 10, "primary": 9, "secondary": 7, "tertiary": 5, "residential": 3.5, "unclassified": 3.5, "living_street": 3}
    road_half = np.array([hw_half.get(str(h).split(";")[0], 3.0) for h in roads["highway"]])
    green = feats[feats.ftype.isin(["park", "green_belt"])].geometry.values if len(feats) else np.array([])
    green_tree = shapely.STRtree(green) if len(green) else None

    def local_area(geom, tree, geoms, half=None) -> float:
        if tree is None or geom.is_empty:
            return 0.0
        idx = tree.query(geom.buffer(12.0), predicate="intersects")
        if not len(idx):
            return 0.0
        parts = [geoms[i].buffer(half[i]) for i in idx] if half is not None else [geoms[i] for i in idx]
        return float(geom.intersection(unary_union(parts)).area)

    log.info("joining %d buildings to %d plots", len(blds), len(plots))
    hull = plots.geometry.buffer(30).union_all() if len(plots) else None
    blds = blds[blds.intersects(hull)].reset_index(drop=True) if hull is not None else blds.iloc[:0]
    pieces, outside = join(plots, blds)

    if heights is not None:
        hmap = heights.set_index("bld_id")["height_median_m"]
        blds["height_m"] = blds["bld_id"].map(hmap)
    else:
        blds["height_m"] = np.nan

    by_plot = pieces.groupby("pi")
    out_by_plot = outside.groupby("pi") if len(outside) else None
    rows = []
    for i, p in enumerate(plots.itertuples(index=False)):
        rule = R.applicable(rules, p.city, p.category, p.prescribed_area_m2, p.use)
        m = dict(plot_id=p.plot_id)
        if i in by_plot.groups:
            pc = by_plot.get_group(i)
            pc = pc[pc.piece_m2 >= 1.0]
        else:
            pc = pieces.iloc[:0]
        covered = float(pc.piece_m2.sum())
        built = unary_union(list(pc.piece.values)) if len(pc) else None
        m["covered_area_m2"] = round(covered, 1)
        m["n_structures"] = int((pc.piece_m2 >= 4).sum())
        m["coverage_pct_of_prescribed"] = 100 * covered / p.prescribed_area_m2 if p.prescribed_area_m2 else np.nan
        m["coverage_pct_of_plan_area"] = 100 * covered / p.plan_area_m2 if p.plan_area_m2 else np.nan
        m["prescribed_vs_plan_area_pct"] = 100 * p.plan_area_m2 / p.prescribed_area_m2 if p.prescribed_area_m2 else np.nan
        m["max_covered_m2"] = rule.get("max_covered_m2")
        m["permitted_coverage_pct"] = rule.get("max_coverage_pct")
        m["coverage_vs_permitted"] = covered / rule["max_covered_m2"] if rule.get("max_covered_m2") else np.nan
        m["bld_perimeter_m"] = float(sum(g.length for g in pc.piece.values)) if len(pc) else 0.0
        m["rule_id"] = rule.get("rule_id")
        m["rule_confidence"] = rule.get("confidence")
        margin = GEOREF_MARGIN.get(p.georef_quality, 3.0)
        proj = rule.get("projection_m", 0.91) or 0.91
        # --- buildable zone
        zone = wkb.loads(p.zone_wkb) if p.zone_wkb is not None else None
        m["has_zone"] = zone is not None
        if zone is not None and built is not None:
            m["outside_zone_m2"] = round(built.difference(zone).area, 1)
            m["outside_zone_beyond_tol_m2"] = round(built.difference(zone.buffer(proj + margin)).area, 1)
        else:
            m["outside_zone_m2"] = None
            m["outside_zone_beyond_tol_m2"] = 0.0
        # --- outside the plot line
        if out_by_plot is not None and i in out_by_plot.groups:
            og = unary_union(list(out_by_plot.get_group(i).outside.values))
        else:
            og = None
        if og is not None and not og.is_empty:
            m["outside_plot_m2"] = round(og.area, 1)
            beyond = og.difference(p.geometry.buffer(proj + margin))
            m["outside_plot_beyond_tol_m2"] = round(beyond.area, 1)
            rd = local_area(beyond, road_tree, road_geoms, road_half)
            gr = local_area(beyond, green_tree, green)
            m["encroach_road_m2"], m["encroach_green_m2"] = rd, gr
            m["encroach_other_m2"] = max(beyond.area - rd - gr, 0.0)
        else:
            m.update(outside_plot_m2=0.0, outside_plot_beyond_tol_m2=0.0, encroach_road_m2=0.0, encroach_green_m2=0.0, encroach_other_m2=0.0)
        # --- setbacks
        m.update(setbacks(p.geometry, built, road_tree, road_geoms) if built is not None else {})
        # --- height
        if len(pc):
            hs = blds["height_m"].values[pc.bi.values]
            ok = ~np.isnan(hs)
            if ok.any():
                w = pc.piece_m2.values[ok]
                order = np.argsort(hs[ok])
                cw = np.cumsum(w[order]) / w.sum()
                h_med = float(hs[ok][order][np.searchsorted(cw, 0.5)])  # area-weighted median
                m["height_median_m"] = round(h_med, 1)
                m["est_storeys"] = int(max(1, round(h_med / C.STOREY_HEIGHT_M)))
            else:
                m["height_median_m"], m["est_storeys"] = np.nan, None
        else:
            m["height_median_m"], m["est_storeys"] = np.nan, None
        m["permitted_height_m"] = rule.get("max_height_m")
        m["permitted_storeys"] = rule.get("max_storeys")
        fl = flag_plot(m, rule, p.georef_quality) if len(pc) else [
            dict(check=c, level="no data", rule_id=rule.get("rule_id"), note="no building detected on plot")
            for c in ("coverage", "encroachment", "height", "setbacks")]
        m["flags"] = json.dumps(fl)
        for f in fl:
            m[f"flag_{f['check']}"] = f["level"]
        lv = [f["level"] for f in fl if f["level"] in LEVELS]
        m["flag_overall"] = max(lv, key=LEVELS.index) if lv else "no data"
        m["rule"] = json.dumps({k: v for k, v in rule.items() if k != "setbacks"} | {"setbacks": rule.get("setbacks")}, default=str)
        rows.append(m)
    met = pd.DataFrame(rows)
    out = plots.drop(columns=["zone_wkb"]).merge(met, on="plot_id", how="left")
    out = gpd.GeoDataFrame(out, geometry="geometry", crs=C.CRS_UTM)
    out.to_parquet(C.PLOT_METRICS_PARQUET)
    log.info("metrics: %s", out["flag_overall"].value_counts().to_dict())
    return out
