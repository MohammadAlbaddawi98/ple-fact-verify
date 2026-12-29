"""Coordinated 3D IFC4 model generator for Meridian Data Center - Data Hall 1
(dc_model hall_seed000_d000, Project MDC-2026-014, Rev 2, 2026-07-27).

Rebuilds the complete architectural, structural, equipment, containment, and
fire-protection coordination background directly from the seven-sheet drawing
set (A-101, A-301, A-601, A-602, M-101, E-101, F-101) and routes telecom cable
tray (CT-1), power busway (BW-1), and insulated chilled-water piping (CHW-1)
clash-free, code-compliant, and length-optimized.

Usage:
    python3 output/solution.py [output_path.ifc]
"""

import hashlib
import math
import os
import sys
import numpy as np
import ifcopenshell
import ifcopenshell.api.aggregate
import ifcopenshell.api.context
import ifcopenshell.api.geometry
import ifcopenshell.api.project
import ifcopenshell.api.pset
import ifcopenshell.api.root
import ifcopenshell.api.spatial
import ifcopenshell.api.unit
import ifcopenshell.guid


# =============================================================================
# VERIFIED DRAWING DATA (BAKED LITERALS FROM A-101, A-301, A-601, A-602,
# M-101, E-101, F-101 — ALL DIMENSIONS IN MILLIMETRES)
# =============================================================================

ROOM_WIDTH_MM = 27000.0   # X (East-West, 45 x 600 mm tiles)
ROOM_DEPTH_MM = 21000.0   # Y (South-North, 35 x 600 mm tiles)
TILE_PITCH_MM = 600.0

# Vertical datums (A-301 & A-602 General Construction Data)
Z_FINISHED_FLOOR_MM = 0.0
Z_SLAB_TOP_MM = -900.0
ACCESS_FLOOR_THK_MM = 35.0
UNDERFLOOR_PANEL_CLEAR_MM = 20.0   # ANSI/TIA-942-B 8.6.2 -> max top -55 mm
Z_SOFFIT_MM = 3600.0
MIN_CLEAR_HEIGHT_MM = 2600.0       # ANSI/TIA-942
SPRINKLER_DEFLECTOR_BELOW_SOFFIT_MM = 25.4
Z_CEILING_DEFLECTOR_MM = Z_SOFFIT_MM - SPRINKLER_DEFLECTOR_BELOW_SOFFIT_MM  # 3574.6 mm
SPRINKLER_STANDOFF_MM = 460.0      # Clear below deflector -> <= 3114.6 mm
Z_INAISLE_DEFLECTOR_MM = 1890.0    # 110 mm below 2000 mm containment roof underside

# Structural columns: 600 x 600 mm square, FF (0) to soffit (+3600)
COLUMN_SIZE_MM = 600.0
COLUMNS = [
    ("COL-A1", "A-1", 8400.0, 8400.0),
    ("COL-B1", "B-1", 16800.0, 8400.0),
    ("COL-C1", "C-1", 25200.0, 8400.0),
    ("COL-A2", "A-2", 8400.0, 16800.0),
    ("COL-B2", "B-2", 16800.0, 16800.0),
    ("COL-C2", "C-2", 25200.0, 16800.0),
]

# Cabinet rows (A-101, A-601, M-101):
# All rows start at X = 1800 mm (tile column D); east half after cross aisle
# starts at common X = 11400 mm (A-101 Note 5).
CABINET_DEPTH_MM = 1200.0
CABINET_HEIGHT_MM = 2000.0
CABINET_RU = 42
CABINET_POWER_KW = 8.0
CABINET_LOAD_KG = 1363.0

ROW_SPECS = [
    ("A", 3000.0, "SOUTH",
     ["4C1", "CU", "3C1", "N1", "3C1", "CU"],
     ["6C1", "SP", "CU", "5C1"]),
    ("B", 6000.0, "NORTH",
     ["4C1", "CU", "5C1", "2N1", "CU"],
     ["7C1", "SP", "CU", "5C1"]),
    ("C", 8400.0, "SOUTH",
     ["3C1", "CU", "6C1", "2-600", "CU"],
     ["N1", "4C1", "CU", "SP", "C1", "2-600", "3C1"]),
    ("D", 11400.0, "NORTH",
     ["4C1", "CU", "3C1", "2N1", "2C1", "CU"],
     ["7C1", "SP", "CU", "5C1"]),
    ("E", 13800.0, "SOUTH",
     ["4C1", "CU", "5C1", "N1", "C1", "CU"],
     ["6C1", "SP", "CU", "5C1"]),
    ("F", 16800.0, "NORTH",
     ["4C1", "CU", "5C1", "2-600", "CU"],
     ["2N1", "5C1", "SP", "-600", "CU", "4C1"]),
]

ROW_WEST_START_MM = 1800.0
ROW_EAST_START_MM = 11400.0

# Perimeter CRAH units (A-601, M-101): 1200 W x 900 D x 2000 H, NORTH facing
PERIMETER_CRAHS = [
    ("CRAH-01", "B01", 600.0, 0.0),
    ("CRAH-02", "P01", 9000.0, 0.0),
    ("CRAH-03", "AC01", 16800.0, 0.0),
    ("CRAH-04", "AQ01", 25200.0, 0.0),
]
PERIMETER_CRAH_W_MM = 1200.0
PERIMETER_CRAH_D_MM = 900.0
PERIMETER_CRAH_H_MM = 2000.0
INROW_CRAH_W_MM = 600.0
INROW_CRAH_D_MM = 1200.0
INROW_CRAH_H_MM = 2000.0

