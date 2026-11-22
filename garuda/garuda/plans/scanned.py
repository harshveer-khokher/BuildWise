"""Scanned-PDF plans: OpenCV line detection + Tesseract OCR, fed into the shared vector extractor.

  1. render the page (or its embedded scan) to greyscale at <= 300 dpi
  2. binarise (adaptive), close small gaps, detect straight line work with a probabilistic Hough transform;
     line thickness (distance transform at the segment midpoint) becomes the 'style', like stroke width in
     vector PDFs, so the same style-selection logic picks plot outlines vs hatch
  3. OCR: digits-only pass for plot numbers, a general pass for land-use words / notes
  4. if Tesseract is unavailable, plots are seeded from the dominant size of rectangular cells (unlabelled)
Coordinates are converted to PDF points (x, -y) so scale cues behave as for vector plans.
"""
from __future__ import annotations

import logging
import os
import shutil

import cv2
import numpy as np
import pymupdf

from .. import config as C
from .model import Plan

log = logging.getLogger(__name__)


def tesseract_available() -> bool:
    import pytesseract
    cmd = C.TESSERACT_CMD or shutil.which("tesseract") or r"C:\Program Files\Tesseract-OCR\tesseract.exe"
    if cmd and os.path.exists(cmd):
        pytesseract.pytesseract.tesseract_cmd = cmd
        return True
    return False


