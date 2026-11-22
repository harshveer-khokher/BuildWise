"""Garuda integration (packages.gis.garuda): layout-plan cross-check findings, citations, unknown-not-pass,
no sanction language, and the /checks/run + report wiring. Uses a real HTTP round trip to an in-process fake
Garuda so the actual urllib client code is exercised."""
from __future__ import annotations

import json
import pathlib
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

import pytest
from fastapi.testclient import TestClient

from packages.gis import garuda
from packages.schema import BuildingModel

pytestmark = pytest.mark.garuda_live
STUB_DIR = pathlib.Path(__file__).resolve().parents[1] / "packages" / "cases" / "stubs"

RECORD = {
    "plot_id": "MOH-70-S01-abc123", "city": "mohali", "sector": "70", "plot_no": "S01", "category": "300 sq yd",
    "prescribed_plot_area_m2": 250.8, "prescribed_area_source": "nominal-category",
    "detected_covered_area_m2": 140.0, "coverage_pct": 55.8, "estimated_storeys": 2,
    "plan": {"plan_id": "sector_70__layout__abc123", "placement_quality": "good"},
    "plot_dims_m": {"width": 12.2, "depth": 20.6},
    "buildable_zone": {"area_m2": 180.0, "width": 10.0, "depth": 18.0, "share_of_plot": 0.72, "source": "zoning-frame"},
    "history": [{"year": 2016, "built_m2": 120, "built_share": 0.48, "height_m": 6.5, "storeys": 2}],
    "plan_source_url": "https://gmada.gov.in/sites/default/files/inline-images/870150632.pdf",
    "atlas_url": "/atlas/?plot=MOH-70-S01-abc123",
    "location": {"lat": 30.70, "lon": 76.71, "street_view": "https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=30.7,76.71"},
    "match": {"resolved_as": "sector as written", "candidates": []},
}


class _Fake(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        q = parse_qs(urlparse(self.path).query)
        if urlparse(self.path).path == "/plot" and q.get("plot_no") == ["S01"]:
            body, code = json.dumps(RECORD).encode(), 200
        else:
            body, code = json.dumps({"detail": "No traced plot"}).encode(), 404
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # silence
        pass


@pytest.fixture(scope="module")
def fake_garuda():
    srv = HTTPServer(("127.0.0.1", 0), _Fake)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
def stub():
    return BuildingModel.model_validate(json.loads((STUB_DIR / "s01_clean_250.model.json").read_text(encoding="utf-8")))


def _clean(obj):
    text = json.dumps(obj, default=str).lower()
    assert "approved" not in text and "compliant" not in text


def test_found_plot_gives_cited_findings(fake_garuda, stub):
    res = garuda.lookup(stub, base_url=fake_garuda)
    assert res["status"] == "found"
    fs = garuda.findings(stub, res)
    by = {f.rule_id: f for f in fs}
    area = by["garuda.plot_area_vs_layout_plan"]
    assert area.status == "pass"                         # 250.0 vs 250.8 is within 5 %
    assert area.observed == 250.0 and area.required == 250.8
    assert area.citation.doc == "layout_plan:sector_70__layout__abc123" and area.citation.url
    assert "garuda.existing_structure" in by and by["garuda.existing_structure"].status == "advisory"
    assert all(f.citation for f in fs)
    _clean([f.model_dump() for f in fs])


def test_area_mismatch_is_an_ambiguity_never_a_violation(fake_garuda, stub):
    stub.plot_area_sqm = 200.0                          # 20 % smaller than the layout plan
    f = next(x for x in garuda.findings(stub, garuda.lookup(stub, base_url=fake_garuda)) if x.rule_id == "garuda.plot_area_vs_layout_plan")
    assert f.status == "ambiguity" and f.severity == "major" and f.ambiguity_class == "instrument_conflict"


def test_zone_without_zoning_line_is_advisory(fake_garuda, stub):
    stub.zoned_area = None
    fs = garuda.findings(stub, garuda.lookup(stub, base_url=fake_garuda))
    z = next(f for f in fs if f.rule_id == "garuda.zoned_area_vs_zoning_plan")
    assert z.status == "advisory" and z.required == 180.0


@pytest.mark.parametrize("change,expected", [
    (lambda m: setattr(m.jurisdiction, "plot_no", None), "no_address"),
    (lambda m: setattr(m.jurisdiction, "plot_no", "999"), "not_found"),
])
def test_missing_or_unknown_plot_is_unknown_not_pass(fake_garuda, stub, change, expected):
    change(stub)
    res = garuda.lookup(stub, base_url=fake_garuda)
    assert res["status"] == expected
    fs = garuda.findings(stub, res)
    assert len(fs) == 1 and fs[0].status == "unknown" and fs[0].citation


def test_unreachable_garuda_is_unknown(stub):
    res = garuda.lookup(stub, base_url="http://127.0.0.1:1", timeout=1)
    assert res["status"] == "unavailable"
    assert garuda.findings(stub, res)[0].status == "unknown"


def test_banned_word_urls_are_dropped():
    assert garuda._safe_url("https://gmada.gov.in/Approved Zoning it city.pdf") is None
    assert garuda._safe_url("https://gmada.gov.in/x.pdf")


def test_checks_run_and_report_include_garuda(fake_garuda, stub, monkeypatch):
    monkeypatch.setattr(garuda, "GARUDA_URL", fake_garuda)
    from packages.api.main import app
    c = TestClient(app)
    r = c.post("/checks/run", json={"model": stub.model_dump(mode="json")})
    assert r.status_code == 200
    j = r.json()
    assert j["garuda"]["status"] == "found" and j["garuda"]["official_area_m2"] == 250.8
    assert any(f["rule_id"].startswith("garuda.") for f in j["findings"])
    _clean(j)
    h = c.post("/report/html", json={"model": stub.model_dump(mode="json"), "findings": j["findings"], "garuda": j["garuda"]})
    assert h.status_code == 200 and "Site context" in h.text and "MOH-70-S01-abc123" in h.text
    md = c.post("/report/markdown", json={"model": stub.model_dump(mode="json"), "findings": j["findings"], "garuda": j["garuda"]})
    assert "Site context (Garuda" in md.text
    pdf = c.post("/report/pdf", json={"model": stub.model_dump(mode="json"), "findings": j["findings"], "garuda": j["garuda"]})
    assert pdf.status_code == 200 and pdf.content[:4] == b"%PDF"
