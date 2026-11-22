"""Step 2 orchestration: every downloaded plan -> traced, georeferenced plot layer.

  python -m garuda plans            # all plans (parallel, resumable: finished plans are cached)
  python -m garuda plans --only sector_78

Per plan: detect source kind -> extract (vector / scanned / CAD) -> georeference (OSM roads; manual control
points override) -> UTM -> QA overlay on satellite imagery. Then all plans are merged into
data/processed/plots.parquet + layout_features.parquet, with categories, prescribed areas and plot IDs.
"""
from __future__ import annotations

import json
import logging
import pickle
import re
import traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
from shapely.strtree import STRtree

from .. import config as C
from .model import CHD_CATEGORIES, MOH_SIZES_SQYD, SQYD, Plan

log = logging.getLogger(__name__)
PLAN_DIR = C.INTERIM / "plans"
CONTROL_DIR = C.LAYOUTS / "control_points"
REPORT_CSV = C.OUTPUTS / "plan_report.csv"
PLAN_DIR.mkdir(parents=True, exist_ok=True)
CONTROL_DIR.mkdir(parents=True, exist_ok=True)


# =========================================================================== inputs
def _sector_names(city: str, location: str) -> tuple[str, str]:
    """(sector label, geocode name) from a manifest location string."""
    loc = location.replace("_", " ")
    if city == "chandigarh":
        # e.g. "Sector 23 - Sector 23D", "Sector 7 - Vivek Vidya Niketan ... Sector 7B"
        m = re.search(r"Sector\s*-?\s*(\d+)\s*-?\s*([A-D])\b", loc, re.I) or re.search(r"Sector\s*-?\s*(\d+)", loc, re.I)
        if m:
            sec = m.group(1) + (m.group(2).upper() if m.lastindex and m.lastindex >= 2 and m.group(2) else "")
            return sec, f"Sector {m.group(1)}"
        name = loc.split(" - ")[0].strip()
        return name, name
    m = re.search(r"Sector\s*-?\s*(\d+)", loc, re.I)
    if m:
        return m.group(1), f"Sector {m.group(1)}"
    name = re.sub(r"\s*\d+$", "", loc).strip()
    return name, name


def plan_inputs() -> list[dict]:
    """All plans: the downloaded manifest plus any DXF/DWG/PDF dropped manually into data/layouts/<city>/."""
    man = json.loads((C.LAYOUTS / "manifest.json").read_text()) if (C.LAYOUTS / "manifest.json").exists() else []
    known = {Path(m["file"]).name for m in man}
    for city in ("chandigarh", "mohali"):
        for f in sorted((C.LAYOUTS / city).glob("*")):
            if f.suffix.lower() in (".pdf", ".dxf", ".dwg") and f.name not in known:
                man.append(dict(city=city, location=f.stem, kind="manual", file=str(f.relative_to(C.ROOT)).replace("\\", "/")))
    out, seen = [], set()
    for m in man:
        f = C.ROOT / m["file"]
        if f.stem in seen:      # GMADA links some files twice
            continue
        seen.add(f.stem)
        sec, geo = _sector_names(m["city"], m["location"])
        out.append(dict(plan_id=f.stem, city=m["city"], sector=sec, geocode=geo, doc_kind=m["kind"],
                        location=m["location"], path=str(f)))
    return out


def source_kind(path: str) -> str:
    ext = Path(path).suffix.lower()
    if ext == ".dxf":
        return "dxf"
    if ext == ".dwg":
        return "dwg"
    import pymupdf
    page = pymupdf.open(path)[0]
    n_draw = len(page.get_drawings())
    if n_draw >= 300:
        return "vector_pdf"
    return "scanned_pdf" if page.get_images() else "vector_pdf"


# =========================================================================== per-plan worker
_CTX = None


def _init_worker():
    global _CTX
    logging.basicConfig(level=logging.WARNING)
    from .georef import OsmContext
    _CTX = OsmContext()


def extract_any(item: dict) -> Plan:
    kind = source_kind(item["path"])
    if kind == "vector_pdf":
        from . import vector
        return vector.extract(item["path"], item["plan_id"], item["city"], item["sector"])
    if kind == "scanned_pdf":
        from . import scanned
        return scanned.extract(item["path"], item["plan_id"], item["city"], item["sector"])
    from . import cad
    return cad.extract(item["path"], item["plan_id"], item["city"], item["sector"])


