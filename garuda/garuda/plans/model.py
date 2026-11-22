"""Shared data model for a traced layout/zoning plan (plan-local coordinates)."""
from __future__ import annotations

from dataclasses import dataclass, field

from shapely.geometry.base import BaseGeometry

# ---- standard plot sizes -----------------------------------------------------
SQYD = 0.83612736  # m2 per square yard
SQFT = 0.09290304

# Marla/kanal: Punjab revenue units, used by both Chandigarh zoning plans and GMADA.
# 1 marla = 272.25 sq ft = 25.29 m2 ; 1 kanal = 20 marla = 505.86 m2.
# Verified on the Sector 23-D zoning plan: a "5 marla" plot is 19'6" x 68'9" = 1,340 sq ft (~5 x 272.25).
MARLA_M2 = 272.25 * SQFT
CHD_CATEGORIES = {  # name -> nominal area (m2)
    "3 marla": 3 * MARLA_M2, "5 marla": 5 * MARLA_M2, "7.5 marla": 7.5 * MARLA_M2, "8 marla": 8 * MARLA_M2,
    "10 marla": 10 * MARLA_M2, "14 marla": 14 * MARLA_M2, "1 kanal": 20 * MARLA_M2, "1.5 kanal": 30 * MARLA_M2,
    "2 kanal": 40 * MARLA_M2, "3 kanal": 60 * MARLA_M2, "4 kanal": 80 * MARLA_M2,
}
# Mohali (GMADA) plots are laid out in sq yd; marla/kanal names follow the Punjab revenue marla (272.25 sq ft = 30.25 sq yd)
MOH_SIZES_SQYD = [50, 75, 100, 125, 150, 175, 200, 250, 300, 350, 400, 450, 500, 600, 750, 1000, 1500, 2000]


def moh_category(sqyd: float) -> str:
    return f"{int(sqyd)} sq yd"


@dataclass
class PlanPlot:
    geom: BaseGeometry                 # plan coordinates (x, -y of PDF), PDF points
    label: str                         # plot number as printed
    zone: BaseGeometry | None = None   # marked buildable zone (hatched area) inside the plot
    zone_frac: float | None = None
    zone_source: str | None = None      # 'zoning-frame' (heavy zoned box) | 'hatch' (hatched area)
    category: str | None = None
    category_source: str | None = None  # 'table' | 'area-fit' | None


@dataclass
class PlanFeature:
    geom: BaseGeometry
    ftype: str       # road | park | green_belt | school | commercial | institutional | public | utility | other
    label: str = ""


@dataclass
class Plan:
    plan_id: str
    city: str
    sector: str
    source_file: str
    kind: str                       # vector_pdf | scanned_pdf | dxf | dwg
    plots: list[PlanPlot] = field(default_factory=list)
    features: list[PlanFeature] = field(default_factory=list)
    road_lines: list[BaseGeometry] = field(default_factory=list)   # plan-space centrelines/edges for georeferencing
    scale_candidates: list[tuple[float, str, float]] = field(default_factory=list)  # (m per unit, method, score)
    unit: str = "pt"
    notes: dict = field(default_factory=dict)  # parsed coverage/FAR/height tables etc.
    warnings: list[str] = field(default_factory=list)
