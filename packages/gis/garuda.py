"""Garuda integration: cross-check a drawing against the authority's own layout plan and the site today.

Garuda (sibling project) traces the official sector layout / zoning plans of Chandigarh and Mohali onto the
map and matches every plot to Google Open Buildings footprints and 2016-2023 satellite heights. Given the
plot address BuildWise already reads from the title block (Jurisdiction.sector / plot_no), Garuda returns:
the plot's prescribed area and category from the layout plan, the plan's marked buildable zone (Chandigarh
zoning frames), what is built on the plot today, and links (official plan PDF, Garuda Atlas, Street View).

CLAUDE.md compliance, because this module produces Findings:
  * rule 1 - every number here is arithmetic on values Garuda measured (shapely geometry on the traced plan,
    satellite footprints); no model output becomes a number or a verdict.
  * rule 2 - every Finding carries a Citation pointing at the actual layout-plan PDF (doc "layout_plan:<id>")
    or the satellite dataset, status "seed_unverified" / "not_stated": these are traced, not gazette-verified.
  * rule 5 - nothing here says approved/compliant; links whose URL contains such a word are dropped.
  * rule 7 - no address, Garuda unreachable, or plot not traced -> status "unknown", never a silent pass.
  * A disagreement with the layout plan is an *ambiguity*, never a violation: Garuda's plan placement and
    tracing carry their own uncertainty, so a mismatch is something to resolve, not a verdict.

Configuration: BUILDWISE_GARUDA_URL (default http://127.0.0.1:8100). Standard library only (urllib).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from shapely.geometry import Polygon

from packages.schema import BuildingModel, Citation, Finding

GARUDA_URL = os.getenv("BUILDWISE_GARUDA_URL", "http://127.0.0.1:8100").rstrip("/")
TIMEOUT_S = float(os.getenv("BUILDWISE_GARUDA_TIMEOUT", "4"))
AREA_OK = 0.05        # within 5 % of the layout plan -> pass
AREA_REVIEW = 0.12    # beyond 12 % -> major ambiguity (likely wrong plot size or wrong plot)
ZONE_OK = 0.10
_BANNED = ("approved", "compliant")
OPEN_BUILDINGS_URL = "https://sites.research.google/gr/open-buildings/"


def _city(model: BuildingModel) -> str | None:
    a = model.jurisdiction.authority
    if a == "CHANDIGARH":
        return "chandigarh"
    if a == "GMADA":
        return "mohali"
    return None   # MC_KHARAR / MC_ZIRAKPUR are outside Garuda's coverage; UNKNOWN -> let Garuda search both


def _safe_url(u: str | None) -> str | None:
    return None if not u or any(w in u.lower() for w in _BANNED) else u


def lookup(model: BuildingModel, base_url: str | None = None, timeout: float | None = None) -> dict[str, Any]:
    """-> {"status": found|not_found|unavailable|no_address|out_of_coverage, "message", "record"}."""
    j = model.jurisdiction
    if not j.plot_no or not j.sector:
        return {"status": "no_address", "message": "the drawing's title block gave no plot number and sector", "record": None}
    if j.authority in ("MC_KHARAR", "MC_ZIRAKPUR"):
        return {"status": "out_of_coverage", "message": "Garuda covers GMADA Mohali and Chandigarh sectors only", "record": None}
    q = {"sector": j.sector, "plot_no": j.plot_no}
    if _city(model):
        q["city"] = _city(model)
    url = f"{base_url or GARUDA_URL}/plot?{urllib.parse.urlencode(q)}"
    try:
        with urllib.request.urlopen(url, timeout=timeout or TIMEOUT_S) as r:
            return {"status": "found", "message": "", "record": json.loads(r.read().decode("utf-8"))}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            try:
                detail = json.loads(e.read().decode("utf-8")).get("detail", "")
            except Exception:  # noqa: BLE001
                detail = ""
            return {"status": "not_found", "message": detail or "plot not in Garuda's traced layout plans", "record": None}
        return {"status": "unavailable", "message": f"Garuda returned HTTP {e.code}", "record": None}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return {"status": "unavailable", "message": f"Garuda not reachable at {base_url or GARUDA_URL} ({e})", "record": None}


def _plan_citation(rec: dict) -> Citation:
    plan = rec.get("plan") or {}
    return Citation(doc=f"layout_plan:{plan.get('plan_id', 'unknown')}",
                    clause=f"plot {rec.get('plot_no') or '?'}, sector {rec.get('sector')}",
                    version="authority PDF as published online, traced by Garuda",
                    url=_safe_url(rec.get("plan_source_url")), status="seed_unverified")


def _status_finding(rule_id: str, title: str) -> Finding:
    return Finding(rule_id=rule_id, status="unknown", severity="minor", title=title,
                   citation=Citation(doc="garuda", clause="layout-plan cross-check", version="n/a", status="not_stated"))


def findings(model: BuildingModel, result: dict[str, Any]) -> list[Finding]:
    st = result["status"]
    if st != "found":
        why = {"no_address": "no plot number / sector on the drawing",
               "out_of_coverage": "outside Garuda's coverage (GMADA Mohali and Chandigarh sectors)",
               "unavailable": "Garuda service not reachable",
               "not_found": "this plot is not among the layout plans Garuda could trace"}[st]
        return [_status_finding("garuda.plot_area_vs_layout_plan", f"Layout-plan cross-check not run: {why}")]
    rec = result["record"]
    out: list[Finding] = []
    cit = _plan_citation(rec)
    placement = (rec.get("plan") or {}).get("placement_quality")
    caveat = " (plan placement is approximate)" if placement == "poor" else ""

    # 1. plot area vs the authority's layout plan
    official = rec.get("prescribed_plot_area_m2")
    drawn = model.plot_area_sqm
    if drawn is None and model.plot_polygon:
        drawn = Polygon(model.plot_polygon).area
    if official is None:
        out.append(_status_finding("garuda.plot_area_vs_layout_plan", "Layout plan gives no area for this plot"))
    elif drawn is None:
        out.append(Finding(rule_id="garuda.plot_area_vs_layout_plan", status="unknown", severity="minor",
                           title=f"Plot area not on the drawing; layout plan says {official:.1f} m²",
                           citation=cit, required=round(official, 1)))
    else:
        diff = abs(drawn - official) / official
        src = "category size" if rec.get("prescribed_area_source") == "nominal-category" else "traced plan geometry"
        if diff <= AREA_OK:
            out.append(Finding(rule_id="garuda.plot_area_vs_layout_plan", status="pass", severity="minor",
                               title=f"Plot area matches the layout plan ({src}) within {diff:.1%}",
                               citation=cit, observed=round(drawn, 1), required=round(official, 1)))
        else:
            major = diff > AREA_REVIEW
            out.append(Finding(rule_id="garuda.plot_area_vs_layout_plan", status="ambiguity",
                               severity="major" if major else "minor",
                               title=(f"Plot area on the drawing differs from the authority's layout plan by {diff:.0%} "
                                      f"({src}){caveat} - confirm the plot size before submission"),
                               citation=cit, observed=round(drawn, 1), required=round(official, 1),
                               ambiguity_class="instrument_conflict" if major else "extraction"))

    # 2. zoning line vs the plan's marked buildable zone (Chandigarh zoning frames)
    zone = rec.get("buildable_zone")
    if zone and zone.get("area_m2"):
        if model.zoned_area:
            za = Polygon(model.zoned_area).area
            d = abs(za - zone["area_m2"]) / zone["area_m2"]
            out.append(Finding(rule_id="garuda.zoned_area_vs_zoning_plan", status="pass" if d <= ZONE_OK else "ambiguity",
                               severity="minor" if d <= 0.25 else "major",
                               title=(f"Zoning line encloses {za:.1f} m²; the zoning plan's buildable box is {zone['area_m2']:.1f} m²"
                                      + ("" if d <= ZONE_OK else f" ({d:.0%} apart){caveat}")),
                               citation=cit, observed=round(za, 1), required=zone["area_m2"],
                               ambiguity_class=None if d <= ZONE_OK else "extraction"))
        else:
            out.append(Finding(rule_id="garuda.zoned_area_vs_zoning_plan", status="advisory", severity="minor",
                               title=(f"The zoning plan marks a buildable box of {zone['area_m2']:.1f} m² "
                                      f"({zone['width']:.1f} m x {zone['depth']:.1f} m) for this plot; the drawing has no zoning line"),
                               citation=cit, required=zone["area_m2"]))

    # 3. what is on the site today (context, not a check on the proposal)
    cov = rec.get("detected_covered_area_m2")
    if cov:
        storeys = rec.get("estimated_storeys")
        out.append(Finding(rule_id="garuda.existing_structure", status="advisory", severity="minor",
                           title=(f"Satellite footprint on this plot today: {cov:.0f} m²"
                                  + (f", about {storeys} storey{'' if storeys == 1 else 's'} (2023)" if storeys else "")
                                  + " - existing construction to account for"),
                           citation=Citation(doc="google_open_buildings_v3", clause="building footprints + 2.5D temporal heights",
                                             version="V3 / 2023 layer", url=OPEN_BUILDINGS_URL, status="not_stated"),
                           observed=round(cov, 1)))
    return out


def summary(result: dict[str, Any]) -> dict[str, Any]:
    """Curated context for the API response, the report and the web panel (no free text from Garuda's
    rule notes, so nothing can smuggle banned wording into a report)."""
    out = {"status": result["status"], "message": result["message"], "garuda_url": GARUDA_URL}
    rec = result.get("record")
    if not rec:
        return out
    plan = rec.get("plan") or {}
    loc = rec.get("location") or {}
    out.update({
        "plot_id": rec.get("plot_id"), "city": rec.get("city"), "sector": rec.get("sector"), "plot_no": rec.get("plot_no"),
        "category": rec.get("category"), "official_area_m2": rec.get("prescribed_plot_area_m2"),
        "official_area_source": rec.get("prescribed_area_source"), "plot_dims_m": rec.get("plot_dims_m"),
        "buildable_zone": rec.get("buildable_zone"), "covered_area_m2": rec.get("detected_covered_area_m2"),
        "coverage_pct": rec.get("coverage_pct"), "estimated_storeys": rec.get("estimated_storeys"),
        "history": rec.get("history") or [], "placement_quality": plan.get("placement_quality"),
        "resolved_as": (rec.get("match") or {}).get("resolved_as"),
        "plan_url": _safe_url(rec.get("plan_source_url")),
        "atlas_url": f"{GARUDA_URL}{rec['atlas_url']}" if rec.get("atlas_url") else None,
        "street_view_url": loc.get("street_view"), "lat": loc.get("lat"), "lon": loc.get("lon"),
    })
    return out
