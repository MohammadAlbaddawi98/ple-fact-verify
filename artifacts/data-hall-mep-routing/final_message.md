The coordinated IFC4 data hall model (`dc_model` `hall_seed000_d000`, Meridian Data Center Phase 1 – Data Hall 1, Project `MDC-2026-014`, Rev 2) has been built and verified against all seven drawing sheets (`A-101`, `A-301`, `A-601`, `A-602`, `M-101`, `E-101`, `F-101`).

### Verified Deliverables on Disk
- `/app/files/dc_model__hall_seed000_d000__mep_routing/output/solution.py` (`37,051 B`) — Self-contained deterministic Python script using `ifcopenshell==0.8.4` + `numpy` + stdlib only (no image/PNG reads; all drawing geometry baked as literals). Accepts `sys.argv[1]` (default `output/model.ifc`) and runs headless in **8.3 s** (`< 300 s`).
- `/app/files/dc_model__hall_seed000_d000__mep_routing/output/model.ifc` (`492,981 B`) — Generated IFC4 model passing `ifcopenshell.validate(..., express_rules=True)` with **0 issues**.
- `/app/files/dc_model__hall_seed000_d000__mep_routing/output/reconciliation.json` (`7,681 B`) — Drawing-note reconciliation log listing numeric clearances, dimensions, and spacing requirements extracted across all seven sheets and how each was applied.

### Rebuilt Coordination Background (Verified Against Drawings)
- **Room & Access Floor (`A-101`, `A-301`, `A-602`)**: `27,000 × 21,000 mm` (`45 × 35` tiles at `600 mm` pitch, SW origin `(0, 0)`), `IfcSlab` (`FLOOR`) 35 mm access-floor panel at `Z = [-35.0, 0.0] mm`, structural slab at `-900 mm`, soffit at `+3600 mm`.
- **Structural Columns (`A-101`, `A-301` Note 4, `F-101` Detail 2)**: 6 `IfcColumn` (`COLUMN`) `600 × 600 × 3600 mm` (`Z = [0, 3600]`) at Grid `(A..C) × (1..2)` (`X = 8400, 16800, 25200`; `Y = 8400, 16800`).
- **Cabinets (`A-101`, `A-601`)**: 128 `IfcFurniture` (`USERDEFINED` / `"Rack"`) — `119 × C1` (`600 × 1200 × 2000 mm`) + `9 × N1` (`800 × 1200 × 2000 mm`) across Rows A–F (`Y_CL = 3000(S), 6000(N), 8400(S), 11400(N), 13800(S), 16800(N)`), west start `X = 1800 mm`, common cross-aisle east start `X = 11400 mm` (`A-101` Note 5), facing rotations about footprint centres (`0 rad` NORTH, `π rad` SOUTH).
- **CRAH Units (`A-601`, `M-101`)**: 22 `IfcUnitaryEquipment` (`AIRHANDLER`) — 4 perimeter CRAHs (`1200 × 900 × 2000 mm`, NORTH, tiles `B01, P01, AC01, AQ01`) + 18 in-row CRAHs (`600 × 1200 × 2000 mm`, 3 per row at exact bay positions).
- **PDUs (`A-101` Note 8, `A-601`, `E-101`)**: 6 `IfcElectricDistributionBoard` (`DISTRIBUTIONBOARD`) `762 × 813 × 1959 mm` (`PDU-01..06`, tiles `AJ05, AK10, AJ14, AK19, AJ23, AK28`), fronts flush with served rows and `4238 mm` clear to east wall at `PDU-06`.
- **Cold-Aisle Containment (`A-101` Detail 2, `A-301` Detail 3, `A-602`)**: 4 `IfcPlate` (`USERDEFINED` / `"ContainmentRoof"`, `8400 × 1400 × 55.5 mm`, `Z = [2000, 2055.5]`) and 8 `IfcDoor` (`DOOR`, `60 × 1400 × 2055.5 mm`, `Z = [0, 2055.5]`) flush outside panel ends for `CAC-BC` (`Y_CL = 7200`) and `CAC-DE` (`Y_CL = 12600`).
- **Sprinkler Heads (`F-101`, `A-301`)**: 79 `IfcFireSuppressionTerminal` (`SPRINKLER`) — 63 ceiling heads (`Z_deflector = 3574.6 mm`, `9 × 7` grid with 2 heads relocated clear of Columns B2 and C2 at `(16435, 16500)` and `(25500, 16435)`) + 16 in-aisle heads (`Z_deflector = 1890.0 mm`, 8 under each contained aisle).

