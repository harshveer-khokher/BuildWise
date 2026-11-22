"""Unit tests for the parts that do not need network or the large data files."""
import json
import os
import sys
from pathlib import Path

import numpy as np
import pytest

os.environ["GARUDA_NO_APP"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from shapely.geometry import Polygon, box  # noqa: E402

from garuda import analysis, rules  # noqa: E402
from garuda.plans import georef, textparse  # noqa: E402
from garuda.plans.model import MARLA_M2, SQYD  # noqa: E402


# ----------------------------------------------------------------------------- text parsing
def test_expand_ranges():
    assert textparse.expand_ranges("2330-2333, 3132, 3365-3366") == {2330, 2331, 2332, 2333, 3132, 3365, 3366}


@pytest.mark.parametrize("txt,name", [("5 MARLA", "5 marla"), ('7½" MARLA', "7.5 marla"), ('712" MARLA', "7.5 marla"),
                                      ("ONE KANAL", "1 kanal"), ("TWO KANAL", "2 kanal")])
def test_size_names(txt, name):
    assert textparse.parse_size_name(txt) == name


def test_category_table_columns_not_aligned_with_headers():
    # mirrors Sub-Sector 23-D: house numbers start left of the HOUSE header
    W = [(1954, 336, 1996, 343, "CATEGORY"), (2022, 336, 2048, 343, "HOUSE"), (2050, 336, 2063, 343, "NO."),
         (2080, 335, 2103, 342, "WIDTH"),
         (1955, 373, 1959, 380, "5"), (1961, 373, 1986, 380, "MARLA"), (2000, 373, 2035, 380, "3464-3466"),
         (1954, 389, 1967, 398, '712"'), (1969, 390, 1994, 397, "MARLA"), (2000, 387, 2037, 394, "2330-2331,"),
         (1955, 410, 1975, 417, "ONE"), (1977, 410, 2000, 417, "KANAL"), (2001, 410, 2036, 417, "2377-2378")]
    cat = textparse.parse_category_table(W)
    assert cat[3464] == "5 marla" and cat[3466] == "5 marla"
    assert cat[2330] == "7.5 marla" and cat[2377] == "1 kanal"


def test_scale_statement():
    assert textparse.parse_scale("SCALE :- 80 FEET TO AN INCH") == 80
    assert textparse.parse_scale("SCALE :­ 8 0    F E E T   T O   A N   I N C H") == 80


# ----------------------------------------------------------------------------- rules
def test_mohali_coverage_matches_punjab_2021_table():
    r = rules.RULES
    # Table 3(A)(1) row 2: 0.65 x (A-150) + 105 for 150-250 m2 ; 0.40 x (A-450) + 280 above 450
    assert rules.applicable(r, "mohali", None, 200.0)["max_covered_m2"] == pytest.approx(0.65 * 50 + 105)
    assert rules.applicable(r, "mohali", None, 500.0)["max_covered_m2"] == pytest.approx(0.40 * 50 + 280)
    assert rules.applicable(r, "mohali", None, 90.0)["max_covered_m2"] == pytest.approx(63.0)
    assert rules.applicable(r, "mohali", None, 300.0)["max_height_m"] == 11.0


def test_mohali_bands_are_continuous():
    r = rules.RULES
    for a in (100, 150, 250, 350, 450):
        lo = rules.applicable(r, "mohali", None, a - 1e-6)["max_covered_m2"]
        hi = rules.applicable(r, "mohali", None, a + 1e-6)["max_covered_m2"]
        assert abs(lo - hi) < 0.01, a


def test_chandigarh_categories():
    r = rules.RULES
    m = rules.applicable(r, "chandigarh", "5 marla", 5 * MARLA_M2)
    assert m["max_coverage_pct"] == pytest.approx(70.0) and m["max_storeys"] == 3
    k = rules.applicable(r, "chandigarh", "1 kanal", 20 * MARLA_M2)
    assert k["max_coverage_pct"] == pytest.approx(50.0)
    big = rules.applicable(r, "chandigarh", "2 kanal", 1000 * SQYD)
    # sliding scale: 250*0.5 + 250*0.33 + 500*0.25 sq yd
    assert big["max_covered_m2"] == pytest.approx((125 + 82.5 + 125) * SQYD)


@pytest.mark.skipif(not (Path(__file__).resolve().parents[1] / "data/bylaws/mohali_punjab_building_rules_2021.pdf").exists(),
                    reason="bylaw PDFs not downloaded")
def test_rule_quotes_found_in_sources():
    rules.build()
    r = rules.load()
    assert r["mohali"]["residential_plot"]["verified"]
    assert r["chandigarh"]["categories"]["marla"]["verified"]


# ----------------------------------------------------------------------------- georeferencing
def test_control_points_recover_affine():
    true = georef.Fit(0.47, np.radians(37.0), 668000.0, 3401900.0, aspect=1.08, shear=0.04)
    pts = np.array([[0, 0], [500, -40], [80, -600], [900, -700], [400, -300]], float)
    utm = true.apply_xy(pts)
    from pyproj import Transformer
    ll = Transformer.from_crs("EPSG:32643", "EPSG:4326", always_xy=True)
    pairs = [{"plan": list(p), "lonlat": list(ll.transform(*u))} for p, u in zip(pts, utm)]
    f = georef.fit_from_control_points(pairs)
    assert np.allclose(f.apply_xy(pts), utm, atol=0.05)
    assert f.scale == pytest.approx(0.47, rel=1e-3) and f.aspect == pytest.approx(1.08, rel=1e-3)


def test_orientation_peaks_mod90():
    ang = np.array([10.0, 100.0, 190.0, 280.0, 55.0])
    w = np.array([5, 5, 5, 5, 1.0])
    assert abs(georef._peaks_mod90(ang, w, k=1)[0] - 10) <= 1


# ----------------------------------------------------------------------------- CAD path
def test_dxf_plot_extraction(tmp_path):
    ezdxf = pytest.importorskip("ezdxf")
    from garuda.plans import cad
    doc = ezdxf.new()
    doc.header["$INSUNITS"] = 6  # metres
    msp = doc.modelspace()
    n = 1
    for row in range(2):
        for col in range(12):
            x0, y0 = col * 8.0, row * 20.0
            msp.add_lwpolyline([(x0, y0), (x0 + 8, y0), (x0 + 8, y0 + 18), (x0, y0 + 18)], close=True, dxfattribs={"layer": "PLOTS"})
            msp.add_text(str(100 + n), dxfattribs={"layer": "NUM", "height": 1.5, "insert": (x0 + 2.5, y0 + 8)})
            n += 1
    f = tmp_path / "toy.dxf"
    doc.saveas(f)
    plan = cad.extract(str(f), "toy", "mohali", "999")
    assert len(plan.plots) == 24
    assert plan.scale_candidates[0][1] == "cad-units" and plan.scale_candidates[0][0] == 1.0
    assert {p.label for p in plan.plots} == {str(100 + i) for i in range(1, 25)}


# ----------------------------------------------------------------------------- join + flags
def test_join_splits_row_houses_and_attributes_outside():
    import geopandas as gpd
    plots = gpd.GeoDataFrame({"plot_id": ["a", "b"]}, geometry=[box(0, 0, 10, 20), box(10, 0, 20, 20)], crs="EPSG:32643")
    # one merged footprint across both plots, spilling 2 m beyond the front line of plot b
    merged = box(2, 2, 18, 18).union(box(12, -2, 18, 2))
    blds = gpd.GeoDataFrame({"bld_id": [0]}, geometry=[merged], crs="EPSG:32643")
    pieces, outside = analysis.join(plots, blds)
    areas = pieces.groupby("pi").piece_m2.sum().to_dict()
    assert areas[0] == pytest.approx(8 * 16)            # split along the plot line
    assert areas[1] == pytest.approx(8 * 16 + 6 * 2)
    assert outside.outside_m2.sum() == pytest.approx(6 * 2)   # 6 x 2 m beyond the plot line
    assert int(outside.pi.iloc[0]) == 1                        # attributed to the plot holding most of it


def _metrics(**kw):
    m = dict(covered_area_m2=100.0, max_covered_m2=100.0, coverage_pct_of_prescribed=70.0, bld_perimeter_m=40.0,
             outside_plot_beyond_tol_m2=0.0, encroach_road_m2=0.0, encroach_green_m2=0.0, encroach_other_m2=0.0,
             height_median_m=9.0, est_storeys=3, has_zone=False, setback_front_m=3.0)
    m.update(kw)
    return m


RULE = {"rule_id": "T", "evaluate_coverage": True, "max_covered_m2": 100.0, "max_coverage_pct": 70.0, "projection_m": 0.91,
        "max_height_m": 11.0, "max_storeys": 3, "confidence": "documented",
        "setbacks": {"front_m": 2.44, "confidence": "assumed"}}


def test_coverage_flag_levels_and_tolerance():
    lv = lambda cov: {f["check"]: f["level"] for f in analysis.flag_plot(_metrics(covered_area_m2=cov), RULE, "good")}["coverage"]
    # tolerance = 0.25 * 0.91 m * 40 m perimeter + 5 % of 100 m2 = 14.1 m2 ; high above tol + 15 m2
    assert lv(100) == "within limits"
    assert lv(112) == "within limits"
    assert lv(118) == "possible"
    assert lv(140) == "high"


def test_flags_capped_for_poor_placement_and_assumed_rules():
    fl = {f["check"]: f for f in analysis.flag_plot(_metrics(covered_area_m2=160, outside_plot_beyond_tol_m2=40), RULE, "poor")}
    assert fl["coverage"]["level"] == "possible" and fl["encroachment"]["level"] == "possible"
    fl = {f["check"]: f for f in analysis.flag_plot(_metrics(setback_front_m=0.0), RULE, "good")}
    assert fl["setbacks"]["level"] == "possible"   # assumed setback values never give "high"
    assert fl["coverage"]["rule_id"] == "T" and fl["coverage"]["permitted"] == 100.0


def test_height_flag_uses_mumty_allowance():
    lv = lambda h, s: {f["check"]: f["level"] for f in analysis.flag_plot(_metrics(height_median_m=h, est_storeys=s), RULE, "good")}["height"]
    assert lv(11.5, 3) == "within limits"
    assert lv(13.0, 4) == "possible"
    assert lv(16.5, 5) == "high"


# ----------------------------------------------------------------------------- API
def test_api_lookup(tmp_path):
    import geopandas as gpd
    from fastapi.testclient import TestClient
    from garuda import api
    from pyproj import Transformer
    x, y = Transformer.from_crs("EPSG:4326", "EPSG:32643", always_xy=True).transform(76.7662, 30.7399)
    fl = [{"check": "coverage", "level": "high", "rule_id": "T", "measured": 120, "permitted": 88, "unit": "m2"}]
    g = gpd.GeoDataFrame([{
        "plot_id": "CHD-23D-3400-abc", "city": "chandigarh", "sector": "23D", "plot_no": "3400", "category": "7.5 marla",
        "use": "residential", "prescribed_area_m2": 189.7, "prescribed_area_source": "nominal-category", "plan_area_m2": 180.0,
        "covered_area_m2": 150.0, "coverage_pct_of_prescribed": 79.1, "permitted_coverage_pct": 70.0, "max_covered_m2": 132.8,
        "outside_zone_m2": 5.0, "outside_plot_m2": 0.0, "n_structures": 1, "setback_front_m": 1.0, "setback_rear_m": 0.5,
        "setback_side_min_m": 0.0, "height_median_m": 9.6, "est_storeys": 3, "permitted_storeys": 3, "flags": json.dumps(fl),
        "flag_overall": "high", "rule": json.dumps({"rule_id": "T"}), "plan_id": "p", "plan_kind": "vector_pdf",
        "georef_quality": "good", "georef_method": "sweep"}], geometry=[box(x - 6, y - 10, x + 6, y + 10)], crs="EPSG:32643")
    p = tmp_path / "m.parquet"
    g.to_parquet(p)
    c = TestClient(api.create_app(p))
    r = c.get("/lookup", params={"lat": 30.7399, "lon": 76.7662})
    assert r.status_code == 200
    j = r.json()
    assert j["plot_id"] == "CHD-23D-3400-abc" and j["estimated_storeys"] == 3 and j["flags"][0]["level"] == "high"
    assert j["prescribed_plot_area_m2"] == 189.7 and j["coverage_pct"] == 79.1 and "street_view" in j["location"]
    assert c.get("/lookup", params={"lat": 30.7400, "lon": 76.7662}).json()["match"].startswith("nearest")
    assert c.get("/lookup", params={"lat": 30.80, "lon": 76.80}).status_code == 404


# ----------------------------------------------------------------------------- block registration
def test_block_registration_recovers_offset():
    from garuda import refine
    # a row of 10 plots 8 x 20 m; row houses built to (almost) the full plot depth, 0.6 m gaps between houses
    plots = [box(i * 8, 0, i * 8 + 8, 20) for i in range(10)]
    houses = [box(i * 8 + 0.3, 0.3, i * 8 + 7.7, 19.7) for i in range(10)]
    true = np.array([3.0, -4.5])
    shifted = [shapely_translate(p, -true[0], -true[1]) for p in plots]   # plan fit is off by -true
    dx, dy, base, best = refine.register_block(np.array(shifted, dtype=object), np.array(houses, dtype=object))
    assert abs(dx - true[0]) <= 0.5 and abs(dy - true[1]) <= 0.5
    assert best > base


def test_block_registration_keeps_smallest_shift_when_depth_is_unconstrained():
    from garuda import refine
    # houses with a 5 m front setback fit anywhere within that slack: the distance penalty keeps the depth
    plots = [box(i * 8, 0, i * 8 + 8, 20) for i in range(10)]
    houses = [box(i * 8 + 0.3, 5, i * 8 + 7.7, 19.7) for i in range(10)]
    shifted = [shapely_translate(p, -3.0, 2.0) for p in plots]
    dx, dy, _, _ = refine.register_block(np.array(shifted, dtype=object), np.array(houses, dtype=object))
    assert abs(dx - 3.0) <= 0.5 and abs(dy) <= 0.5


def shapely_translate(g, dx, dy):
    from shapely import affinity
    return affinity.translate(g, dx, dy)


# ----------------------------------------------------------------------------- atlas
def test_gini_and_lorenz():
    from garuda.atlas import analyses as AN
    assert AN.gini([5, 5, 5, 5]) == pytest.approx(0.0)
    assert AN.gini([0, 0, 0, 10]) == pytest.approx(0.75)
    L = AN.lorenz([1, 1, 1, 1])
    assert L[0] == [0.0, 0.0] and L[-1][1] == pytest.approx(1.0) and L[10][1] == pytest.approx(0.5)


def test_floor_added_needs_a_sustained_gain():
    import pandas as pd
    from garuda.atlas import analyses as AN
    yrs = AN.YEARS
    rows = []
    series = {"steady": [6] * 8,
              "grew_2020": [6, 6, 6, 6, 9.5, 9.4, 9.8, 9.6],
              "blip_2018": [6, 6, 9.0, 6, 6, 6, 6, 6]}      # one noisy year must not count
    for pid, hs in series.items():
        for y, h in zip(yrs, hs):
            rows.append({"plot_id": pid, "year": y, "height_m": h, "built_frac": 0.6})
    ev = AN.plot_events(pd.DataFrame(rows))
    assert np.isnan(ev.loc["steady", "floor_added_year"])
    assert ev.loc["grew_2020", "floor_added_year"] == 2020
    assert np.isnan(ev.loc["blip_2018", "floor_added_year"])


def test_collector_rates_and_phase_map():
    from garuda.atlas import rates
    assert rates.rate_per_sqyd("chandigarh", "33A")[0] == 147_600
    assert rates.rate_per_sqyd("chandigarh", "8C")[0] == 178_600
    assert rates.rate_per_sqyd("chandigarh", "40B")[0] == 128_200
    assert rates.rate_per_sqyd("mohali", "65")[0] == 55_000
    assert rates.rate_per_sqyd("mohali", "95")[0] == 36_000
    assert rates.MOHALI_PHASE_TO_SECTOR["4"] == "59" and rates.MOHALI_PHASE_TO_SECTOR["3B1"] == "60"


# ----------------------------------------------------------------------------- BuildWise integration: addresses + /plot
@pytest.mark.parametrize("raw,city,key", [
    ("Sector-40B", None, "40B"), ("SECTOR 33 A", None, "33A"), ("sec.70", None, "70"),
    ("Phase-4", "mohali", "59"), ("phase-3b1", "mohali", "60"), ("Phase - 11", "mohali", "65"),
])
def test_title_block_sectors(raw, city, key):
    from garuda.address import normalise_sector
    c, k, _ = normalise_sector(raw)
    assert k == key and (city is None or c == city)


def test_plot_numbers_and_sub_sector_matching():
    from garuda.address import normalise_plot_no, sector_matches
    assert normalise_plot_no("-1488") == "1488" and normalise_plot_no("Plot No. 769,") == "769"
    assert sector_matches("40B", "40") and sector_matches("40B", "40B") and not sector_matches("40B", "40A")
    assert not sector_matches("4A", "40")


def test_api_plot_by_address(tmp_path):
    import geopandas as gpd
    from fastapi.testclient import TestClient
    from garuda import api
    g = gpd.GeoDataFrame([{
        "plot_id": "CHD-23D-3400-x", "city": "chandigarh", "sector": "23D", "plot_no": "3400", "category": "7.5 marla",
        "use": "residential", "prescribed_area_m2": 189.7, "plan_area_m2": 180.0, "flags": "[]", "rule": "{}",
        "plan_id": "p", "georef_quality": "good", "flag_overall": "within limits"}],
        geometry=[box(668000, 3401000, 668008, 3401023)], crs="EPSG:32643")
    p = tmp_path / "m.parquet"
    g.to_parquet(p)
    c = TestClient(api.create_app(p))
    r = c.get("/plot", params={"sector": "Sector-23D", "plot_no": "-3400"})
    assert r.status_code == 200
    j = r.json()
    assert j["plot_id"] == "CHD-23D-3400-x" and j["plot_dims_m"] == {"width": 8.0, "depth": 23.0}
    assert c.get("/plot", params={"sector": "Sector 23", "plot_no": "3400"}).status_code == 200   # no sub-sector letter
    assert c.get("/plot", params={"sector": "Phase-4", "plot_no": "3400"}).status_code == 404
    assert c.get("/plot/CHD-23D-3400-x").json()["atlas_url"].endswith("CHD-23D-3400-x")
