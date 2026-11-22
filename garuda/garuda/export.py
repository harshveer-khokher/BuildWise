"""Step 8 - export plots with metrics and flags.

outputs/plots.geojson       every plot, WGS84, all metrics, flags as nested JSON (the full deliverable)
viewer/data/plots_lite.geojson   rounded coordinates + the properties the map needs (fast to load)
outputs/summary.json        counts by city / flag / placement quality
"""
from __future__ import annotations

import json
import logging
import math

import geopandas as gpd
import numpy as np

from . import config as C

log = logging.getLogger(__name__)
LITE_PROPS = ["plot_id", "city", "sector", "plot_no", "category", "prescribed_area_m2", "plan_area_m2", "covered_area_m2",
              "coverage_pct_of_prescribed", "permitted_coverage_pct", "max_covered_m2", "outside_plot_m2",
              "outside_zone_m2", "n_structures", "height_median_m", "est_storeys", "permitted_storeys", "permitted_height_m",
              "flag_coverage", "flag_encroachment", "flag_height", "flag_setbacks", "flag_overall", "georef_quality", "rule_id"]


def _clean(v):
    if isinstance(v, (np.floating, float)):
        return None if math.isnan(v) else round(float(v), 2)
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, np.bool_):
        return bool(v)
    return v


def _round_coords(geom: dict, nd: int = 6) -> dict:
    def r(c):
        return [r(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0], nd), round(c[1], nd)]
    return {"type": geom["type"], "coordinates": r(geom["coordinates"])}


def run() -> None:
    gdf = gpd.read_parquet(C.PLOT_METRICS_PARQUET)
    ll = gdf.to_crs(C.CRS_WGS84)
    c = gdf.geometry.representative_point().to_crs(C.CRS_WGS84)
    ll["lat"], ll["lon"] = c.y.round(6), c.x.round(6)
    feats, lite = [], []
    for row, geom in zip(ll.drop(columns="geometry").to_dict("records"), ll.geometry.values):
        props = {k: _clean(v) for k, v in row.items()
                 if k not in ("flags", "rule") and not isinstance(v, (bytes, bytearray))}
        props["flags"] = json.loads(row["flags"]) if isinstance(row.get("flags"), str) else []
        props["rule"] = json.loads(row["rule"]) if isinstance(row.get("rule"), str) else None
        gj = _round_coords(geom.__geo_interface__, 7)
        feats.append({"type": "Feature", "geometry": gj, "properties": props})
        lp = {k: props.get(k) for k in LITE_PROPS}
        lp["violations"] = [f"{f['check']}: {f['level']} ({f.get('rule_id')}) measured {f.get('measured')} vs permitted {f.get('permitted')} {f.get('unit') or ''}"
                            for f in props["flags"] if f.get("level") in ("high", "possible")]
        lp["lat"], lp["lon"] = props["lat"], props["lon"]
        lite.append({"type": "Feature", "geometry": _round_coords(geom.__geo_interface__, 6), "properties": lp})
    attribution = "Building footprints: Google Open Buildings V3 (CC BY 4.0); heights: Open Buildings 2.5D Temporal; roads: (c) OpenStreetMap contributors (ODbL)"
    C.PLOTS_GEOJSON.write_text(json.dumps({"type": "FeatureCollection", "attribution": attribution, "features": feats}), encoding="utf8")
    (C.VIEWER / "data").mkdir(parents=True, exist_ok=True)
    (C.VIEWER / "data" / "plots_lite.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": lite}, separators=(",", ":")), encoding="utf8")
    summ = {
        "plots": int(len(gdf)),
        "by_city": gdf.city.value_counts().to_dict(),
        "flag_overall": gdf.flag_overall.value_counts().to_dict(),
        "by_check": {k: gdf[f"flag_{k}"].value_counts().to_dict() for k in ("coverage", "encroachment", "height", "setbacks") if f"flag_{k}" in gdf},
        "georef_quality": gdf.georef_quality.value_counts().to_dict(),
        "plans": int(gdf.plan_id.nunique()),
    }
    (C.OUTPUTS / "summary.json").write_text(json.dumps(summ, indent=2), encoding="utf8")
    log.info("exported %d plots -> %s", len(gdf), C.PLOTS_GEOJSON)
