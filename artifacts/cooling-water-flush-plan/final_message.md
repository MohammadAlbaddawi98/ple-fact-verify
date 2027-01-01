The completed turnover package has been generated, independently verified, and written to:

- `/filesystem/final_batch4__mechanical_task5_pcw_flush_mop__blind/output/submission.zip` (34,363 bytes; verified via `audit_deliverables` and independent recomputation with 0 errors)

### Archive Contents (7 Required Files)
1. `flush_plan.csv` — 52 rows covering all 8 tie-in-bounded circuits (`C1`–`C8`) across all required stages (`HYDRO` only for unaccepted circuits `C3, C5, C6, C7`; `INITIAL_FLUSH`, `CHEM_CLEAN`, `DRAIN_RINSE`, `PASSIVATE`, `HOLD`, `FINAL_FILL` for all 8 circuits), exact Darcy–Weisbach / Colebrook–White hydraulics, rented skid vocabulary (`FS-600-A`, `FS-600-B`, `FS-1200-A`), bypass/fine-filtration protection, and `RETAIN_AND_TOP_UP` turnover.
2. `chemistry_plan.csv` — 40 rows covering `CL-100` (C1–C5, C7), `CL-210` (C6 aluminium, C8 galvanized), `PD-45` dispersant (4.5 ppm active), `PS-330` polysilicate inhibitor (40 ppm passivation / 80 ppm turnover on `V_s`), and `TA-90` tolyltriazole (10 ppm on copper circuits `C4–C7`), with whole-package per-row rounding and exact pH band intersections.
3. `acceptance_matrix.csv` — 192 rows covering all 4 mandatory gates (`RINSE`, `PASSIVATION`, `DISCHARGE`, `TURNOVER`) across `C1`–`C8`, tied to low-point sample tags `DV-C1-01`..`DV-C8-01` and authorised discharge point `MH-14`.
4. `schedule.csv` — 57 activities respecting stage & cascade precedence, `SI-05` (`FS-1200-A` >= h 48), `SI-04` (reduced metered water Days 2–3, Day 6 idle), `C-101` softener `SF-1` daily capacity (<= 5,225 gal/day), `SW-04`/`E-701` panel power limits, and `CX-01 Rev B` milestones (turnover complete at Hour 637.7 / Day 26 vs. TM-4 Day 47 = 1,128 h).
5. `resources.json` — Reconciled skid assignments, daily water/softener profiles, discharge & cascade balance, power checks, chemical procurement lead times (`order_by_day`: Day -10 to Day -4), and total/apportioned cost breakdown.
6. `constraint_register.csv` — 129 atomic rows citing exclusively active, adopted governing documents and exact clauses (zero citations to superseded, cancelled, or non-adopted documents).
7. `MOP.md` — Full engineering design basis, exact `GOVERNING CONSTRAINT <circuit>: <family> (margin <value>)` declarations and five-constraint margin table, conflict/defect resolutions and rationale for rejected documents, step-by-step execution procedure (including lump-sum scope per Section 23 25 16 cl.3.10 f), and OSHA `29 CFR 1910.1200` / `VD-07` Hazard Communication safety plan.

### Key Verified Results
- **Total Programme Cost (`resources.json` `cost.total_usd`):** **$48,091.43**
  - Skid rental: **$9,110.00** (`FS-1200-A` 5 days, `FS-600-A` 10 days, `FS-600-B` 2 days)
  - Commissioning crew: **$18,040.00** (22 shifts on `CREW-1`)
  - Water: **$5,136.02** (506,449.7 gal metered @ $6.20/kgal + 100,809.6 gal trucked @ $19.80/kgal; avg $8.4577/kgal)
  - Effluent: **$9,111.41** (496,284.1 gal sewer @ $9.40/kgal + 26,466.3 gal mandatory Cu/Zn tanker haul @ $168.00/kgal)
  - Chemicals: **$6,694.00** (24× `CL-100`, 6× `CL-210`, 8× `PD-45`, 18× `PS-330`, 4× `TA-90`)
- **Mass Balance (`23 25 16 cl.3.9`):** Draw `607,259.3 gal` = Sewer `496,284.1 gal` + Haul `26,466.3 gal` + Standing `sum(V_s) = 84,509.0 gal` (exact closure).
- **Governing Constraint (All Circuits C1–C8):** `programme_discharge_volume` (`496,284.1 / 500,000 gal` under `SW-03 Rev B` using all 7 cascades `C1 -> C5 -> C3 -> C4 -> C8 -> C2 -> C6 -> C7`, relative margin **0.00743**).
- **Key Document Findings Resolved:**
  - `SW-03 Rev B` (2026-07-21) supersedes `SW-03 Rev A` and `RFI-031`'s 540,000 gal sewer cap down to **500,000 gal**.
  - `CX-02` lacks pressure charts for `C3` (`TR-0414`), `C5` (`TR-0416`), `C6` (`TR-0417`), and `C7` (`TR-0418`), requiring hydrostatic testing at 127.5 psig for 120 min prior to TM-1 (`01 91 13 cl.1.3`, `23 21 16 cl.3.3`); `C1, C2, C4, C8` have signed charts on file and are not retested.
  - `SW-02` `Cl + SO4 = 860 mg/L > 800 ppm` disqualifies nitrite programs (`UFC 3-230-13` 6-2.2.2/6-2.2.4); `M-PID-103 Rev C` (line `4033` = 3 legs) supersedes Rev A; `SW-02` hardness (`288 mg/L CaCO3`) is mitigated to `201–247 mg/L (< 250 ppm)` across all 8 circuits within `SF-1` (`C-101`) 88,000-grain/day capacity.