def process_one(item: dict, force: bool = False) -> dict:
    from . import georef
    out = PLAN_DIR / f"{item['plan_id']}.pkl"
    if out.exists() and not force:
        with open(out, "rb") as fh:
            rec = pickle.load(fh)
        return rec["summary"]
    summ = dict(plan_id=item["plan_id"], city=item["city"], sector=item["sector"], doc_kind=item["doc_kind"],
                source=Path(item["path"]).name, status="error")
    try:
        plan = extract_any(item)
        summ.update(kind=plan.kind, n_plots=len(plan.plots), n_features=len(plan.features),
                    warnings="; ".join(plan.warnings), scale_candidates=len(plan.scale_candidates))
        fit = None
        cp = CONTROL_DIR / f"{item['plan_id']}.json"
        if cp.exists():
            fit = georef.fit_from_control_points(json.loads(cp.read_text()))
        elif plan.plots:
            prior = georef.prior_location(item["city"], item["geocode"])
            summ["prior_found"] = prior is not None
            fit = georef.fit_plan(plan, _CTX, prior)
        if fit is None:
            summ["status"] = "no-plots" if not plan.plots else "unplaced"
        else:
            georef.to_utm(plan, fit)
            summ.update(status="placed", **{f"fit_{k}": v for k, v in fit.to_dict().items()})
            _overlay(plan, fit)
        with open(out, "wb") as fh:
            pickle.dump({"plan": plan, "fit": fit.to_dict() if fit else None, "summary": summ}, fh)
    except Exception as e:  # noqa: BLE001
        summ["error"] = f"{type(e).__name__}: {e}"[:300]
        log.error("plan %s failed: %s\n%s", item["plan_id"], e, traceback.format_exc())
    return summ


def _overlay(plan: Plan, fit) -> None:
    from .. import overlay
    if not plan.plots:
        return
    plots = gpd.GeoDataFrame({"zone": gpd.GeoSeries([p.zone for p in plan.plots])},
                             geometry=[p.geom for p in plan.plots], crs=C.CRS_UTM)
    feats = gpd.GeoDataFrame({"ftype": [f.ftype for f in plan.features]}, geometry=[f.geom for f in plan.features], crs=C.CRS_UTM)
    title = (f"{plan.city.title()} {plan.sector} | {plan.plan_id} | {len(plan.plots)} plots | fit {fit.method} "
             f"q={fit.quality} road-dist {fit.cost:.1f} m")
    try:
        overlay.plan_overlay(plots, feats, C.OVERLAYS / plan.city / f"{plan.plan_id}.jpg", title, roads=_CTX.all_roads if _CTX else None)
    except Exception as e:  # noqa: BLE001
        log.warning("overlay failed for %s: %s", plan.plan_id, e)


# =========================================================================== merge
def _categorise(city: str, area: float, use: str) -> tuple[str | None, float | None, str]:
    """Nearest standard plot size (within 12 %) -> (category, nominal area m2, source)."""
    if use != "residential":
        return None, None, "measured"
    if city == "chandigarh":
        names, vals = list(CHD_CATEGORIES), np.array(list(CHD_CATEGORIES.values()))
    else:
        names = [f"{s} sq yd" for s in MOH_SIZES_SQYD]
        vals = np.array(MOH_SIZES_SQYD, float) * SQYD
    r = np.abs(np.log(area / vals))
    i = int(np.argmin(r))
    if r[i] < 0.12:
        return names[i], float(vals[i]), "area-fit"
    return None, None, "measured"


def plan_sanity(plan: Plan) -> tuple[bool, str]:
    """Reject placements whose 'plots' are not plot-like on the ground (slivers from dimension/hatch lines,
    absurd sizes): median area 30-5000 m2 and median aspect ratio < 6."""
    a = np.array([p.geom.area for p in plan.plots])
    asp = []
    for p in plan.plots:
        r = p.geom.minimum_rotated_rectangle
        if r.geom_type != "Polygon":
            continue
        c = np.asarray(r.exterior.coords)
        e = sorted([np.hypot(*(c[1] - c[0])), np.hypot(*(c[2] - c[1]))])
        asp.append(e[1] / max(e[0], 1e-6))
    ma, mr = float(np.median(a)), float(np.median(asp)) if asp else 99.0
    if not 30 <= ma <= 5000:
        return False, f"implausible median plot area {ma:.0f} m2"
    if mr >= 6:
        return False, f"implausible plot shapes (median aspect {mr:.1f})"
    return True, ""


