# Garuda — building vs. layout-plan compliance for Chandigarh + Mohali

Standalone pipeline: Open Buildings footprints → matched to plots traced from official sector layout/zoning
plans → compared with bylaws → flags → GeoJSON, lookup API, Google Maps viewer.

```
python -m garuda run          # whole pipeline (resumable; cached steps are reused)
python -m garuda serve        # http://127.0.0.1:8100/ viewer · /atlas/ · /lookup · /plot · /docs (BuildWise owns :8000)
python -m garuda status       # what exists + placement-quality and flag counts
python -m pytest tests -q     # unit tests (no network / big data needed)
```

## Layout
| path | what |
|---|---|
| `garuda/config.py` | paths, CRS (EPSG:32643), thresholds; secrets only from `.env` |
| `garuda/buildings.py` | step 1: DuckDB coarse cut of the 7 GB CSV → clip to study area → GeoParquet |
| `garuda/osm.py` | OSM admin boundaries, sector polygons, roads, junctions (Overpass, with backoff) |
| `garuda/download_layouts.py` | scrapes GMADA node/5678 + chandigarh.gov.in/zoning-plans → `data/layouts/` + manifest |
| `garuda/plans/vector.py` | vector-PDF extraction (style selection, plots, parcels, zones, features, scale cues) |
| `garuda/plans/scanned.py` | scanned PDFs: OpenCV Hough lines + Tesseract OCR (incl. rotated digits) |
| `garuda/plans/cad.py` | DXF (ezdxf); DWG → DXF via ODA File Converter or LibreDWG first |
| `garuda/plans/georef.py` | plan → map transform from OSM roads/junctions; manual control-point override |
| `garuda/plans/build.py` | batch over all plans (process pool), QA overlays, merge to `plots.parquet` |
| `garuda/refine.py` | step 2c: per-block rigid registration of plots onto building rows (see below) |
| `garuda/rules.py` | `rules.json` with sources, clauses, verified quotes; rule evaluator |
| `garuda/heights.py` | Earth Engine 2.5D Temporal heights, server-side `reduceRegions` per footprint |
| `garuda/analysis.py` | join + split, metrics, flags |
| `garuda/export.py`, `api.py`, `viewer/index.html` | GeoJSON, FastAPI lookup, Google Maps viewer |
| `outputs/overlays/<city>/*.jpg` | every traced plan over satellite imagery, road-fit placement |
| `outputs/overlays/final/<city>/*.jpg` | final plot layer after block registration (yellow) vs road fit (red) |
| `outputs/plan_report.csv` | per-plan extraction + placement metrics |

`data/` and `outputs/` are git-ignored. `.env` (git-ignored) holds `GOOGLE_MAPS_API_KEY`, `EE_PROJECT_ID`
(`chd-mohali-buildings`), optional `ODA_CONVERTER_PATH`, `DWG2DXF_PATH`, `TESSERACT_CMD`.

## Results snapshot (first full run, 2026-11-14)
- 332,302 buildings (conf ≥ 0.65). 190 plan files → 109 placed (82 Chandigarh, 27 Mohali). 80 had no
  numbered plots: 56 are single-site commercial/institutional zoning plans; 9 residential sheets failed, mostly
  text drawn as outlines or poor scans. 1 was unplaced.
- 33,411 plots (Mohali 20,203, Chandigarh 13,208). Placement by plot: good 7,890 / fair 8,813 / poor 16,708.
- Overall flag: high 2,416, possible 6,892, within limits 16,767, no data (no building) 7,336.
  Heights are "no data" until Earth Engine is authenticated.
- Current outputs (heights included, `outputs/summary.json`): high 2,428, possible 7,376, within limits
  16,271, no data 7,336. 108 plans contribute plots after de-duplication.
- A full rerun takes ~70 min for plan tracing (5 workers) + ~5 min for everything else.

## Garuda Atlas (analyses + scrollytelling web app)
```
python -m garuda atlas     # EE yearly heights (all 332k buildings), NDVI/heat, 7 analyses -> atlas/data/ (~5 min + EE)
python -m garuda serve     # then open http://127.0.0.1:8100/atlas/   (?autoplay=1 hands-free; ?plot=<id> deep link)
python atlas/qa_screens.py http://127.0.0.1:8100/atlas/   # headless screenshots of every step (Playwright)
```
| path | what |
|---|---|
| `garuda/atlas/ee_data.py` | EE: 2.5D Temporal 2016-23 stacked (16 bands) → per-building median height & presence; Sentinel-2 NDVI 2023; Landsat 8/9 summer LST; PNG rasters |
| `garuda/atlas/analyses.py` | plot×year panel + A1–A7 |
| `garuda/atlas/rates.py` | official collector rates (hand-transcribed, cited) + Mohali Phase→Sector map |
| `garuda/atlas/export_web.py` | runs everything, writes compact JSON + plan-sheet PNGs for the app |
| `atlas/` | index.html, app.js (steps: camera/layers/chart per step), charts.js (D3), style.css |

