"""Step 1b / 2c - OpenStreetMap: admin boundaries, sector polygons, roads, junctions.

Outputs (data/osm/): admin.gpkg, sectors.gpkg, roads.gpkg, junctions.gpkg (EPSG:32643)
and data/processed/study_area.gpkg (Chandigarh UT + Mohali built-up area).
Mohali has no clean city polygon in OSM (Nominatim returns the 1,082 km2 district) and OSM
sector polygons are incomplete, so Mohali = the SAS Nagar (Mohali) tahsil minus the UT.
"""
from __future__ import annotations

import logging
import re

import geopandas as gpd
import osmnx as ox
import pandas as pd
import requests
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union, polygonize

from . import config as C

log = logging.getLogger(__name__)
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
BBOX = (C.COARSE_BBOX["min_lat"], C.COARSE_BBOX["min_lon"], C.COARSE_BBOX["max_lat"], C.COARSE_BBOX["max_lon"])
ox.settings.timeout = 180
ox.settings.use_cache = True
ox.settings.cache_folder = str(C.OSM_DIR / "cache")


def overpass(query: str, tries: int = 6) -> dict:
    """POST an Overpass query, rotating endpoints with exponential backoff (public servers are often at capacity)."""
    import time
    last = None
    for attempt in range(tries):
        for url in OVERPASS:
            try:
                r = requests.post(url, data={"data": query}, timeout=300, headers={"User-Agent": "garuda-research"})
                r.raise_for_status()
                return r.json()
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("overpass %s failed (attempt %d): %s", url, attempt + 1, str(e)[:120])
        time.sleep(min(10 * 2 ** attempt, 120))
    raise RuntimeError(f"all Overpass endpoints failed: {last}")


def _geom_from_way(el) -> Polygon | None:
    pts = [(p["lon"], p["lat"]) for p in el.get("geometry", [])]
    if len(pts) < 4 or pts[0] != pts[-1]:
        return None
    return Polygon(pts)


def _geom_from_relation(el):
    outers, inners = [], []
    for m in el.get("members", []):
        if m["type"] != "way" or "geometry" not in m:
            continue
        ls = LineString([(p["lon"], p["lat"]) for p in m["geometry"]])
        (outers if m.get("role") == "outer" else inners).append(ls)
    polys = list(polygonize(unary_union(outers))) if outers else []
    if not polys:
        return None
    u = unary_union(polys)
    if inners:
        u = u.difference(unary_union(list(polygonize(unary_union(inners)))))
    return u


def fetch_admin() -> gpd.GeoDataFrame:
    chd = ox.geocode_to_gdf("Chandigarh, India").iloc[[0]][["geometry"]].assign(name="Chandigarh UT", city="chandigarh")
    j = overpass('[out:json][timeout:120];rel(9894877);out geom;')
    g = _geom_from_relation(j["elements"][0])
    moh = gpd.GeoDataFrame({"name": ["SAS Nagar (Mohali) Tahsil"], "city": ["mohali"]}, geometry=[g], crs=C.CRS_WGS84)
    return pd.concat([chd.set_crs(C.CRS_WGS84, allow_override=True), moh], ignore_index=True).pipe(gpd.GeoDataFrame, crs=C.CRS_WGS84)


def fetch_sectors() -> gpd.GeoDataFrame:
    b = ",".join(map(str, BBOX))
    j = overpass(f'[out:json][timeout:180];(way["name"~"^Sector[ -]?[0-9]+",i]["landuse"]({b});'
                 f'way["name"~"^Sector[ -]?[0-9]+",i]["place"]({b});'
                 f'rel["name"~"^Sector[ -]?[0-9]+",i]({b}););out geom tags;')
    rows = []
    for el in j["elements"]:
        g = _geom_from_way(el) if el["type"] == "way" else _geom_from_relation(el)
        if g is None or g.is_empty:
            continue
        name = el["tags"].get("name", "")
        m = re.search(r"Sector[ -]?(\d+)\s*([A-Za-z]?)", name, re.I)
        rows.append(dict(osm_id=el["id"], name=name, sector=(m.group(1) + m.group(2).upper()) if m else None,
                         landuse=el["tags"].get("landuse"), geometry=g))
    return gpd.GeoDataFrame(rows, crs=C.CRS_WGS84)


