"""Step 1 - Open Buildings V3: coarse cut in DuckDB, exact clip + reproject to GeoParquet.

The raw tile (S2 cell 391) is ~7 GB of gzipped CSV covering far more than the
study area, so DuckDB streams it once and keeps only rows inside a coarse
lat/lon box with confidence >= MIN_CONFIDENCE. GeoPandas then clips to the OSM
administrative boundaries (Chandigarh UT + SAS Nagar/Mohali), reprojects to
EPSG:32643 and writes GeoParquet.
"""
from __future__ import annotations

import logging
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd
import shapely

from . import config as C

log = logging.getLogger(__name__)


def find_raw_buildings() -> Path:
    """Locate the Open Buildings CSV(.gz): data/raw first, then project root."""
    for base in (C.RAW, C.ROOT):
        hits = sorted(base.glob("*buildings*.csv*")) + sorted(base.glob("*.csv.gz"))
        if hits:
            return hits[0]
    raise FileNotFoundError("No Open Buildings CSV found in data/raw/ or project root")


def coarse_extract(force: bool = False) -> Path:
    out = C.BUILDINGS_COARSE
    if out.exists() and not force:
        log.info("coarse buildings exist: %s", out)
        return out
    src = find_raw_buildings()
    b = C.COARSE_BBOX
    log.info("DuckDB coarse extract from %s (this streams ~7 GB; several minutes)", src)
    con = duckdb.connect()
    con.execute("PRAGMA threads=8")
    tmp = out.with_suffix(".tmp.parquet")
    con.execute(
        f"""
        COPY (
          SELECT latitude, longitude, area_in_meters, confidence,
                 geometry AS wkt, full_plus_code
          FROM read_csv('{src.as_posix()}', header=true, compression='auto',
                        columns={{'latitude':'DOUBLE','longitude':'DOUBLE',
                                  'area_in_meters':'DOUBLE','confidence':'DOUBLE',
                                  'geometry':'VARCHAR','full_plus_code':'VARCHAR'}})
          WHERE latitude  BETWEEN {b['min_lat']} AND {b['max_lat']}
            AND longitude BETWEEN {b['min_lon']} AND {b['max_lon']}
            AND confidence >= {C.MIN_CONFIDENCE}
        ) TO '{tmp.as_posix()}' (FORMAT PARQUET, COMPRESSION ZSTD)
        """
    )
    tmp.replace(out)
    n = con.execute(f"SELECT count(*) FROM read_parquet('{out.as_posix()}')").fetchone()[0]
    log.info("coarse extract: %d rows", n)
    return out


def clip_and_save(force: bool = False) -> Path:
    """Clip coarse buildings to the study area, reproject, save GeoParquet."""
    out = C.BUILDINGS_PARQUET
    if out.exists() and not force:
        log.info("buildings GeoParquet exists: %s", out)
        return out
    coarse = coarse_extract()
    df = pd.read_parquet(coarse)
    geom = shapely.from_wkt(df["wkt"].to_numpy())
    gdf = gpd.GeoDataFrame(df.drop(columns="wkt"), geometry=geom, crs=C.CRS_WGS84)
    gdf = gdf[gdf.confidence >= C.MIN_CONFIDENCE]
    gdf = gdf.to_crs(C.CRS_UTM)

    if C.STUDY_AREA.exists():
        area = gpd.read_file(C.STUDY_AREA).to_crs(C.CRS_UTM)
        mask = area.geometry.union_all().buffer(C.STUDY_BUFFER_M)
        # centroid test: keep a building if its centroid is in the (buffered) study area
        keep = gdf.geometry.centroid.within(mask)
        log.info("clip to study area: %d -> %d", len(gdf), int(keep.sum()))
        gdf = gdf[keep]
    else:
        log.warning("study area not built yet; saving coarse-box buildings only")

    gdf = gdf.reset_index(drop=True)
    gdf.insert(0, "bld_id", range(len(gdf)))
    gdf["area_m2"] = gdf.geometry.area  # recomputed in metric CRS (area_in_meters is on the ellipsoid)
    gdf.to_parquet(out, compression="zstd")
    log.info("wrote %s (%d buildings)", out, len(gdf))
    return out
