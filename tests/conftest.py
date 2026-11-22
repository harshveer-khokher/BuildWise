"""Keep the suite hermetic with respect to Garuda (packages.gis.garuda).

/checks/run and the report routes call the Garuda service for the layout-plan cross-check. Unless a test is
marked `garuda_live` (tests/test_garuda.py, which starts its own in-process fake Garuda), the lookup is
stubbed to "unavailable" so results never depend on whether a Garuda server happens to run on this machine.
"""
import pytest


def pytest_configure(config):
    config.addinivalue_line("markers", "garuda_live: talk to a (fake, in-process) Garuda HTTP server")


@pytest.fixture(autouse=True)
def _no_live_garuda(request, monkeypatch):
    if request.node.get_closest_marker("garuda_live"):
        yield
        return
    from packages.gis import garuda

    monkeypatch.setattr(garuda, "lookup", lambda model, base_url=None, timeout=None: {
        "status": "unavailable", "message": "Garuda stubbed out in tests", "record": None})
    yield
