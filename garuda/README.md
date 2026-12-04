# Garuda: BuildWise's city-scale layer

BuildWise checks one drawing before it is submitted. Garuda answers the other half: **what was
actually built across Chandigarh and Mohali, and how does it compare with the plot the authority laid
out?** It traces the authorities' own sector layout and zoning plans onto the map, matches each of
the cities' ~332,000 buildings to its plot, compares them with the bylaws, and powers BuildWise's
layout-plan cross-check through a small lookup API.

Garuda flags are **leads for inspection, not findings**: plans are traced automatically and placed on
the map with measurable error, so every plot carries a placement-quality grade, and flags from
poorly placed plans are capped at "possible".

## Pipeline

```
Google Open Buildings V3 (CSV, 7 GB) --DuckDB--> buildings in the study area (EPSG:32643 GeoParquet)
GMADA + chandigarh.gov.in plan PDFs  --trace-->  numbered plots, buildable zones, parks, roads
                                     --georef--> FFT road matching to OpenStreetMap + affine refinement
                                     --refine--> per-block rigid registration onto building rows
rules.json (cited, quote-verified)   --join-->   coverage / encroachment / zone / height flags
Earth Engine 2.5D Temporal heights   -------->   storeys, 2016-2023 build history
                                     -------->   GeoJSON, /lookup + /plot API, map viewer, Atlas
```

| Path | What |
|---|---|
| `garuda/buildings.py`, `osm.py`, `download_layouts.py` | inputs: footprints, OSM roads/boundaries, the official plan PDFs |
| `garuda/plans/` | vector-PDF tracing (PyMuPDF), scanned plans (OpenCV + Tesseract), DXF/DWG (ezdxf + ODA/LibreDWG), georeferencing, batch build |
| `garuda/refine.py` | block registration: one rigid shift (≤ 12 m) per block of plots |
| `garuda/rules.py`, `analysis.py` | rule values with sources and verified quotes; per-plot metrics and flags |
| `garuda/heights.py`, `garuda/atlas/` | Earth Engine heights, NDVI and land-surface temperature; the seven Atlas analyses |
| `garuda/api.py`, `address.py` | FastAPI service: `/lookup` (lat/lon), `/plot` (title-block address), viewer and Atlas |
| `atlas/` | Garuda Atlas: a scrolling 3D map story (MapLibre + deck.gl + D3) |
| `viewer/` | plot/building map viewer (Google Maps satellite, or Leaflet + Esri without a key) |

## Running it

```bash
cd garuda
pip install -r requirements.txt
cp .env.example .env          # optional: GOOGLE_MAPS_API_KEY, EE_PROJECT_ID (Earth Engine)
python -m garuda run          # whole pipeline; resumable, cached steps are reused (~75 min first time)
python -m garuda atlas        # Earth Engine heights + Atlas analyses (needs `earthengine authenticate`)
python -m garuda serve        # http://127.0.0.1:8100/  viewer · /atlas/ · /plot · /lookup · /docs
python -m garuda status       # what exists, placement quality and flag counts
python -m pytest tests -q     # 33 unit tests, no network or large data needed
```

Put the Open Buildings tile `391_buildings.csv.gz` in `garuda/` or `garuda/data/raw/`.
`data/`, `outputs/`, `.env` and all generated files are git-ignored.

## BuildWise integration

BuildWise reads `Plot No` and `Sector`/`Phase` from the drawing's title block and calls
`GET /plot?sector=<as printed>&plot_no=<n>&city=chandigarh|mohali`. Garuda resolves forms such as
"Sector-40B" and "Phase-4" (= Sector 59, via the official phase-sector equivalence in the collector-rate
schedule), and returns the official plot area and buildable zone, the building on site today, its
2016-2023 history, the plan PDF and an Atlas link. BuildWise turns that into cited findings; a
disagreement is always an **ambiguity, never a violation**. Details: [`../INTEGRATION.md`](../INTEGRATION.md).

## Results (full run)

- 332,302 buildings (confidence ≥ 0.65); 189 plan sheets downloaded, 109 traced and placed
  (82 Chandigarh, 27 Mohali), 108 of which contribute plots after de-duplication; 33,411 plots.
- Coverage: 80 Chandigarh sector/sub-sector areas across 32 sectors, and Mohali sectors 53-56, 60, 61,
  63-67, 69-71, 73, 77, 78 plus Aerocity and Eco City. Not covered: Mohali sectors 48-52, 57-59, 62, 68,
  72, 74-76 and 79 onward, IT City, MediCity, Kharar and Zirakpur, and the rest of Chandigarh. Only good
  or fair placements (16,660 plots, 56 sectors) feed the Atlas.
- Placement: good 7,890 / fair 8,813 / poor 16,708 plots.
- Flags, with Earth Engine heights (`outputs/summary.json`): high 2,428 / possible 7,376 /
  within limits 16,271 / no building 7,336. By check (high / possible): coverage 628 / 3,897,
  encroachment 1,670 / 2,205, setbacks 386 / 2,618, height 17 / 874.
- Atlas (16,660 well-placed residential plots): Punjab's 2021 rules raised Mohali houses by 0.61 m
  relative to Chandigarh (p = 0.0002) while Chandigarh's 2017 change had no measurable effect; about
  60 % of legal floor area is used; building up is 2.8x as likely when half the neighbours have done
  so; surface heat follows tree cover, not built cover.

## Limitations

Coverage is limited to plots on plans that are published online and traced successfully. Placement is
automatic and graded; poorly placed plans are never used for analysis, and their flags are capped. The 4 m
height layer under-reads small houses. Mohali setbacks rely on an assumed uniform zoning drawing that
is not online. Every assumption is recorded in [`CLAUDE.md`](CLAUDE.md).

## Data and licences

Google Open Buildings V3 and 2.5D Temporal (CC BY 4.0), OpenStreetMap (ODbL), Sentinel-2 (Copernicus),
Landsat 8/9 (USGS), Esri World Imagery (attributed on every overlay), and the plans and rules published by
the Chandigarh Administration and GMADA. Street View is only ever an outbound link to Google Maps.
