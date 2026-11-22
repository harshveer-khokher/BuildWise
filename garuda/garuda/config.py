"""Central configuration: paths, CRS, thresholds. Secrets come from .env only."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA = ROOT / "data"
RAW = DATA / "raw"
BYLAWS = DATA / "bylaws"
LAYOUTS = DATA / "layouts"
OSM_DIR = DATA / "osm"
INTERIM = DATA / "interim"
PROCESSED = DATA / "processed"
OUTPUTS = ROOT / "outputs"
OVERLAYS = OUTPUTS / "overlays"
QA = OUTPUTS / "qa"
VIEWER = ROOT / "viewer"

for _p in (RAW, BYLAWS, LAYOUTS, OSM_DIR, INTERIM, PROCESSED, OVERLAYS, QA):
    _p.mkdir(parents=True, exist_ok=True)

# --- CRS -------------------------------------------------------------------
CRS_WGS84 = "EPSG:4326"
CRS_UTM = "EPSG:32643"  # UTM 43N, metric CRS used for every area/length calculation

# --- Study area ------------------------------------------------------------
# Coarse lat/lon box used to cut the multi-GB Open Buildings tile in DuckDB;
# the exact clip is then done with OSM admin boundaries (buffered).
COARSE_BBOX = dict(min_lat=30.56, max_lat=30.86, min_lon=76.55, max_lon=76.95)
STUDY_BUFFER_M = 300  # buffer on OSM admin boundaries before clipping buildings

MIN_CONFIDENCE = 0.65

# --- Secrets / environment ---------------------------------------------------
GOOGLE_MAPS_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
EE_PROJECT_ID = os.getenv("EE_PROJECT_ID", "")
ODA_CONVERTER_PATH = os.getenv("ODA_CONVERTER_PATH", "")
DWG2DXF_PATH = os.getenv("DWG2DXF_PATH", "")
_TESS_DEFAULT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "") or (_TESS_DEFAULT if os.path.exists(_TESS_DEFAULT) else "")
API_HOST = os.getenv("API_HOST", "127.0.0.1")
API_PORT = int(os.getenv("API_PORT", "8100"))  # BuildWise owns 8000

# --- Files -----------------------------------------------------------------
BUILDINGS_PARQUET = PROCESSED / "buildings.parquet"
BUILDINGS_COARSE = INTERIM / "buildings_coarse.parquet"
STUDY_AREA = PROCESSED / "study_area.gpkg"
PLOTS_PARQUET = PROCESSED / "plots.parquet"
FEATURES_PARQUET = PROCESSED / "layout_features.parquet"  # roads/parks/green belts/zones
RULES_JSON = PROCESSED / "rules.json"
HEIGHTS_PARQUET = PROCESSED / "building_heights.parquet"
PLOT_METRICS_PARQUET = PROCESSED / "plot_metrics.parquet"
PLOTS_GEOJSON = OUTPUTS / "plots.geojson"

# --- Analysis parameters ---------------------------------------------------
STOREY_HEIGHT_M = 3.2