def merge(min_quality: str = "poor") -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    order = {"manual": 0, "good": 1, "fair": 2, "poor": 3}
    recs = []
    for f in sorted(PLAN_DIR.glob("*.pkl")):
        with open(f, "rb") as fh:
            r = pickle.load(fh)
        if r["fit"] is None or not r["plan"].plots:
            continue
        ok, why = plan_sanity(r["plan"])
        if not ok and r["fit"]["quality"] != "manual":
            r["fit"]["quality"] = "poor"
            r["fit"]["quality_note"] = why
        # In built-up sectors a correct placement puts buildings on most plots. Low occupancy is a necessary-
        # condition failure (wrong place, or slivers traced as plots). Sectors still being built also fail it;
        # their flags are capped, which is harmless because empty plots raise no flags.
        occ = r["fit"].get("plot_occupancy", float("nan"))
        if r["fit"]["quality"] in ("good", "fair") and occ == occ:
            cap = "good" if occ >= 0.60 else ("fair" if occ >= 0.35 else "poor")
            if order[cap] > order[r["fit"]["quality"]]:
                r["fit"]["quality_note"] = f"downgraded: only {occ:.0%} of plots hold a building"
                r["fit"]["quality"] = cap
        if order.get(r["fit"]["quality"], 3) > order[min_quality]:
            continue
        recs.append(r)
    # priority: placement quality, zoning before layout sheets, more plots first
    recs.sort(key=lambda r: (order.get(r["fit"]["quality"], 3), 0 if "zoning" in r["summary"]["doc_kind"] else 1, -len(r["plan"].plots)))
    rows, frows, kept = [], [], []
    for r in recs:
        plan: Plan = r["plan"]
        fit = r["fit"]
        use = "non_residential" if r["summary"]["doc_kind"] == "zoning_commercial" else "residential"
        tree = STRtree(kept) if kept else None
        mine: list = []            # plots kept from this plan (sheets sometimes carry overlapping drawings)
        order_k = sorted(range(len(plan.plots)), key=lambda k: (plan.plots[k].label == "", -plan.plots[k].geom.area))
        for k in order_k:
            p = plan.plots[k]
            g = p.geom
            if g.is_empty or g.area < 15:
                continue
            if tree is not None:
                idx = tree.query(g, predicate="intersects")
                if len(idx) and max(kept[i].intersection(g).area for i in idx) > 0.3 * g.area:
                    continue   # already covered by a higher-priority plan
            if mine and max((m.intersection(g).area for m in mine if m.intersects(g)), default=0.0) > 0.3 * g.area:
                continue       # overlapping duplicate within the same sheet
            mine.append(g)
            label = p.label or f"u{k}"
            # Buildable zones: Chandigarh zoning frames / hatch; Mohali only from zoning sheets' frames (GMADA layout
            # sheets mark no buildable zones and their hatching is land-use colouring).
            zone, zsrc = p.zone, p.zone_source
            if plan.city == "mohali" and (zsrc != "zoning-frame" or "zoning" not in r["summary"]["doc_kind"]):
                zone, zsrc = None, None
            cat, nominal, src = (p.category, CHD_CATEGORIES.get(p.category), "table") if p.category_source == "table" else _categorise(plan.city, g.area, use)
            rows.append(dict(
                plot_id=f"{'CHD' if plan.city == 'chandigarh' else 'MOH'}-{plan.sector}-{label}-{plan.plan_id[-6:]}",
                city=plan.city, sector=plan.sector, plot_no=p.label or None, use=use,
                category=cat, category_source=src if cat else None,
                prescribed_area_m2=round(nominal, 1) if nominal else round(g.area, 1),
                prescribed_area_source="nominal-category" if nominal else "plan-geometry",
                plan_area_m2=round(g.area, 1),
                zone_wkb=zone.wkb if zone is not None else None, zone_source=zsrc,
                plan_id=plan.plan_id, plan_kind=plan.kind, georef_quality=fit["quality"], georef_method=fit["method"],
                georef_road_dist_m=round(fit["cost"], 1), geometry=g))
            kept.append(g)
        for j, f in enumerate(plan.features):
            frows.append(dict(feature_id=f"{plan.plan_id}-f{j}", city=plan.city, sector=plan.sector, ftype=f.ftype,
                              label=f.label, plan_id=plan.plan_id, georef_quality=fit["quality"], geometry=f.geom))
    plots = gpd.GeoDataFrame(rows, crs=C.CRS_UTM) if rows else gpd.GeoDataFrame(columns=["plot_id", "geometry"], geometry="geometry", crs=C.CRS_UTM)
    feats = gpd.GeoDataFrame(frows, crs=C.CRS_UTM) if frows else gpd.GeoDataFrame(columns=["feature_id", "ftype", "geometry"], geometry="geometry", crs=C.CRS_UTM)
    if len(plots):
        plots["plot_id"] = _dedupe_ids(plots["plot_id"])
    plots.to_parquet(C.PLOTS_PARQUET)
    feats.to_parquet(C.FEATURES_PARQUET)
    log.info("merged %d plots, %d features from %d plans", len(plots), len(feats), len(recs))
    return plots, feats


def _dedupe_ids(ids: pd.Series) -> pd.Series:
    seen: dict[str, int] = {}
    out = []
    for i in ids:
        n = seen.get(i, 0)
        out.append(i if n == 0 else f"{i}-{n}")
        seen[i] = n + 1
    return pd.Series(out, index=ids.index)


# =========================================================================== entry
def run(force: bool = False, only: str | None = None, workers: int | None = None) -> pd.DataFrame:
    items = plan_inputs()
    if only:
        items = [i for i in items if only in i["plan_id"]]
    # geocode priors serially first (Nominatim allows 1 request/s); workers then hit the cache
    from . import georef
    for it in items:
        georef.prior_location(it["city"], it["geocode"])
    workers = workers or max(1, min(24, (__import__("os").cpu_count() or 4) - 2))
    log.info("tracing %d plans with %d workers", len(items), workers)
    summ = []
    with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker) as ex:
        futs = {ex.submit(process_one, it, force): it for it in items}
        for k, fu in enumerate(as_completed(futs), 1):
            s = fu.result()
            summ.append(s)
            log.info("[%d/%d] %s: %s %s plots q=%s", k, len(items), s["plan_id"], s["status"], s.get("n_plots"), s.get("fit_quality"))
    df = pd.DataFrame(summ)
    df.to_csv(REPORT_CSV, index=False)
    merge()
    return df
