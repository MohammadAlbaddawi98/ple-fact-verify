The roof deck design deliverable for Building A of the DC-2 Helena Data Centre has been completed, verified against all governing project documents and standards, and written to:

- **`/filesystem/final_batch4__structural_task7_roof_deck_design__blind/output/submission.zip`** (`37,809 bytes`, CRC verified, deterministic export audit: **PASS**) containing at its root:
  1. `deck_design.xlsx` (`Zones`, `DesignBasis`, `Drifts`, `CalcSummary`, `Diaphragm`, `BOM`)
  2. `roof_deck_plan.dxf` (project grid coordinates in feet; layers `S-DECK-ZONE`, `S-DECK-TEXT`, `S-FRAMING`, `S-OPENING`, plus `S-GRID`, `S-BRACE`, `S-ANNO`)
  3. `constraint_register.xlsx` (`Register` sheet: 106 atomic verbatim rows across governing documents only; zero superseded citations, 1 document/row, $\le 3$ clauses/row, $\le 8$ numbers/row)
  4. `design_basis.md` (complete engineering narrative, conflict resolution, derivations, FE diaphragm analysis, zoning decisions, and cost breakdown)

---

### Governing Document Precedence & Key Conflicts Resolved
- **Transmittal `T-118` (01 Aug 2026) & `DC2-A-STR_Model_Note.txt`:** `DC2-A-STR Rev C` (IFC, authored in mm) is the geometry of record; current drawings (`A-201 Rev C`, `M-401 Rev C`, `S-101 Rev 3`, `S-501 Rev 2`) govern over withdrawn `A-201 Rev B` (which had `SCR-N` at `y = 158 ft` vs. relocated `y = 164 ft` centreline / `163.67–164.33 ft` in Rev C; `SCR-E` at `x = 215.67–216.33 ft, y = 24–144 ft`). Adjacent `DC-1 Building B` rows in `Rooftop_Equipment_Schedule.xlsx` and archived `Hall_A_Deck_Design_2019_Butte.pdf` are excluded.
- **`EOR-DC-RD-01 Rev 2` (31 Jul 2026) supersedes Rev 1:** mandates unreduced deck live load `Lr = 20 psf` (`UFC 3-301-01 Table E-1 Item 51`, not 12 psf), 4-direction windward/leeward snow drifts (Clause 5.4), `20%` flat-roof snow added to effective seismic weight (`pf > 30 psf`, Clause 7.2), computed diaphragm classification (Clause 9.3), 14-rectangle limit (Clause 10.2), and boundary/opening-edge minimum `36/7` + `3` sidelaps/span (Clause 10.4).
- **Site Hazard & Procurement:** `SNOW-2026-014 Rev 0` Table 6-1 governs (`pg = 63 psf` RC-II basis, AHJ accepted, `Is = 1.10` applied once; Canyon Ferry CSV 34 psf is supporting data only); `USGS_ASCE7-22_RC-III_SiteClass-D` governs (`SDS = 0.44`, `SD1 = 0.24`, SDC `D`, superseding the 2019 ASCE 7-16 RC-II Site Class C preliminary file); `16 gage` is excluded (14-week mill lead time $> 9$-week allowance in `OBD-DC2-A` Section 5 & `Deck_Stock_Availability_2026-07.xlsx`); button punch (`BP`) sidelaps are excluded on `18 gage` (`NORDECK B-36` Clause 6.4).

---

### Design Basis & Scheduled Drifts (`DesignBasis` & `Drifts` Sheets)
- **Snow & Gravity:** `PG_PSF = 63`, `CE = 0.90`, `CT = 1.0`, `IS = 1.10`, `PF_PSF = 43.66` (`43.659 psf`), `GAMMA_PCF = 22.19`, `hb = 1.968 ft`, `LR_PSF = 20`.
- **Scheduled Drifts:**
  - `MEP-PH-1` face `W`: `104.28 psf`, band `60.00` → `41.20 ft` (leeward, `lu = 120 ft`)
  - `SCR-N` face `S`: `89.46 psf`, band `163.67` → `147.54 ft` (windward, `lu = 163.67 ft`)
  - `PARAPET` face `N`: `34.01 psf`, band `179.33` → `167.07 ft` (windward, truncated at `hc = 1.533 ft`)
  - `RTU-1` face `E`: `98.17 psf`, band `36.00` → `53.70 ft` (windward, `lu = 204 ft`)
