"""Step 2a - download layout / zoning plans into data/layouts/.

GMADA: scrape the 'Layout/Zoning Plans' table (node/5678): one row per location,
columns Layout Plan / Zoning Plan / Commercial Pockets.
Chandigarh: the UT Department of Urban Planning site; URLs are tried from a
configurable list (CHD_PLAN_URLS in data/layouts/chandigarh_sources.txt, one URL
per line, optionally `Sector N | url`). TLS verification is never disabled.

Every file is recorded in data/layouts/manifest.json (location, kind, source, sha1).
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import re
import subprocess
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit


from . import config as C

log = logging.getLogger(__name__)

GMADA_PAGE = "https://gmada.gov.in/node/5678/"
CHD_PAGE = "https://chandigarh.gov.in/zoning-plans"
MANIFEST = C.LAYOUTS / "manifest.json"
UA = {"User-Agent": "Mozilla/5.0 (Garuda research tool; contact: project owner)"}


def _slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_").lower()[:60]


def parse_gmada_table(page_html: str) -> list[dict]:
    rows = re.findall(r"<tr.*?</tr>", page_html, flags=re.S)
    out = []
    kinds = ["layout", "zoning", "commercial"]
    for r in rows[1:]:
        cells = re.findall(r"<td.*?</td>", r, flags=re.S)
        if len(cells) < 4:
            continue
        loc = html.unescape(re.sub(r"<[^>]+>", "", cells[0])).strip()
        loc = re.sub(r"\s+", " ", loc)
        for kind, cell in zip(kinds, cells[1:4]):
            for href in re.findall(r'href="([^"]+\.pdf)"', cell, flags=re.I):
                out.append(dict(city="mohali", location=loc, kind=kind,
                                url=urljoin(GMADA_PAGE, html.unescape(href))))
    return out


def parse_chandigarh_table(page_html: str) -> list[dict]:
    """chandigarh.gov.in/zoning-plans: Sector | Residential plans | Commercial & institutional plans."""
    out = []
    for r in re.findall(r"<tr.*?</tr>", page_html, flags=re.S)[1:]:
        cells = re.findall(r"<td.*?</td>", r, flags=re.S)
        if len(cells) < 3:
            continue
        sector = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", cells[0]))).strip()
        for kind, cell in zip(("zoning_residential", "zoning_commercial"), cells[1:3]):
            for href, text in re.findall(r'<a[^>]+href="([^"]+\.(?:pdf|dwg|dxf))"[^>]*>(.*?)</a>', cell, flags=re.S | re.I):
                label = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", text))).strip()
                out.append(dict(city="chandigarh", location=f"{sector} - {label}" if label.lower() != sector.lower() else sector,
                                kind=kind, url=urljoin(CHD_PAGE, html.unescape(href))))
    return out


def _curl(url: str, dest: Path | None = None, timeout: int = 180) -> bytes | None:
    """Fetch via the system curl (Windows schannel). Python's OpenSSL rejects these
    government servers (legacy renegotiation / missing intermediate cert), whereas
    curl validates them properly - so verification stays ON, nothing is bypassed."""
    safe = urlsplit(url)._replace(path=quote(urlsplit(url).path, safe="/%()")).geturl()
    cmd = ["curl", "-sSL", "--fail", "-m", str(timeout), "-A", UA["User-Agent"], safe]
    if dest is not None:
        cmd += ["-o", str(dest)]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=timeout + 10)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("curl failed %s: %s", url, e)
        return None
    if p.returncode != 0:
        log.warning("curl %s -> exit %s %s", url, p.returncode, p.stderr.decode(errors="ignore")[:150])
        return None
    return p.stdout if dest is None else b"ok"


def _download(url: str, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 1000:
        return True
    ok = _curl(url, dest) is not None
    if ok and dest.stat().st_size < 1000:
        dest.unlink()
        return False
    return ok


def chandigarh_sources() -> list[dict]:
    """User-maintainable list of Chandigarh plan URLs (see module docstring)."""
    f = C.LAYOUTS / "chandigarh_sources.txt"
    out = []
    if f.exists():
        for line in f.read_text(encoding="utf8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            loc, _, url = line.rpartition("|")
            out.append(dict(city="chandigarh", location=loc.strip() or Path(urlsplit(url.strip()).path).stem,
                            kind="layout", url=url.strip()))
    return out


def run(force: bool = False) -> list[dict]:
    items = []
    body = _curl(GMADA_PAGE, timeout=60)
    if body:
        items += parse_gmada_table(body.decode("utf8", "ignore"))
    else:
        log.error("GMADA page unavailable")
    body = _curl(CHD_PAGE, timeout=60)
    if body:
        items += parse_chandigarh_table(body.decode("utf8", "ignore"))
    else:
        log.error("Chandigarh zoning page unavailable")
    items += chandigarh_sources()
    manifest = []
    for it in items:
        ext = Path(urlsplit(it["url"]).path).suffix.lower() or ".pdf"
        d = C.LAYOUTS / it["city"]
        d.mkdir(exist_ok=True)
        fn = f"{_slug(it['location'])}__{it['kind']}__{hashlib.sha1(it['url'].encode()).hexdigest()[:6]}{ext}"
        dest = d / fn
        ok = _download(it["url"], dest)
        if ok:
            it["file"] = str(dest.relative_to(C.ROOT)).replace("\\", "/")
            it["sha1"] = hashlib.sha1(dest.read_bytes()).hexdigest()
            manifest.append(it)
    MANIFEST.write_text(json.dumps(manifest, indent=1), encoding="utf8")
    log.info("layouts: %d files in manifest", len(manifest))
    return manifest
