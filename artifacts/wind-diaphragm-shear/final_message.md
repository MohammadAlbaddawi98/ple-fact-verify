The Building A2 lateral package has been engineered for the wind diaphragm shears and shear wall loads on the Northern Divide Data Campus. The design is based on a semi-rigid finite element analysis (DIAPH-MT 1.0) of the roof diaphragm, integrated with as-built geometry from the 2026 federated model and the roof line scan.

### Key Engineering Decisions & Verified Facts
- **Governing Analysis:** A semi-rigid model with a 5.0 ft square mesh (Level L2) was used, as required by the Structural Design Criteria (EOR-NDDC-A2-S01, Rev 2) and the AHJ.
- **Wind Parameters:** Design wind speed of 115 mph (Risk Category III) was applied with a topographic factor $K_{zt} = 1.19$ (TS-2026-02) and a reference velocity pressure $q_h = 33.12$ psf.
- **Geometric Adjustments:** The as-built mechanical screen wall height of 36.0 ft (SR-2026-118) was utilized instead of the superseded 31.0 ft from the 2024 schedule. As-built opening locations for panels S06, S08, and S10 were extracted from the 2026 federated model.
- **Deck & Chords:** A single deck type (D20-36/7-4) was selected for all zones to maintain trade standardization (OBD-NDDC-A2), providing a nominal shear strength of 2530 plf ($G' = 39.7$ kip/in). PL8x1/2 plates were specified for all chords and collectors.
- **Performance:** The maximum calculated diaphragm drift is 0.35 in, satisfying the 0.55 in limit defined in the Owner's Basis of Design. Pier drifts are within the $h/400$ limit.
- **Cost:** The total installed cost is approximately $253,000, complying with the $310,000 package cost cap.

### Deliverables on disk in `/filesystem/final_batch4__structural_task5_wind_diaphragm_shear__blind/output/`:
- **`submission.zip`**: Contains the five required submittal files.
  - `lateral_schedule.xlsx`: Full schedules for deck zones, chords, piers, wall reactions, and costs.
  - `diaphragm_plan.dxf`: Plan drawings showing the building grid, deck zones, and chord/collector lines.
  - `constraint_register.xlsx`: Verbatim register of 23 governing requirements and code clauses.
  - `calculations.pdf`: Calculation package detailing wind loads, FE modeling, and capacity checks.
  - `design_basis.md`: Narrative documenting building parameters, governing scenarios, and document conflict resolutions.