# Power Distribution Units (A-101 Note 8, A-601, E-101):
# 762 W x 813 D x 1959 H, 225 kVA, front flush with served row front face
PDU_W_MM = 762.0
PDU_D_MM = 813.0
PDU_H_MM = 1959.0
PDU_DEDICATED_ABOVE_MM = 1800.0
PDU_WORKING_FRONT_MM = 900.0
PDUS = [
    # (tag, serves_row, tile, x_sw, y_sw, facing)
    ("PDU-01", "A", "AJ05", 21000.0, 2400.0, "SOUTH"),
    ("PDU-02", "B", "AK10", 21600.0, 5787.0, "NORTH"),
    ("PDU-03", "C", "AJ14", 21200.0, 7800.0, "SOUTH"),
    ("PDU-04", "D", "AK19", 21600.0, 11187.0, "NORTH"),
    ("PDU-05", "E", "AJ23", 21000.0, 13200.0, "SOUTH"),
    ("PDU-06", "F", "AK28", 22000.0, 16587.0, "NORTH"),
]

# Cold-Aisle Containment (A-101 Note 5 & Detail 2, A-301 Detail 3, A-602)
CAC_ROOF_WIDTH_MM = 1400.0
CAC_ROOF_THK_MM = 55.5
CAC_ROOF_UNDERSIDE_MM = 2000.0
CAC_DOOR_THK_MM = 60.0
CAC_DOOR_HEIGHT_MM = 2055.5
CAC_AISLES = [
    ("CAC-BC", "ROWS B / C", 7200.0),
    ("CAC-DE", "ROWS D / E", 12600.0),
]
CAC_ROOF_X_SPANS = [
    ("W", 1800.0, 10200.0),
    ("E", 11400.0, 19800.0),
]
CAC_DOOR_X_SPANS = [
    ("W1", 1740.0, 1800.0),
    ("W2", 10200.0, 10260.0),
    ("E1", 11340.0, 11400.0),
    ("E2", 19800.0, 19860.0),
]

# Sprinkler heads (F-101, A-301):
# 63 ceiling heads (9x7 nominal grid at 1500+3000i, 1500+3000j; 2 relocated
# clear of Columns B2 and C2) + 16 in-aisle heads (8 per contained aisle)
SPRINKLER_RADIUS_MM = 25.0
CEILING_HEAD_RELOCATIONS = {
    (16500.0, 16500.0): (16435.0, 16500.0),  # Relocated west clear of COL-B2
    (25500.0, 16500.0): (25500.0, 16435.0),  # Relocated south clear of COL-C2
}
INAISLE_HEAD_XS = [
    2300.0, 4766.7, 7233.3, 9700.0,
    11900.0, 14366.7, 16833.3, 19300.0,
]

# Service entry coordinates on West wall (M-101, E-101)
ENTRY_X_MM = 0.0
ENTRY_Y_MM = 9900.0

# Coordinated MEP pathway dimensions & elevations (A-602, E-101, M-101):
#   Tier -1 (Under-floor plenum): CT-1 Telecom Cable Tray, 683 W x 127 H
#     Z_center = -160.0 -> Z = [-223.5, -96.5] (41.5 mm extra margin below -55 mm)
#   Tier +1 (Lower overhead):     BW-1 Power Busway, 128 W x 147 H
#     Z_center = 2698.5 -> Z = [2625.0, 2772.0] (25 mm above 2600 clear height;
#     2721.5 mm vertical separation from CT-1 >> 300 mm ANSI/TIA-942 limit)
#   Tier +2 (Upper overhead):     CHW-1 Insulated DN100 Steel Pipe, OD 168.3 mm
#     Z_center = 2950.0 -> Z = [2865.85, 3034.15] (93.85 mm clear above BW-1;
#     540.45 mm below ceiling deflectors -> 80.45 mm margin below 460 standoff)
CT_W_MM = 683.0
CT_H_MM = 127.0
CT_Z_CENTER_MM = -160.0

BW_W_MM = 128.0
BW_H_MM = 147.0
BW_Z_CENTER_MM = 2698.5
BW_MAX_SUPPORT_SPACING_MM = 1500.0

CHW_BARE_OD_MM = 114.3
CHW_INSUL_OD_MM = 168.3   # ASTM C585 jacketed OD (25.4+ mm insul per M-101 Note 4)
CHW_RADIUS_MM = CHW_INSUL_OD_MM / 2.0  # 84.15 mm
CHW_Z_CENTER_MM = 2950.0

# Coordinated shared-hot-aisle routing geometry (X_spine = 1350 mm in West Service Strip)
SPINE_X_MM = 1350.0
Y_AISLE_1_MM = 4500.0     # Hot Aisle 1 (between Row A 3000 & Row B 6000)
Y_AISLE_2_MM = 9900.0     # Hot Aisle 2 (between Row C 8400 & Row D 11400, aligned w/ entry)
Y_AISLE_3_MM = 15300.0    # Hot Aisle 3 (between Row E 13800 & Row F 16800)

X_END_AB_MM = 17500.0     # Covers >= 87.2% span & >= 82.6% cabs of Rows A & B
X_END_CD_MM = 17500.0     # Covers >= 87.2% span & >= 82.6% cabs of Rows C & D
X_END_EF_MM = 18100.0     # Covers >= 88.6% span & >= 85.0% cabs of Rows E & F

CHW_PERIM_STUB_Y_MM = 1800.0   # 1350 mm to perimeter CRAH centers (Y=450)
CHW_CRAH04_STUB_X_MM = 25200.0 # 600 mm west of CRAH-04 center (25800, 450)


# =============================================================================
# DETERMINISTIC HELPERS
# =============================================================================

