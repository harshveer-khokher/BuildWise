"""Parse text on plans: category tables, scale statements, coverage tables, feature keywords."""
from __future__ import annotations

import re

KW = [  # (regex, ftype) - first match wins; matched against upper-cased label text
    (r"GREEN\s*BELT|GREEN\s*SPACE|GREEN AREA|FOREST|NURSERY", "green_belt"),
    (r"\bPARK\b|GARDEN|PLAY\s*GROUND|PLAYGROUND|GOLF|OPEN SPACE|STADIUM|SPORTS|COMMUNITY CENTRE|SWIMMING", "park"),
    (r"SCHOOL|COLLEGE|EDUCATION|UNIVERSITY|INSTITUT", "school"),
    (r"HOSPITAL|DISPENSARY|MEDICAL|HEALTH|MEDICITY", "institutional"),
    (r"COMMERCIAL|SHOPPING|MARKET|BOOTH|SCO\b|SCF\b|BOOTHS", "commercial"),
    (r"GOVERNMENT|GOVT|PUBLIC|TEMPLE|MANDIR|GURUDWARA|MOSQUE|CHURCH|RELIGIOUS|JANJ|COMMUNITY|POST OFFICE|FIRE|POLICE|OLD AGE|SUB STATION|SUB-STATION|WATER WORKS|TUBE\s*WELL|DUMPING|GARBAGE", "public"),
    (r"\bROAD\b|\bV[-\s]?\d\b|HIGHWAY|JUNCTION", "road"),
    (r"RESERVED|PERIPHERAL", "other"),
]


def classify_label(text: str) -> str | None:
    t = text.upper()
    for rx, ft in KW:
        if re.search(rx, t):
            return ft
    return None


# (?<![\d.]) stops "7.5 MARLA" matching the 5-marla pattern; 7.5 / 1.5 are tested before 5 / 1.
_N = r"(?<![\d.])"
_SIZE = [(_N + r"7\.5\s*MARLA", "7.5 marla"), (_N + r"3\s*MARLA", "3 marla"), (_N + r"5\s*MARLA", "5 marla"),
         (_N + r"8\s*MARLA", "8 marla"), (_N + r"10\s*MARLA", "10 marla"), (_N + r"14\s*MARLA", "14 marla"),
         (_N + r"1\.5\s*KANAL", "1.5 kanal"), (r"(?:\bONE|" + _N + r"1)\s*KANAL", "1 kanal"),
         (r"(?:\bTWO|" + _N + r"2)\s*KANAL", "2 kanal"), (r"(?:\bTHREE|" + _N + r"3)\s*KANAL", "3 kanal"),
         (r"(?:\bFOUR|" + _N + r"4)\s*KANAL", "4 kanal")]


def parse_size_name(txt: str) -> str | None:
    t = txt.upper().replace("½", ".5")
    # "7½"" is extracted as '7.5"' or, from some fonts, '712"' (the ½ glyph read as "12")
    t = re.sub(r"(?<![\d.])7\s*(?:\.5|12)?\s*[\"”']*\s*MARLA", "7.5 MARLA", t)
    t = re.sub(r"(?<![\d.])1\s*(?:\.5|12)\s*[\"”']*\s*KANAL", "1.5 KANAL", t)
    for rx, name in _SIZE:
        if re.search(rx, t):
            return name
    return None


def expand_ranges(s: str) -> set[int]:
    """'2330-2369, 3132-3139, 3365' -> set of ints."""
    out: set[int] = set()
    s = s.replace("–", "-").replace("—", "-")
    for a, b in re.findall(r"(\d{1,5})\s*-\s*(\d{1,5})", s):
        a, b = int(a), int(b)
        if 0 <= b - a <= 3000:
            out.update(range(a, b + 1))
    s2 = re.sub(r"\d{1,5}\s*-\s*\d{1,5}", " ", s)
    out.update(int(x) for x in re.findall(r"\b\d{1,5}\b", s2))
    return out


def parse_category_table(words: list[tuple]) -> dict[int, str]:
    """Chandigarh zoning plans: a table 'S.No. | CATEGORY | HOUSE NO. | WIDTH ...'.

    `words` are PyMuPDF words (x0,y0,x1,y1,text,...). Returns {plot number -> category name}.
    """
    cat_hdr = next((w for w in words if w[4].upper().startswith("CATEGORY")), None)
    hou_hdr = next((w for w in words if w[4].upper().startswith("HOUSE")), None)
    if not cat_hdr or not hou_hdr:
        return {}
    y_top = max(cat_hdr[3], hou_hdr[3])
    cat_x0 = cat_hdr[0] - 6
    # cell text is not aligned under its header: the house-number column starts right after the end of the
    # CATEGORY header and runs to the next header on the right (e.g. 'WIDTH OF THE CONSTRUCTION ...')
    hou_x0 = cat_hdr[2] + 1
    right = [w[0] for w in words if abs(w[1] - hou_hdr[1]) < 3 and w[0] > hou_hdr[2] + 20]
    hou_x1 = min(right) - 1 if right else hou_hdr[0] + 130
    # category column words below header: rows are anchored on the word MARLA/KANAL
    col = [w for w in words if w[1] > y_top - 1 and cat_x0 <= w[0] < hou_x0 and w[1] < y_top + 140]
    anchors = sorted([w for w in col if re.fullmatch(r"(?i)marla|kanal", w[4].strip('"”\' '))], key=lambda w: w[1])
    rows = []
    for a in anchors:
        line = " ".join(w[4] for w in sorted((w for w in col if abs(((w[1] + w[3]) / 2) - ((a[1] + a[3]) / 2)) < 5), key=lambda w: w[0]))
        name = parse_size_name(line)
        if name:
            rows.append(((a[1] + a[3]) / 2, name))
    if not rows:
        return {}
    out: dict[int, str] = {}
    for i, (yc, name) in enumerate(rows):
        y0 = yc - 6 if i == 0 else (rows[i - 1][0] + yc) / 2 - 1
        y1 = (yc + rows[i + 1][0]) / 2 - 1 if i < len(rows) - 1 else yc + 22
        txt = " ".join(w[4] for w in sorted((w for w in words if hou_x0 <= w[0] < hou_x1 and y0 <= (w[1] + w[3]) / 2 < y1),
                                              key=lambda w: (round(w[1]), w[0])))
        for n in expand_ranges(txt):
            out[n] = name
    return out


def parse_scale(text: str) -> float | None:
    """'SCALE :- 80 FEET TO AN INCH' -> feet per inch."""
    t = re.sub(r"\s+", "", text.upper())
    m = re.search(r"SCALE[:\-­]*(\d+)FEETTOANINCH", t)
    return float(m.group(1)) if m else None


def parse_coverage_table(text: str) -> dict:
    """Pull 'MAX PLOT COVERAGE / F.A.R.' rows (e.g. 'ONE KANAL 50% 1.50', 'UPTO 70% (65% + UPTO 5%)')."""
    t = re.sub(r"[ \t]+", " ", text.upper().replace("­", ""))
    out = {}
    for name, rx in (("marla", r"MARLA HOUSES?\s*(?:UPTO\s*)?(\d{2,3})\s*%"), ("kanal", r"ONE KANAL\s*(\d{2,3})\s*%")):
        m = re.search(rx, t)
        if m:
            out[name + "_coverage_pct"] = float(m.group(1))
    return out