### Coordinated MEP Routing & Verification Results (Reopened `output/model.ifc`)
All three services originate at the exact west-wall entry `(0, 9900)` (`E-101`, `M-101`), run spines inside the west service strip (`X = 1350 mm`, `A-101` Keyed Note 2), and branch east through the three column-free, containment-free hot aisles (`Y = 4500, 9900, 15300 mm`), terminating branches cleanly at outer faces (`0.0 mm` overlap, `0.0 mm` touching gap):

| Service | IFC Class / PredefinedType | Section (mm) | Elevation Band Z (mm) | Zone / Tier | Length (m) | Components / Entry Dist |
|---|---|---|---|---|---|---|
| Telecom Tray (`CT-1`) | `IfcCableCarrierSegment` / `CABLELADDERSEGMENT` | `683 W × 127 H` | `[-223.5, -96.5]` (`CL -160.0`) | Under-floor plenum (Tier -1) | **60.52** | `1` / `0.00 mm` |
| Power Busway (`BW-1`) | `IfcCableSegment` / `BUSBARSEGMENT` | `128 W × 147 H` | `[2625.0, 2772.0]` (`CL 2698.5`) | Overhead lower (Tier +1) | **61.07** | `1` / `0.00 mm` |
| Chilled Water (`CHW-1`) | `IfcPipeSegment` / `RIGIDSEGMENT` | `OD 168.3` (ASTM C585 over `114.3` bare + `≥25.4` insul) | `[2865.85, 3034.15]` (`CL 2950.0`) | Overhead upper (Tier +2) | **79.28** | `1` / `0.00 mm` |
| **Total Routed Length** | — | — | — | **60.52 m under-floor / 140.35 m overhead** | **200.87** | **All 1 component** |

- **Schema & Geometry Gate**: `0` EXPRESS validation issues (`express_rules=True`); `MILLI METRE` length units; all `409` parameterized profiles use 2D points only; all `409` 3D shapes tessellated cleanly with scene extent `X[0.000, 27.000], Y[0.000, 21.000], Z[-0.243, 3.600] m`.
- **Clash Gate**: **0 hard clashes** (`> 2.0 mm`); exact maximum 3D AABB overlap across all `83,436` product pairs is **`0.0000 mm`**.
- **Connectivity & Coverage Gate**:
  - Row length coverage within `2500 mm` across the row (`≥ 80%` required): Row A (`90.2% / 90.2% / 100.0%`), Row B (`87.2% / 87.2% / 100.0%`), Row C (`89.2%`), Row D (`87.2%`), Row E (`93.6%`), Row F (`88.6%`) for `CT-1 / BW-1 / CHW-1` (and `≥ 82.6%` discrete cabinet count coverage on every row).
  - All 22 CRAHs (4 perimeter + 18 in-row) reached by `CHW-1`: worst 2D centre distance = **`1445.2 mm`** (`CRAH-04`, limit `2500 mm`).
- **Code Compliance & Diagnostics**:
  - Minimum overhead headroom: **`2625.0 mm`** (`2605.0 mm` to compact `BuswayHanger` brackets; limit `2600 mm`).
  - Under-floor tray clearance below access-floor panel underside (`-35 mm`): **`61.5 mm`** (`41.5 mm` margin beyond the `20 mm` ANSI/TIA-942-B 8.6.2 requirement).
  - Minimum ceiling sprinkler deflector vertical clearance: **`540.57 mm`** (`+80.57 mm` margin beyond `460 mm` standoff and `+90.57 mm` beyond NFPA 13 `450 mm` obstruction zone).
  - Tray-to-busway separation: **`2721.50 mm`** vertically (`>> 300 mm` ANSI/TIA-942 7.3.1 Table 2).
  - PDU 1800 mm dedicated electrical space above (`NEC 110.26(E)`): **0 violations**; minimum horizontal clearance from any PDU to `CHW-1` is **`1203.0 mm`** (`906.85 mm` vertical clearance from PDU top `1959 mm` to CHW bottom `2865.85 mm`).
  - Supports (`IfcBuildingElementProxy`, `ObjectType` = `BuswayHanger`, `TraySupport`, `PipeHanger`): maximum `BuswayHanger` spacing **`1435.1 mm`** (`≤ 1500 mm` per `E-101` Note 4 / NFPA 70 Art. 368).
- **Deterministic Export Audit**: `PASS` on all three delivered files under `output/`.