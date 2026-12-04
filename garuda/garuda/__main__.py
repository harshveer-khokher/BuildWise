"""Single entry point.

    python -m garuda run              # whole pipeline, every step resumable (cached outputs are reused)
    python -m garuda run --force      # recompute everything except the raw downloads
    python -m garuda plans [--only X] # just trace/georeference plans
    python -m garuda analyze          # merge plans + block registration + heights (if EE) + metrics + flags + export
    python -m garuda serve            # lookup API + map viewer on http://127.0.0.1:8100 (BuildWise owns :8000)
    python -m garuda status           # what exists, placement quality, flag counts
    python -m garuda atlas            # Earth Engine yearly heights / NDVI / heat + the 7 analyses -> atlas/data
                                      #   then open http://127.0.0.1:8100/atlas/ (via `serve`)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from . import config as C

log = logging.getLogger("garuda")


def _step(name, fn, *a, **k):
    t = time.time()
    log.info("=== %s", name)
    out = fn(*a, **k)
    log.info("=== %s done in %.0fs", name, time.time() - t)
    return out


def run(args):
    from . import analysis, buildings, download_layouts, export, heights, osm, overlay, refine, rules
    from .plans import build
    _step("1a OSM boundaries, sectors, roads, junctions", osm.build, args.force)
    _step("1b Open Buildings -> GeoParquet (EPSG:32643)", buildings.clip_and_save, args.force)
    if not args.skip_download:
        _step("2a download layout / zoning plans", download_layouts.run)
    _step("3 rules.json from bylaws", rules.build)
    _step("2b trace + georeference plans", build.run, args.force, args.only, args.workers)
    _step("2c local block registration", refine.run)
    _step("heights (Earth Engine)", heights.run, args.force)
    _step("4-7 join, metrics, flags", analysis.run)
    _step("8 export GeoJSON", export.run)
    _step("11 final plot-layer overlays", overlay.final_overlays)
    atlas(args)
    status(args)


def analyze(args):
    from . import analysis, export, heights, overlay, refine
    from .plans import build
    _step("merge traced plans", build.merge)
    _step("2c local block registration", refine.run)
    _step("heights (Earth Engine)", heights.run, args.force)
    _step("4-7 join, metrics, flags", analysis.run)
    _step("8 export GeoJSON", export.run)
    _step("11 final plot-layer overlays", overlay.final_overlays)


def atlas(args):
    from .atlas import ee_data, export_web
    _step("atlas: yearly heights 2016-2023 (Earth Engine)", ee_data.temporal, args.force)
    _step("atlas: NDVI + surface heat (Earth Engine)", ee_data.env, args.force)
    _step("atlas: analyses + web data", export_web.build)


def plans(args):
    from .plans import build
    _step("trace + georeference plans", build.run, args.force, args.only, args.workers)


def serve(args):
    import uvicorn
    uvicorn.run("garuda.api:app", host=C.API_HOST, port=args.port or C.API_PORT, reload=False)


def plan_grid(args):
    """Render a plan sheet with a labelled grid in plan coordinates (PDF points, y negated) for control points."""
    import pymupdf
    from PIL import Image, ImageDraw
    from .plans.build import plan_inputs
    it = next((i for i in plan_inputs() if args.only and args.only in i["plan_id"]), None)
    if it is None:
        raise SystemExit("give --only <plan id substring>")
    page = pymupdf.open(it["path"])[0]
    page.set_rotation(0)                      # plan coordinates are in the unrotated page frame
    zoom = 2.0
    pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom))
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    d = ImageDraw.Draw(img)
    step = 100
    for x in range(0, int(page.rect.width) + 1, step):
        d.line([(x * zoom, 0), (x * zoom, img.height)], fill=(255, 0, 0), width=1)
        d.text((x * zoom + 3, 3), f"x={x}", fill=(255, 0, 0))
    for y in range(0, int(page.rect.height) + 1, step):
        d.line([(0, y * zoom), (img.width, y * zoom)], fill=(0, 0, 255), width=1)
        d.text((3, y * zoom + 3), f"y={-y}", fill=(0, 0, 255))
    out = C.QA / f"grid_{it['plan_id']}.png"
    img.save(out)
    print(f"wrote {out}\ncontrol points: data/layouts/control_points/{it['plan_id']}.json = "
          '[{"plan": [x, y], "lonlat": [lon, lat]}, ...]  (>= 3 points)')


def status(args):
    import pandas as pd
    for p in (C.BUILDINGS_PARQUET, C.PLOTS_PARQUET, C.RULES_JSON, C.HEIGHTS_PARQUET, C.PLOT_METRICS_PARQUET, C.PLOTS_GEOJSON):
        print(f"{'OK ' if p.exists() else '-- '} {p.relative_to(C.ROOT)}")
    rep = C.OUTPUTS / "plan_report.csv"
    if rep.exists():
        df = pd.read_csv(rep)
        print("\nplans:", len(df), "| status:", df.status.value_counts().to_dict())
        if "fit_quality" in df:
            print("placement quality:", df.fit_quality.value_counts().to_dict())
    s = C.OUTPUTS / "summary.json"
    if s.exists():
        print("\nsummary:", json.dumps(json.loads(s.read_text()), indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="garuda")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "plans", "analyze", "serve", "status", "plan-grid", "atlas"):
        sp = sub.add_parser(name)
        sp.add_argument("--force", action="store_true")
        sp.add_argument("--only", default=None, help="substring of plan ids to process")
        sp.add_argument("--workers", type=int, default=None, help="parallel plan workers (RAM bound; default 5)")
        sp.add_argument("--skip-download", action="store_true")
        sp.add_argument("--port", type=int, default=None)
    args = ap.parse_args(argv)
    if args.cmd in ("run", "plans") and args.workers is None:
        args.workers = 5
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("pyogrio", "urllib3", "googleapiclient", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    {"run": run, "plans": plans, "analyze": analyze, "serve": serve, "status": status, "plan-grid": plan_grid, "atlas": atlas}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
