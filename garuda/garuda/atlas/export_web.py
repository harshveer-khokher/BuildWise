"""Run every atlas analysis and write the compact JSON + images the web app (atlas/) reads.

    python -m garuda atlas            # builds atlas/data/*
Showcase places (for the 3D chapters) are chosen from the data, not by hand: the sector with the most
houses that added a floor (per city), and inside it the block with the most such events.
"""
from __future__ import annotations

import json
import logging
import pickle
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pymupdf
import shapely
from PIL import Image
from pyproj import Transformer

from .. import config as C
from ..plans.georef import Fit
from . import analyses as AN
from .ee_data import TEMPORAL_PARQUET, YEARS

log = logging.getLogger(__name__)
OUT = C.ROOT / "atlas" / "data"
TO_LL = Transformer.from_crs(C.CRS_UTM, C.CRS_WGS84, always_xy=True)
SNAP_PLANS = ["sector_65__zoning__d3fc1a", "sector_33_sector_33a__zoning_residential__74ffce", "sector_61__layout__1d9293"]


def _ring(geom, nd=6):
    g = geom if geom.geom_type == "Polygon" else max(geom.geoms, key=lambda x: x.area)
    x, y = TO_LL.transform(*np.asarray(g.exterior.coords).T)
    return [[round(a, nd), round(b, nd)] for a, b in zip(x, y)]


def _pt(geom, nd=6):
    c = geom.representative_point()
    x, y = TO_LL.transform(c.x, c.y)
    return [round(x, nd), round(y, nd)]


_NAN = __import__("re").compile(r"(?<=[:,\[])(?:NaN|-?Infinity)(?=[,\]\}])")


def _write(name: str, obj) -> None:
    """Compact JSON; NaN/Infinity (which Python emits but browsers reject) become null."""
    OUT.mkdir(parents=True, exist_ok=True)
    s = json.dumps(obj, separators=(",", ":"), default=lambda o: float(o) if isinstance(o, (np.floating, np.integer)) else str(o))
    (OUT / name).write_text(_NAN.sub("null", s), encoding="utf8")


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if np.isnan(o) else round(float(o), 4)
    if isinstance(o, np.integer):
        return int(o)
    return o


# --------------------------------------------------------------------------- opening: plans snapping onto the map
def snap_plans() -> list[dict]:
    from ..plans.build import PLAN_DIR, plan_inputs
    items = {i["plan_id"]: i for i in plan_inputs()}
    out = []
    for pid in SNAP_PLANS:
        f = PLAN_DIR / f"{pid}.pkl"
        if not f.exists() or pid not in items:
            continue
        rec = pickle.load(open(f, "rb"))
        if not rec["fit"]:
            continue
        fd = rec["fit"]
        fit = Fit(fd["scale"], fd["theta"], fd["tx"], fd["ty"], aspect=fd["aspect"], shear=fd["shear"])
        page = pymupdf.open(items[pid]["path"])[0]
        page.set_rotation(0)
        W, H = page.rect.width, page.rect.height
        zoom = min(2400 / max(W, H), 3.0)
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("RGBA")
        a = np.asarray(img).copy()
        white = (a[:, :, :3].min(axis=2) > 235)
        a[white, 3] = 0                      # paper becomes transparent, linework stays
        (OUT / "plans").mkdir(parents=True, exist_ok=True)
        Image.fromarray(a).save(OUT / "plans" / f"{pid}.png", optimize=True)
        # page corners (PDF y down) -> plan coords (x, -y) -> UTM -> lon/lat ; order: left-bottom, left-top, right-top, right-bottom
        corners_pdf = [(0, H), (0, 0), (W, 0), (W, H)]
        utm = fit.apply_xy(np.array([(x, -y) for x, y in corners_pdf], float))
        ll = [list(map(lambda v: round(v, 7), TO_LL.transform(u[0], u[1]))) for u in utm]
        out.append({"plan_id": pid, "image": f"data/plans/{pid}.png", "corners": ll,
                    "city": items[pid]["city"], "sector": items[pid]["sector"], "label": items[pid]["location"]})
    return out


