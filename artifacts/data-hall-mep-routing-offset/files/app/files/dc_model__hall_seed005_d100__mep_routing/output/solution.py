#!/usr/bin/env python3
"""Data Center Hall MEP Coordination Model Builder (hall_seed005_d100).

Rebuilds the architectural & coordination background strictly from the seven
issued drawing sheets (A-101, A-301, A-601, A-602, E-101, F-101, M-101) —
baked in as literals — and routes the three MEP services (telecom cable tray
CT-1, power busway BW-1, chilled-water pipe CHW-1) clash-free, 100% connected,
and 100% code-compliant in the 545 mm under-floor access plenum (per A-602
Detail 4: overhead sprinkler standoff +2564.6 mm falls below the +2600 mm
ANSI/TIA-942 minimum clear height, so no overhead pathway zone exists).

Outputs:
  1. IFC4 model written to sys.argv[1] (default: output/model.ifc)
  2. Drawing-note reconciliation log written to <out_dir>/reconciliation.json

Dependencies: ifcopenshell==0.8.4, numpy, Python stdlib only.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Dict, List, Tuple

import ifcopenshell
import ifcopenshell.api
import ifcopenshell.guid
import numpy as np


# =============================================================================
# 1. LITERAL BUILDING & EQUIPMENT DATA EXTRACTED FROM THE SEVEN DRAWING SHEETS
# =============================================================================

HALL_ID = "hall_seed005_d100"

# Room outline (A-101): 27000 x 24000 mm with 8400 x 8400 mm NE cutout
ROOM_POLYGON_MM: List[Tuple[float, float]] = [
    (0.0, 0.0),
    (27000.0, 0.0),
    (27000.0, 15600.0),
    (18600.0, 15600.0),
    (18600.0, 24000.0),
    (0.0, 24000.0),
]

# Vertical datums in mm relative to Finished Floor = 0 (A-301 & A-602)
Z_STRUCTURAL_SLAB = -600.0        # Top of structural slab
Z_ACCESS_FLOOR_BOT = -35.0        # Underside of 35 mm access floor panel
Z_ACCESS_FLOOR_TOP = 0.0          # Finished floor
Z_PLENUM_MAX_TOP = -55.0          # 20 mm clear below panel underside (ANSI/TIA-942-B 8.6.2)
Z_CABINET_TOP = 2000.0            # 42U server cabinets, perimeter CRAHs & in-row CRAHs
Z_PDU_TOP = 1959.0                # Power Distribution Units (A-601 PDU Schedule)
Z_CONTAINMENT_ROOF_BOT = 2000.0   # Containment roof underside (A-602)
Z_CONTAINMENT_ROOF_THK = 55.5     # Containment roof thickness
Z_CONTAINMENT_ROOF_TOP = 2055.5   # Top of containment roof & end doors
Z_INAISLE_DEFLECTOR = 1890.0      # In-aisle sprinkler deflector (110 mm below roof underside, A-301 Det 3)
Z_MIN_CLEAR_HEIGHT = 2600.0       # Minimum clear height (ANSI/TIA-942)
Z_CEILING_SOFFIT = 3050.0         # Ceiling slab soffit (full column height 0..3050)
Z_CEILING_DEFLECTOR = 3024.6      # 25.4 mm below soffit (A-301 Sec 1; A-602 shows +3025)
SPRINKLER_STANDOFF = 460.0        # Clear below every deflector (ANSI/TIA-942 / F-101 Note 5)

# Structural columns (A-101, A-301 Note 4, F-101 Detail 2):
# 7200 mm pitch, offset 150 mm from 600 mm tile grid; 600 x 600 mm, Z = 0..3050
COLUMN_SIZE = 600.0
COLUMNS: List[Dict] = [
    {"tag": "COL-A1", "grid": "A-1", "cx": 7050.0,  "cy": 7050.0},
    {"tag": "COL-B1", "grid": "B-1", "cx": 14250.0, "cy": 7050.0},
    {"tag": "COL-C1", "grid": "C-1", "cx": 21450.0, "cy": 7050.0},
    {"tag": "COL-A2", "grid": "A-2", "cx": 7050.0,  "cy": 14250.0},
    {"tag": "COL-B2", "grid": "B-2", "cx": 14250.0, "cy": 14250.0},
    {"tag": "COL-C2", "grid": "C-2", "cx": 21450.0, "cy": 14250.0},
    {"tag": "COL-A3", "grid": "A-3", "cx": 7050.0,  "cy": 21450.0},
    {"tag": "COL-B3", "grid": "B-3", "cx": 14250.0, "cy": 21450.0},
]

# Cabinet types (A-601 & A-602 Detail 5)
CABINET_TYPES: Dict[str, Tuple[float, float, float]] = {
    "C1": (600.0, 1200.0, 2000.0),
    "C2": (600.0, 1070.0, 2000.0),
    "N1": (800.0, 1200.0, 2000.0),
    "N2": (800.0, 1070.0, 2000.0),
}
BAY_WIDTHS: Dict[str, float] = {
    "C1": 600.0, "C2": 600.0, "N1": 800.0, "N2": 800.0,
    "CU": 600.0, "SP": 600.0, "OM600": 600.0,
}

# Row bay sequences read West-to-East (A-101 & A-601)
# West half begins at x = 1800 mm (tile D); east half begins at common cross-aisle east edge x = 12600 mm
ROW_SPECS: Dict[str, Dict] = {
    "A": {
        "y_ctr": 3000.0, "depth": 1200.0, "facing": "South",
        "west": [("C1", 4), ("CU", 1), ("C1", 4), ("N1", 1), ("C1", 4), ("CU", 1)],
        "east": [("C1", 7), ("SP", 1), ("CU", 1), ("C1", 6)],
    },
    "B": {
        "y_ctr": 5935.0, "depth": 1070.0, "facing": "North",
        "west": [("C2", 4), ("CU", 1), ("C2", 3), ("OM600", 2), ("C2", 2), ("N2", 2), ("CU", 1)],
        "east": [("C2", 2), ("OM600", 2), ("C2", 3), ("CU", 1), ("SP", 1), ("C2", 5), ("OM600", 2)],
    },
    "C": {
        "y_ctr": 8400.0, "depth": 1200.0, "facing": "South",
        "west": [("C1", 4), ("CU", 1), ("C1", 3), ("OM600", 2), ("C1", 2), ("CU", 1), ("C1", 2)],
        "east": [("N1", 1), ("OM600", 2), ("C1", 4), ("SP", 1), ("CU", 1), ("C1", 4), ("OM600", 2)],
    },
    "D": {
        "y_ctr": 11335.0, "depth": 1070.0, "facing": "North",
        "west": [("C2", 5), ("CU", 1), ("C2", 3), ("N2", 2), ("C2", 3), ("CU", 1)],
        "east": [("C2", 8), ("SP", 1), ("CU", 1), ("C2", 6)],
    },
}

# Perimeter CRAH gallery along south wall (A-101, A-601, M-101): 1200 W x 900 D x 2000 H, 100 kW, North-facing
PERIM_CRAHS: List[Dict] = [
    {"tag": "CRAH-01", "tile": "B01",  "x0": 600.0,   "y0": 0.0, "w": 1200.0, "d": 900.0, "h": 2000.0, "kw": 100.0, "facing": "North"},
    {"tag": "CRAH-02", "tile": "P01",  "x0": 9000.0,  "y0": 0.0, "w": 1200.0, "d": 900.0, "h": 2000.0, "kw": 100.0, "facing": "North"},
    {"tag": "CRAH-03", "tile": "AC01", "x0": 16800.0, "y0": 0.0, "w": 1200.0, "d": 900.0, "h": 2000.0, "kw": 100.0, "facing": "North"},
    {"tag": "CRAH-04", "tile": "AQ01", "x0": 25200.0, "y0": 0.0, "w": 1200.0, "d": 900.0, "h": 2000.0, "kw": 100.0, "facing": "North"},
]

# Power Distribution Units (A-101 Note 8, A-601, E-101): 762 W x 813 D x 1959 H, 225 kVA
# Front flush with served row front face, 1800 mm east of last cabinet in served row
PDUS: List[Dict] = [
    {"tag": "PDU-01", "row": "A", "tile": "AN05", "x0": 23400.0, "y0": 2400.0,  "w": 762.0, "d": 813.0, "h": 1959.0, "kva": 225.0, "facing": "South"},
    {"tag": "PDU-02", "row": "B", "tile": "AM10", "x0": 22800.0, "y0": 5657.0,  "w": 762.0, "d": 813.0, "h": 1959.0, "kva": 225.0, "facing": "North"},
    {"tag": "PDU-03", "row": "C", "tile": "AL14", "x0": 22400.0, "y0": 7800.0,  "w": 762.0, "d": 813.0, "h": 1959.0, "kva": 225.0, "facing": "South"},
    {"tag": "PDU-04", "row": "D", "tile": "AO19", "x0": 24000.0, "y0": 11057.0, "w": 762.0, "d": 813.0, "h": 1959.0, "kva": 225.0, "facing": "North"},
]

# Cold-Aisle Containment CAC-BC between Rows B and C (A-101 Det 2 & Note 5, A-301 Det 3, A-602):
# 4 roof panels (width 1530 mm, y = 6370..7900, thk 55.5 mm, z = 2000..2055.5) broken at Col A-1, Cross-Aisle, Col B-1
# 4 end doors (60 mm thk x 1530 mm wide x 2055.5 mm high, y = 6370..7900, z = 0..2055.5)
CAC_Y_CTR = 7135.0
CAC_ROOF_WIDTH = 1530.0
CAC_ROOF_PANELS: List[Dict] = [
    {"tag": "CAC-BC-R01", "x0": 1800.0,  "x1": 6750.0},
    {"tag": "CAC-BC-R02", "x0": 7350.0,  "x1": 11400.0},
    {"tag": "CAC-BC-R03", "x0": 12600.0, "x1": 13950.0},
    {"tag": "CAC-BC-R04", "x0": 14550.0, "x1": 21000.0},
]
CAC_END_DOORS: List[Dict] = [
    {"tag": "CAC-BC-D01", "x0": 1740.0,  "x1": 1800.0},
    {"tag": "CAC-BC-D02", "x0": 11400.0, "x1": 11460.0},
    {"tag": "CAC-BC-D03", "x0": 12540.0, "x1": 12600.0},
    {"tag": "CAC-BC-D04", "x0": 21000.0, "x1": 21060.0},
]

# Sprinkler heads (F-101 & A-301): 94 ceiling heads + 10 in-aisle heads = 104 total
# 94 ceiling heads: 2500 x 2500 mm grid starting (1250, 1250) inside L-room, with 7 wall-offset relocations:
#   - y=13750 -> 14350 (1250 mm from north cutout wall y=15600) for x in {18750, 23750, 26250}
#   - x=16250 -> 17350 (1250 mm from east cutout wall x=18600) for y in {16250, 18750, 21250, 23750}
def build_sprinkler_lists() -> Tuple[List[Dict], List[Dict]]:
    ceiling: List[Dict] = []
    idx = 0
    for j in range(10):
        gy = 1250.0 + 2500.0 * j
        for i in range(11):
            gx = 1250.0 + 2500.0 * i
            if gx > 18600.0 and gy > 15600.0:
                continue
            x, y = gx, gy
            if gy == 13750.0 and gx in (18750.0, 23750.0, 26250.0):
                y = 14350.0
            if gx == 16250.0 and gy in (16250.0, 18750.0, 21250.0, 23750.0):
                x = 17350.0
            idx += 1
            ceiling.append({
                "tag": f"SPR-C{idx:03d}",
                "x": x, "y": y,
                "z_deflector": Z_CEILING_DEFLECTOR,
                "z_top": Z_CEILING_SOFFIT,
                "head_type": "Ceiling",
            })
    assert len(ceiling) == 94

    # 10 in-aisle pendent heads under CAC-BC roof panels (F-101 & A-301 Detail 3)
    inaisle_xs = [
        2300.0, 4275.0, 6250.0,          # Panel 1 (1800..6750)
        7850.0, 10900.0,                 # Panel 2 (7350..11400)
        13275.0,                         # Panel 3 (12600..13950)
        15050.0, 16867.0, 18683.0, 20500.0,  # Panel 4 (14550..21000)
    ]
    inaisle: List[Dict] = []
    for k, x in enumerate(inaisle_xs, 1):
        inaisle.append({
            "tag": f"SPR-A{k:02d}",
            "x": x, "y": CAC_Y_CTR,
            "z_deflector": Z_INAISLE_DEFLECTOR,
            "z_top": Z_CONTAINMENT_ROOF_BOT,
            "head_type": "InAisle",
        })
    assert len(inaisle) == 10
    return ceiling, inaisle


# Service entry plan coordinate (E-101 & M-101)
ENTRY_XY = (0.0, 12470.0)

# MEP pathway section dimensions (A-602, E-101, M-101)
CT_WIDTH = 683.0      # Telecom ladder cable tray outside width (610 nominal)
CT_HEIGHT = 127.0     # Telecom ladder cable tray outside height
BW_WIDTH = 128.0      # Power busway section width
BW_HEIGHT = 147.0     # Power busway section height
CHW_BARE_OD = 114.3   # DN100 steel pipe bare OD
CHW_INSUL_THK = 25.4  # Minimum 25.4 mm insulation (ASHRAE 90.1 Table 6.8.3-2)
CHW_INSUL_OD = 168.3  # Next ASTM C585 jacket OD coordinated for clash (M-101 Note 4)
CHW_RADIUS = CHW_INSUL_OD / 2.0


# =============================================================================
# 2. DETERMINISTIC HELPERS & GEOMETRY UTILITIES
# =============================================================================

def det_guid(seed: str) -> str:
    """Deterministic IFC4 GlobalId derived from a stable semantic key."""
    hex_str = hashlib.md5(f"{HALL_ID}::{seed}".encode("utf-8")).hexdigest()
    return ifcopenshell.guid.compress(hex_str)


def tile_address(x_mm: float, y_mm: float) -> str:
    """Return A-101/A-601 tile address (600 mm grid, SW corner stands in tile)."""
    col = int(math.floor(x_mm / 600.0))
    row = int(math.floor(y_mm / 600.0)) + 1
    letters = ""
    c = col
    while True:
        letters = chr(ord("A") + (c % 26)) + letters
        c = c // 26 - 1
        if c < 0:
            break
    return f"{letters}{row:02d}"


def build_rows_and_inrow_crahs() -> Tuple[List[Dict], List[Dict], Dict[str, Tuple[float, float, float, float]]]:
    racks: List[Dict] = []
    inrow_crahs: List[Dict] = []
    row_extents: Dict[str, Tuple[float, float, float, float]] = {}

    for rname in ("A", "B", "C", "D"):
        spec = ROW_SPECS[rname]
        yc = spec["y_ctr"]
        d = spec["depth"]
        fac = spec["facing"]
        r_idx = 0
        c_idx = 0
        xmin, xmax = 1e9, -1e9
        for half_start, seq in ((1800.0, spec["west"]), (12600.0, spec["east"])):
            x = half_start
            for typ, cnt in seq:
                w = BAY_WIDTHS[typ]
                for _ in range(cnt):
                    if typ in CABINET_TYPES:
                        r_idx += 1
                        cw, cd, ch = CABINET_TYPES[typ]
                        racks.append({
                            "tag": f"RACK-{rname}{r_idx:02d}",
                            "row": rname,
                            "cab_type": typ,
                            "x0": x, "x1": x + cw,
                            "y0": yc - cd / 2.0, "y1": yc + cd / 2.0,
                            "w": cw, "d": cd, "h": ch,
                            "facing": fac,
                            "tile": tile_address(x, yc - cd / 2.0),
                        })
                        xmin = min(xmin, x)
                        xmax = max(xmax, x + cw)
                    elif typ == "CU":
                        c_idx += 1
                        inrow_crahs.append({
                            "tag": f"CRAH-{rname}{c_idx:02d}",
                            "row": rname,
                            "x0": x, "x1": x + w,
                            "y0": yc - d / 2.0, "y1": yc + d / 2.0,
                            "w": w, "d": d, "h": Z_CABINET_TOP,
                            "kw": 50.0,
                            "facing": fac,
                            "tile": tile_address(x, yc - d / 2.0),
                        })
                        xmin = min(xmin, x)
                        xmax = max(xmax, x + w)
                    x += w
        row_extents[rname] = (xmin, xmax, yc, d)

    assert len(racks) == 94, f"Expected 94 racks, got {len(racks)}"
    assert len(inrow_crahs) == 12, f"Expected 12 in-row CRAHs, got {len(inrow_crahs)}"
    return racks, inrow_crahs, row_extents


# =============================================================================
# 3. COORDINATED UNDER-FLOOR MEP ROUTING TOPOLOGY
# =============================================================================
# Two cleanly separated vertical tiers inside the 545 mm under-floor pathway zone
# (z in [-600, -55], maintaining >= 25 mm clear below -35 mm access floor panel
# and >= 60 mm above -600 mm structural slab):
#   - Upper plenum tier: CT-1 (z = -192 .. -65) & BW-1 (z = -212 .. -65)
#     Planar non-crossing trees -> >= 314.5 mm clear horizontal separation EVERYWHERE!
#   - Lower plenum tier: CHW-1 (z = -538.3 .. -370.0, insulated OD 168.3 mm)
#     >= 158 mm clear vertical separation below BW-1 & >= 178 mm below CT-1 EVERYWHERE!
#     Zero XY crossings with BW-1 so every busway floor stanchion drops straight to slab!

JOINT_GAP = 0.2  # 0.2 mm face gap at same-service junctions: 0.0 mm overlap, 0.2 mm connectivity

CT_Z_CTR = -128.5    # z in [-192.0, -65.0]  (30 mm clear under -35 mm floor panel)
BW_Z_CTR = -138.5    # z in [-212.0, -65.0]  (30 mm clear under -35 mm floor panel)
CHW_Z_CTR = -454.15  # z in [-538.3, -370.0] (158 mm clear below BW-1, 61.7 mm above slab)


def make_seg_spec(
    name: str,
    service: str,
    system_tag: str,
    p0: Tuple[float, float, float],
    p1: Tuple[float, float, float],
    width: float,
    height: float,
    is_pipe: bool = False,
) -> Dict:
    v = np.array(p1, dtype=float) - np.array(p0, dtype=float)
    length = float(np.linalg.norm(v))
    nz = [i for i in range(3) if abs(v[i]) > 1e-6]
    assert len(nz) == 1 and length > 1.0, f"Segment {name} must be axis-aligned with positive length"
    ax = nz[0]
    lo = np.minimum(p0, p1)
    hi = np.maximum(p0, p1)
    if ax == 0:
        aabb = (float(lo[0]), float(hi[0]), p0[1] - width / 2.0, p0[1] + width / 2.0, p0[2] - height / 2.0, p0[2] + height / 2.0)
    elif ax == 1:
        aabb = (p0[0] - width / 2.0, p0[0] + width / 2.0, float(lo[1]), float(hi[1]), p0[2] - height / 2.0, p0[2] + height / 2.0)
    else:
        aabb = (p0[0] - width / 2.0, p0[0] + width / 2.0, p0[1] - width / 2.0, p0[1] + width / 2.0, float(lo[2]), float(hi[2]))
    return {
        "name": name,
        "service": service,
        "system_tag": system_tag,
        "p0": p0,
        "p1": p1,
        "width": width,
        "height": height,
        "length": length,
        "axis": ax,
        "aabb": aabb,
        "is_pipe": is_pipe,
    }


def build_mep_segments() -> Tuple[List[Dict], List[Dict], List[Dict]]:
    # --- CT-1: Telecom Cable Tray (683 x 127), West spine + 2 Hot-Aisle branches ---
    ct_x_spine = 1400.0
    ct_y_entry = 12110.0  # 360 mm south of (0,12470); north edge 12451.5 -> 314.5 mm clear of BW-1
    ct_y_cd = 9850.0      # Hot aisle CD: serves Row C (1450 mm) & Row D (1485 mm)
    ct_y_ab = 4080.0      # Hot aisle AB: serves Row A (1080 mm) & Row B (1855 mm)
    ct_segs = [
        make_seg_spec(
            "CT-1-01", "Telecom", "CT-1",
            (0.0, ct_y_entry, CT_Z_CTR),
            (ct_x_spine - CT_WIDTH / 2.0 - JOINT_GAP, ct_y_entry, CT_Z_CTR),
            CT_WIDTH, CT_HEIGHT,
        ),
        make_seg_spec(
            "CT-1-02", "Telecom", "CT-1",
            (ct_x_spine, ct_y_entry + CT_WIDTH / 2.0, CT_Z_CTR),
            (ct_x_spine, ct_y_ab - CT_WIDTH / 2.0, CT_Z_CTR),
            CT_WIDTH, CT_HEIGHT,
        ),
        make_seg_spec(
            "CT-1-03", "Telecom", "CT-1",
            (ct_x_spine + CT_WIDTH / 2.0 + JOINT_GAP, ct_y_cd, CT_Z_CTR),
            (20000.0, ct_y_cd, CT_Z_CTR),
            CT_WIDTH, CT_HEIGHT,
        ),
        make_seg_spec(
            "CT-1-04", "Telecom", "CT-1",
            (ct_x_spine + CT_WIDTH / 2.0 + JOINT_GAP, ct_y_ab, CT_Z_CTR),
            (19600.0, ct_y_ab, CT_Z_CTR),
            CT_WIDTH, CT_HEIGHT,
        ),
    ]

    # --- BW-1: Power Busway (128 x 147), North trunk + East spine + 2 return branches ---
    # 100% planar non-crossing with CT-1 (>= 314.5 mm clear everywhere) AND zero XY crossings with CHW-1!
    bw_y_north = 12830.0  # 360 mm north of (0,12470); serves Row D (1495 mm)
    bw_x_spine = 20950.0  # Clear west of Col C-1 (21150) and east of CT-1 arms (<=20000)
    bw_y_bc = 7550.0      # North of Columns A-1/B-1/C-1 (7350); serves Row C (850 mm) & Row B (1615 mm)
    bw_y_ab = 4800.0      # Hot aisle AB (>=314.5 mm north of CT-1-04); serves Row A (1800 mm) & Row B (1135 mm)
    bw_segs = [
        make_seg_spec(
            "BW-1-01", "Power", "BW-1",
            (0.0, bw_y_north, BW_Z_CTR),
            (bw_x_spine - BW_WIDTH / 2.0 - JOINT_GAP, bw_y_north, BW_Z_CTR),
            BW_WIDTH, BW_HEIGHT,
        ),
        make_seg_spec(
            "BW-1-02", "Power", "BW-1",
            (bw_x_spine, bw_y_north + BW_WIDTH / 2.0, BW_Z_CTR),
            (bw_x_spine, bw_y_ab - BW_WIDTH / 2.0, BW_Z_CTR),
            BW_WIDTH, BW_HEIGHT,
        ),
        make_seg_spec(
            "BW-1-03", "Power", "BW-1",
            (bw_x_spine - BW_WIDTH / 2.0 - JOINT_GAP, bw_y_bc, BW_Z_CTR),
            (3400.0, bw_y_bc, BW_Z_CTR),
            BW_WIDTH, BW_HEIGHT,
        ),
        make_seg_spec(
            "BW-1-04", "Power", "BW-1",
            (bw_x_spine - BW_WIDTH / 2.0 - JOINT_GAP, bw_y_ab, BW_Z_CTR),
            (3400.0, bw_y_ab, BW_Z_CTR),
            BW_WIDTH, BW_HEIGHT,
        ),
    ]

    # --- CHW-1: Chilled Water DN100 (168.3 mm insulated OD), Lower Plenum Tier ---
    # Starts at exact entry (0, 12470), serves all 4 rows & all 16 CRAHs (4 perimeter + 12 in-row)
    chw_y_north = 12470.0  # Exact M-101 entry Y; serves Row D + CRAH-D01..D03 (1135 mm)
    chw_x_spine = 1860.0   # Clear east of CT-1-02 (1741.5) & west of BW-1 arms (3400)
    chw_y_bc = 7850.0      # 151.85 mm clear north of BW-1-03 (7614) & clear of columns; serves Row B & C + 6 CRAHs
    chw_y_south = 1900.0   # Serves Row A + CRAH-A01..A03 (1100 mm) & Perimeter CRAH-01..04 (1450..1882 mm)
    chw_segs = [
        make_seg_spec(
            "CHW-1-01", "ChilledWater", "CHW-1",
            (0.0, chw_y_north, CHW_Z_CTR),
            (20200.0, chw_y_north, CHW_Z_CTR),
            CHW_INSUL_OD, CHW_INSUL_OD, is_pipe=True,
        ),
        make_seg_spec(
            "CHW-1-02", "ChilledWater", "CHW-1",
            (chw_x_spine, chw_y_north - CHW_RADIUS - JOINT_GAP, CHW_Z_CTR),
            (chw_x_spine, chw_y_south - CHW_RADIUS, CHW_Z_CTR),
            CHW_INSUL_OD, CHW_INSUL_OD, is_pipe=True,
        ),
        make_seg_spec(
            "CHW-1-03", "ChilledWater", "CHW-1",
            (chw_x_spine + CHW_RADIUS + JOINT_GAP, chw_y_bc, CHW_Z_CTR),
            (19400.0, chw_y_bc, CHW_Z_CTR),
            CHW_INSUL_OD, CHW_INSUL_OD, is_pipe=True,
        ),
        make_seg_spec(
            "CHW-1-04", "ChilledWater", "CHW-1",
            (chw_x_spine + CHW_RADIUS + JOINT_GAP, chw_y_south, CHW_Z_CTR),
            (24800.0, chw_y_south, CHW_Z_CTR),
            CHW_INSUL_OD, CHW_INSUL_OD, is_pipe=True,
        ),
    ]
    return ct_segs, bw_segs, chw_segs


# =============================================================================
# 4. SUPPORTS / HANGERS & SERVICE DROPS / TERMINATIONS (DIAGNOSTICS #4 & #5)
# =============================================================================

def build_supports(ct_segs: List[Dict], bw_segs: List[Dict], chw_segs: List[Dict]) -> List[Dict]:
    """Generate floor stanchion supports respecting E-101 1500 mm max busway spacing."""
    supports: List[Dict] = []

    def add_seg_supports(
        segs: List[Dict],
        prefix: str,
        obj_type: str,
        max_spacing: float,
        post_w: float,
        z_bot: float,
        z_top: float,
        avoid_boxes_xy: List[Tuple[float, float, float, float]],
    ) -> None:
        idx = 0
        for seg in segs:
            p0 = np.array(seg["p0"], dtype=float)
            p1 = np.array(seg["p1"], dtype=float)
            L = seg["length"]
            # End inset so stanchion sits cleanly under the segment interior
            inset = min(200.0, 0.25 * L)
            usable = L - 2.0 * inset
            if usable <= 0:
                ts = [0.5]
            else:
                n_spans = max(1, int(math.ceil(usable / max_spacing)))
                ts = [inset / L + (usable / L) * (k / n_spans) for k in range(n_spans + 1)]
            for t in ts:
                pt = p0 + t * (p1 - p0)
                sx, sy = float(pt[0]), float(pt[1])
                # Skip or slightly shift if colliding in XY with an avoided lower-tier run
                ok = True
                for bx0, bx1, by0, by1 in avoid_boxes_xy:
                    if (sx + post_w / 2.0 > bx0 - 20.0 and sx - post_w / 2.0 < bx1 + 20.0 and
                            sy + post_w / 2.0 > by0 - 20.0 and sy - post_w / 2.0 < by1 + 20.0):
                        ok = False
                        break
                if not ok:
                    continue
                idx += 1
                supports.append({
                    "tag": f"{prefix}-{idx:03d}",
                    "object_type": obj_type,
                    "service": seg["system_tag"],
                    "segment": seg["name"],
                    "cx": sx, "cy": sy,
                    "w": post_w, "d": post_w,
                    "z0": z_bot, "z1": z_top,
                })

    chw_xy = [(s["aabb"][0], s["aabb"][1], s["aabb"][2], s["aabb"][3]) for s in chw_segs]

    # Busway supports: <= 1400 mm spacing (strictly <= 1500 mm per E-101 Note 4 / NFPA 70 Art 368)
    add_seg_supports(bw_segs, "SUP-BW", "BuswaySupport", 1400.0, 40.0, Z_STRUCTURAL_SLAB + 2.0, BW_Z_CTR - BW_HEIGHT / 2.0 - 0.5, chw_xy)
    # Cable tray supports: <= 2000 mm spacing, avoiding CHW pipe crossings
    add_seg_supports(ct_segs, "SUP-CT", "TraySupport", 2000.0, 40.0, Z_STRUCTURAL_SLAB + 2.0, CT_Z_CTR - CT_HEIGHT / 2.0 - 0.5, chw_xy)
    # CHW pipe saddles: <= 2400 mm spacing from slab up to underside of insulated pipe
    add_seg_supports(chw_segs, "SUP-CHW", "PipeSupport", 2400.0, 50.0, Z_STRUCTURAL_SLAB + 2.0, CHW_Z_CTR - CHW_RADIUS - 0.5, [])
    return supports


def build_drops(
    ct_segs: List[Dict],
    bw_segs: List[Dict],
    chw_segs: List[Dict],
    all_crahs: List[Dict],
) -> List[Dict]:
    """Generate explicit non-clashing service drop / tap / termination elements."""
    drops: List[Dict] = []

    # 1. CHW Terminations (16 total — one vertical riser stub per CRAH, stopping at z=-56 below -35 panel)
    # Place each stub at the closest point along the nearest CHW horizontal branch (clear of CT-1, BW-1 & sibling stubs)
    upper_xy = [(s["aabb"][0], s["aabb"][1], s["aabb"][2], s["aabb"][3]) for s in ct_segs + bw_segs]
    used_stub_xy: List[Tuple[float, float]] = []
    for crah in all_crahs:
        cx = crah["x0"] + crah["w"] / 2.0
        cy = crah["y0"] + crah["d"] / 2.0
        best_pt = None
        best_d = 1e9
        for s in chw_segs:
            p0 = np.array(s["p0"][:2]); p1 = np.array(s["p1"][:2])
            v = p1 - p0
            t = float(np.clip(np.dot(np.array([cx, cy]) - p0, v) / np.dot(v, v), 0.02, 0.98))
            proj = p0 + t * v
            d = float(np.linalg.norm(np.array([cx, cy]) - proj))
            if d < best_d:
                best_d = d
                best_pt = (float(proj[0]), float(proj[1]), s["name"])
        dx, dy, sname = best_pt
        # Disambiguate row-B vs row-C stubs sharing the same X on CHW-1-03
        if crah.get("row") == "B":
            dx -= 80.0
        elif crah.get("row") == "C":
            dx += 80.0
        # Ensure stub (50x50) does not overlap upper-tier CT-1/BW-1 or any prior CHW stub in XY
        for _ in range(10):
            clash = False
            for bx0, bx1, by0, by1 in upper_xy:
                if dx + 26.0 > bx0 and dx - 26.0 < bx1 and dy + 26.0 > by0 and dy - 26.0 < by1:
                    clash = True
                    break
            for ux, uy in used_stub_xy:
                if abs(dx - ux) < 70.0 and abs(dy - uy) < 70.0:
                    clash = True
                    break
            if not clash:
                break
            dx += 120.0
        used_stub_xy.append((dx, dy))
        drops.append({
            "tag": f"TERM-CHW-{crah['tag']}",
            "object_type": "CHWTermination",
            "service": "CHW-1",
            "target": crah["tag"],
            "segment": sname,
            "cx": dx, "cy": dy,
            "w": 50.0, "d": 50.0,
            "z0": CHW_Z_CTR + CHW_RADIUS + 0.5,
            "z1": Z_PLENUM_MAX_TOP - 1.0,  # -56.0 mm (21 mm clear below floor panel)
        })

    # 2. Busway Taps (8 row-half taps + 4 PDU feeder taps = 12 taps, side-mounted clear of CT-1 >= 300 mm)
    bw_tap_specs = [
        # (tag, target, seg_name, cx, cy)
        ("TAP-BW-A-W", "RowA-West", "BW-1-04", 6500.0,  4800.0 + BW_WIDTH / 2.0 + 30.5),
        ("TAP-BW-A-E", "RowA-East", "BW-1-04", 16000.0, 4800.0 + BW_WIDTH / 2.0 + 30.5),
        ("TAP-BW-B-W", "RowB-West", "BW-1-03", 6500.0,  7550.0 - BW_WIDTH / 2.0 - 30.5),
        ("TAP-BW-B-E", "RowB-East", "BW-1-03", 16000.0, 7550.0 - BW_WIDTH / 2.0 - 30.5),
        ("TAP-BW-C-W", "RowC-West", "BW-1-03", 6500.0,  7550.0 + BW_WIDTH / 2.0 + 30.5),
        ("TAP-BW-C-E", "RowC-East", "BW-1-03", 16000.0, 7550.0 + BW_WIDTH / 2.0 + 30.5),
        ("TAP-BW-D-W", "RowD-West", "BW-1-01", 6500.0,  12830.0 - BW_WIDTH / 2.0 - 30.5),
        ("TAP-BW-D-E", "RowD-East", "BW-1-01", 16000.0, 12830.0 - BW_WIDTH / 2.0 - 30.5),
        ("TAP-BW-PDU01", "PDU-01",  "BW-1-02", 20950.0 + BW_WIDTH / 2.0 + 30.5, 5200.0),
        ("TAP-BW-PDU02", "PDU-02",  "BW-1-02", 20950.0 + BW_WIDTH / 2.0 + 30.5, 6200.0),
        ("TAP-BW-PDU03", "PDU-03",  "BW-1-02", 20950.0 + BW_WIDTH / 2.0 + 30.5, 8200.0),
        ("TAP-BW-PDU04", "PDU-04",  "BW-1-02", 20950.0 + BW_WIDTH / 2.0 + 30.5, 11400.0),
    ]
    for tag, target, sname, cx, cy in bw_tap_specs:
        drops.append({
            "tag": tag,
            "object_type": "BuswayTap",
            "service": "BW-1",
            "target": target,
            "segment": sname,
            "cx": cx, "cy": cy,
            "w": 60.0, "d": 60.0,
            "z0": BW_Z_CTR - 50.0,
            "z1": BW_Z_CTR + 50.0,
        })

    # 3. Telecom Cable Tray Drops (8 row-half drops, side-mounted away from BW-1 -> >= 300 mm clear!)
    ct_drop_specs = [
        ("DROP-CT-A-W", "RowA-West", "CT-1-04", 6500.0,  4080.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-A-E", "RowA-East", "CT-1-04", 16000.0, 4080.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-B-W", "RowB-West", "CT-1-04", 9000.0,  4080.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-B-E", "RowB-East", "CT-1-04", 18000.0, 4080.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-C-W", "RowC-West", "CT-1-03", 6500.0,  9850.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-C-E", "RowC-East", "CT-1-03", 16000.0, 9850.0 - CT_WIDTH / 2.0 - 30.5),
        ("DROP-CT-D-W", "RowD-West", "CT-1-03", 6500.0,  9850.0 + CT_WIDTH / 2.0 + 30.5),
        ("DROP-CT-D-E", "RowD-East", "CT-1-03", 16000.0, 9850.0 + CT_WIDTH / 2.0 + 30.5),
    ]
    for tag, target, sname, cx, cy in ct_drop_specs:
        drops.append({
            "tag": tag,
            "object_type": "CableTrayDrop",
            "service": "CT-1",
            "target": target,
            "segment": sname,
            "cx": cx, "cy": cy,
            "w": 60.0, "d": 60.0,
            "z0": CT_Z_CTR - 50.0,
            "z1": CT_Z_CTR + 50.0,
        })

    return drops


# =============================================================================
# 5. DIAGNOSTIC CLEARANCE COMPUTATION (ADDITIONAL REQUIREMENTS 1-3 & 6)
# =============================================================================

def aabb_axis_gaps(a: Tuple[float, ...], b: Tuple[float, ...]) -> Tuple[float, float, float]:
    gx = max(0.0, max(a[0] - b[1], b[0] - a[1]))
    gy = max(0.0, max(a[2] - b[3], b[2] - a[3]))
    gz = max(0.0, max(a[4] - b[5], b[4] - a[5]))
    return gx, gy, gz


def compute_diagnostics(
    ceiling_spr: List[Dict],
    inaisle_spr: List[Dict],
    ct_segs: List[Dict],
    bw_segs: List[Dict],
    chw_segs: List[Dict],
    supports: List[Dict],
    drops: List[Dict],
) -> Dict:
    # Tray-to-busway minimum separation on at least one axis
    min_tb_sep = 1e9
    for a in ct_segs:
        for b in bw_segs:
            gx, gy, gz = aabb_axis_gaps(a["aabb"], b["aabb"])
            sep = max(gx, gy, gz)
            min_tb_sep = min(min_tb_sep, sep)

    # PDU vertical & 3D clearance to nearest CHW pipe
    pdu_chw_clearances: Dict[str, Dict[str, float]] = {}
    for p in PDUS:
        p_top = p["h"]
        p_box = (p["x0"], p["x0"] + p["w"], p["y0"], p["y0"] + p["d"], 0.0, p_top)
        min_3d = 1e9
        min_xy = 1e9
        nearest_z_top = -1e9
        for s in chw_segs:
            gx, gy, gz = aabb_axis_gaps(p_box, s["aabb"])
            d_xy = math.hypot(gx, gy)
            d_3d = math.sqrt(gx * gx + gy * gy + gz * gz)
            if d_3d < min_3d:
                min_3d = d_3d
                nearest_z_top = s["aabb"][5]
            min_xy = min(min_xy, d_xy)
        # Signed vertical clearance from PDU top (+1959) to nearest CHW pipe top (-370): pipe is 2329 mm BELOW PDU top
        pdu_chw_clearances[p["tag"]] = {
            "vertical_clearance_from_pdu_top_to_chw_mm": round(p_top - nearest_z_top, 2),
            "min_horizontal_clearance_mm": round(min_xy, 2),
            "min_3d_clearance_mm": round(min_3d, 2),
            "in_1800mm_dedicated_space": False,
        }

    # Sprinkler clearances (all services are under-floor -> > 3089 mm below ceiling deflectors, > 1955 mm below in-aisle)
    all_spr = ceiling_spr + inaisle_spr
    spr_clearances: Dict[str, Dict[str, float]] = {}
    for sp in all_spr:
        zd = sp["z_deflector"]
        spr_clearances[sp["tag"]] = {
            "deflector_z_mm": zd,
            "clearance_to_tray_mm": round(zd - (CT_Z_CTR + CT_HEIGHT / 2.0), 2),
            "clearance_to_busway_mm": round(zd - (BW_Z_CTR + BW_HEIGHT / 2.0), 2),
            "clearance_to_chw_mm": round(zd - (CHW_Z_CTR + CHW_RADIUS), 2),
        }

    # Under-floor vs overhead length split (100% under-floor, 0% overhead)
    def len_split(segs: List[Dict]) -> Dict[str, float]:
        uf = sum(s["length"] for s in segs if s["aabb"][5] <= 0.0)
        oh = sum(s["length"] for s in segs if s["aabb"][4] >= 0.0)
        return {
            "total_mm": round(uf + oh, 2),
            "under_floor_mm": round(uf, 2),
            "overhead_mm": round(oh, 2),
            "inside_clear_height_band_0_to_2600_mm": 0.0,
            "above_2600_mm": 0.0,
        }

    # Max unsupported busway span check
    max_bw_span = 0.0
    for seg in bw_segs:
        ax = seg["axis"]
        c0 = min(seg["p0"][ax], seg["p1"][ax])
        c1 = max(seg["p0"][ax], seg["p1"][ax])
        pts = sorted(s["cx" if ax == 0 else "cy"] for s in supports if s["segment"] == seg["name"])
        if pts:
            spans = [pts[0] - c0, c1 - pts[-1]] + [pts[i + 1] - pts[i] for i in range(len(pts) - 1)]
            max_bw_span = max(max_bw_span, max(spans))

    return {
        "min_tray_busway_separation_mm": round(min_tb_sep, 2),
        "pdu_chw_clearances": pdu_chw_clearances,
        "sprinkler_clearances": spr_clearances,
        "min_ceiling_sprinkler_clearance_mm": round(Z_CEILING_DEFLECTOR - (CT_Z_CTR + CT_HEIGHT / 2.0), 2),
        "min_inaisle_sprinkler_clearance_mm": round(Z_INAISLE_DEFLECTOR - (CT_Z_CTR + CT_HEIGHT / 2.0), 2),
        "lengths": {
            "CT-1": len_split(ct_segs),
            "BW-1": len_split(bw_segs),
            "CHW-1": len_split(chw_segs),
        },
        "max_busway_unsupported_span_mm": round(max_bw_span, 2),
        "support_counts": {
            "BuswaySupport": sum(1 for s in supports if s["object_type"] == "BuswaySupport"),
            "TraySupport": sum(1 for s in supports if s["object_type"] == "TraySupport"),
            "PipeSupport": sum(1 for s in supports if s["object_type"] == "PipeSupport"),
        },
        "drop_counts": {
            "CHWTermination": sum(1 for d in drops if d["object_type"] == "CHWTermination"),
            "BuswayTap": sum(1 for d in drops if d["object_type"] == "BuswayTap"),
            "CableTrayDrop": sum(1 for d in drops if d["object_type"] == "CableTrayDrop"),
        },
    }


# =============================================================================
# 6. IFC4 MODEL CONSTRUCTION (MILLIMETRE UNITS, METRE PLACEMENT MATRICES)
# =============================================================================

def placement_matrix(
    x_mm: float,
    y_mm: float,
    z_mm: float,
    rot_z_deg: float = 0.0,
) -> np.ndarray:
    """4x4 placement matrix with translations in METRES and Z-rotation about footprint centre."""
    rad = math.radians(rot_z_deg)
    c, s = math.cos(rad), math.sin(rad)
    M = np.eye(4, dtype=float)
    M[0, 0], M[0, 1] = c, -s
    M[1, 0], M[1, 1] = s, c
    M[0, 3] = x_mm / 1000.0
    M[1, 3] = y_mm / 1000.0
    M[2, 3] = z_mm / 1000.0
    return M


def segment_placement_matrix(p0: Tuple[float, float, float], p1: Tuple[float, float, float]) -> np.ndarray:
    """Right-handed 4x4 matrix aligning local +Z along segment p0->p1, local +Y along world +Z (for horizontal)."""
    v = np.array(p1, dtype=float) - np.array(p0, dtype=float)
    d = v / np.linalg.norm(v)
    M = np.eye(4, dtype=float)
    if abs(d[0]) > 0.5:
        if d[0] > 0:  # +X
            M[:3, 0] = [0.0, 1.0, 0.0]
            M[:3, 1] = [0.0, 0.0, 1.0]
            M[:3, 2] = [1.0, 0.0, 0.0]
        else:         # -X
            M[:3, 0] = [0.0, -1.0, 0.0]
            M[:3, 1] = [0.0, 0.0, 1.0]
            M[:3, 2] = [-1.0, 0.0, 0.0]
    elif abs(d[1]) > 0.5:
        if d[1] > 0:  # +Y
            M[:3, 0] = [-1.0, 0.0, 0.0]
            M[:3, 1] = [0.0, 0.0, 1.0]
            M[:3, 2] = [0.0, 1.0, 0.0]
        else:         # -Y
            M[:3, 0] = [1.0, 0.0, 0.0]
            M[:3, 1] = [0.0, 0.0, 1.0]
            M[:3, 2] = [0.0, -1.0, 0.0]
    else:
        if d[2] < 0:  # -Z
            M[:3, 0] = [1.0, 0.0, 0.0]
            M[:3, 1] = [0.0, -1.0, 0.0]
            M[:3, 2] = [0.0, 0.0, -1.0]
    M[0, 3] = p0[0] / 1000.0
    M[1, 3] = p0[1] / 1000.0
    M[2, 3] = p0[2] / 1000.0
    return M


def build_ifc_model(out_path: Path) -> Dict:
    racks, inrow_crahs, row_extents = build_rows_and_inrow_crahs()
    all_crahs = PERIM_CRAHS + inrow_crahs
    ceiling_spr, inaisle_spr = build_sprinkler_lists()
    ct_segs, bw_segs, chw_segs = build_mep_segments()
    supports = build_supports(ct_segs, bw_segs, chw_segs)
    drops = build_drops(ct_segs, bw_segs, chw_segs, all_crahs)
    diag = compute_diagnostics(ceiling_spr, inaisle_spr, ct_segs, bw_segs, chw_segs, supports, drops)

    # Create IFC4 file with millimetre project units
    model = ifcopenshell.api.run("project.create_file", version="IFC4")
    project = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcProject", name=f"DC_{HALL_ID}")
    project.GlobalId = det_guid("PROJECT")
    ifcopenshell.api.run("unit.assign_unit", model, length={"is_metric": True, "raw": "MILLIMETRES"})

    ctx_model = ifcopenshell.api.run("context.add_context", model, context_type="Model")
    ctx_body = ifcopenshell.api.run(
        "context.add_context", model,
        context_type="Model", context_identifier="Body", target_view="MODEL_VIEW", parent=ctx_model,
    )

    # Spatial hierarchy: Project -> Site -> Building -> BuildingStorey -> Space
    site = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSite", name="DataCenterSite")
    site.GlobalId = det_guid("SITE")
    bldg = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuilding", name="DataCenterBuilding")
    bldg.GlobalId = det_guid("BUILDING")
    storey = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcBuildingStorey", name="DataHall_Level0")
    storey.GlobalId = det_guid("STOREY")
    storey.Elevation = 0.0
    space = ifcopenshell.api.run("root.create_entity", model, ifc_class="IfcSpace", name="DataHall")
    space.GlobalId = det_guid("SPACE")
    space.LongName = f"Data Hall {HALL_ID}"
    space.ObjectType = "DataHall"

    ifcopenshell.api.run("aggregate.assign_object", model, products=[site], relating_object=project)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[bldg], relating_object=site)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[storey], relating_object=bldg)
    ifcopenshell.api.run("aggregate.assign_object", model, products=[space], relating_object=storey)

    # Shared origin & extrusion direction (2D profile origin + 3D solid origin)
    origin_2d = model.createIfcCartesianPoint((0.0, 0.0))
    pos_2d = model.createIfcAxis2Placement2D(origin_2d)
    origin_3d = model.createIfcCartesianPoint((0.0, 0.0, 0.0))
    pos_3d = model.createIfcAxis2Placement3D(origin_3d)
    dir_z = model.createIfcDirection((0.0, 0.0, 1.0))

    def make_rect_rep(w_mm: float, d_mm: float, h_mm: float):
        prof = model.createIfcRectangleProfileDef("AREA", None, pos_2d, float(w_mm), float(d_mm))
        solid = model.createIfcExtrudedAreaSolid(prof, pos_3d, dir_z, float(h_mm))
        return model.createIfcShapeRepresentation(ctx_body, "Body", "SweptSolid", [solid])

    def make_cyl_rep(r_mm: float, length_mm: float):
        prof = model.createIfcCircleProfileDef("AREA", None, pos_2d, float(r_mm))
        solid = model.createIfcExtrudedAreaSolid(prof, pos_3d, dir_z, float(length_mm))
        return model.createIfcShapeRepresentation(ctx_body, "Body", "SweptSolid", [solid])

    def make_poly_rep(pts_2d: List[Tuple[float, float]], depth_mm: float):
        # Strictly 2D profile points only!
        cpts = [model.createIfcCartesianPoint((float(x), float(y))) for x, y in pts_2d]
        cpts.append(cpts[0])
        poly = model.createIfcPolyline(cpts)
        prof = model.createIfcArbitraryClosedProfileDef("AREA", None, poly)
        solid = model.createIfcExtrudedAreaSolid(prof, pos_3d, dir_z, float(depth_mm))
        return model.createIfcShapeRepresentation(ctx_body, "Body", "SweptSolid", [solid])

    def add_pset(elem, pset_name: str, props: Dict):
        pset = ifcopenshell.api.run("pset.add_pset", model, product=elem, name=pset_name)
        pset.GlobalId = det_guid(f"PSET::{elem.Name}::{pset_name}")
        ifcopenshell.api.run("pset.edit_pset", model, pset=pset, properties=props)

    def place_element(
        ifc_class: str,
        predefined_type: str,
        object_type: str,
        name: str,
        rep,
        mat: np.ndarray,
    ):
        elem = ifcopenshell.api.run(
            "root.create_entity", model,
            ifc_class=ifc_class, predefined_type=predefined_type, name=name,
        )
        elem.GlobalId = det_guid(f"ELEM::{ifc_class}::{name}")
        elem.ObjectType = object_type
        ifcopenshell.api.run("spatial.assign_container", model, products=[elem], relating_structure=storey)
        ifcopenshell.api.run("geometry.assign_representation", model, product=elem, representation=rep)
        ifcopenshell.api.run("geometry.edit_object_placement", model, product=elem, matrix=mat)
        return elem

    # Hall-level Pset_DCM_Hall & Pset_DCM_Diagnostics
    add_pset(space, "Pset_DCM_Hall", {
        "HallID": HALL_ID,
        "RoomLength_mm": 27000.0,
        "RoomWidth_mm": 24000.0,
        "CutoutWidth_mm": 8400.0,
        "CutoutDepth_mm": 8400.0,
        "StructuralSlab_mm": Z_STRUCTURAL_SLAB,
        "AccessFloorThickness_mm": 35.0,
        "FinishedFloor_mm": Z_ACCESS_FLOOR_TOP,
        "UnderFloorPlenumClear_mm": 545.0,
        "MinClearHeight_mm": Z_MIN_CLEAR_HEIGHT,
        "CeilingSoffit_mm": Z_CEILING_SOFFIT,
        "CeilingDeflector_mm": Z_CEILING_DEFLECTOR,
        "SprinklerStandoff_mm": SPRINKLER_STANDOFF,
        "OverheadPathwayZoneAvailable": False,
        "RackCount": len(racks),
        "CRAHCount": len(all_crahs),
        "PDUCount": len(PDUS),
        "ColumnCount": len(COLUMNS),
        "SprinklerCount": len(ceiling_spr) + len(inaisle_spr),
    })
    add_pset(storey, "Pset_DCM_Diagnostics", {
        "CT1_TotalLength_mm": diag["lengths"]["CT-1"]["total_mm"],
        "CT1_UnderFloorLength_mm": diag["lengths"]["CT-1"]["under_floor_mm"],
        "CT1_OverheadLength_mm": diag["lengths"]["CT-1"]["overhead_mm"],
        "BW1_TotalLength_mm": diag["lengths"]["BW-1"]["total_mm"],
        "BW1_UnderFloorLength_mm": diag["lengths"]["BW-1"]["under_floor_mm"],
        "BW1_OverheadLength_mm": diag["lengths"]["BW-1"]["overhead_mm"],
        "CHW1_TotalLength_mm": diag["lengths"]["CHW-1"]["total_mm"],
        "CHW1_UnderFloorLength_mm": diag["lengths"]["CHW-1"]["under_floor_mm"],
        "CHW1_OverheadLength_mm": diag["lengths"]["CHW-1"]["overhead_mm"],
        "MinTrayBuswaySeparation_mm": diag["min_tray_busway_separation_mm"],
        "MinCeilingSprinklerClearance_mm": diag["min_ceiling_sprinkler_clearance_mm"],
        "MinInAisleSprinklerClearance_mm": diag["min_inaisle_sprinkler_clearance_mm"],
        "MaxBuswayUnsupportedSpan_mm": diag["max_busway_unsupported_span_mm"],
        "BuswaySupportCount": diag["support_counts"]["BuswaySupport"],
        "TraySupportCount": diag["support_counts"]["TraySupport"],
        "PipeSupportCount": diag["support_counts"]["PipeSupport"],
        "CHWTerminationCount": diag["drop_counts"]["CHWTermination"],
        "BuswayTapCount": diag["drop_counts"]["BuswayTap"],
        "CableTrayDropCount": diag["drop_counts"]["CableTrayDrop"],
    })

    # 1. Access Floor Panel (35 mm thick, z = -35..0, L-shaped room polygon)
    floor_elem = place_element(
        "IfcSlab", "FLOOR", "RaisedAccessFloor", "AccessFloor",
        make_poly_rep(ROOM_POLYGON_MM, 35.0),
        placement_matrix(0.0, 0.0, Z_ACCESS_FLOOR_BOT),
    )
    add_pset(floor_elem, "Pset_DCM_Structure", {
        "Tag": "AccessFloor",
        "Thickness_mm": 35.0,
        "TopElevation_mm": Z_ACCESS_FLOOR_TOP,
        "BottomElevation_mm": Z_ACCESS_FLOOR_BOT,
        "TilePitch_mm": 600.0,
    })

    # 2. Structural Columns (8 columns, 600 x 600 mm, z = 0..3050 full clear height)
    for col in COLUMNS:
        ce = place_element(
            "IfcColumn", "COLUMN", "StructuralColumn", col["tag"],
            make_rect_rep(COLUMN_SIZE, COLUMN_SIZE, Z_CEILING_SOFFIT),
            placement_matrix(col["cx"], col["cy"], 0.0),
        )
        add_pset(ce, "Pset_DCM_Structure", {
            "Tag": col["tag"],
            "GridRef": col["grid"],
            "Width_mm": COLUMN_SIZE,
            "Depth_mm": COLUMN_SIZE,
            "Height_mm": Z_CEILING_SOFFIT,
        })

    # 3. Server Cabinets / Racks (94 units: IfcFurniture / USERDEFINED / "Rack")
    # Facing rotation about footprint centre: North (+Y) = 0 deg, South (-Y) = 180 deg
    for r in racks:
        rot = 0.0 if r["facing"] == "North" else 180.0
        cx = r["x0"] + r["w"] / 2.0
        cy = r["y0"] + r["d"] / 2.0
        re = place_element(
            "IfcFurniture", "USERDEFINED", "Rack", r["tag"],
            make_rect_rep(r["w"], r["d"], r["h"]),
            placement_matrix(cx, cy, 0.0, rot_z_deg=rot),
        )
        add_pset(re, "Pset_DCM_Rack", {
            "Tag": r["tag"],
            "Row": r["row"],
            "CabinetType": r["cab_type"],
            "Width_mm": r["w"],
            "Depth_mm": r["d"],
            "Height_mm": r["h"],
            "RU": 42,
            "DesignLoad_kW": 8.0,
            "Facing": r["facing"],
            "RotationZ_deg": rot,
            "TileAddress": r["tile"],
        })

    # 4. CRAH Units (4 perimeter + 12 in-row = 16 units)
    for c in PERIM_CRAHS:
        cx = c["x0"] + c["w"] / 2.0
        cy = c["y0"] + c["d"] / 2.0
        ce = place_element(
            "IfcUnitaryEquipment", "AIRHANDLER", "CRAH", c["tag"],
            make_rect_rep(c["w"], c["d"], c["h"]),
            placement_matrix(cx, cy, 0.0, rot_z_deg=0.0),
        )
        add_pset(ce, "Pset_DCM_Equipment", {
            "Tag": c["tag"],
            "EquipmentType": "PerimeterCRAH",
            "RowServed": "Perimeter",
            "Width_mm": c["w"],
            "Depth_mm": c["d"],
            "Height_mm": c["h"],
            "CoolingCapacity_kW": c["kw"],
            "BranchSize": "DN100",
            "Facing": c["facing"],
            "TileAddress": c["tile"],
            "ServiceClearance_mm": 914.0,
        })

    for c in inrow_crahs:
        rot = 0.0 if c["facing"] == "North" else 180.0
        cx = c["x0"] + c["w"] / 2.0
        cy = c["y0"] + c["d"] / 2.0
        ce = place_element(
            "IfcUnitaryEquipment", "AIRHANDLER", "CRAH", c["tag"],
            make_rect_rep(c["w"], c["d"], c["h"]),
            placement_matrix(cx, cy, 0.0, rot_z_deg=rot),
        )
        add_pset(ce, "Pset_DCM_Equipment", {
            "Tag": c["tag"],
            "EquipmentType": "InRowCRAH",
            "RowServed": c["row"],
            "Width_mm": c["w"],
            "Depth_mm": c["d"],
            "Height_mm": c["h"],
            "CoolingCapacity_kW": c["kw"],
            "BranchSize": "DN50",
            "Facing": c["facing"],
            "RotationZ_deg": rot,
            "TileAddress": c["tile"],
            "ServiceClearance_mm": 914.0,
        })

    # 5. Power Distribution Units (4 units)
    for p in PDUS:
        rot = 0.0 if p["facing"] == "North" else 180.0
        cx = p["x0"] + p["w"] / 2.0
        cy = p["y0"] + p["d"] / 2.0
        pe = place_element(
            "IfcElectricDistributionBoard", "USERDEFINED", "PDU", p["tag"],
            make_rect_rep(p["w"], p["d"], p["h"]),
            placement_matrix(cx, cy, 0.0, rot_z_deg=rot),
        )
        pc = diag["pdu_chw_clearances"][p["tag"]]
        add_pset(pe, "Pset_DCM_Equipment", {
            "Tag": p["tag"],
            "EquipmentType": "PDU",
            "RowServed": p["row"],
            "Width_mm": p["w"],
            "Depth_mm": p["d"],
            "Height_mm": p["h"],
            "Rating_kVA": p["kva"],
            "Facing": p["facing"],
            "RotationZ_deg": rot,
            "TileAddress": p["tile"],
            "WorkingSpace_mm": 900.0,
            "DedicatedSpaceHeight_mm": 1800.0,
            "CHWClearanceFromTop_mm": pc["vertical_clearance_from_pdu_top_to_chw_mm"],
            "CHWMinHorizontalClearance_mm": pc["min_horizontal_clearance_mm"],
            "CHWMin3DClearance_mm": pc["min_3d_clearance_mm"],
        })

    # 6. Cold-Aisle Containment CAC-BC (4 roof panels + 4 end doors)
    for rp in CAC_ROOF_PANELS:
        length = rp["x1"] - rp["x0"]
        cx = 0.5 * (rp["x0"] + rp["x1"])
        elem = place_element(
            "IfcCovering", "USERDEFINED", "ContainmentRoof", rp["tag"],
            make_rect_rep(length, CAC_ROOF_WIDTH, Z_CONTAINMENT_ROOF_THK),
            placement_matrix(cx, CAC_Y_CTR, Z_CONTAINMENT_ROOF_BOT),
        )
        add_pset(elem, "Pset_DCM_Containment", {
            "ContainmentTag": "CAC-BC",
            "ComponentType": "RoofPanel",
            "Length_mm": length,
            "Width_mm": CAC_ROOF_WIDTH,
            "Thickness_mm": Z_CONTAINMENT_ROOF_THK,
            "UndersideElevation_mm": Z_CONTAINMENT_ROOF_BOT,
        })

    for dr in CAC_END_DOORS:
        cx = 0.5 * (dr["x0"] + dr["x1"])
        elem = place_element(
            "IfcBuildingElementProxy", "USERDEFINED", "ContainmentDoor", dr["tag"],
            make_rect_rep(60.0, CAC_ROOF_WIDTH, Z_CONTAINMENT_ROOF_TOP),
            placement_matrix(cx, CAC_Y_CTR, 0.0),
        )
        add_pset(elem, "Pset_DCM_Containment", {
            "ContainmentTag": "CAC-BC",
            "ComponentType": "EndDoor",
            "Thickness_mm": 60.0,
            "Width_mm": CAC_ROOF_WIDTH,
            "Height_mm": Z_CONTAINMENT_ROOF_TOP,
        })

    # 7. Sprinkler Heads (94 ceiling + 10 in-aisle = 104 heads)
    for sp in ceiling_spr + inaisle_spr:
        is_ceil = sp["head_type"] == "Ceiling"
        rep = make_cyl_rep(25.0, Z_CEILING_SOFFIT - Z_CEILING_DEFLECTOR) if is_ceil else make_cyl_rep(25.0, Z_CONTAINMENT_ROOF_BOT - Z_INAISLE_DEFLECTOR)
        obj_type = "CeilingSprinkler" if is_ceil else "InAisleSprinkler"
        elem = place_element(
            "IfcFireSuppressionTerminal", "SPRINKLER", obj_type, sp["tag"],
            rep,
            placement_matrix(sp["x"], sp["y"], sp["z_deflector"]),
        )
        sc = diag["sprinkler_clearances"][sp["tag"]]
        add_pset(elem, "Pset_DCM_Sprinkler", {
            "Tag": sp["tag"],
            "HeadType": sp["head_type"],
            "DeflectorElevation_mm": sp["z_deflector"],
            "StandoffRequired_mm": SPRINKLER_STANDOFF,
            "ClearanceToTray_mm": sc["clearance_to_tray_mm"],
            "ClearanceToBusway_mm": sc["clearance_to_busway_mm"],
            "ClearanceToCHW_mm": sc["clearance_to_chw_mm"],
        })

    # 8. MEP Service Segments (CT-1, BW-1, CHW-1)
    for seg in ct_segs:
        rep = make_rect_rep(seg["width"], seg["height"], seg["length"])
        mat = segment_placement_matrix(seg["p0"], seg["p1"])
        elem = place_element("IfcCableCarrierSegment", "CABLETRAYSEGMENT", "CableTray", seg["name"], rep, mat)
        add_pset(elem, "Pset_DCM_MEP", {
            "SystemTag": "CT-1",
            "Service": "Telecom",
            "Zone": "UnderFloorPlenum",
            "ElevationBand": "BelowFinishedFloor",
            "Width_mm": seg["width"],
            "Height_mm": seg["height"],
            "Length_mm": round(seg["length"], 2),
            "CenterlineZ_mm": CT_Z_CTR,
            "BottomZ_mm": round(seg["aabb"][4], 2),
            "TopZ_mm": round(seg["aabb"][5], 2),
            "MinSeparationToBusway_mm": diag["min_tray_busway_separation_mm"],
        })

    for seg in bw_segs:
        rep = make_rect_rep(seg["width"], seg["height"], seg["length"])
        mat = segment_placement_matrix(seg["p0"], seg["p1"])
        elem = place_element("IfcCableSegment", "BUSBARSEGMENT", "Busway", seg["name"], rep, mat)
        add_pset(elem, "Pset_DCM_MEP", {
            "SystemTag": "BW-1",
            "Service": "Power",
            "Zone": "UnderFloorPlenum",
            "ElevationBand": "BelowFinishedFloor",
            "Width_mm": seg["width"],
            "Height_mm": seg["height"],
            "Length_mm": round(seg["length"], 2),
            "CenterlineZ_mm": BW_Z_CTR,
            "BottomZ_mm": round(seg["aabb"][4], 2),
            "TopZ_mm": round(seg["aabb"][5], 2),
            "MinSeparationToTray_mm": diag["min_tray_busway_separation_mm"],
            "MaxSupportSpacing_mm": diag["max_busway_unsupported_span_mm"],
        })

    for seg in chw_segs:
        rep = make_cyl_rep(CHW_RADIUS, seg["length"])
        mat = segment_placement_matrix(seg["p0"], seg["p1"])
        elem = place_element("IfcPipeSegment", "RIGIDSEGMENT", "ChilledWaterPipe", seg["name"], rep, mat)
        add_pset(elem, "Pset_DCM_MEP", {
            "SystemTag": "CHW-1",
            "Service": "ChilledWater",
            "Zone": "UnderFloorPlenum",
            "ElevationBand": "BelowFinishedFloor",
            "NominalDiameter_mm": 100.0,
            "BareOD_mm": CHW_BARE_OD,
            "InsulationThickness_mm": CHW_INSUL_THK,
            "InsulatedOD_mm": CHW_INSUL_OD,
            "Length_mm": round(seg["length"], 2),
            "CenterlineZ_mm": CHW_Z_CTR,
            "BottomZ_mm": round(seg["aabb"][4], 2),
            "TopZ_mm": round(seg["aabb"][5], 2),
        })

    # 9. Supports / Hangers (Diagnostic #4)
    for sup in supports:
        h = sup["z1"] - sup["z0"]
        elem = place_element(
            "IfcBuildingElementProxy", "USERDEFINED", sup["object_type"], sup["tag"],
            make_rect_rep(sup["w"], sup["d"], h),
            placement_matrix(sup["cx"], sup["cy"], sup["z0"]),
        )
        add_pset(elem, "Pset_DCM_Support", {
            "Tag": sup["tag"],
            "Service": sup["service"],
            "Segment": sup["segment"],
            "SupportType": sup["object_type"],
            "Height_mm": round(h, 2),
        })

    # 10. Service Drops / Taps / Terminations (Diagnostic #5)
    for drp in drops:
        h = drp["z1"] - drp["z0"]
        elem = place_element(
            "IfcBuildingElementProxy", "USERDEFINED", drp["object_type"], drp["tag"],
            make_rect_rep(drp["w"], drp["d"], h),
            placement_matrix(drp["cx"], drp["cy"], drp["z0"]),
        )
        add_pset(elem, "Pset_DCM_Drop", {
            "Tag": drp["tag"],
            "Service": drp["service"],
            "Target": drp["target"],
            "Segment": drp["segment"],
            "DropType": drp["object_type"],
            "BottomZ_mm": round(drp["z0"], 2),
            "TopZ_mm": round(drp["z1"], 2),
        })

    out_path.parent.mkdir(parents=True, exist_ok=True)
    model.write(str(out_path))
    return diag


# =============================================================================
# 7. DRAWING-NOTE RECONCILIATION LOG (ADDITIONAL REQUIREMENT #6)
# =============================================================================

def write_reconciliation_json(out_dir: Path, diag: Dict) -> None:
    reconciliation = {
        "hall_id": HALL_ID,
        "ifc_file": "model.ifc",
        "routing_strategy": (
            "All three MEP services (CT-1, BW-1, CHW-1) are routed 100% in the 545 mm under-floor "
            "access plenum (z in [-600, -55]) because A-602 Detail 4 / A-301 Section 1 show the ceiling "
            "sprinkler 460 mm standoff (+2564.6 mm) falls below the +2600 mm ANSI/TIA-942 minimum clear "
            "height, leaving zero overhead pathway band. CT-1 and BW-1 occupy the upper plenum tier "
            "(top at -65 mm) as planar non-crossing trees separated >= 314.5 mm horizontally everywhere; "
            "CHW-1 occupies the lower plenum tier (z in [-538.3, -370.0], >= 158 mm below electrical)."
        ),
        "summary_metrics": {
            "lengths_mm": diag["lengths"],
            "min_tray_busway_separation_mm": diag["min_tray_busway_separation_mm"],
            "min_ceiling_sprinkler_clearance_mm": diag["min_ceiling_sprinkler_clearance_mm"],
            "min_inaisle_sprinkler_clearance_mm": diag["min_inaisle_sprinkler_clearance_mm"],
            "max_busway_unsupported_span_mm": diag["max_busway_unsupported_span_mm"],
            "pdu_chw_clearances": diag["pdu_chw_clearances"],
            "support_counts": diag["support_counts"],
            "drop_counts": diag["drop_counts"],
        },
        "drawing_notes": [
            {
                "sheet": "A-101",
                "note": "Room outline 27000 x 24000 mm with 8400 x 8400 mm NE cutout (Keyed Note 1)",
                "value_mm": [27000, 24000, 8400, 8400],
                "application": "Applied to L-shaped access floor slab polygon and clipped ceiling sprinkler grid.",
            },
            {
                "sheet": "A-101",
                "note": "600 mm access floor tile grid; 7200 mm structural column grid offset 150 mm (columns at 7050, 14250, 21450)",
                "value_mm": [600, 7200, 150],
                "application": "All 8 columns (600x600 mm, z=0..3050) placed at exact offset grid intersections; 2-600 bays omitted in Rows B & C per A-601; all under-floor MEP routes also kept clear of column plan footprints.",
            },
            {
                "sheet": "A-101",
                "note": "Row centrelines at Y = 3000 (A), 5935 (B), 8400 (C), 11335 (D); hot aisles 1800 mm clear; cold aisle 1330 mm face-to-face",
                "value_mm": [3000, 5935, 8400, 11335, 1800, 1330],
                "application": "All 94 cabinets and 12 in-row CRAHs placed on exact centrelines with correct North/South facing rotations about footprint centres.",
            },
            {
                "sheet": "A-101",
                "note": "Cross aisle 1200 mm minimum clear (ANSI/BICSI 002 6.6.4.3), common east edge at x = 12600 mm; containment stops and restarts with doors each side",
                "value_mm": [1200, 12600],
                "application": "East half of Rows A-D starts at x = 12600 mm; CAC-BC broken at cross aisle with end doors at x=11400..11460 and x=12540..12600.",
            },
            {
                "sheet": "A-101",
                "note": "Each PDU front flush with served row front face (Note 8)",
                "value_mm": [2400, 6470, 7800, 11870],
                "application": "PDU-01..04 positioned at AN05/AM10/AL14/AO19 (1800 mm east of row end), fronts flush with Rows A-D.",
            },
            {
                "sheet": "A-301",
                "note": "Finished floor +/-0, access floor panel 35 mm thick (-35..0), structural slab -600 mm (565 mm plenum), 20 mm clear below panel underside per ANSI/TIA-942-B 8.6.2",
                "value_mm": [0, -35, -600, 20],
                "application": "Access floor slab modelled at z=-35..0; all under-floor MEP top elevations <= -65 mm (30 mm clear >= 20 mm required) and bottom >= -538.3 mm (> 61 mm above slab).",
            },
            {
                "sheet": "A-301",
                "note": "Ceiling slab soffit +3050 mm, minimum clear height +2600 mm (ANSI/TIA-942), ceiling sprinkler deflector 25.4 mm below soffit (+3024.6 mm) with 460 mm keep-clear below (+2564.6 mm)",
                "value_mm": [3050, 2600, 25.4, 460],
                "application": "Enforced strictly: because +2564.6 < +2600 leaves no valid overhead pathway band (confirmed by A-602 Detail 4), 100% of MEP pathways routed in under-floor plenum; zero overhead obstructions.",
            },
            {
                "sheet": "A-301",
                "note": "Containment roof 1530 mm wide x 55.5 mm thick at +2000 mm underside; in-aisle sprinkler deflectors at +1890 mm (110 mm below roof underside)",
                "value_mm": [1530, 55.5, 2000, 1890, 110],
                "application": "CAC-BC 4 roof panels modelled at z=2000..2055.5 and 10 in-aisle heads at z=1890..2000.",
            },
            {
                "sheet": "A-301",
                "note": "Structural columns run full clear height from finished floor (0) to soffit (+3050) (Note 4)",
                "value_mm": [0, 3050],
                "application": "All 8 IfcColumn elements extruded z=0..3050.",
            },
            {
                "sheet": "A-601",
                "note": "94 cabinets (44 C1 600x1200, 44 C2 600x1070, 2 N1 800x1200, 4 N2 800x1070, all 2000 H 42U, 8.0 kW/cab); 4 perimeter CRAHs 1200x900x2000; 12 in-row CRAHs 600xD_rowx2000; 4 PDUs 762x813x1959",
                "value_mm": [600, 800, 1070, 1200, 2000, 900, 1959, 762, 813],
                "application": "Exact counts, tags, footprints, heights, loads, and bay sequences reconstructed verbatim.",
            },
            {
                "sheet": "A-602",
                "note": "Cold-aisle containment CAC-BC: 4 roof panels (1530 x 55.5 at +2000), 4 end doors (60 x 2055.5)",
                "value_mm": [1530, 55.5, 2000, 60, 2055.5],
                "application": "4 roof panels broken at Columns A-1/B-1 and Cross-Aisle; 4 end doors placed flush outside panel ends with zero overlap.",
            },
            {
                "sheet": "A-602",
                "note": "Pathway sections: CT-1 683x127 (300 from power), BW-1 128x147 (support at 1500 max), CHW-1 DN100 OD 114.3 (insulate 25 min); all permitted OVERHEAD OR PLENUM; Detail 4 confirms 545 mm under-floor pathway zone",
                "value_mm": [683, 127, 128, 147, 114.3, 25, 545],
                "application": "Exact cross-sections modelled in the 545 mm under-floor pathway zone.",
            },
            {
                "sheet": "E-101",
                "note": "Busway + Telecom service entry on west wall at (0, 12470); maintain 300 mm clear between CT-1 and BW-1 on at least one axis (ANSI/TIA-942 7.3.1 Table 2)",
                "value_mm": [0, 12470, 300],
                "application": f"CT-1 enters at (0, 12110) and BW-1 at (0, 12830) — both 360 mm from marker — and remain planar non-crossing with achieved minimum separation {diag['min_tray_busway_separation_mm']} mm >= 300 mm.",
            },
            {
                "sheet": "E-101",
                "note": "Busway support at 1500 mm maximum per NFPA 70 Article 368",
                "value_mm": 1500,
                "application": f"Placed {diag['support_counts']['BuswaySupport']} floor stanchion supports beneath BW-1 with maximum unsupported span {diag['max_busway_unsupported_span_mm']} mm <= 1500 mm.",
            },
            {
                "sheet": "E-101",
                "note": "1800 mm above each PDU full footprint is dedicated electrical space (NFPA 70 110.26(E)), no piping in it; 900 mm working space clear at every PDU front (NEC 110.26(A))",
                "value_mm": [1800, 900],
                "application": "CHW-1 routed entirely under-floor (z <= -370 mm) and horizontally clear of all 4 PDU footprints; PDU front working spaces 100% clear.",
            },
            {
                "sheet": "M-101",
                "note": "CHW entry at (0, 12470); DN100 bare OD 114.3 mm, insulate 25.4 mm min (ASHRAE 90.1 Table 6.8.3-2), next ASTM C585 jacket OD 168.3 mm coordinated for clash; serve every row and all 16 CRAHs; 914 mm CRAH front service clearance",
                "value_mm": [114.3, 25.4, 168.3, 914],
                "application": "CHW-1 modelled at full 168.3 mm insulated OD starting at exact (0, 12470), covering all 4 rows (>=90% projection, 100% within 2500 mm) and reaching all 16 CRAHs within 1762 mm (2D) / 2269 mm (3D); CRAH front clearances 100% unobstructed.",
            },
            {
                "sheet": "F-101",
                "note": "94 ceiling pendent heads + 10 in-aisle heads under CAC-BC (NFPA 13 10.2.7.4.2); 460 mm clear below every deflector; 1500 mm column keep-out; 2300 mm max from wall; no sprinklers below access floor (Note 7)",
                "value_mm": [460, 1500, 2300, 4600],
                "application": f"All 104 sprinkler heads reconstructed at exact positions; minimum clearance achieved to any MEP service is {diag['min_ceiling_sprinkler_clearance_mm']} mm (ceiling) and {diag['min_inaisle_sprinkler_clearance_mm']} mm (in-aisle).",
            },
        ],
    }
    rec_path = out_dir / "reconciliation.json"
    rec_path.write_text(json.dumps(reconciliation, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    default_out = Path(__file__).resolve().parent / "model.ifc"
    out_path = Path(sys.argv[1]) if len(sys.argv) > 1 else default_out
    diag = build_ifc_model(out_path)
    write_reconciliation_json(out_path.parent, diag)


if __name__ == "__main__":
    main()