Decisions and caveats (atlas):
- **Sample**: residential plots in good/fair (or manual) placements: 16,660 plots, 56 sectors. Poor
  placements are never analysed.
- **Presence**: a building "exists" in a year if the median `building_presence` over its footprint is ≥ 0.25.
  At 0.5 only 56 % of 2023 footprints counted. "Added a floor" = height ≥ 2.5 m above 2016, sustained
  (every later year ≥ 1.5 m above). Year-to-year height noise is ~0.75 m median.
- **A1, rule changes**: TWFE event study + pooled DiDs on houses built by 2016. Both cities sit in S2 cell
  '39' with identical inference runs every year, so dataset-version shifts are absorbed by year effects. The 2016
  coefficient is not zero (pre-trend), and the app states this. Results: Chandigarh CBR 2017 DiD +0.14 m
  (CI −0.06 to 0.35, n.s.); Mohali after Punjab rules 2021 +0.61 m (CI 0.29–0.93, p=0.0002).
- **A2, capacity**: permitted floor area = FAR × prescribed area (CHD marla 2.0, kanal+ 1.5 (assumed for
  above-kanal), Mohali 2.1); built = footprint × round(h/3.2). Value = unused floor area × land collector rate ÷ FAR
  (land-equivalent). Rates: UT Chandigarh w.e.f. 01-04-2025 item 7; Tehsil Mohali 2025-26 p.20 (scanned, read
  by eye). Result: 59.8 % of permitted floor area used, ≈ ₹18,945 crore unused, 16.3 % of plots over FAR.
  The 4 m height layer underestimates small houses, so "unused" is likely overstated; say so if asked.
- **A3, neighbours**: discrete-time logit, year effects, size class, log area, SE clustered by sector;
  placebo shuffles neighbours' timelines within sector (200×). OR 2.8 at half the neighbours, 8.0 at all;
  placebo p < 0.005.
- **A4, risk**: target = any "high" flag (coverage / encroachment / zone). Logistic regression (explanations
  = coefficient × standardised value) vs gradient boosting; 5-fold GroupKFold by sector. AUC 0.76 / 0.83.
  Not applied outside traced plots (its features need a plot).
