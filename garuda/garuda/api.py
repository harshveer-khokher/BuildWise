"""Step 9 - lookup API (FastAPI) + viewer host.

  python -m garuda serve            # http://127.0.0.1:8100/  (viewer)  /atlas/  /lookup  /plot  /docs
GET /lookup?lat=30.7399&lon=76.7662 returns the plot at that point (or the nearest plot within 15 m) with its
prescribed area, category, applicable rules, detected covered area, coverage %, estimated storeys and flags.
GET /plot?sector=Phase-4&plot_no=351[&city=mohali] resolves a title-block address (used by BuildWise) and adds
the official plot geometry summary, the marked buildable zone, 2016-2023 built history and source plan link.
GET /plot/{plot_id} returns the same record for a known plot id.
Port 8100 by default: BuildWise (the drawing checker) owns 8000.
"""
from __future__ import annotations

import json
import math
import os
from functools import lru_cache
from pathlib import Path

import geopandas as gpd
import numpy as np
import shapely
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pyproj import Transformer

from . import config as C

NEAREST_M = 15.0


class Store:
    def __init__(self, path: Path):
        self.gdf = gpd.read_parquet(path) if path.exists() else gpd.GeoDataFrame(geometry=[], crs=C.CRS_UTM)
        self.tree = shapely.STRtree(self.gdf.geometry.values) if len(self.gdf) else None
        self.to_utm = Transformer.from_crs(C.CRS_WGS84, C.CRS_UTM, always_xy=True)
        self.by_id = {pid: i for i, pid in enumerate(self.gdf["plot_id"].values)} if len(self.gdf) else {}
        self.zones: dict = {}
        self.history = None
        self.plan_urls: dict = {}
        try:  # optional extras: marked buildable zone, yearly built history, official plan URL
            if C.PLOTS_PARQUET.exists() and path == C.PLOT_METRICS_PARQUET:
                import pandas as pd
                z = pd.read_parquet(C.PLOTS_PARQUET, columns=["plot_id", "zone_wkb", "zone_source"])
                z = z[z.zone_wkb.notna()]
                self.zones = {pid: (shapely.from_wkb(w), src) for pid, w, src in zip(z.plot_id, z.zone_wkb, z.zone_source)}
                panel = C.PROCESSED / "plot_year_panel.parquet"
                if panel.exists():
                    self.history = pd.read_parquet(panel).set_index("plot_id").sort_values("year")
                man = C.LAYOUTS / "manifest.json"
                if man.exists():
                    self.plan_urls = {Path(m["file"]).stem: m["url"] for m in json.loads(man.read_text())}
        except Exception:  # noqa: BLE001 - extras are best-effort; the core lookup must still work
            pass

    def find(self, lat: float, lon: float):
        if self.tree is None:
            return None, None
        x, y = self.to_utm.transform(lon, lat)
        pt = shapely.Point(x, y)
        hit = self.tree.query(pt, predicate="within")
        if len(hit):
            # smallest containing plot (nested features/plots)
            i = min(hit, key=lambda k: self.gdf.geometry.values[k].area)
            return int(i), 0.0
        i, d = self.tree.query_nearest(pt, max_distance=NEAREST_M, return_distance=True)
        if len(i):
            return int(i[0]), float(d[0])
        return None, None


def _num(v, nd=1):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    if math.isnan(f):
        return None
    return int(round(f)) if nd == 0 else round(f, nd)