# --------------------------------------------------------------------------- showcase geometry
def showcase(plots, ev, city: str) -> tuple[str, int]:
    e = ev.join(plots.set_index("plot_id")[["city", "sector", "block_id"]], how="inner")
    e = e[e.city == city]
    sec = e[e.floor_added_year.notna()].groupby("sector").size().sort_values(ascending=False)
    s = sec.index[0]
    blk = e[(e.sector == s) & e.floor_added_year.notna()].groupby("block_id").size().sort_values(ascending=False).index[0]
    return s, int(blk)


def buildings_3d(plots_s: gpd.GeoDataFrame) -> list[dict]:
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET, columns=["bld_id", "geometry"])
    hull = plots_s.geometry.buffer(15).union_all()
    b = blds[blds.intersects(hull)]
    yr = pd.read_parquet(TEMPORAL_PARQUET).set_index("bld_id")
    out = []
    for bid, g in zip(b.bld_id.values, b.geometry.values):
        if bid not in yr.index:
            continue
        r = yr.loc[bid]
        h = [round(float(r[f"h_{y}"]), 1) if r[f"p_{y}"] >= AN.PRESENT and pd.notna(r[f"h_{y}"]) else 0.0 for y in YEARS]
        out.append({"p": _ring(g), "h": h})
    return out