- **A5, density**: one dwelling per storey; plans assumed one family per plot → 2.08× planned.
- **A6, heat**: plot-mean LST ~ built fraction + NDVI + log area + city, clustered SE. Built fraction
  has essentially no effect (−0.01 °C per 10 %; Landsat's 30 m pixels are plot-scale). NDVI does (−0.21 °C per 0.1).
  The app's story is "heat follows the trees".
- **A7**: Gini / Lorenz of plot area (planned) and floor area (built) per sector with ≥ 25 plots.
- Street View is only ever a link that opens Google Maps. The atlas basemap is Esri, and Google's terms forbid
  Street View imagery beside a non-Google map. No Street View content is analysed (Maps Platform Terms
  3.2.3(c)).

## BuildWise integration (the parent repo; Garuda lives in its `garuda/` folder)
- Garuda serves on **:8100**; BuildWise (drawing checker: FastAPI :8000, Vite web :5173) calls
  `GET /plot?sector=<as on the title block>&plot_no=<n>&city=chandigarh|mohali`. `garuda/address.py` resolves
  "Sector-40B", "Sector 40" (any sub-sector), "Phase-4" (= Sector 59, via the official Phase-Sector equivalence in
  `atlas/rates.py`), and "-1488" style plot numbers. Candidates are ranked by placement quality, and all are listed.
- The record adds plot dimensions, the marked buildable zone (from `plots.parquet` zone_wkb), the 2016-23 built
  history (`plot_year_panel.parquet`), the official plan URL and the Atlas deep link `/atlas/?plot=<id>`.
- BuildWise side: `packages/gis/garuda.py` + findings `garuda.*` (layout-plan mismatch = ambiguity, never a
  violation; missing = unknown), report "Site context" section, `web/src/components/GarudaPanel.jsx`; logged
  in its `INTEGRATION.md` (2026-11-22). BuildWise tests stub Garuda unless marked `garuda_live`.
- Coverage limit: only plots Garuda traced and placed. The four BuildWise sample drawing sets do not resolve
  yet (Sector 59 failed to trace, the Sector 60 / 40-B sheets lack those plot numbers).

## Environment notes
- Windows, Python 3.14; packages installed to the user site (so don't run project code with `python -I`).
- Tesseract 5.4 installed via winget at `C:\Program Files\Tesseract-OCR` (auto-detected).
- Python's OpenSSL rejects both government sites (GMADA: legacy renegotiation; chandigarh.gov.in: missing
  intermediate cert). Downloads therefore go through the system `curl` (Windows schannel) with full certificate
  verification. TLS verification is never disabled. `urbanplanning.chd.gov.in` has an expired certificate and is
  not used.
- RAM is 15 GB: plan tracing runs 5 workers by default (`--workers`).
- Earth Engine needs a one-time `earthengine authenticate` by the user; until then heights are "no data".

## Assumptions and decisions (read before changing behaviour)

### Data / study area
- The Open Buildings file is `391_buildings.csv.gz` in the project root (not `data/raw/` as described); the
  loader looks in `data/raw/` first, then the root. Coarse cut: lat 30.56–30.86, lon 76.55–76.95, confidence ≥ 0.65.
- **Chandigarh** = OSM UT boundary (Nominatim). **Mohali** = OSM relation 9894877 "S.A.S. Nagar (Mohali) Tahsil"
  minus the UT (Nominatim only returns the 1,082 km² district; OSM sector polygons cover only ~40 sectors).
  Buildings are kept if their centroid is within 300 m of these areas.
- `area_m2` is recomputed in EPSG:32643; `area_in_meters` from the source is kept.

### Plans
- Sources: GMADA "Zoning and Layout Plans" table (42 PDFs) and chandigarh.gov.in "Zoning Plans" (147 PDFs:
  sub-sector residential zoning plans + site-specific commercial/institutional plans). No DXF/DWG is published
  by either authority; the CAD path is implemented and unit-tested on a synthetic DXF only. Drop CAD files
  (or other PDFs) into `data/layouts/<city>/` and they are picked up.
- **Units**: marla/kanal are Punjab revenue units for both cities: 1 marla = 272.25 sq ft = 25.29 m²,
  1 kanal = 20 marla. Checked on Sub-Sector 23-D: a "5 marla" plot is 19'6" × 68'9" ≈ 1,340 sq ft.
- **Plot = parcel, not the zoned box.** Chandigarh zoning plans draw the permitted built-up box heavy and the
  front open strip / rear courtyard as separate cells. Parcels are rebuilt by growing the labelled box along
  its depth with cells spanning its full width; the box becomes the plot's *marked buildable zone*
  (`zone_source = zoning-frame`). Hatched areas give zones elsewhere (`zone_source = hatch`). In Mohali, zones
  are kept only from GMADA *zoning* sheets' frames: layout sheets mark no buildable zone and their hatching is
  land-use colouring.
- Plot outlines are the stroke-style set that encloses the most printed plot numbers one-per-face; among sets
  within 10 % of the best count the one with the largest median face wins (styles that only add labels by
  cutting parcels are rejected). Unlabelled plot-size rectangles adjoining labelled plots are added (GMADA
  numbers only some plots). Labels inside the title block / notes / legend / inset band are ignored.
- **Prescribed plot area**: the category's nominal area when the plan's category table gives it (Chandigarh
  23-D style tables) or when the traced, georeferenced area is within 12 % of a standard size (Chandigarh:
  3/5/7.5/8/10/14 marla, 1/1.5/2/3/4 kanal; Mohali: standard sq-yd sizes). Otherwise the traced plan
  geometry area is used (`prescribed_area_source = plan-geometry`).
- Scanned plans are the weakest path: Hough line detection is noisy on hatched scans, and OCR misses many
  numbers, so far fewer plots per sheet are recovered than on vector sheets. Low-resolution GMADA scans
  (≈1,240 px wide) generally produce nothing.
- When both a GMADA layout and zoning sheet cover a sector, plots are de-duplicated: better placement first,
  zoning before layout, then more plots; a plot overlapping kept plots by > 30 % is dropped.

### Georeferencing (most important limitation)
- Plans have no coordinates and are often **not to scale** (digitised/stretched sheets: the printed dimension
  strings, category tables and plot-size lattice disagree by up to ~20 % on the same sheet). The transform is a
  6-parameter affine (scale, aspect, shear, rotation, translation).
- The road-network fit follows the brief: it matches plan block outlines and plan junction squares to OSM roads
  and junction nodes. Candidates come from scale cues plus a 7 % scale sweep, Manhattan-angle rotations from OSM
  road orientation, a Nominatim sector prior and the containing face of the OSM major-road network (buffered
  250 m, soft penalty), all searched by FFT correlation. The top 12 hypotheses are refined.
- **Building footprints are used only as a discrete tie-break** between road-fitted hypotheses whose road
  objective is within 20 m of the best (plot occupancy + share of building centroids in plots). They never
  move the fitted geometry, so a 4–6-parameter global transform over hundreds of plots cannot hide individual
  encroachments. `selected_by` records whether roads or the tie-break picked the pose.
- Chandigarh's repeating sector grid makes road-only matching ambiguous; some placements will be wrong. Every
  plan gets `quality` good/fair/poor from the road fit (mean block-outline→road distance and share of OSM road
  length crossing zoned boxes) and a satellite overlay in `outputs/overlays/`. **Flags from "poor" plans are
  capped at "possible".**
- Even "good" road fits are off by ~5–12 m locally (plans are distorted; OSM centrelines are approximate),
  which is useless for plot-line checks. **Step 2c, block registration (`garuda/refine.py`)**: every block
  (connected adjoining plots of one plan) gets one rigid translation of at most 12 m. It maximises
  Σ_buildings max_plot overlap on a 0.5 m raster, with a 0.4 %-per-metre distance penalty so a row slid by one
  plot width (aliasing) resolves to the nearest solution. The shift is applied only if it gains ≥ 4 % of the
  block's building area. This is the one place footprints influence geometry. A single house cannot pull a block
  of 10–40 plots, but a **row-wide uniform encroachment can be partly absorbed**, so encroachment flags describe
  deviations from the row, not absolute positions. Depth is unconstrained when houses keep a front setback; the
  road-fit depth is then kept. Per plot: `block_id`, `block_shift_m`, `block_registration`
  (shifted / kept / too-few-buildings), `block_fit_gain`; `geometry_planfit_wkb` keeps the road-fit geometry.
- **Occupancy cap**: at merge time "good" needs ≥ 60 % of plots holding a building centroid and "fair"
  ≥ 35 %, otherwise the plan is "poor". This is a necessary condition only, since a wrong placement over dense
  fabric can still pass. Sectors still being built fail it too; their flags are capped, which is harmless.
- **Plan sanity**: placements whose plots are not plot-like (median area outside 30–5,000 m² or median
  aspect ≥ 6, e.g. slivers traced from dimension lines) are downgraded to "poor" at merge time
  (`quality_note`).
- Plots overlapping a higher-priority plot by > 30 % are dropped, both across sheets and within a sheet
  (some sheets carry overlapping drawings).
- **Manual fix**: put `data/layouts/control_points/<plan_id>.json` =
  `[{"plan": [x, y], "lonlat": [lon, lat]}, ...]` (≥ 3 points; plan x/y = PDF points with y negated) and rerun
  `python -m garuda plans --only <plan_id> --force`. The least-squares affine replaces the automatic fit
  (`quality = manual`).

### Rules (`data/processed/rules.json`)
- Mohali: Punjab Urban Planning & Development Building Rules 2021, Part II 3(A)(1) residential plots —
  piecewise ground coverage, FAR 2.1, 11 m, G+2, projections 0.91 m / balconies 1.22 m. Setbacks are
  deferred by the rules to "Uniform Zoning Plan Drawing 01/2020 CTP(Pb)", which is not online: front 2.44 m /
  rear 1.5 m are **assumed** and setback flags are capped at "possible". (A Feb-2026 news report of stilt + 4
  floors in GMADA township zones is not used; no notification was found.)
- Chandigarh: the C.B.R. (Urban) 2017 text could not be downloaded (indiacode.nic.in unreachable), so values
  come from the revised zoning plans that state they follow it (23-D): marla houses 70 % (65 % + 5 %), FAR 2.0,
  3 storeys, 10.06 m; one kanal 50 %, FAR 1.5, 3 storeys, 10.67 m; projections 0.91 m (marla) / 1.83 m
  (kanal). Plots above one kanal use the sliding scale printed on unrevised plans (50 % of the first 250 sq yd,
  33 % of the next 250, 25 % of the rest) — marked `partial`. Setbacks = the zoned box on the plan.
- Every rule cites document + clause, and `rules.build()` checks the quoted phrases against the extracted
  text (`verified`).

### Metrics and flags
- Pieces of a footprint inside a plot count toward that plot; the part outside every plot goes to the plot
  holding most of the building ("outside plot line"), split into road (OSM centrelines buffered by class
  half-width), park/green belt (plan features) and other public land.
- Tolerances: coverage = ¼ × projection allowance × building perimeter (eaves in footprints) + 5 % of the
  permitted area; encroachment and zone checks use a band of projection allowance + registration margin
  (good 1.5 m, fair 3 m, poor 5 m, manual 1 m); height: possible above limit + 1.5 m, high above + 4.25 m
  (2.75 m mumty allowance + 1.5 m data error) and only if estimated storeys also exceed the limit.
- Storeys = area-weighted median height ÷ 3.2 m, at least 1. Heights use the 2023 layer.
- Setbacks are approximate: front = plot edge (of the minimum rotated rectangle) nearest an OSM road.
- Imagery for QA overlays: Esri World Imagery tiles (no key needed, attributed on each image). The viewer
  uses Google Maps satellite when `GOOGLE_MAPS_API_KEY` is set, and otherwise falls back to Leaflet + Esri.