_MAJOR = {"motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
          "motorway_link", "trunk_link", "primary_link", "secondary_link", "tertiary_link", "living_street"}


def fetch_roads():
    """Roads as LineStrings + junction points (node degree >= 3 on non-service roads)."""
    b = ",".join(map(str, BBOX))
    j = overpass(f'[out:json][timeout:240];way["highway"]["highway"!~"footway|steps|path|corridor|proposed|construction|bridleway|cycleway|pedestrian"]({b});out geom;')
    rows, deg, pos = [], {}, {}
    for el in j["elements"]:
        g = el.get("geometry")
        if not g or len(g) < 2 or "nodes" not in el:
            continue
        t = el["tags"]
        rows.append(dict(osmid=el["id"], name=t.get("name"), highway=t.get("highway"), lanes=t.get("lanes"),
                         width=t.get("width"), oneway=t.get("oneway"),
                         geometry=LineString([(q["lon"], q["lat"]) for q in g])))
        if t.get("highway") in _MAJOR:
            ids = el["nodes"]
            for k, nid in enumerate(ids):
                deg[nid] = deg.get(nid, 0) + (1 if k in (0, len(ids) - 1) else 2)
                pos[nid] = (g[k]["lon"], g[k]["lat"])
    edges = gpd.GeoDataFrame(rows, crs=C.CRS_WGS84)
    jn = [(nid, d, Point(pos[nid])) for nid, d in deg.items() if d >= 3]
    junc = gpd.GeoDataFrame({"osmid": [x[0] for x in jn], "degree": [x[1] for x in jn]},
                            geometry=[x[2] for x in jn], crs=C.CRS_WGS84)
    return edges, junc


def build(force: bool = False) -> None:
    """Fetch every OSM layer that is missing (resumable: a failed Overpass call keeps earlier layers)."""
    f = {k: C.OSM_DIR / f"{k}.gpkg" for k in ("admin", "sectors", "roads", "junctions")}
    if force or not f["admin"].exists():
        fetch_admin().to_crs(C.CRS_UTM).to_file(f["admin"], driver="GPKG")
    if force or not f["sectors"].exists():
        fetch_sectors().to_crs(C.CRS_UTM).to_file(f["sectors"], driver="GPKG")
    if force or not f["roads"].exists() or not f["junctions"].exists():
        edges, junc = fetch_roads()
        edges.to_crs(C.CRS_UTM).to_file(f["roads"], driver="GPKG")
        junc.to_crs(C.CRS_UTM).to_file(f["junctions"], driver="GPKG")
        log.info("OSM: %d road edges, %d junctions", len(edges), len(junc))
    build_study_area(force)


def build_study_area(force: bool = False):
    if C.STUDY_AREA.exists() and not force:
        return
    admin = gpd.read_file(C.OSM_DIR / "admin.gpkg").to_crs(C.CRS_UTM)
    sec = gpd.read_file(C.OSM_DIR / "sectors.gpkg").to_crs(C.CRS_UTM)
    chd = admin[admin.city == "chandigarh"].geometry.iloc[0]
    tahsil = admin[admin.city == "mohali"].geometry.iloc[0]
    moh = tahsil.difference(chd)  # OSM has only ~40 sector polygons, so the full tahsil is the Mohali study area
    area = gpd.GeoDataFrame({"city": ["chandigarh", "mohali"]}, geometry=[chd, moh], crs=C.CRS_UTM)
    area.to_file(C.STUDY_AREA, driver="GPKG")
    log.info("study area: Chandigarh %.0f km2, Mohali %.0f km2", chd.area / 1e6, moh.area / 1e6)


def load(name: str) -> gpd.GeoDataFrame:
    return gpd.read_file(C.OSM_DIR / f"{name}.gpkg")