class ScanPage:
    has_dimensions = False

    def __init__(self, path: str, pno: int = 0, max_px: int = 9000):
        doc = pymupdf.open(path)
        page = doc[pno]
        W, H = page.rect.width, page.rect.height
        img = None
        ims = page.get_images()
        if len(ims) == 1:   # a single full-page scan: decode it at native resolution
            raw = doc.extract_image(ims[0][0])
            arr = cv2.imdecode(np.frombuffer(raw["image"], np.uint8), cv2.IMREAD_GRAYSCALE)
            if arr is not None and max(arr.shape) <= max_px:
                if page.rotation in (90, 270):
                    arr = cv2.rotate(arr, cv2.ROTATE_90_CLOCKWISE if page.rotation == 90 else cv2.ROTATE_90_COUNTERCLOCKWISE)
                img = arr
        if img is None:
            dpi = min(300, int(72 * max_px / max(W, H)))
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
            img = np.frombuffer(pix.samples, np.uint8).reshape(pix.height, pix.width)
        self.k = W / img.shape[1]            # px -> pt
        self.width, self.height = W, H
        self.img = img
        self._lines_from_raster(img)
        self._ocr(img)

    def _lines_from_raster(self, img):
        bw = cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 31, 15)
        bw = cv2.morphologyEx(bw, cv2.MORPH_CLOSE, np.ones((3, 3), np.uint8))
        dist = cv2.distanceTransform(bw, cv2.DIST_L2, 3)
        min_len = max(15, int(min(img.shape) * 0.006))
        segs = cv2.HoughLinesP(bw, 1, np.pi / 720, threshold=40, minLineLength=min_len, maxLineGap=4)
        segs = segs.reshape(-1, 4).astype(float) if segs is not None else np.empty((0, 4))
        # extend each segment 3 px at both ends to close junction gaps left by Hough
        d = segs[:, 2:] - segs[:, :2]
        n = np.hypot(d[:, 0], d[:, 1])[:, None] + 1e-9
        u = d / n
        segs = np.hstack([segs[:, :2] - 3 * u, segs[:, 2:] + 3 * u])
        mx = ((segs[:, 0] + segs[:, 2]) / 2).astype(int).clip(0, img.shape[1] - 1)
        my = ((segs[:, 1] + segs[:, 3]) / 2).astype(int).clip(0, img.shape[0] - 1)
        thick = 2 * dist[my, mx]
        style = np.digitize(thick, [2.5, 4.5, 7.0])          # thickness buckets play the role of stroke styles
        self.segs = np.stack([segs[:, 0] * self.k, -segs[:, 1] * self.k, segs[:, 2] * self.k, -segs[:, 3] * self.k], axis=1)
        self.style_id = style.astype(np.int32)
        self.styles = {i: (None, float(w)) for i, w in enumerate([1.0, 3.5, 6.0, 9.0])}

    def _ocr(self, img):
        self.lines, self.words, self.seed_labels = [], [], []
        if not tesseract_available():
            log.warning("Tesseract not found: scanned plan gets unlabelled plots only")
            self.fulltext = ""
            return
        import pytesseract
        H0, W0 = img.shape
        # Plot numbers are often printed vertically: OCR the digits on the upright and both 90-degree
        # rotations, mapping boxes back to the original pixel frame.
        passes = [(img, None, "--psm 11 -c tessedit_char_whitelist=0123456789", True),
                  (cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE), "cw", "--psm 11 -c tessedit_char_whitelist=0123456789", True),
                  (cv2.rotate(img, cv2.ROTATE_90_COUNTERCLOCKWISE), "ccw", "--psm 11 -c tessedit_char_whitelist=0123456789", True),
                  (img, None, "--psm 11", False)]
        seen = set()
        for im, rot, cfg, digits in passes:
            try:
                d = pytesseract.image_to_data(im, config=cfg, output_type=pytesseract.Output.DICT)
            except Exception as e:  # noqa: BLE001
                log.warning("OCR failed: %s", e)
                continue
            for t, x, y, w, h, conf in zip(d["text"], d["left"], d["top"], d["width"], d["height"], d["conf"]):
                t = (t or "").strip()
                if not t or float(conf) < (55 if digits else 60) or digits != t.isdigit():
                    continue
                if rot == "cw":      # rotated (x', y') -> original (y', H0 - 1 - x')
                    x, y, w, h = y, H0 - (x + w), h, w
                elif rot == "ccw":   # rotated (x', y') -> original (W0 - 1 - y', x')
                    x, y, w, h = W0 - (y + h), x, h, w
                key = (t, int(x // 8), int(y // 8))
                if key in seen:
                    continue
                seen.add(key)
                bb = (x * self.k, -(y + h) * self.k, (x + w) * self.k, -y * self.k)
                self.lines.append((t, (bb[0] + bb[2]) / 2, (bb[1] + bb[3]) / 2, bb, min(w, h) * self.k))
                self.words.append((x * self.k, y * self.k, (x + w) * self.k, (y + h) * self.k, t))
        self.fulltext = "\n".join(l[0] for l in self.lines)


def extract(path: str, plan_id: str, city: str, sector: str) -> Plan:
    from . import vector
    sp = ScanPage(path)
    plan = Plan(plan_id=plan_id, city=city, sector=sector, source_file=str(path), kind="scanned_pdf")
    if not any(vector.LABEL_RX.match(l[0]) for l in sp.lines):
        sp.seed_labels = _seed_labels(sp)
        plan.warnings.append(f"no OCR plot numbers; {len(sp.seed_labels)} cells seeded by size")
    return vector.extract_from(sp, plan)


def _seed_labels(sp: ScanPage) -> list:
    """Without OCR: pseudo-labels at rectangular faces of the dominant cell size (thickest closed style)."""
    from shapely.geometry import Point
    from . import vector
    best = []
    for st in sorted(set(sp.style_id.tolist())):
        polys = vector._polygonize(sp.segs[sp.style_id >= st])
        rect = [p for p in polys if p.area > 4 and p.area / max(p.minimum_rotated_rectangle.area, 1e-9) > 0.85]
        if len(rect) < 10:
            continue
        la = np.log([p.area for p in rect])
        h, e = np.histogram(la, bins=40)
        m = np.argmax(h)
        sel = [p for p, v in zip(rect, la) if e[max(m - 2, 0)] <= v <= e[min(m + 3, 40)]]
        if len(sel) > len(best):
            best = sel
    return [("", p.representative_point(), p.area / 20.0) for p in best]