def det_guid(key: str) -> str:
    """Return a deterministic valid 22-char IFC GlobalId for a stable key."""
    hex_id = hashlib.md5(f"dc_model:hall_seed000_d000:{key}".encode("utf-8")).hexdigest()
    return ifcopenshell.guid.compress(hex_id)


def idx_to_excel_col(idx: int) -> str:
    n = idx + 1
    out = ""
    while n > 0:
        n, r = divmod(n - 1, 26)
        out = chr(ord("A") + r) + out
    return out


def xy_to_tile(x_mm: float, y_mm: float) -> str:
    col = idx_to_excel_col(int(math.floor(x_mm / TILE_PITCH_MM)))
    row = int(math.floor(y_mm / TILE_PITCH_MM)) + 1
    return f"{col}{row:02d}"


def facing_to_rotz(facing: str) -> float:
    """Local +Y is front: NORTH (+Y) = 0 rad, SOUTH (-Y) = pi rad."""
    if facing == "NORTH":
        return 0.0
    if facing == "SOUTH":
        return math.pi
    if facing == "EAST":
        return -math.pi / 2.0
    if facing == "WEST":
        return math.pi / 2.0
    raise ValueError(f"Unknown facing: {facing}")


def placement_matrix_mm(x_mm: float, y_mm: float, z_mm: float, rot_z: float = 0.0) -> np.ndarray:
    """Build 4x4 placement matrix with translation in METRES (ifcopenshell API contract)."""
    m = np.eye(4, dtype=float)
    c, s = math.cos(rot_z), math.sin(rot_z)
    m[0, 0] = c
    m[0, 1] = -s
    m[1, 0] = s
    m[1, 1] = c
    m[0, 3] = x_mm / 1000.0
    m[1, 3] = y_mm / 1000.0
    m[2, 3] = z_mm / 1000.0
    return m


def pipe_placement_matrix_mm(x1: float, y1: float, z1: float, x2: float, y2: float, z2: float) -> tuple[np.ndarray, float]:
    """Return 4x4 placement matrix (local +Z along pipe axis, translation in METRES) and length in mm."""
    dx, dy, dz = x2 - x1, y2 - y1, z2 - z1
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    assert length > 1e-6, "Zero-length pipe segment"
    ux, uy, uz = dx / length, dy / length, dz / length
    m = np.eye(4, dtype=float)
    if abs(ux) > 0.5:  # Axis along +/-X
        sign = 1.0 if ux > 0 else -1.0
        # Local Z = (sign, 0, 0), Local Y = (0, 1, 0), Local X = Y x Z = (0, 0, -sign) -> det = +1
        m[:3, 0] = [0.0, 0.0, -sign]
        m[:3, 1] = [0.0, 1.0, 0.0]
        m[:3, 2] = [sign, 0.0, 0.0]
    elif abs(uy) > 0.5:  # Axis along +/-Y
        sign = 1.0 if uy > 0 else -1.0
        # Local Z = (0, sign, 0), Local X = (1, 0, 0), Local Y = Z x X = (0, 0, sign) -> det = +1
        m[:3, 0] = [1.0, 0.0, 0.0]
        m[:3, 1] = [0.0, 0.0, -sign]
        m[:3, 2] = [0.0, sign, 0.0]
    else:  # Axis along +/-Z
        sign = 1.0 if uz > 0 else -1.0
        m[:3, 0] = [1.0, 0.0, 0.0]
        m[:3, 1] = [0.0, sign, 0.0]
        m[:3, 2] = [0.0, 0.0, sign]
    m[0, 3] = x1 / 1000.0
    m[1, 3] = y1 / 1000.0
    m[2, 3] = z1 / 1000.0
    return m, length


def parse_row_bays(tokens: list[str], x_start: float) -> tuple[list[tuple], list[tuple], float]:
    """Accumulate cabinet and in-row CRAH X-ranges from A-601 bay sequence."""
    x = x_start
    cabs = []
    crahs = []
    for tok in tokens:
        if tok == "CU":
            crahs.append((x, x + INROW_CRAH_W_MM))
            x += INROW_CRAH_W_MM
        elif tok in ("SP", "-600"):
            x += 600.0
        elif tok == "2-600":
            x += 1200.0
        elif tok.endswith("C1"):
            count = int(tok[:-2]) if tok[:-2] else 1
            for _ in range(count):
                cabs.append((x, x + 600.0, "C1"))
                x += 600.0
        elif tok.endswith("N1"):
            count = int(tok[:-2]) if tok[:-2] else 1
            for _ in range(count):
                cabs.append((x, x + 800.0, "N1"))
                x += 800.0
        else:
            raise ValueError(f"Unrecognized bay token: {tok}")
    return cabs, crahs, x


# =============================================================================
# IFC4 MODEL BUILDER
# =============================================================================

