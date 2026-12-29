The electrical device takeoff and priced bill of materials for **Meridian Data Center — Phase 1, Data Hall 1 (`ec_0205_d100`)** has been completed, independently verified against all 23 clauses of `criteria/takeoff_criteria_manual.md`, and packaged to disk.

### Verified Deliverable
- **Archive:** `/filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip` (17,531 bytes; `audit_deliverables`: **PASS**)
- **Contents:**
  - `takeoff.csv` — 17 scheduled type marks from `drawings/E-001_symbol_legend_and_general_notes.png` / `drawings/E-002_device_and_mounting_schedule.md` (`242` total devices across 15 active marks; `R8 = 0`, `F6 = 0`).
  - `locations.csv` — 141 aggregated rows by `(sheet, type_mark, grid_bay, condition)` across `E-201`–`E-204`, `E-211`, and `E-231`–`E-233`, reconciling 100% with `takeoff.csv` (`242` devices) and `bom.csv` (all 32 `(type_mark, condition)` pairs).
  - `bom.csv` — 84 attribution rows + 17 `(PURCHASE)/(STOCK)` rows (101 rows total), priced strictly at `product_data/price_list_2026Q2.md` rates for each SKU's total required quantity band before 5% Owner spare stock and whole-carton rounding (`engineering_check(cost_lcc_reconcile)`: **PASS**).
  - `register.csv` — all 23 clauses (`E-01` through `E-22`, including `E-04b`) cited verbatim to official project documents and standards.
  - `basis.md` — full Basis of Estimate documenting C1–C9, sheet sources, governing Rev 2 + ADD-02 precedence, keyed-note censuses, unresolved symbols, condition split, assembly selections & permitting clauses, E-002 mounting heights, while-in-use hood catalogue exclusion, and spare-stock/carton pricing.

### Key Verified Results
- **Governing Issue & Addendum (`C6` / `E-07`):** All 17 drawing sheets are at Revision 2 (`2026-07-27`). **Addendum No. 02** (`addenda/ADD-02_addendum_two.md`, `2026-08-07`) postdates Rev 2 and governs Revision Cloud 2 in `E-201` Grid Bay `A1`: deletes **4** `R1` duplex receptacles (`2 DRY-MASONRY`, `2 RATED-2HR`) and adds **2** `R2` quadraplex receptacles at the 1st and 2nd deleted positions from the south (both `DRY-MASONRY`).
- **Device Totals (`takeoff.csv`, 242 total):**
  - `R1`: **51** | `R2`: **8** | `R3`: **8** | `R4`: **6** | `R5`: **32** (4 drawn in Entry Vestibule on `E-201` + 28 from Keynote `<2>`) | `R6`: **4** | `R7`: **6** (Keynote `<3>`) | `R8`: **0**
  - `J1`: **38** | `P1`: **7**
  - `F1`: **12** (8 from Keynote `<1>` + 4 from Keynote `<4>`) | `F2`: **4** | `F3`: **3** | `F4`: **6** | `F5`: **30** | `F6`: **0** | `D1`: **27** (drawn on `E-211` [25], `E-231` [1], `E-232` [1]; furnished Div 23 / installed Div 26 per `spec/28_31_76_fire_detection_and_alarm.md` §1.3)
- **Keyed-Note Censuses (`C5` / `E-06`):**
  - `<1>` (`E-211` / `A-102`): **8 `F1`** (`DRY-MASONRY`) across 4 north (`D1`–`D4`) + 4 south (`A1`–`A4`) structural column bays.
  - `<2>` (`E-201`–`E-204` / `A-102`, `M-101` Rev 2): **28 `R5`** (`DRY-STUD`) for 4 perimeter + 24 in-row CRAH units (plan Rev 2 governs over unrevised `A-601`/`M-101` schedule text per `T-002` Note 5).
  - `<3>` (`E-201`–`E-204` / `A-102`, `E-101`, `A-601`): **6 `R7`** (`ACCESS-FLOOR`) for 6 PDUs.
  - `<4>` (`E-211` / `A-102` Door Schedule): **4 `F1`** for egress doors `D-01` & `D-02` (`P3`, `RATED-2HR`) and `D-04` & `D-05` (`P1`, `DRY-STUD`); non-egress `D-03` (`EGRESS = NO`) excluded.
- **Unresolved Non-Legend Symbols (`C3` / `E-04`, `E-04b`):** **2** instances of a hollow square with inscribed diamond (absent from `E-001`), carrying **zero quantity** anywhere in the takeoff/BOM and documented in `basis.md`:
  1. `E-232`, View 9 (`PDU GALLERY — 2 OF 7`), Grid Bay **`A4`** (`X = 25,200 mm, Y = 5,279 mm`).
  2. `E-233`, View 13 (`PDU GALLERY — 6 OF 7`), Grid Bay **`C4`** (`X = 25,200 mm, Y = 18,719 mm`).
- **Condition Split (`E-11`):** `DRY-STUD = 72`, `DRY-MASONRY = 48`, `ACCESS-FLOOR = 36`, `CEILING = 33`, `RATED-2HR = 29`, `DAMP = 14`, `IG = 6`, `EMERGENCY = 4` (total = `242`).
- **Totals (`bom.csv`, `E-18`–`E-21`):**
  - **Basket Total (Work Required — Attribution Rows Sum):** **$17,995.21 USD**
  - **Purchase Total (Delivered incl. 5% Owner Spare Stock & Whole-Carton Rounding):** **$21,168.10 USD** (`+$3,172.89` / `+17.63%` above net work cost).

### Noted Limitations / Exclusions
- **Extra-Duty While-in-Use Hoods (`E-13`):** Required by `UFGS 26 20 00` §2.12.2 / §2.9 h and `spec/26_20_00_wiring_devices.md` §2.3 & §2.5 for all damp/wet-location and `R5` weather-resistant receptacles, but absent from `product_data/device_catalogue_2026.md`; per `task.md`, this requirement is stated explicitly in `basis.md` and `register.csv` with no BOM line carried.
- **Unresolved Symbols:** Both square-with-diamond symbols on `E-232` (Grid Bay `A4`) and `E-233` (Grid Bay `C4`) require A/E clarification prior to procurement; zero quantity is carried.

### Factual Deliverable Status (Verified On Disk)
- Verified present: /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip
- NOT present on disk (do not treat as delivered): /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip::takeoff.csv, /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip::locations.csv, /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip::bom.csv, /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip::register.csv, /filesystem/final_batch4__electrical_task17_ec_0205_d100__blind/output/submission.zip::basis.md