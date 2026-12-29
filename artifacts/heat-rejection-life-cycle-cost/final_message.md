The 95% construction document package for the Papago Federal Center condenser water heat rejection replacement has been completed, verified on disk, and packaged to:

- **`/filesystem/final_batch4__mechanical_task3_ct_heat_lcc__blind/output/submission.zip`** (103,974 bytes; `audit_deliverables`: PASS) containing:
  - `CT_SCHEDULE_CUP.dxf`, `CT_SCHEDULE_ANNEX.dxf`, `CT_SCHEDULE_LAB.dxf`
  - `CT_CALC_CUP.xlsx`, `CT_CALC_ANNEX.xlsx`, `CT_CALC_LAB.xlsx`
  - `constraint_register.csv` (83 atomic rows covering all adopted criteria; zero superseded/cancelled authorities)
  - `design_basis.md`

### Key Design Selections and Verified Results

- **Climatic & Property Basis** (`climate/LCD_72278023183_PHOENIX_AIRPORT_AZ_2022..2024.csv`, `FM-15`/`FM-16`, 26,527 paired observations; `DC-02` §§5.1–5.5, `UFC 3-410-01` §2-4.2.4, `GSA PBS-P100` §5.1.3, `RFI-031`):
  - Design wet-bulb = **80.0 °F** (`75.0 °F` 1.0% annual WB + `5.0 °F` adder); redundancy wet-bulb = **81.0 °F** (`76.0 °F` 0.4% annual WB + `5.0 °F` adder); 99.6% annual dry-bulb = **41.0 °F** (`> 32 °F` ⇒ `BASINHEATER = NO`).
  - Mean station pressure = **28.722063 inHg (97,264.08 Pa)**; **180** scenario bins (`2 °F` WB × `5 °F` DB, scaled to `8,760.0` h/yr).
  - Evaporation formulation: **`SATURATED-EXIT`** (`EnergyPlus_src_CondenserLoopTowers.cc::calculateWaterUsage` + `DC-02` §7 density correlation), applied consistently across water balance, allocation checks, and `EC-01` LCC pricing.
- **Water Chemistry** (`water/WQP_USGS-332255112182101_results.csv` 2022-07-26 complete analysis, `WT-01` §§2–4.1, `UFM 3-230-13` §5-3.2.5 & App. A):
  - Dissolved Ca = `109 mg/L` (`272.173 ppm` as CaCO3), measured ROE TDS = `1,720 mg/L`, dissolved SiO2 = `16.0 mg/L` (`COC_silica = 9.375`), acid-controlled circulating M-alkalinity = `120 ppm` as CaCO3, `PSI >= 5.60` at achieved design CWR governs allowable COC.
- **Federal LCC Basis** (`10 CFR 436 Subpart A`, `EC-01`, 2025 Annual Supplement `NISTIR85-3273-40 - V2.xlsx`, `UT-01`, `PW-LTR-014/019`, `WT-01`, `VD-05`):
  - Real discount rate `d = 3.0%` (`1.5%` implied inflation), `1`-yr construction period (beneficial occupancy 1 Oct 2026), `26`-yr study period (`1 + 25` yr service life of `SS-304`/`SS-316`), `UPVNonFuel = 16.905969`, `UPVStarElectricity = 15.335223` (West/Mountain Commercial), `UPVStarWater = 21.777005` (`e_real = 1.9704%/yr`).

| Plant | Selected Equipment (All `SS-304`, `DE-2`, Premium 6P TEFC Motors) | Design Flow (gpm) | `CWSDESIGN` / Achieved CWS (°F) | Reset `CWSMIN` / `CWSOFFSET` (°F) | Scheduled / Max COC | Peak Coincident kW / MCC Spare (kW) | Annual Makeup / Allocation (kgal) | Basic LCC ($) | Proposed LCC ($) | Net Savings ($) | Governing Constraint (Margin) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| **CUP** | 4 × `CTX-0600-S` (20 hp, 91.7%) | 1,800 | 86.0 / 85.36 | 65.5 / 11.5 | 4.14 / 4.1421 | 515.07 / 528.00 | 9,564.4 / 10,300 | 5,891,408 | 5,645,535 | **245,873** | `electrical capacity` (`0.0245`) |
| **ANNEX** | 4 × `CTX-0600-S` (20 hp, 91.7%) | 1,800 | 86.5 / 85.69 | 79.5 / 11.5 | 4.00 / 4.0009 | 570.73 / 590.00 | 12,577.8 / 12,600 (`PW-LTR-019`) | 7,900,808 | 7,639,731 | **261,077** | `water allocation` (`0.0018`) |
| **LAB** | 3 × `CTX-0900-H` (20 hp, 91.7%) | 2,025 | 86.5 / 85.99 | 57.5 / 8.7 | 3.87 / 3.8794 | 633.86 / 641.14 (`RFI-034`) | 16,967.1 / 17,400 | 8,064,176 | 7,768,694 | **295,482** | `electrical capacity` (`0.0114`) |

### Document Conflict Resolutions Recorded (`design_basis.md`)
- `CONFLICT 1: ADOPTED UFC 3-410-01 Paragraph 2-4.2.4 | SET ASIDE GSA PBS-P100 Paragraph 5.3.1`
- `CONFLICT 2: ADOPTED UFM 3-230-13 5 February 2026 | SET ASIDE UFC 3-230-13 1 March 2023`
- `CONFLICT 3: ADOPTED M-401 Revision C | SET ASIDE M-401 Revision B`

### Verification Summary
- Reopened every file inside `output/submission.zip` from disk: verified DXF `$INSUNITS=2`, exact `M-CTWR-PLAN` closed polyline counts and dimensions, strict interior placement inside `M-401` Rev C equipment zones with ≥6.0 ft air inlet clearances on all faces and between cells, ≥1.0 ft clearance from `S-401` framing seams with operating PSF ≤ allowable in every cell's zone, ≥34.0 ft separation from all outdoor air intakes (≥25.0 ft required), and visually inspected rendered roof layouts.
- Verified all three `CT_CALC_P.xlsx` workbooks with `openpyxl(..., data_only=True)`: all required keys and 180 `OffDesign` rows numeric (zero missing/formula-error cells), `Hours` summing to `8,760.0`, energy/water/LCC accounting identities exact, and all hard constraints (design point, YorkCalc envelope, flow limits, N-1 redundancy at 81.0 °F, PSI ≥ 5.60, annual/peak-day water and sewer limits, MCC spare capacity, motor efficiency, drift, materials, sound, and net savings optimality) satisfied.