def plot_json(row) -> dict:
    flags = json.loads(row["flags"]) if isinstance(row.get("flags"), str) else []
    rule = json.loads(row["rule"]) if isinstance(row.get("rule"), str) else None
    c = row.geometry.representative_point()
    lon, lat = Transformer.from_crs(C.CRS_UTM, C.CRS_WGS84, always_xy=True).transform(c.x, c.y)
    return {
        "plot_id": row["plot_id"], "city": row["city"], "sector": row["sector"], "plot_no": row.get("plot_no"),
        "category": row.get("category"), "use": row.get("use"),
        "prescribed_plot_area_m2": _num(row.get("prescribed_area_m2")),
        "prescribed_area_source": row.get("prescribed_area_source"),
        "plan_traced_area_m2": _num(row.get("plan_area_m2")),
        "applicable_rules": rule,
        "detected_covered_area_m2": _num(row.get("covered_area_m2")),
        "coverage_pct": _num(row.get("coverage_pct_of_prescribed")),
        "permitted_coverage_pct": _num(row.get("permitted_coverage_pct")),
        "max_permitted_covered_m2": _num(row.get("max_covered_m2")),
        "built_outside_zone_m2": _num(row.get("outside_zone_m2")),
        "built_outside_plot_m2": _num(row.get("outside_plot_m2")),
        "n_structures": _num(row.get("n_structures"), 0),
        "setbacks_m": {k: _num(row.get(f"setback_{k}_m"), 2) for k in ("front", "rear", "side_min")},
        "height_median_m": _num(row.get("height_median_m")),
        "estimated_storeys": None if row.get("est_storeys") in (None,) or (isinstance(row.get("est_storeys"), float) and math.isnan(row.get("est_storeys"))) else int(row.get("est_storeys")),
        "permitted_storeys": _num(row.get("permitted_storeys"), 0),
        "flags": flags, "flag_overall": row.get("flag_overall"),
        "plan": {"plan_id": row.get("plan_id"), "kind": row.get("plan_kind"), "placement_quality": row.get("georef_quality"),
                 "placement_method": row.get("georef_method")},
        "location": {"lat": round(lat, 6), "lon": round(lon, 6),
                     "street_view": f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat:.6f},{lon:.6f}"},
        "attribution": "Google Open Buildings (CC BY 4.0); (c) OpenStreetMap contributors",
    }


QUALITY_RANK = {"manual": 0, "good": 1, "fair": 2, "poor": 3}


def plot_extras(store: "Store", row) -> dict:
    """Geometry summary in metres, marked zone, yearly history, and the official plan sheet."""
    g = row.geometry
    c = np.asarray(g.minimum_rotated_rectangle.exterior.coords)
    sides = sorted([float(np.hypot(*(c[1] - c[0]))), float(np.hypot(*(c[2] - c[1])))])
    out = {"plot_dims_m": {"width": round(sides[0], 2), "depth": round(sides[1], 2)}}
    z = store.zones.get(row["plot_id"])
    if z is not None:
        zone, src = z
        zc = np.asarray(zone.minimum_rotated_rectangle.exterior.coords)
        zs = sorted([float(np.hypot(*(zc[1] - zc[0]))), float(np.hypot(*(zc[2] - zc[1])))])
        out["buildable_zone"] = {"area_m2": _num(zone.area), "width": round(zs[0], 2), "depth": round(zs[1], 2),
                                 "share_of_plot": round(zone.area / g.area, 3), "source": src}
    if store.history is not None and row["plot_id"] in store.history.index:
        h = store.history.loc[[row["plot_id"]]]
        out["history"] = [{"year": int(y), "built_m2": _num(b), "built_share": _num(f, 3), "height_m": _num(hm),
                           "storeys": _num(st, 0)}
                          for y, b, f, hm, st in zip(h.year, h.built_m2, h.built_frac, h.height_m, h.storeys)]
    pid = row.get("plan_id")
    if pid in store.plan_urls:
        out["plan_source_url"] = store.plan_urls[pid]
    out["atlas_url"] = f"/atlas/?plot={row['plot_id']}"
    return out


