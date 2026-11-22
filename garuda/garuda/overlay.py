"""Satellite overlays for visual QA of plan placement (deliverable 11).

Basemap: Esri World Imagery XYZ tiles (no API key needed; attribution drawn on every image). If a
GOOGLE_MAPS_API_KEY is set the viewer uses Google imagery, but these static QA images stay on Esri so the
pipeline never needs a key. Tiles are cached under data/interim/tiles/.
"""
from __future__ import annotations

import io
import logging
import math
import subprocess
from pathlib import Path

import geopandas as gpd
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from pyproj import Transformer

from . import config as C

log = logging.getLogger(__name__)
TILE_URL = "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}"
TILE_DIR = C.INTERIM / "tiles"
ATTRIB = "Imagery: Esri, Maxar, Earthstar Geographics | Buildings: Google Open Buildings (CC BY 4.0) | Roads: (c) OpenStreetMap"
_to_ll = Transformer.from_crs(C.CRS_UTM, C.CRS_WGS84, always_xy=True)


def _ll_to_px(lon, lat, z):
    n = 2 ** z * 256
    x = (np.asarray(lon) + 180.0) / 360.0 * n
    lr = np.radians(np.asarray(lat))
    y = (1 - np.log(np.tan(lr) + 1 / np.cos(lr)) / math.pi) / 2 * n
    return x, y


def _tile(z, x, y) -> Image.Image:
    f = TILE_DIR / str(z) / str(x) / f"{y}.jpg"
    if not f.exists():
        f.parent.mkdir(parents=True, exist_ok=True)
        # system curl (TLS verified via the OS store); a missing tile becomes grey
        p = subprocess.run(["curl", "-sSL", "--fail", "-m", "30", "-A", "garuda-qa", "-o", str(f), TILE_URL.format(z=z, x=x, y=y)],
                           capture_output=True)
        if p.returncode != 0 or not f.exists():
            return Image.new("RGB", (256, 256), (90, 90, 90))
    try:
        return Image.open(f).convert("RGB")
    except Exception:  # noqa: BLE001
        f.unlink(missing_ok=True)
        return Image.new("RGB", (256, 256), (90, 90, 90))


