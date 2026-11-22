"""Official collector rates (land value, Rs per sq yd) used to value unused building rights.

Transcribed by hand from the official documents (both downloaded to data/rates/):
  Chandigarh: District Collector, UT Chandigarh, collector rates w.e.f. 01-04-2025, item 7 "RESIDENTIAL"
              https://chandigarh.gov.in/cadmin//uploads/1777878817_72a413a05e9934260eb2.pdf
  Mohali    : Collector rates of Tehsil Mohali 2025-26 (notified 17-10-2025), p.20 "1. Resident",
              "rates of residential ... properties of Mohali city for the year 2025-2026" (new rate column)
              https://cdn.s3waas.gov.in/s394f6d7e04a4d452035300f18b984988c/uploads/2025/10/17615604269048.pdf
The Mohali table also gives the official Phase -> Sector equivalence used for addresses.
"""
from __future__ import annotations

import re

SQYD_M2 = 0.83612736

CHD_RESIDENTIAL = [  # (first sector, last sector, Rs per sq yd)
    (1, 12, 178_600), (14, 37, 147_600), (38, 999, 128_200),
]
CHD_SOURCE = "UT Chandigarh collector rates w.e.f. 01-04-2025, item 7 (Residential)"

MOH_RESIDENTIAL = {  # sector -> Rs per sq yd (2025-26 rate)
    **{s: 55_000 for s in (48, 53, 54, 55, 56, 57, 59, 60, 61, 63, 64, 65, 66, 67, 68, 69, 70, 71,
                           76, 77, 78, 79, 80, 85, 86, 87, 88, 89, 90, 91)},
    74: 38_000, 83: 25_000, 122: 25_000,
    **{s: 36_000 for s in range(92, 122)},
}
MOH_NAMED = {"aerocity": 55_000, "it city": 55_000, "101 alpha": 55_000, "66a": 55_000, "82a": 55_000, "83a": 36_000}
MOH_SOURCE = "SAS Nagar collector rates, Tehsil Mohali 2025-26, p.20 items 98-117 (Residential)"

# Official Phase -> Sector equivalence (same table, items 100-105)
MOHALI_PHASE_TO_SECTOR = {"1": "55", "2": "54", "3A": "53", "3B1": "60", "3B2": "60", "4": "59", "5": "59",
                          "6": "56", "7": "61", "9": "63", "10": "64", "11": "65"}


def rate_per_sqyd(city: str, sector: str | None) -> tuple[int | None, str]:
    s = (sector or "").lower()
    if city == "chandigarh":
        m = re.match(r"(\d+)", s)
        if not m:
            return None, CHD_SOURCE
        n = int(m.group(1))
        for a, b, r in CHD_RESIDENTIAL:
            if a <= n <= b:
                return r, CHD_SOURCE
        return None, CHD_SOURCE
    for k, r in MOH_NAMED.items():
        if k in s:
            return r, MOH_SOURCE
    m = re.match(r"(\d+)", s)
    if m and int(m.group(1)) in MOH_RESIDENTIAL:
        return MOH_RESIDENTIAL[int(m.group(1))], MOH_SOURCE
    return None, MOH_SOURCE


def rate_per_m2(city: str, sector: str | None) -> float | None:
    r, _ = rate_per_sqyd(city, sector)
    return r / SQYD_M2 if r else None
