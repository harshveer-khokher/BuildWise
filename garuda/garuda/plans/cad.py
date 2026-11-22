"""CAD plans: DXF via ezdxf; DWG converted to DXF with ODA File Converter or LibreDWG (dwg2dxf) first.

Entities in model space (LINE, LWPOLYLINE, POLYLINE, ARC, CIRCLE, SPLINE, block INSERTs exploded) become
segments whose 'style' is the layer (+ lineweight), and TEXT/MTEXT become text lines - the same inputs the
vector-PDF extractor uses, so plot detection, features and georeferencing are shared. Drawing units come
from $INSUNITS; when known they give an exact scale candidate.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path

import numpy as np

from .. import config as C
from .model import Plan

log = logging.getLogger(__name__)
UNIT_M = {1: 0.0254, 2: 0.3048, 4: 0.001, 5: 0.01, 6: 1.0, 14: 0.1, 21: 0.3048006096}  # $INSUNITS -> metres


def dwg_to_dxf(path: Path) -> Path:
    """Convert DWG -> DXF (cached). Tries ODA File Converter, then LibreDWG dwg2dxf."""
    out_dir = C.INTERIM / "dwg2dxf"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (path.stem + ".dxf")
    if out.exists():
        return out
    oda = C.ODA_CONVERTER_PATH or shutil.which("ODAFileConverter")
    if oda:
        tmp_in = out_dir / "_in"
        tmp_in.mkdir(exist_ok=True)
        shutil.copy(path, tmp_in / path.name)
        subprocess.run([oda, str(tmp_in), str(out_dir), "ACAD2018", "DXF", "0", "1", path.name], check=False, timeout=600)
        if out.exists():
            return out
    d2d = C.DWG2DXF_PATH or shutil.which("dwg2dxf")
    if d2d:
        subprocess.run([d2d, "-y", "-o", str(out), str(path)], check=False, timeout=600)
        if out.exists():
            return out
    raise RuntimeError("DWG conversion needs ODA File Converter (ODA_CONVERTER_PATH) or LibreDWG dwg2dxf (DWG2DXF_PATH)")


class CadPage:
    """Page-like view of a DXF model space for vector.extract_from (y already points up)."""

    def __init__(self, dxf_path: Path):
        import ezdxf
        doc = ezdxf.readfile(str(dxf_path))
        self.unit_m = UNIT_M.get(int(doc.header.get("$INSUNITS", 0)), None)
        msp = doc.modelspace()
        segs, styles, sid = [], [], {}
        self.lines, self.words = [], []

        def add_pts(pts, key):
            k = sid.setdefault(key, len(sid))
            for a, b in zip(pts[:-1], pts[1:]):
                if a != b:
                    segs.append((a[0], a[1], b[0], b[1]))
                    styles.append(k)

        def handle(e, depth=0):
            t = e.dxftype()
            key = (e.dxf.get("layer", "0"), int(e.dxf.get("lineweight", -1)))
            if t == "LINE":
                add_pts([tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]], key)
            elif t in ("LWPOLYLINE", "POLYLINE", "ARC", "CIRCLE", "SPLINE", "ELLIPSE"):
                try:
                    from ezdxf import path as dpath
                    p = dpath.make_path(e)
                    add_pts([tuple(v)[:2] for v in p.flattening(0.05)], key)
                except Exception:  # noqa: BLE001
                    pass
            elif t in ("TEXT", "MTEXT", "ATTRIB"):
                txt = e.plain_text() if t == "MTEXT" else e.dxf.get("text", "")
                txt = (txt or "").strip()
                if txt:
                    x, y = tuple(e.dxf.insert)[:2]
                    h = float((e.dxf.get("char_height", 1.0) if t == "MTEXT" else e.dxf.get("height", 1.0)) or 1.0)
                    w = max(len(txt) * 0.6 * h, h)
                    bb = (x, y, x + w, y + h)
                    self.lines.append((txt, x + w / 2, y + h / 2, bb, h))
                    self.words.append((x, -(y + h), x + w, -y, txt))   # PDF-style (y down) for table parsing
            elif t == "INSERT" and depth < 4:
                try:
                    for v in e.virtual_entities():
                        handle(v, depth + 1)
                except Exception:  # noqa: BLE001
                    pass

        for e in msp:
            handle(e)
        self.segs = np.asarray(segs, float).reshape(-1, 4)
        self.style_id = np.asarray(styles, np.int32)
        self.styles = {v: (None, float(k[1] if k[1] > 0 else 25) / 100.0) for k, v in sid.items()}
        self.layer_names = {v: k[0] for k, v in sid.items()}
        if len(self.segs):
            self.width = float(np.ptp(self.segs[:, [0, 2]]))
            self.height = float(np.ptp(self.segs[:, [1, 3]]))
        else:
            self.width = self.height = 1.0
        self.fulltext = "\n".join(l[0] for l in self.lines)
        self.has_dimensions = True


def extract(path: str, plan_id: str, city: str, sector: str) -> Plan:
    from . import vector
    p = Path(path)
    kind = "dwg" if p.suffix.lower() == ".dwg" else "dxf"
    dxf = dwg_to_dxf(p) if kind == "dwg" else p
    page = CadPage(dxf)
    plan = Plan(plan_id=plan_id, city=city, sector=sector, source_file=str(path), kind=kind, unit="dxf")
    plan = vector.extract_from(page, plan)
    if page.unit_m:
        # exact drawing units: put the unit conversion first; keep lattice cues for unit-less drawings
        plan.scale_candidates.insert(0, (page.unit_m, "cad-units", 1.0))
    elif not plan.scale_candidates:
        plan.scale_candidates = [(0.3048, "cad-assumed-feet", 0.5), (1.0, "cad-assumed-metres", 0.5)]
    return plan