def basemap(bounds_utm, max_px: int = 2200):
    """Return (image, to_px) for a UTM bbox; to_px maps UTM x,y arrays to image pixel coords."""
    minx, miny, maxx, maxy = bounds_utm
    lon0, lat0 = _to_ll.transform(minx, miny)
    lon1, lat1 = _to_ll.transform(maxx, maxy)
    for z in range(19, 10, -1):
        x0, y1 = _ll_to_px(lon0, lat0, z)
        x1, y0 = _ll_to_px(lon1, lat1, z)
        if max(x1 - x0, y1 - y0) <= max_px:
            break
    tx0, tx1, ty0, ty1 = int(x0 // 256), int(x1 // 256), int(y0 // 256), int(y1 // 256)
    mosaic = Image.new("RGB", ((tx1 - tx0 + 1) * 256, (ty1 - ty0 + 1) * 256))
    for tx in range(tx0, tx1 + 1):
        for ty in range(ty0, ty1 + 1):
            mosaic.paste(_tile(z, tx, ty), ((tx - tx0) * 256, (ty - ty0) * 256))
    ox, oy = tx0 * 256, ty0 * 256
    img = mosaic.crop((int(x0 - ox), int(y0 - oy), int(x1 - ox), int(y1 - oy)))

    def to_px(xs, ys):
        lon, lat = _to_ll.transform(np.asarray(xs), np.asarray(ys))
        px, py = _ll_to_px(lon, lat, z)
        return px - x0, py - y0

    return img, to_px


def _draw_geom(dr: ImageDraw.ImageDraw, g, to_px, outline, fill=None, width=2):
    if g is None or g.is_empty:
        return
    gt = g.geom_type
    if gt in ("Polygon",):
        xs, ys = g.exterior.xy
        px, py = to_px(xs, ys)
        dr.polygon(list(zip(px, py)), outline=outline, fill=fill, width=width)
    elif gt in ("LineString", "LinearRing"):
        xs, ys = g.xy
        px, py = to_px(xs, ys)
        dr.line(list(zip(px, py)), fill=outline, width=width)
    elif hasattr(g, "geoms"):
        for p in g.geoms:
            _draw_geom(dr, p, to_px, outline, fill, width)


def render(bounds_utm, layers: list[tuple], out: Path, title: str = "", pad: float = 60.0) -> Path:
    """layers: list of (iterable_of_geoms, outline_rgba, fill_rgba_or_None, width)."""
    b = (bounds_utm[0] - pad, bounds_utm[1] - pad, bounds_utm[2] + pad, bounds_utm[3] + pad)
    img, to_px = basemap(b)
    over = Image.new("RGBA", img.size, (0, 0, 0, 0))
    dr = ImageDraw.Draw(over)
    for geoms, outline, fill, width in layers:
        for g in geoms:
            _draw_geom(dr, g, to_px, outline, fill, width)
    out_img = Image.alpha_composite(img.convert("RGBA"), over).convert("RGB")
    d2 = ImageDraw.Draw(out_img)
    try:
        font = ImageFont.truetype("arial.ttf", 18)
        small = ImageFont.truetype("arial.ttf", 13)
    except OSError:
        font = small = ImageFont.load_default()
    d2.rectangle((0, 0, out_img.width, 28), fill=(0, 0, 0))
    d2.text((8, 4), title, fill=(255, 255, 255), font=font)
    d2.rectangle((0, out_img.height - 20, out_img.width, out_img.height), fill=(0, 0, 0))
    d2.text((6, out_img.height - 18), ATTRIB, fill=(220, 220, 220), font=small)
    out.parent.mkdir(parents=True, exist_ok=True)
    out_img.save(out, quality=88)
    return out


def plan_overlay(plan_plots: gpd.GeoDataFrame, plan_features: gpd.GeoDataFrame | None, out: Path, title: str,
                 roads: gpd.GeoDataFrame | None = None, buildings: gpd.GeoDataFrame | None = None) -> Path:
    """Standard QA overlay: plots (yellow), buildable zones (cyan), features (by type), OSM roads (red)."""
    b = plan_plots.total_bounds
    layers = []
    if roads is not None and len(roads):
        layers.append((roads.cx[b[0] - 100:b[2] + 100, b[1] - 100:b[3] + 100].geometry, (255, 60, 60, 200), None, 2))
    if buildings is not None and len(buildings):
        layers.append((buildings.cx[b[0]:b[2], b[1]:b[3]].geometry, (255, 160, 0, 200), None, 1))
    fcol = {"park": (60, 220, 90, 230), "green_belt": (0, 160, 60, 230), "school": (90, 160, 255, 230),
            "commercial": (255, 90, 220, 230), "road": (255, 255, 255, 230)}
    if plan_features is not None and len(plan_features):
        for ft, grp in plan_features.groupby("ftype"):
            layers.append((grp.geometry, fcol.get(ft, (200, 200, 200, 230)), None, 3))
    layers.append((plan_plots.geometry, (255, 240, 0, 255), None, 2))
    if "zone" in plan_plots and plan_plots["zone"].notna().any():
        layers.append((plan_plots["zone"].dropna(), (0, 230, 255, 200), None, 1))
    return render(b, layers, out, title)


def final_overlays(metrics_path=None, out_dir=None) -> int:
    """Per-plan overlays of the FINAL plot layer (after block registration): yellow = final plot lines,
    thin red = the road-fit position before block registration, cyan = buildable zones, OSM roads in red."""
    import shapely
    metrics_path = metrics_path or C.PLOT_METRICS_PARQUET
    out_dir = out_dir or (C.OVERLAYS / "final")
    m = gpd.read_parquet(metrics_path)
    roads = gpd.read_file(C.OSM_DIR / "roads.gpkg")
    n = 0
    for plan_id, g in m.groupby("plan_id"):
        before = gpd.GeoSeries(shapely.from_wkb(g["geometry_planfit_wkb"].values), crs=C.CRS_UTM) \
            if "geometry_planfit_wkb" in g else gpd.GeoSeries([], crs=C.CRS_UTM)
        b = g.total_bounds
        layers = [(roads.cx[b[0] - 100:b[2] + 100, b[1] - 100:b[3] + 100].geometry, (255, 60, 60, 160), None, 1),
                  (before.values, (255, 80, 80, 200), None, 1),
                  (g.geometry.values, (255, 240, 0, 255), None, 2)]
        q = g.georef_quality.iloc[0]
        moved = (g.block_registration == "shifted").mean() if "block_registration" in g else 0
        title = (f"{g.city.iloc[0].title()} {g.sector.iloc[0]} | {plan_id} | {len(g)} plots | placement {q} | "
                 f"{moved:.0%} of plots block-registered")
        try:
            render(b, layers, out_dir / g.city.iloc[0] / f"{plan_id}.jpg", title)
            n += 1
        except Exception as e:  # noqa: BLE001
            log.warning("final overlay failed for %s: %s", plan_id, e)
    log.info("wrote %d final overlays to %s", n, out_dir)
    return n