def resolve_address(store: "Store", sector: str, plot_no: str, city: str | None = None) -> tuple[list[int], str]:
    from .address import normalise_plot_no, normalise_sector, sector_matches
    city_n, key, how = normalise_sector(sector, city)
    no = normalise_plot_no(plot_no)
    if key is None or no is None:
        return [], how if key is None else "could not read a plot number"
    g = store.gdf
    nos = g["plot_no"].fillna("").astype(str).str.upper().str.replace(r"\s+", "", regex=True)
    m = (nos == no).to_numpy(copy=True)   # pandas 3: .values can be a read-only view
    if city_n:
        m &= (g["city"] == city_n).values
    idx = [i for i in np.nonzero(m)[0] if sector_matches(str(g["sector"].values[i]), key)]
    idx.sort(key=lambda i: QUALITY_RANK.get(g["georef_quality"].values[i], 3))
    return idx, how


def create_app(metrics_path: Path | None = None) -> FastAPI:
    app = FastAPI(title="Garuda plot lookup", version="1.0",
                  description="Chandigarh + Mohali building vs. layout-plan compliance lookup")
    store = Store(metrics_path or C.PLOT_METRICS_PARQUET)

    @app.get("/health")
    def health():
        return {"status": "ok", "plots": int(len(store.gdf))}

    @app.get("/lookup")
    def lookup(lat: float = Query(..., ge=-90, le=90), lon: float = Query(..., ge=-180, le=180)):
        i, d = store.find(lat, lon)
        if i is None:
            raise HTTPException(404, detail="No traced plot at this location (only areas with online layout plans are covered).")
        out = plot_json(store.gdf.iloc[i])
        out["match"] = "inside" if d == 0 else f"nearest plot, {d:.1f} m away"
        return JSONResponse(out)

    @app.get("/plot")
    def plot_by_address(sector: str = Query(..., description="as written on the drawing, e.g. 'Sector-40B' or 'Phase-4'"),
                        plot_no: str = Query(...), city: str | None = Query(None, pattern="^(chandigarh|mohali)$")):
        """Resolve a title-block address to the official plot (best placement first; all candidates listed)."""
        idx, how = resolve_address(store, sector, plot_no, city)
        if not idx:
            raise HTTPException(404, detail=f"No traced plot for plot {plot_no!r} in {sector!r} ({how}). Only sectors "
                                            "with an online layout plan that Garuda could trace are covered.")
        best = store.gdf.iloc[idx[0]]
        out = plot_json(best) | plot_extras(store, best)
        out["match"] = {"resolved_as": how, "candidates": [
            {"plot_id": store.gdf["plot_id"].values[i], "sector": store.gdf["sector"].values[i],
             "placement_quality": store.gdf["georef_quality"].values[i]} for i in idx]}
        return JSONResponse(out)

    @app.get("/plot/{plot_id}")
    def plot_by_id(plot_id: str):
        i = store.by_id.get(plot_id)
        if i is None:
            raise HTTPException(404, detail=f"unknown plot id {plot_id!r}")
        row = store.gdf.iloc[i]
        return JSONResponse(plot_json(row) | plot_extras(store, row))

    @app.get("/config.js", response_class=PlainTextResponse)
    def config_js():
        # The Maps key is injected at runtime from .env so it is never written into the repository.
        cfg = {"mapsKey": C.GOOGLE_MAPS_API_KEY, "dataUrl": "/viewer/data/plots_lite.geojson"}
        return PlainTextResponse(f"window.GARUDA_CONFIG = {json.dumps(cfg)};", media_type="application/javascript")

    @app.get("/")
    def index():
        return FileResponse(C.VIEWER / "index.html")

    if C.VIEWER.exists():
        app.mount("/viewer", StaticFiles(directory=str(C.VIEWER)), name="viewer")
    atlas = C.ROOT / "atlas"
    if atlas.exists():
        # Garuda Atlas: the scrollytelling app (data built by `python -m garuda atlas`)
        app.mount("/atlas", StaticFiles(directory=str(atlas), html=True), name="atlas")
    return app


app = create_app() if os.getenv("GARUDA_NO_APP") is None else None
