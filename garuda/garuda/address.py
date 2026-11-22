"""Plot addresses as architects write them -> Garuda plots.

Title blocks say things like "PLOT NO.-1488, SECTOR-40B, CHANDIGARH", "Plot No 351, Phase-4 Mohali" or
"Plot No.-769, phase-3b1". Mohali phases are mapped to sectors with the official equivalence printed in the
SAS Nagar collector-rate schedule 2025-26 (atlas/rates.py). A Chandigarh sector without its sub-sector letter
("Sector 40") matches every sub-sector sheet of that sector.
"""
from __future__ import annotations

import re

from .atlas.rates import MOHALI_PHASE_TO_SECTOR


def normalise_plot_no(s: str | None) -> str | None:
    if s is None:
        return None
    m = re.search(r"\d+\s*[A-Za-z]?", str(s))
    return re.sub(r"\s+", "", m.group(0)).upper() if m else None


def normalise_sector(sector: str | None, city: str | None = None) -> tuple[str | None, str | None, str]:
    """-> (city or None, sector key as Garuda stores it, how it was resolved)."""
    if not sector:
        return city, None, "no sector given"
    s = str(sector).strip().upper().replace("_", " ")
    ph = re.search(r"PHASE\s*[-:]?\s*(\d+\s*[AB]?\s*\d?)", s)
    if ph:
        key = re.sub(r"\s+", "", ph.group(1))
        sec = MOHALI_PHASE_TO_SECTOR.get(key)
        if sec:
            return "mohali", sec, f"Mohali Phase {key} = Sector {sec} (official Phase-Sector equivalence)"
        return "mohali", None, f"unknown Mohali phase {key}"
    m = re.search(r"(\d{1,3})\s*[-]?\s*([A-D])?\b", s.replace("SECTOR", " ").replace("SEC.", " ").replace("SEC", " "))
    if not m:
        return city, None, f"could not read a sector from {sector!r}"
    num, letter = m.group(1), (m.group(2) or "")
    return city, f"{int(num)}{letter}", "sector as written"


def sector_matches(stored: str, wanted: str) -> bool:
    """'40B' matches '40B'; '40' (no letter on the drawing) matches '40A', '40B', ... ."""
    if stored.upper() == wanted.upper():
        return True
    m = re.fullmatch(r"(\d+)", wanted)
    return bool(m) and re.fullmatch(rf"{m.group(1)}[A-D]?", stored.upper()) is not None