- **Wind & Seismic:** `QH_PSF = 29.93`, `A_ZONE_FT = 12.8`, `WIND_X_KIP = 118.0`, `WIND_Y_KIP = 152.0`, `SDS = 0.44`, `IE = 1.25`, `R = 3.25`, `W_SEISMIC_PSF = 26.73` (`18.0 + 0.20 × 43.659`), `FPX_KIP = 195.43` (gross plan area; `190.87 kip` on net decked cells), `DIAPHRAGM_CLASS = semi-rigid`.

---

### Selected Roof Deck Design & Verification (`deck_design.xlsx` & `roof_deck_plan.dxf`)
Using NORDECK B-36 (`1.5 in` Type B, `36 in` cover, 3-span continuous at `6 ft-0 in`), the roof is zoned into **2 gages (`18`, `22`), 3 attachment patterns, 4 zones, and 14 axis-aligned 6 ft × 6 ft rectangles** covering all **1,172 decked cells (`42,192 sf`)** and excluding all **28 opening cells** (`RO-1`, `RO-2`, and `RO-3` `[180, 210] × [60, 84] ft`):

| Zone | Rects | Area (sf) | Gage | Support Pattern | Sidelap | `G'` (kip/in) | Gov. Scenario | Shear (plf) | Gravity (psf) | Uplift (psf) |
|---|---:|---:|---:|---|---|---:|---|---:|---:|---:|
| `Z1` | 2 | 8,640 | 18 | `36/9` | `SCREW-10`, 5/span | 45.6 | `S04` | 1017.4 / 1225.7 | 160.9 / 177.0 | 101.2 / 126.0 |
| `Z2` | 2 | 6,912 | 22 | `36/9` | `BP`, 4/span | 17.6 | `S07` | 489.2 / 521.5 | 98.2 / 106.0 | 74.2 / 80.0 |
| `Z3` | 8 | 17,784 | 18 | `36/7` | `SCREW-10`, 3/span | 26.8 | `S02` | 648.9 / 742.7 | 160.9 / 177.0 | 74.2 / 99.4 |
| `Z4` | 2 | 8,856 | 22 | `36/7` | `SCREW-10`, 3/span | 17.5 | `S04` | 464.7 / 496.3 | 103.5 / 106.0 | 47.3 / 63.4 |

- **Diaphragm Lateral Performance (`S05–S10`):** Max shear `1017.4 plf` (`S08`, $\le 1225.7\text{ plf}$), max in-plane diaphragm deflection `1.364 in` (`S08`, $\le 1.60\text{ in}$; `MDD/ADVE = 0.51–1.11 <= 2.0` → **`semi-rigid`**), max chord force `30.7 kip` (`S08`, $\le 38.0\text{ kip}$ splice), max `Omega_0`-amplified collector force **`56.5 kip`** (`S10`, $\le 58.0\text{ kip}$ splice; `55.1 kip` on net-area seismic weight), regularising spring reaction `< 0.04%` (`< 2%`).
- **BOM & Installed Cost (`CP-RD-2026`):** `26,424 sf` 18 ga (`$116,794.08`), `15,768 sf` 22 ga (`$48,092.40`), `18,136 ea` HX-12 support fasteners (`$24,483.60`), `8,376 ea` sidelap connectors (`6,840 SCREW-10` + `1,536 BP` = `$8,357.52`), and `$21,040.00` indirect set-ups (2 gages, 3 patterns, 4 zones, 14 rectangles) = **`$218,767.60`** total installed cost.