# --------------------------------------------------------------------------- main
def build() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    plots = AN.load_plots(sample_only=True)
    panel_all = AN.build_panel()
    panel = panel_all[panel_all.plot_id.isin(plots.plot_id)]
    ev = AN.plot_events(panel)
    meta = {"generated": pd.Timestamp.now().isoformat(timespec="minutes"), "years": YEARS,
            "sample_plots": int(len(plots)), "sample_sectors": int(plots.sector.nunique()),
            "all_plots": int(len(pd.read_parquet(C.PLOT_METRICS_PARQUET, columns=["plot_id"]))),
            "buildings": int(len(pd.read_parquet(C.BUILDINGS_PARQUET, columns=["bld_id"])))}

    # opening
    snaps = snap_plans()
    _write("snap.json", snaps)

    # sector outlines (labels / choropleths)
    secs = []
    for (city, sector), g in plots.groupby(["city", "sector"]):
        u = shapely.union_all(shapely.buffer(g.geometry.values, 6)).buffer(-6)
        if u.is_empty:
            continue
        secs.append({"city": city, "sector": sector, "poly": _ring(u.convex_hull), "c": _pt(u), "plots": int(len(g))})
    _write("sectors.json", secs)

    # A1
    log.info("A1 rule change")
    a1 = AN.a1_rule_change(plots, panel, ev)
    show = {}
    for city in ("chandigarh", "mohali"):
        s, blk = showcase(plots, ev, city)
        ps = plots[(plots.city == city) & (plots.sector == s)]
        e = ev.reindex(ps.plot_id)
        show[city] = {"sector": s, "block": blk, "center": _pt(shapely.union_all(ps.geometry.values)),
                      "plots": [{"p": _ring(g), "fy": None if pd.isna(fy) else int(fy), "b": int(b)}
                                for g, fy, b in zip(ps.geometry.values, e.floor_added_year.values, ps.block_id.values)],
                      "buildings": buildings_3d(ps)}
        _write(f"show_{city}.json", show[city])
        a1[f"showcase_{city}"] = {"sector": s, "block": blk, "center": show[city]["center"]}
    _write("a1.json", _clean(a1))

    # A2
    log.info("A2 capacity")
    a2, a2p, a2s = AN.a2_capacity(plots, panel)
    a2["sectors"] = _clean(a2s.to_dict("records"))
    _write("a2.json", _clean(a2))
    envelope = []
    for city in ("chandigarh", "mohali"):
        ps = plots[(plots.city == city) & (plots.sector == show[city]["sector"])]
        d = a2p.set_index("plot_id").reindex(ps.plot_id)
        for g, sc, hr, over in zip(ps.geometry.values, ps.size_class.values, d.headroom_m2.values, d.over_far.values):
            envelope.append({"city": city, "p": _ring(g), "hmax": AN.MAX_H[sc], "headroom": None if pd.isna(hr) else round(float(hr), 1),
                             "over": bool(over) if pd.notna(over) else False})
    _write("a2_envelope.json", envelope)

    # A3
    log.info("A3 contagion")
    a3 = AN.a3_contagion(plots, ev)
    _write("a3.json", _clean(a3))

    # A4
    log.info("A4 risk")
    a4, risk = AN.a4_risk(plots, panel, ev)
    r = risk.merge(plots[["plot_id", "city", "sector", "plot_no", "geometry"]], on="plot_id")
    why_cols = [c for c in r.columns if c.startswith("why_")]
    pts = []
    binary = {"is_marla", "is_kanal", "is_mohali"}

    def why_label(feat: str, value) -> str:
        # additive model: for a yes/no feature that is OFF, the contribution comes from *not* having it
        lab = a4["labels"][feat]
        return f"not a {lab}" if feat in binary and not value else lab

    for row in r.itertuples(index=False):
        rd = row._asdict()
        top = sorted(((why_label(c[4:], rd[c[4:]]), rd[c]) for c in why_cols), key=lambda t: -abs(t[1]))[:4]
        pts.append({"c": _pt(row.geometry), "r": round(float(row.risk), 3), "o": int(row.observed_high), "id": row.plot_id,
                    "s": row.sector, "n": row.plot_no, "why": [[t[0], round(float(t[1]), 3)] for t in top]})
    _write("a4_points.json", pts)
    queue = r.sort_values("risk", ascending=False).head(50)
    a4["queue"] = [{"id": q.plot_id, "sector": q.sector, "plot_no": q.plot_no, "city": q.city, "risk": round(float(q.risk), 3),
                    "c": _pt(q.geometry), "p": _ring(q.geometry)} for q in queue.itertuples()]
    _write("a4.json", _clean(a4))

    # A5
    log.info("A5 density")
    a5, a5s = AN.a5_density(plots, panel)
    a5["sectors"] = _clean(a5s.to_dict("records"))
    p23 = panel[panel.year == 2023].set_index("plot_id").storeys
    _write("a5_dots.json", [[*_pt(g), int(p23.get(pid, 0) or 0)] for pid, g in zip(plots.plot_id, plots.geometry)])
    _write("a5.json", _clean(a5))

    # A6
    log.info("A6 green & heat")
    try:
        a6, a6p, a6s = AN.a6_green_heat(plots, panel)
        a6["sectors"] = _clean(a6s.to_dict("records"))
        _write("a6.json", _clean(a6))
        m = a6p.merge(plots[["plot_id", "geometry"]], on="plot_id")
        _write("a6_points.json", [[*_pt(g), int(h), int(s), None if pd.isna(t) else round(float(t), 1)]
                                  for g, h, s, t in zip(m.geometry, m.heat_t, m.size_t, m.lst_mean_c)])
        feats = gpd.read_parquet(C.FEATURES_PARQUET)
        parks = feats[feats.ftype.isin(["park", "green_belt"]) & feats.georef_quality.isin(["good", "fair"])]
        _write("a6_parks.json", [_ring(g) for g in parks.geometry.values if g.area > 100])
    except FileNotFoundError:
        log.warning("A6 skipped: run ee_data.env() first")

    # A7
    log.info("A7 inequality")
    _write("a7.json", _clean(AN.a7_inequality(plots, panel)))

    # explore layer: every traced plot (all placement qualities), compact
    allp = gpd.read_parquet(C.PLOT_METRICS_PARQUET)
    _write("explore.json", [{"p": _ring(g), "id": pid, "f": fo, "q": q[0]} for g, pid, fo, q in
                            zip(allp.geometry.values, allp.plot_id.values, allp.flag_overall.values, allp.georef_quality.values)])
    _write("meta.json", _clean(meta))
    log.info("atlas data written to %s", OUT)
    return meta