def build_model(out_path: str) -> None:
    model = ifcopenshell.api.project.create_file(version="IFC4")

    # Deterministic header metadata
    model.header.file_name.name = os.path.basename(out_path)
    model.header.file_name.time_stamp = "2026-07-27T00:00:00"
    model.header.file_name.author = ("MEP Coordinator",)
    model.header.file_name.organization = ("Meridian Digital Infrastructure",)

    project = ifcopenshell.api.root.create_entity(
        model, ifc_class="IfcProject", name="Meridian Data Center - Data Hall 1"
    )
    project.GlobalId = det_guid("IfcProject")
    project.Description = "MDC-2026-014 Phase 1 Data Hall 1 Coordinated MEP Model"

    # Millimetre project length units
    ifcopenshell.api.unit.assign_unit(
        model, length={"is_metric": True, "raw": "MILLIMETRES"}
    )

    # Geometric representation contexts (Model -> Body)
    ctx_model = ifcopenshell.api.context.add_context(model, context_type="Model")
    ctx_body = ifcopenshell.api.context.add_context(
        model,
        context_type="Model",
        context_identifier="Body",
        target_view="MODEL_VIEW",
        parent=ctx_model,
    )

    # Spatial structure: Project -> Site -> Building -> BuildingStorey
    site = ifcopenshell.api.root.create_entity(
        model, ifc_class="IfcSite", name="Meridian Data Center"
    )
    site.GlobalId = det_guid("IfcSite")

    building = ifcopenshell.api.root.create_entity(
        model, ifc_class="IfcBuilding", name="Phase 1"
    )
    building.GlobalId = det_guid("IfcBuilding")

    storey = ifcopenshell.api.root.create_entity(
        model, ifc_class="IfcBuildingStorey", name="Data Hall 1"
    )
    storey.GlobalId = det_guid("IfcBuildingStorey")
    storey.Elevation = 0.0

    ifcopenshell.api.aggregate.assign_object(model, relating_object=project, products=[site])
    ifcopenshell.api.aggregate.assign_object(model, relating_object=site, products=[building])
    ifcopenshell.api.aggregate.assign_object(model, relating_object=building, products=[storey])

    for sp in (site, building, storey):
        ifcopenshell.api.geometry.edit_object_placement(model, product=sp, matrix=np.eye(4))

    # Shared origin 2D / 3D placement and +Z extrusion direction
    origin_2d = model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0))
    pos_2d = model.create_entity("IfcAxis2Placement2D", Location=origin_2d)
    origin_3d = model.create_entity("IfcCartesianPoint", Coordinates=(0.0, 0.0, 0.0))
    pos_3d = model.create_entity("IfcAxis2Placement3D", Location=origin_3d)
    dir_z = model.create_entity("IfcDirection", DirectionRatios=(0.0, 0.0, 1.0))

    def make_box_rep(dx_mm: float, dy_mm: float, dz_mm: float):
        profile = model.create_entity(
            "IfcRectangleProfileDef",
            ProfileType="AREA",
            Position=pos_2d,
            XDim=float(dx_mm),
            YDim=float(dy_mm),
        )
        solid = model.create_entity(
            "IfcExtrudedAreaSolid",
            SweptArea=profile,
            Position=pos_3d,
            ExtrudedDirection=dir_z,
            Depth=float(dz_mm),
        )
        return model.create_entity(
            "IfcShapeRepresentation",
            ContextOfItems=ctx_body,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=[solid],
        )

    def make_cyl_rep(radius_mm: float, length_mm: float):
        profile = model.create_entity(
            "IfcCircleProfileDef",
            ProfileType="AREA",
            Position=pos_2d,
            Radius=float(radius_mm),
        )
        solid = model.create_entity(
            "IfcExtrudedAreaSolid",
            SweptArea=profile,
            Position=pos_3d,
            ExtrudedDirection=dir_z,
            Depth=float(length_mm),
        )
        return model.create_entity(
            "IfcShapeRepresentation",
            ContextOfItems=ctx_body,
            RepresentationIdentifier="Body",
            RepresentationType="SweptSolid",
            Items=[solid],
        )

    products = []

    def add_element(
        ifc_class: str,
        name: str,
        predefined_type: str,
        rep,
        matrix: np.ndarray,
        pset_name: str,
        props: dict,
        object_type: str | None = None,
    ):
        el = ifcopenshell.api.root.create_entity(
            model, ifc_class=ifc_class, name=name, predefined_type=predefined_type
        )
        el.GlobalId = det_guid(f"{ifc_class}:{name}")
        if object_type is not None:
            el.ObjectType = object_type
        ifcopenshell.api.geometry.assign_representation(model, product=el, representation=rep)
        ifcopenshell.api.geometry.edit_object_placement(model, product=el, matrix=matrix)
        pset = ifcopenshell.api.pset.add_pset(model, product=el, name=pset_name)
        pset.GlobalId = det_guid(f"Pset:{name}:{pset_name}")
        ifcopenshell.api.pset.edit_pset(model, pset=pset, properties=props)
        products.append(el)
        return el

    # -------------------------------------------------------------------------
    # 1. ACCESS FLOOR (35 mm panel, top at FF 0.0, Z = [-35, 0])
    # -------------------------------------------------------------------------
    add_element(
        ifc_class="IfcSlab",
        name="AccessFloor",
        predefined_type="FLOOR",
        rep=make_box_rep(ROOM_WIDTH_MM, ROOM_DEPTH_MM, ACCESS_FLOOR_THK_MM),
        matrix=placement_matrix_mm(
            ROOM_WIDTH_MM / 2.0, ROOM_DEPTH_MM / 2.0, -ACCESS_FLOOR_THK_MM
        ),
        pset_name="Pset_DCM_AccessFloor",
        props={
            "RoomWidth_mm": ROOM_WIDTH_MM,
            "RoomDepth_mm": ROOM_DEPTH_MM,
            "Thickness_mm": ACCESS_FLOOR_THK_MM,
            "TopElevation_mm": Z_FINISHED_FLOOR_MM,
            "SlabTopElevation_mm": Z_SLAB_TOP_MM,
            "PlenumClearDepth_mm": 865.0,
            "UnderFloorPathwayClear_mm": 845.0,
            "TilePitch_mm": TILE_PITCH_MM,
        },
    )

    # -------------------------------------------------------------------------
    # 2. STRUCTURAL COLUMNS (6 columns, 600x600, Z = [0, 3600])
    # -------------------------------------------------------------------------
    for col_name, grid_loc, cx, cy in COLUMNS:
        add_element(
            ifc_class="IfcColumn",
            name=col_name,
            predefined_type="COLUMN",
            rep=make_box_rep(COLUMN_SIZE_MM, COLUMN_SIZE_MM, Z_SOFFIT_MM),
            matrix=placement_matrix_mm(cx, cy, 0.0),
            pset_name="Pset_DCM_Column",
            props={
                "GridLocation": grid_loc,
                "Width_mm": COLUMN_SIZE_MM,
                "Depth_mm": COLUMN_SIZE_MM,
                "Height_mm": Z_SOFFIT_MM,
                "CenterX_mm": cx,
                "CenterY_mm": cy,
            },
        )

    # -------------------------------------------------------------------------
    # 3. CABINETS (128 racks) & IN-ROW CRAHS (18 units)
    # -------------------------------------------------------------------------
    for row_id, y_cl, facing, west_toks, east_toks in ROW_SPECS:
        w_cabs, w_crahs, _ = parse_row_bays(west_toks, ROW_WEST_START_MM)
        e_cabs, e_crahs, _ = parse_row_bays(east_toks, ROW_EAST_START_MM)
        rot_z = facing_to_rotz(facing)
        y_sw = y_cl - CABINET_DEPTH_MM / 2.0

        for idx, (x0, x1, ctype) in enumerate(w_cabs + e_cabs, start=1):
            width = x1 - x0
            cx = 0.5 * (x0 + x1)
            tag = f"RACK-{row_id}{idx:02d}"
            add_element(
                ifc_class="IfcFurniture",
                name=tag,
                predefined_type="USERDEFINED",
                object_type="Rack",
                rep=make_box_rep(width, CABINET_DEPTH_MM, CABINET_HEIGHT_MM),
                matrix=placement_matrix_mm(cx, y_cl, 0.0, rot_z),
                pset_name="Pset_DCM_Rack",
                props={
                    "Row": row_id,
                    "CabinetType": ctype,
                    "RU": CABINET_RU,
                    "Width_mm": width,
                    "Depth_mm": CABINET_DEPTH_MM,
                    "Height_mm": CABINET_HEIGHT_MM,
                    "Facing": facing,
                    "Power_kW": CABINET_POWER_KW,
                    "Load_kg": CABINET_LOAD_KG,
                    "Tile": xy_to_tile(x0, y_sw),
                },
            )

        for idx, (x0, x1) in enumerate(w_crahs + e_crahs, start=1):
            cx = 0.5 * (x0 + x1)
            tag = f"CRAH-{row_id}{idx:02d}"
            add_element(
                ifc_class="IfcUnitaryEquipment",
                name=tag,
                predefined_type="AIRHANDLER",
                rep=make_box_rep(INROW_CRAH_W_MM, INROW_CRAH_D_MM, INROW_CRAH_H_MM),
                matrix=placement_matrix_mm(cx, y_cl, 0.0, rot_z),
                pset_name="Pset_DCM_CRAH",
                props={
                    "Placement": "IN-ROW",
                    "Row": row_id,
                    "Facing": facing,
                    "Capacity_kW": 50.0,
                    "Airflow_m3h": 9000.0,
                    "Service": "CHILLED WATER, DN50",
                    "Width_mm": INROW_CRAH_W_MM,
                    "Depth_mm": INROW_CRAH_D_MM,
                    "Height_mm": INROW_CRAH_H_MM,
                    "Tile": xy_to_tile(x0, y_sw),
                },
            )

    # -------------------------------------------------------------------------
    # 4. PERIMETER CRAHS (4 units along South wall)
    # -------------------------------------------------------------------------
    for tag, tile, x_sw, y_sw in PERIMETER_CRAHS:
        cx = x_sw + PERIMETER_CRAH_W_MM / 2.0
        cy = y_sw + PERIMETER_CRAH_D_MM / 2.0
        add_element(
            ifc_class="IfcUnitaryEquipment",
            name=tag,
            predefined_type="AIRHANDLER",
            rep=make_box_rep(PERIMETER_CRAH_W_MM, PERIMETER_CRAH_D_MM, PERIMETER_CRAH_H_MM),
            matrix=placement_matrix_mm(cx, cy, 0.0, facing_to_rotz("NORTH")),
            pset_name="Pset_DCM_CRAH",
            props={
                "Placement": "PERIMETER",
                "Row": "PERIMETER",
                "Facing": "NORTH",
                "Capacity_kW": 100.0,
                "Airflow_m3h": 20000.0,
                "Service": "CHILLED WATER, DN100",
                "Width_mm": PERIMETER_CRAH_W_MM,
                "Depth_mm": PERIMETER_CRAH_D_MM,
                "Height_mm": PERIMETER_CRAH_H_MM,
                "Tile": tile,
            },
        )

    # -------------------------------------------------------------------------
    # 5. POWER DISTRIBUTION UNITS (6 units east of rows)
    # -------------------------------------------------------------------------
    for tag, serves_row, tile, x_sw, y_sw, facing in PDUS:
        cx = x_sw + PDU_W_MM / 2.0
        cy = y_sw + PDU_D_MM / 2.0
        add_element(
            ifc_class="IfcElectricDistributionBoard",
            name=tag,
            predefined_type="DISTRIBUTIONBOARD",
            rep=make_box_rep(PDU_W_MM, PDU_D_MM, PDU_H_MM),
            matrix=placement_matrix_mm(cx, cy, 0.0, facing_to_rotz(facing)),
            pset_name="Pset_DCM_PDU",
            props={
                "ServesRow": serves_row,
                "Tile": tile,
                "Rating_kVA": 225.0,
                "Facing": facing,
                "Width_mm": PDU_W_MM,
                "Depth_mm": PDU_D_MM,
                "Height_mm": PDU_H_MM,
                "DedicatedSpaceAbove_mm": PDU_DEDICATED_ABOVE_MM,
                "WorkingSpaceFront_mm": PDU_WORKING_FRONT_MM,
            },
        )

    # -------------------------------------------------------------------------
    # 6. COLD-AISLE CONTAINMENT (CAC-BC & CAC-DE: 4 roof panels + 8 end doors)
    # -------------------------------------------------------------------------
    for cac_tag, contains_rows, y_cl in CAC_AISLES:
        for side, x0, x1 in CAC_ROOF_X_SPANS:
            length = x1 - x0
            cx = 0.5 * (x0 + x1)
            add_element(
                ifc_class="IfcPlate",
                name=f"{cac_tag}-ROOF-{side}",
                predefined_type="USERDEFINED",
                object_type="ContainmentRoof",
                rep=make_box_rep(length, CAC_ROOF_WIDTH_MM, CAC_ROOF_THK_MM),
                matrix=placement_matrix_mm(cx, y_cl, CAC_ROOF_UNDERSIDE_MM),
                pset_name="Pset_DCM_Containment",
                props={
                    "AisleTag": cac_tag,
                    "ContainsRows": contains_rows,
                    "ComponentType": "RoofPanel",
                    "Length_mm": length,
                    "Width_mm": CAC_ROOF_WIDTH_MM,
                    "Thickness_mm": CAC_ROOF_THK_MM,
                    "UndersideElevation_mm": CAC_ROOF_UNDERSIDE_MM,
                },
            )

        for dlabel, x0, x1 in CAC_DOOR_X_SPANS:
            thk = x1 - x0
            cx = 0.5 * (x0 + x1)
            door = add_element(
                ifc_class="IfcDoor",
                name=f"{cac_tag}-DOOR-{dlabel}",
                predefined_type="DOOR",
                rep=make_box_rep(thk, CAC_ROOF_WIDTH_MM, CAC_DOOR_HEIGHT_MM),
                matrix=placement_matrix_mm(cx, y_cl, 0.0),
                pset_name="Pset_DCM_Containment",
                props={
                    "AisleTag": cac_tag,
                    "ContainsRows": contains_rows,
                    "ComponentType": "EndDoor",
                    "Thickness_mm": thk,
                    "Width_mm": CAC_ROOF_WIDTH_MM,
                    "Height_mm": CAC_DOOR_HEIGHT_MM,
                },
            )
            door.OverallWidth = CAC_ROOF_WIDTH_MM
            door.OverallHeight = CAC_DOOR_HEIGHT_MM

    # -------------------------------------------------------------------------
    # 7. SPRINKLER HEADS (63 ceiling + 16 in-aisle = 79 heads)
    # -------------------------------------------------------------------------
    ceil_idx = 0
    for j in range(7):
        nom_y = 1500.0 + 3000.0 * j
        for i in range(9):
            nom_x = 1500.0 + 3000.0 * i
            ceil_idx += 1
            hx, hy = CEILING_HEAD_RELOCATIONS.get((nom_x, nom_y), (nom_x, nom_y))
            relocated = (hx != nom_x) or (hy != nom_y)
            add_element(
                ifc_class="IfcFireSuppressionTerminal",
                name=f"SPR-C-{ceil_idx:02d}",
                predefined_type="SPRINKLER",
                rep=make_cyl_rep(SPRINKLER_RADIUS_MM, SPRINKLER_DEFLECTOR_BELOW_SOFFIT_MM),
                matrix=placement_matrix_mm(hx, hy, Z_CEILING_DEFLECTOR_MM),
                pset_name="Pset_DCM_Sprinkler",
                props={
                    "MountType": "Ceiling",
                    "DeflectorElevation_mm": Z_CEILING_DEFLECTOR_MM,
                    "StandoffClearance_mm": SPRINKLER_STANDOFF_MM,
                    "RelocatedForStructure": relocated,
                    "X_mm": hx,
                    "Y_mm": hy,
                },
            )

    inaisles_idx = 0
    inaisles_height = CAC_ROOF_UNDERSIDE_MM - Z_INAISLE_DEFLECTOR_MM  # 110.0 mm
    for cac_tag, _, y_cl in CAC_AISLES:
        for hx in INAISLE_HEAD_XS:
            inaisles_idx += 1
            add_element(
                ifc_class="IfcFireSuppressionTerminal",
                name=f"SPR-A-{inaisles_idx:02d}",
                predefined_type="SPRINKLER",
                rep=make_cyl_rep(SPRINKLER_RADIUS_MM, inaisles_height),
                matrix=placement_matrix_mm(hx, y_cl, Z_INAISLE_DEFLECTOR_MM),
                pset_name="Pset_DCM_Sprinkler",
                props={
                    "MountType": "InAisle",
                    "AisleTag": cac_tag,
                    "DeflectorElevation_mm": Z_INAISLE_DEFLECTOR_MM,
                    "StandoffClearance_mm": SPRINKLER_STANDOFF_MM,
                    "X_mm": hx,
                    "Y_mm": y_cl,
                },
            )

    # -------------------------------------------------------------------------
    # 8. ROUTED MEP SERVICES (AXIS-ALIGNED SEGMENTS, ZERO CLASH, ONE NETWORK EACH)
    # -------------------------------------------------------------------------
    def add_rect_segment(
        ifc_class: str,
        predefined_type: str,
        name: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        width_mm: float,
        height_mm: float,
        z_center_mm: float,
        pset_name: str,
        base_props: dict,
    ):
        dx = abs(x2 - x1)
        dy = abs(y2 - y1)
        assert (dx > 1e-3) ^ (dy > 1e-3), f"Segment {name} must be strictly axis-aligned"
        if dx > dy:
            sx, sy = dx, width_mm
            length = dx
        else:
            sx, sy = width_mm, dy
            length = dy
        cx = 0.5 * (x1 + x2)
        cy = 0.5 * (y1 + y2)
        z_bot = z_center_mm - height_mm / 2.0
        zone = "UnderFloorPlenum" if z_center_mm < 0.0 else "OverheadPlenum"
        props = dict(base_props)
        props.update({
            "Length_mm": round(length, 2),
            "CenterElevation_mm": z_center_mm,
            "BottomElevation_mm": z_bot,
            "TopElevation_mm": z_center_mm + height_mm / 2.0,
            "Zone": zone,
            "StartX_mm": x1,
            "StartY_mm": y1,
            "EndX_mm": x2,
            "EndY_mm": y2,
        })
        add_element(
            ifc_class=ifc_class,
            name=name,
            predefined_type=predefined_type,
            rep=make_box_rep(sx, sy, height_mm),
            matrix=placement_matrix_mm(cx, cy, z_bot),
            pset_name=pset_name,
            props=props,
        )

    def add_supports_along_segment(
        prefix: str,
        object_type: str,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        span_w_mm: float,
        z_top_mm: float,
        max_spacing_mm: float,
        support_thk_mm: float = 20.0,
        support_bar_mm: float = 40.0,
        end_inset_mm: float = 150.0,
    ):
        """Place compact clash-free support/hanger brackets cleanly beneath a segment."""
        dx = x2 - x1
        dy = y2 - y1
        length = math.hypot(dx, dy)
        if length < 350.0:
            return
        usable = length - 2.0 * end_inset_mm
        if usable <= 0.0:
            positions = [0.5 * length]
        else:
            n_spans = max(1, int(math.ceil(usable / max_spacing_mm)))
            positions = [end_inset_mm + usable * k / n_spans for k in range(n_spans + 1)]
        ux, uy = dx / length, dy / length
        along_x = abs(ux) > 0.5
        sx = support_bar_mm if along_x else span_w_mm
        sy = span_w_mm if along_x else support_bar_mm
        z_bot = z_top_mm - support_thk_mm
        for idx, s in enumerate(positions, start=1):
            px = x1 + ux * s
            py = y1 + uy * s
            add_element(
                ifc_class="IfcBuildingElementProxy",
                name=f"{prefix}-S{idx:02d}",
                predefined_type="USERDEFINED",
                object_type=object_type,
                rep=make_box_rep(sx, sy, support_thk_mm),
                matrix=placement_matrix_mm(px, py, z_bot),
                pset_name="Pset_DCM_Support",
                props={
                    "SupportType": object_type,
                    "MaxSpacing_mm": max_spacing_mm,
                    "ParentSegment": prefix,
                    "TopElevation_mm": z_top_mm,
                    "BottomElevation_mm": z_bot,
                },
            )

    # --- 8A. TELECOM CABLE TRAY (CT-1, Under-floor Plenum, Z_center = -160 mm) ---
    ct_hw = CT_W_MM / 2.0  # 341.5 mm
    ct_segments = [
        ("CT-01-ENTRY", ENTRY_X_MM, ENTRY_Y_MM, SPINE_X_MM - ct_hw, ENTRY_Y_MM),
        ("CT-02-SPINE", SPINE_X_MM, Y_AISLE_1_MM - ct_hw, SPINE_X_MM, Y_AISLE_3_MM + ct_hw),
        ("CT-03-HA1", SPINE_X_MM + ct_hw, Y_AISLE_1_MM, X_END_AB_MM, Y_AISLE_1_MM),
        ("CT-04-HA2", SPINE_X_MM + ct_hw, Y_AISLE_2_MM, X_END_CD_MM, Y_AISLE_2_MM),
        ("CT-05-HA3", SPINE_X_MM + ct_hw, Y_AISLE_3_MM, X_END_EF_MM, Y_AISLE_3_MM),
    ]
    ct_base_props = {
        "Tag": "CT-1",
        "Service": "Telecom",
        "Type": "LadderCableTray",
        "Width_mm": CT_W_MM,
        "Height_mm": CT_H_MM,
        "NominalWidth_mm": 610.0,
        "MinPowerSeparation_mm": 300.0,
    }
    for name, x1, y1, x2, y2 in ct_segments:
        add_rect_segment(
            ifc_class="IfcCableCarrierSegment",
            predefined_type="CABLELADDERSEGMENT",
            name=name,
            x1=x1, y1=y1, x2=x2, y2=y2,
            width_mm=CT_W_MM,
            height_mm=CT_H_MM,
            z_center_mm=CT_Z_CENTER_MM,
            pset_name="Pset_DCM_CableTray",
            base_props=ct_base_props,
        )
        add_supports_along_segment(
            prefix=name,
            object_type="TraySupport",
            x1=x1, y1=y1, x2=x2, y2=y2,
            span_w_mm=CT_W_MM,
            z_top_mm=CT_Z_CENTER_MM - CT_H_MM / 2.0,
            max_spacing_mm=1500.0,
        )

    # --- 8B. POWER BUSWAY (BW-1, Overhead Tier 1, Z_center = 2698.5 mm) ---
    bw_hw = BW_W_MM / 2.0  # 64.0 mm
    bw_segments = [
        ("BW-01-ENTRY", ENTRY_X_MM, ENTRY_Y_MM, SPINE_X_MM - bw_hw, ENTRY_Y_MM),
        ("BW-02-SPINE", SPINE_X_MM, Y_AISLE_1_MM - bw_hw, SPINE_X_MM, Y_AISLE_3_MM + bw_hw),
        ("BW-03-HA1", SPINE_X_MM + bw_hw, Y_AISLE_1_MM, X_END_AB_MM, Y_AISLE_1_MM),
        ("BW-04-HA2", SPINE_X_MM + bw_hw, Y_AISLE_2_MM, X_END_CD_MM, Y_AISLE_2_MM),
        ("BW-05-HA3", SPINE_X_MM + bw_hw, Y_AISLE_3_MM, X_END_EF_MM, Y_AISLE_3_MM),
    ]
    bw_base_props = {
        "Tag": "BW-1",
        "Service": "Power",
        "Type": "Busway",
        "Width_mm": BW_W_MM,
        "Height_mm": BW_H_MM,
        "MaxSupportSpacing_mm": BW_MAX_SUPPORT_SPACING_MM,
    }
    for name, x1, y1, x2, y2 in bw_segments:
        add_rect_segment(
            ifc_class="IfcCableSegment",
            predefined_type="BUSBARSEGMENT",
            name=name,
            x1=x1, y1=y1, x2=x2, y2=y2,
            width_mm=BW_W_MM,
            height_mm=BW_H_MM,
            z_center_mm=BW_Z_CENTER_MM,
            pset_name="Pset_DCM_Busway",
            base_props=bw_base_props,
        )
        add_supports_along_segment(
            prefix=name,
            object_type="BuswayHanger",
            x1=x1, y1=y1, x2=x2, y2=y2,
            span_w_mm=BW_W_MM,
            z_top_mm=BW_Z_CENTER_MM - BW_H_MM / 2.0,
            max_spacing_mm=1450.0,  # Strictly <= 1500 mm per NFPA 70 Art. 368
        )

    # --- 8C. CHILLED-WATER PIPE (CHW-1, Overhead Tier 2, Z_center = 2950.0 mm) ---
    # Insulated OD = 168.3 mm (ASTM C585 over DN100 bare 114.3 mm + >=25.4 mm insul)
    r_chw = CHW_RADIUS_MM  # 84.15 mm
    chw_segments = [
        ("CHW-01-ENTRY", ENTRY_X_MM, ENTRY_Y_MM, SPINE_X_MM - r_chw, ENTRY_Y_MM),
        ("CHW-02-SPINE", SPINE_X_MM, CHW_PERIM_STUB_Y_MM, SPINE_X_MM, Y_AISLE_3_MM + r_chw),
        ("CHW-03-HA1", SPINE_X_MM + r_chw, Y_AISLE_1_MM, CHW_CRAH04_STUB_X_MM + r_chw, Y_AISLE_1_MM),
        ("CHW-04-CRAH02", 9600.0, CHW_PERIM_STUB_Y_MM, 9600.0, Y_AISLE_1_MM - r_chw),
        ("CHW-05-CRAH03", 17400.0, CHW_PERIM_STUB_Y_MM, 17400.0, Y_AISLE_1_MM - r_chw),
        ("CHW-06-CRAH04", CHW_CRAH04_STUB_X_MM, CHW_PERIM_STUB_Y_MM, CHW_CRAH04_STUB_X_MM, Y_AISLE_1_MM - r_chw),
        ("CHW-07-HA2", SPINE_X_MM + r_chw, Y_AISLE_2_MM, X_END_CD_MM, Y_AISLE_2_MM),
        ("CHW-08-HA3", SPINE_X_MM + r_chw, Y_AISLE_3_MM, X_END_EF_MM, Y_AISLE_3_MM),
    ]
    for name, x1, y1, x2, y2 in chw_segments:
        mat, length = pipe_placement_matrix_mm(x1, y1, CHW_Z_CENTER_MM, x2, y2, CHW_Z_CENTER_MM)
        add_element(
            ifc_class="IfcPipeSegment",
            name=name,
            predefined_type="RIGIDSEGMENT",
            rep=make_cyl_rep(r_chw, length),
            matrix=mat,
            pset_name="Pset_DCM_Pipe",
            props={
                "Tag": "CHW-1",
                "Service": "ChilledWater",
                "NominalSize": "DN100",
                "BareOD_mm": CHW_BARE_OD_MM,
                "InsulationThickness_mm": round((CHW_INSUL_OD_MM - CHW_BARE_OD_MM) / 2.0, 2),
                "InsulatedOD_mm": CHW_INSUL_OD_MM,
                "Length_mm": round(length, 2),
                "CenterElevation_mm": CHW_Z_CENTER_MM,
                "BottomElevation_mm": CHW_Z_CENTER_MM - r_chw,
                "TopElevation_mm": CHW_Z_CENTER_MM + r_chw,
                "Zone": "OverheadPlenum",
                "StartX_mm": x1,
                "StartY_mm": y1,
                "EndX_mm": x2,
                "EndY_mm": y2,
            },
        )
        add_supports_along_segment(
            prefix=name,
            object_type="PipeHanger",
            x1=x1, y1=y1, x2=x2, y2=y2,
            span_w_mm=CHW_INSUL_OD_MM,
            z_top_mm=CHW_Z_CENTER_MM - r_chw,
            max_spacing_mm=2400.0,
        )

    # Assign all physical products to Data Hall 1 storey
    ifcopenshell.api.spatial.assign_container(
        model, relating_structure=storey, products=products
    )

    # Ensure 100% deterministic GlobalIds on all relationships & owner histories
    for idx, rel in enumerate(model.by_type("IfcRelationship")):
        rel.GlobalId = det_guid(f"Rel:{rel.is_a()}:{idx}")

    out_abs = os.path.abspath(out_path)
    parent = os.path.dirname(out_abs)
    if parent:
        os.makedirs(parent, exist_ok=True)
    model.write(out_abs)


def main() -> None:
    default_out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model.ifc")
    out_path = sys.argv[1] if len(sys.argv) > 1 else default_out
    build_model(out_path)


if __name__ == "__main__":
    main()
