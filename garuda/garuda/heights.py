"""Building heights from the Open Buildings 2.5D Temporal dataset (Earth Engine).

Collection GOOGLE/Research/open-buildings-temporal/v1: yearly (2016-2023) 4 m effective-resolution rasters with
bands building_presence, building_height (m) and building_fractional_count, tiled per S2 cell. Heights are
computed server-side: footprints are sent in chunks as a FeatureCollection, `reduceRegions` takes the median
(and pixel count) of building_height inside each footprint on the year's mosaic, and only those per-building
numbers come back. Only buildings that touch a traced plot are sent.

One-time setup (interactive, by the user):
    earthengine authenticate          # browser sign-in, stores credentials locally
EE_PROJECT_ID in .env selects the Cloud project registered for Earth Engine.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import geopandas as gpd
import numpy as np
import pandas as pd

from . import config as C

log = logging.getLogger(__name__)
COLLECTION = "GOOGLE/Research/open-buildings-temporal/v1"
YEAR = 2023
CHUNK = 1000
THREADS = 8


def init_ee() -> bool:
    try:
        import ee
        ee.Initialize(project=C.EE_PROJECT_ID or None)
        ee.Number(1).getInfo()
        return True
    except Exception as e:  # noqa: BLE001
        log.warning("Earth Engine not available (%s). Run `earthengine authenticate` once and set EE_PROJECT_ID "
                    "in .env; heights will be reported as 'no data' until then.", str(e)[:160])
        return False


def _image(bounds_ll):
    import ee
    region = ee.Geometry.Rectangle(list(bounds_ll))
    col = (ee.ImageCollection(COLLECTION)
           .filterBounds(region)
           .filterDate(f"{YEAR}-01-01", f"{YEAR + 1}-01-01"))
    return col.select("building_height").mosaic()


def _chunk(img, gdf_ll: gpd.GeoDataFrame) -> pd.DataFrame:
    import ee
    feats = [ee.Feature(ee.Geometry(g.__geo_interface__), {"bld_id": int(b)})
             for b, g in zip(gdf_ll.bld_id.values, gdf_ll.geometry.values)]
    fc = ee.FeatureCollection(feats)
    red = ee.Reducer.median().combine(ee.Reducer.count(), sharedInputs=True)
    res = img.reduceRegions(collection=fc, reducer=red, scale=4, tileScale=2)
    for attempt in range(5):
        try:
            info = res.getInfo()
            break
        except Exception as e:  # noqa: BLE001
            if attempt == 4:
                raise
            log.warning("EE chunk retry %d: %s", attempt + 1, str(e)[:100])
            time.sleep(5 * 2 ** attempt)
    rows = [{"bld_id": f["properties"]["bld_id"], "height_median_m": f["properties"].get("median"),
             "n_pixels": f["properties"].get("count")} for f in info["features"]]
    return pd.DataFrame(rows)


def run(force: bool = False) -> pd.DataFrame | None:
    if C.HEIGHTS_PARQUET.exists() and not force:
        return pd.read_parquet(C.HEIGHTS_PARQUET)
    if not init_ee():
        return None
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET)
    if C.PLOTS_PARQUET.exists():
        plots = gpd.read_parquet(C.PLOTS_PARQUET)
        if len(plots):
            idx = plots.sindex.query(blds.geometry, predicate="intersects")[0]
            blds = blds.iloc[np.unique(idx)]
    ll = blds[["bld_id", "geometry"]].to_crs(C.CRS_WGS84)
    ll["geometry"] = ll.geometry.simplify(0.000003)  # ~0.3 m: keeps requests small
    img = _image(ll.total_bounds)
    chunks = [ll.iloc[i:i + CHUNK] for i in range(0, len(ll), CHUNK)]
    log.info("EE heights for %d buildings in %d chunks (year %d)", len(ll), len(chunks), YEAR)
    out = []
    with ThreadPoolExecutor(THREADS) as ex:
        futs = [ex.submit(_chunk, img, c) for c in chunks]
        for k, f in enumerate(as_completed(futs), 1):
            try:
                out.append(f.result())
            except Exception as e:  # noqa: BLE001
                log.error("EE chunk failed: %s", str(e)[:200])
            if k % 20 == 0:
                log.info("EE %d/%d chunks", k, len(chunks))
    df = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["bld_id", "height_median_m", "n_pixels"])
    df["year"] = YEAR
    df["est_storeys"] = np.maximum(1, np.round(df["height_median_m"].astype(float) / C.STOREY_HEIGHT_M))
    df.to_parquet(C.HEIGHTS_PARQUET)
    log.info("wrote %s (%d rows)", C.HEIGHTS_PARQUET, len(df))
    return df
