"""Earth Engine inputs for the atlas (computed server-side; only per-feature numbers or small PNGs return).

temporal : Open Buildings 2.5D Temporal, yearly 2016-2023 -> per building median height and presence per year
env      : Sentinel-2 NDVI (2023) and Landsat 8/9 land-surface temperature (summer 2022-23) -> per plot means,
           plus small PNG rasters of the study area for the swipe map.
"""
from __future__ import annotations

import json
import logging
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import geopandas as gpd
import numpy as np
import pandas as pd

from .. import config as C

log = logging.getLogger(__name__)
YEARS = list(range(2016, 2024))
TEMPORAL_PARQUET = C.PROCESSED / "building_heights_yearly.parquet"
ENV_PARQUET = C.PROCESSED / "plot_env.parquet"
ATLAS_RASTERS = C.ROOT / "atlas" / "data" / "rasters"


def _init():
    import ee
    ee.Initialize(project=C.EE_PROJECT_ID or None)
    return ee


def _retry(fn, tries=5):
    for a in range(tries):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            if a == tries - 1:
                raise
            log.warning("EE retry %d: %s", a + 1, str(e)[:120])
            time.sleep(5 * 2 ** a)


def _reduce_chunks(img, gdf_ll: gpd.GeoDataFrame, id_col: str, reducer, scale: float, chunk: int,
                   threads: int = 8) -> pd.DataFrame:
    import ee

    def one(part: gpd.GeoDataFrame) -> pd.DataFrame:
        fc = ee.FeatureCollection([ee.Feature(ee.Geometry(g.__geo_interface__), {id_col: int(i)})
                                   for i, g in zip(part[id_col].values, part.geometry.values)])
        res = img.reduceRegions(collection=fc, reducer=reducer, scale=scale, tileScale=4)
        info = _retry(res.getInfo)
        return pd.DataFrame([f["properties"] for f in info["features"]])

    parts = [gdf_ll.iloc[i:i + chunk] for i in range(0, len(gdf_ll), chunk)]
    out = []
    with ThreadPoolExecutor(threads) as ex:
        futs = [ex.submit(one, p) for p in parts]
        for k, f in enumerate(as_completed(futs), 1):
            try:
                out.append(f.result())
            except Exception as e:  # noqa: BLE001
                log.error("EE chunk failed: %s", str(e)[:200])
            if k % 25 == 0 or k == len(parts):
                log.info("EE %d/%d chunks", k, len(parts))
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame()


def temporal(force: bool = False, only_plots: bool = False) -> pd.DataFrame:
    """Per building and year: median building_height (m) and building_presence inside the footprint."""
    if TEMPORAL_PARQUET.exists() and not force:
        return pd.read_parquet(TEMPORAL_PARQUET)
    ee = _init()
    blds = gpd.read_parquet(C.BUILDINGS_PARQUET, columns=["bld_id", "geometry"])
    if only_plots:
        plots = gpd.read_parquet(C.PLOTS_PARQUET, columns=["geometry"])
        blds = blds.iloc[np.unique(plots.sindex.query(blds.geometry, predicate="intersects")[0])]
    ll = blds.to_crs(C.CRS_WGS84)
    ll["geometry"] = ll.geometry.simplify(0.000003)
    col = ee.ImageCollection("GOOGLE/Research/open-buildings-temporal/v1")
    bands = []
    for y in YEARS:
        im = col.filterDate(f"{y}-01-01", f"{y + 1}-01-01").mosaic()
        bands += [im.select("building_height").rename(f"h_{y}"), im.select("building_presence").rename(f"p_{y}")]
    stack = ee.Image.cat(bands)
    log.info("EE temporal heights for %d buildings x %d years", len(ll), len(YEARS))
    df = _reduce_chunks(stack, ll, "bld_id", ee.Reducer.median(), scale=2, chunk=1500)
    df.to_parquet(TEMPORAL_PARQUET)
    log.info("wrote %s (%d rows)", TEMPORAL_PARQUET, len(df))
    return df


