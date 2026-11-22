"""Step 3 - rules file (data/processed/rules.json) built from the bylaws and the zoning-plan notes.

Each rule carries its source document, clause and a verbatim quote; `build()` checks every quote against the
extracted text of the source (bylaw PDF or zoning plan) and records `verified`. Rules whose values could not be
found in any available document are marked `confidence: "assumed"`; flags raised against assumed rules are
capped at "possible" (see analysis.py).

Sources actually used (downloaded into data/bylaws/ and data/layouts/):
  Mohali  : Punjab Urban Planning and Development Building Rules, 2021 (Punjab Govt. Gazette 10-09-2021),
            Part II, 3(A)(1) "Residential Plots or Villas" and 3(A)(2) "Residential Independent Floor".
  Chandigarh: the Chandigarh Building Rules (Urban) 2017 text could not be downloaded (indiacode.nic.in
            unreachable), so the controls are taken from the revised zoning plans that state they were
            "prepared on the basis of notification of C.B.R.(URBAN) 2017" (e.g. Sub-Sector 23-D), and the
            older sliding-scale site-coverage clause printed on unrevised zoning plans (e.g. Sector 10-C).
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from . import config as C
from .plans.model import MARLA_M2, SQYD

log = logging.getLogger(__name__)

PUNJAB_2021 = "data/bylaws/mohali_punjab_building_rules_2021.pdf"
CHD_23D = "data/layouts/chandigarh/sector_23_sector_23d__zoning_residential__00dc9a.pdf"
CHD_10C_GLOB = "data/layouts/chandigarh/sector_10_sector_10c__zoning_residential__*.pdf"

RULES: dict = {
    "meta": {
        "description": "Permitted ground coverage, height/storeys, setbacks and projection allowances per plot category.",
        "units": {"area": "m2", "length": "m"},
        "marla_m2": MARLA_M2, "kanal_m2": 20 * MARLA_M2, "sq_yd_m2": SQYD,
        "tolerance_note": "Projection allowances below are used as the roof-overhang/projection tolerance for "
                          "encroachment and setback checks; footprints from Open Buildings include eaves.",
    },
    "mohali": {
        "authority": "GMADA / Punjab Department of Housing & Urban Development",
        "residential_plot": {
            "rule_id": "PB-BR-2021-3A1",
            "source": PUNJAB_2021,
            "clause": "Part II, 3(A)(1) Residential Plots or Villas, Table rows 2, 5, 6, 22, 23",
            "confidence": "documented",
            # ground coverage: piecewise on plot area A (m2): coverage = a * (A - base) + offset
            "ground_coverage_bands": [
                {"min_m2": 0, "max_m2": 100, "a": 0.70, "base_m2": 0, "offset_m2": 0},
                {"min_m2": 100, "max_m2": 150, "a": 0.70, "base_m2": 0, "offset_m2": 0},
                {"min_m2": 150, "max_m2": 250, "a": 0.65, "base_m2": 150, "offset_m2": 105},
                {"min_m2": 250, "max_m2": 350, "a": 0.60, "base_m2": 250, "offset_m2": 170},
                {"min_m2": 350, "max_m2": 450, "a": 0.50, "base_m2": 350, "offset_m2": 230},
                {"min_m2": 450, "max_m2": None, "a": 0.40, "base_m2": 450, "offset_m2": 280},
            ],
            "far": 2.1,
            "max_height_m": 11.0,
            "max_storeys": 3,
            "storeys_note": "Ground + 2 floors (excluding basement)",
            "projection_m": 0.91, "balcony_m": 1.22,
            "quotes": ["0.65 x", "Area-150)", "11m from the plinth level of the building", "Ground + 2 Floors (excluding basement)",
                       "0.91m or 1/3 corresponding depth"],
            "setbacks": {
                "confidence": "assumed",
                "note": "The 2021 rules defer setbacks to 'Uniform Zoning Plan Drawing no. 01/2020 CTP(Pb)', which is not "
                        "published online. Values below are conservative assumptions (front 2.44 m mirrors the 8'-0\" "
                        "basement setback in the same table; rear 1.5 m); setback flags are therefore capped at 'possible'.",
                "front_m": 2.44, "rear_m": 1.5, "side_m": 0.0,
                "quote": "Uniform Zoning Plan Drawing no. 01/2020",
            },
        },
        "independent_floor": {
            "rule_id": "PB-BR-2021-3A2", "source": PUNJAB_2021, "confidence": "documented",
            "clause": "Part II, 3(A)(2) Residential Independent Floor",
            "note": "Recorded for reference; plots are evaluated under 3(A)(1) unless a plan marks them as independent floors.",
            "max_height_m": 15.0, "max_storeys": 4, "storeys_note": "Four floors excluding stilt",
            "quotes": ["Four Floors excluding stilt", "Below 15m including stilt"],
        },
        "non_residential": {
            "rule_id": "MOH-NONRES-DEFAULT", "confidence": "assumed",
            "note": "Commercial / institutional sites follow site-specific zoning; only encroachment is evaluated.",
        },
    },
    "chandigarh": {
        "authority": "Chandigarh Administration, Department of Urban Planning",
        "categories": {
            "marla": {
                "rule_id": "CBR-2017-ZP-MARLA",
                "applies_to": "plots below 1 kanal (3, 5, 7.5, 8, 10, 14 marla)",
                "source": CHD_23D,
                "clause": "Zoning plan notes 2 (Site coverage), 3 (Height), 5 (Projections); 'prepared on the basis of notification of C.B.R.(URBAN) 2017'",
                "confidence": "documented",
                "max_ground_coverage_pct": 70.0, "coverage_note": "65% + up to 5%",
                "far": 2.0, "max_storeys": 3, "max_height_m": 10.06,
                "projection_m": 0.91, "side_projection_m": 0.45,
                "setbacks": {"confidence": "documented", "source": "zoning-frame",
                             "note": "Building lines are the zoned (hatched) box drawn on the zoning plan for each plot."},
                "quotes": ["MARLA HOUSES", "UPTO 70% (65% + UPTO 5%)", "10.06m (33'-0\")", "0.91m (3'-0\")"],
            },
            "one_kanal": {
                "rule_id": "CBR-2017-ZP-KANAL",
                "applies_to": "1 kanal plots",
                "source": CHD_23D,
                "clause": "Zoning plan notes 2, 3, 5 (one kanal houses)",
                "confidence": "documented",
                "max_ground_coverage_pct": 50.0, "far": 1.5, "max_storeys": 3, "max_height_m": 10.67,
                "projection_m": 1.83, "side_projection_m": 0.45,
                "setbacks": {"confidence": "documented", "source": "zoning-frame",
                             "note": "Building lines from the zoned box where the plan draws one; otherwise not evaluated."},
                "quotes": ["ONE KANAL", "10.67m (35'-0\")", "1.83m (6'-0\")"],
            },
            "above_one_kanal": {
                "rule_id": "CHD-ZP-SLIDING",
                "applies_to": "plots above 1 kanal",
                "source": CHD_10C_GLOB,
                "clause": "Zoning plan note 2 'Site coverage' (unrevised sector zoning plans)",
                "confidence": "partial",
                "note": "C.B.R.(Urban) 2017 table for plots above one kanal not available; the sliding-scale clause "
                        "printed on unrevised zoning plans is used. Height as for one-kanal houses.",
                "coverage_bands_sqyd": [
                    {"upto_sqyd": 250, "pct": 50.0},
                    {"upto_sqyd": 500, "pct": 33.0},
                    {"upto_sqyd": None, "pct": 25.0},
                ],
                "max_storeys": 3, "max_height_m": 10.67, "projection_m": 1.83, "side_projection_m": 0.45,
                "setbacks": {"confidence": "documented", "source": "zoning-frame"},
                "quotes": ["FIRST 250 SQ. YARDS OR UNDER 50 PERCENT", "NEXT 250 SQ. YARDS OR PART 33 PERCENT"],
            },
            "non_residential": {
                "rule_id": "CHD-NONRES-DEFAULT", "confidence": "assumed",
                "note": "Commercial / institutional sites follow site-specific zoning plans; only encroachment is evaluated.",
            },
        },
    },
}


# ----------------------------------------------------------------------------- evaluation helpers
def _band_coverage_m2(bands: list[dict], area: float) -> float:
    for b in bands:
        if area >= b["min_m2"] and (b["max_m2"] is None or area <= b["max_m2"]):
            return b["a"] * (area - b["base_m2"]) + b["offset_m2"]
    return 0.0


def _sliding_sqyd(bands: list[dict], area_m2: float) -> float:
    sqyd, prev, cov = area_m2 / SQYD, 0.0, 0.0
    for b in bands:
        top = b["upto_sqyd"] if b["upto_sqyd"] is not None else float("inf")
        part = max(0.0, min(sqyd, top) - prev)
        cov += part * b["pct"] / 100.0
        prev = top
        if sqyd <= top:
            break
    return cov * SQYD


def applicable(rules: dict, city: str, category: str | None, plot_area_m2: float, use: str = "residential") -> dict:
    """Resolve the rule set for one plot -> dict with max_covered_m2, coverage %, height, storeys, setbacks..."""
    if not isinstance(category, str) or not category:
        category = None          # NaN / None from parquet
    if city == "mohali":
        if use != "residential":
            r = rules["mohali"]["non_residential"]
            return {"rule_id": r["rule_id"], "confidence": r["confidence"], "evaluate_coverage": False}
        r = rules["mohali"]["residential_plot"]
        cov = _band_coverage_m2(r["ground_coverage_bands"], plot_area_m2)
        return {"rule_id": r["rule_id"], "source": r["source"], "clause": r["clause"], "confidence": r["confidence"],
                "evaluate_coverage": True, "max_covered_m2": cov, "max_coverage_pct": 100 * cov / plot_area_m2,
                "far": r["far"], "max_height_m": r["max_height_m"], "max_storeys": r["max_storeys"],
                "projection_m": r["projection_m"], "setbacks": r["setbacks"]}
    cats = rules["chandigarh"]["categories"]
    if use != "residential":
        r = cats["non_residential"]
        return {"rule_id": r["rule_id"], "confidence": r["confidence"], "evaluate_coverage": False}
    kanal = 20 * MARLA_M2
    if category and "marla" in category or (not category and plot_area_m2 < 0.9 * kanal):
        key = "marla"
    elif (category == "1 kanal") or (not category and plot_area_m2 < 1.25 * kanal):
        key = "one_kanal"
    else:
        key = "above_one_kanal"
    r = cats[key]
    if key == "above_one_kanal":
        cov = _sliding_sqyd(r["coverage_bands_sqyd"], plot_area_m2)
    else:
        cov = plot_area_m2 * r["max_ground_coverage_pct"] / 100.0
    return {"rule_id": r["rule_id"], "source": r["source"], "clause": r["clause"], "confidence": r["confidence"],
            "evaluate_coverage": True, "max_covered_m2": cov, "max_coverage_pct": 100 * cov / plot_area_m2,
            "far": r.get("far"), "max_height_m": r["max_height_m"], "max_storeys": r["max_storeys"],
            "projection_m": r["projection_m"], "setbacks": r["setbacks"]}


# ----------------------------------------------------------------------------- build + verify
def _source_text(src: str) -> str:
    import glob

    import pymupdf
    files = glob.glob(str(C.ROOT / src))
    txt = ""
    for f in files[:1]:
        txt = "\n".join(p.get_text() for p in pymupdf.open(f))
    return re.sub(r"\s+", " ", txt.replace("\xad", "")).upper()


def _verify(node: dict, cache: dict) -> None:
    if isinstance(node, dict):
        if "quotes" in node and "source" in node:
            src = node["source"]
            if src not in cache:
                cache[src] = _source_text(src)
            txt = cache[src]
            found = {q: (re.sub(r"\s+", " ", q).upper() in txt) for q in node["quotes"]}
            node["verified"] = bool(txt) and all(found.values())
            node["quotes_found"] = found
        for v in node.values():
            _verify(v, cache)


def build(force: bool = False) -> Path:
    import copy
    rules = copy.deepcopy(RULES)
    _verify(rules, {})
    C.RULES_JSON.write_text(json.dumps(rules, indent=2, ensure_ascii=False), encoding="utf8")
    n_bad = []

    def walk(n, path=""):
        if isinstance(n, dict):
            if n.get("verified") is False:
                n_bad.append(path)
            for k, v in n.items():
                walk(v, f"{path}/{k}")
    walk(rules)
    if n_bad:
        log.warning("rules with unverified quotes: %s", n_bad)
    log.info("wrote %s", C.RULES_JSON)
    return C.RULES_JSON


def load() -> dict:
    if not C.RULES_JSON.exists():
        build()
    return json.loads(C.RULES_JSON.read_text(encoding="utf8"))