def _ndvi_lst_images(ee, region):
    s2 = (ee.ImageCollection("COPERNICUS/S2_SR_HARMONIZED").filterBounds(region)
          .filterDate("2023-01-01", "2024-01-01").filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", 20)))

    def mask_s2(im):
        scl = im.select("SCL")
        return im.updateMask(scl.neq(3).And(scl.neq(8)).And(scl.neq(9)).And(scl.neq(10)))

    ndvi = s2.map(mask_s2).map(lambda im: im.normalizedDifference(["B8", "B4"]).rename("ndvi")).median()
    ls = (ee.ImageCollection("LANDSAT/LC08/C02/T1_L2").merge(ee.ImageCollection("LANDSAT/LC09/C02/T1_L2"))
          .filterBounds(region).filter(ee.Filter.calendarRange(4, 6, "month"))
          .filterDate("2022-01-01", "2024-01-01").filter(ee.Filter.lt("CLOUD_COVER", 20)))

    def lst(im):
        qa = im.select("QA_PIXEL")
        ok = qa.bitwiseAnd(1 << 3).eq(0).And(qa.bitwiseAnd(1 << 4).eq(0))   # no cloud, no cloud shadow
        return im.select("ST_B10").multiply(0.00341802).add(149.0).subtract(273.15).rename("lst").updateMask(ok)

    return ndvi, ls.map(lst).median()


def env(force: bool = False) -> pd.DataFrame:
    """Per plot mean NDVI (2023) and summer LST (Apr-Jun 2022-23, deg C) + PNG rasters for the atlas."""
    if ENV_PARQUET.exists() and not force:
        return pd.read_parquet(ENV_PARQUET)
    ee = _init()
    plots = gpd.read_parquet(C.PLOTS_PARQUET, columns=["plot_id", "geometry"]).reset_index(drop=True)
    plots["pid"] = np.arange(len(plots))
    ll = plots.to_crs(C.CRS_WGS84)
    b = ll.total_bounds
    region = ee.Geometry.Rectangle([b[0] - 0.01, b[1] - 0.01, b[2] + 0.01, b[3] + 0.01])
    ndvi, lst = _ndvi_lst_images(ee, region)
    df = _reduce_chunks(ee.Image.cat([ndvi, lst]), ll[["pid", "geometry"]], "pid", ee.Reducer.mean(), scale=10, chunk=2000)
    df = df.rename(columns={"ndvi": "ndvi_mean", "lst": "lst_mean_c"})
    df["plot_id"] = plots.plot_id.values[df.pid.astype(int).values]
    df = df.drop(columns="pid")
    df.to_parquet(ENV_PARQUET)
    export_rasters(ee)
    return df


def export_rasters(ee=None) -> dict:
    """Small georeferenced PNGs of NDVI and LST over the whole study area (for the swipe map)."""
    ee = ee or _init()
    area = gpd.read_file(C.STUDY_AREA).to_crs(C.CRS_WGS84)
    b = [float(v) for v in area.total_bounds]
    region = ee.Geometry.Rectangle(b, None, False)
    ndvi, lst = _ndvi_lst_images(ee, region)
    ATLAS_RASTERS.mkdir(parents=True, exist_ok=True)
    meta = {}
    for name, im, vis in (("ndvi", ndvi, {"min": 0.0, "max": 0.6, "palette": ["f7f4e8", "d9ef8b", "91cf60", "1a9850", "00441b"]}),
                          ("lst", lst, {"min": 30, "max": 46, "palette": ["2c7bb6", "abd9e9", "ffffbf", "fdae61", "d7191c"]})):
        url = im.visualize(**vis).getThumbURL({"region": region, "dimensions": 2048, "format": "png", "crs": "EPSG:4326"})
        subprocess.run(["curl", "-sSL", "--fail", "-m", "300", "-o", str(ATLAS_RASTERS / f"{name}.png"), url], check=True)
        meta[name] = {"bounds": b, "vis": vis}
    (ATLAS_RASTERS / "rasters.json").write_text(json.dumps(meta, indent=1))
    log.info("wrote NDVI/LST rasters to %s", ATLAS_RASTERS)
    return meta
