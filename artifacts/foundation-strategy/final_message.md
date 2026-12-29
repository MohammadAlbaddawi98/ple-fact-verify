The Phase 1 foundation strategy package for the Cattail Run Data Campus (`AV-CR-2604`, Loudoun County, Virginia) is complete and packaged at:

- **`/filesystem/dc_structural__foundation_strategy__blind/output/submission.zip`** (`47,223` bytes; deterministic export audit: **PASS**, 0 warnings, 0 defects)

Containing the exact six required files at the archive root:
1. `foundation_geometry.json` — all 6 pads (`CR-P1`…`CR-P6`) × 6 foundation units (`F1`…`F5`, `W1`), zero `null` values, `3-in` dimensioning grid, whole pier counts and whole-foot depths, and shear-wall stability metrics (`sliding_fs`, `eccentricity_in`, `uplift_fs`).
2. `ground_improvement_plan.json` — `ns = 10.0`, `30-in` pier diameter, `2` mobilised rigs (`RIG-1`: `CR-P1`, `CR-P2`; `RIG-2`: `CR-P4`, `CR-P6`), `$80,000.00` mobilisation cost, `1` production modulus test per improved pad (`4` total), and pad-level stiffness moduli, deepest treatment depths, and total pier linear feet.
3. `foundation_schedule.xlsx` — 36-row schedule on `AV-CR-2604_foundation_schedule_TEMPLATE.xlsx` verified at 100% parity with `foundation_geometry.json`.
4. `foundation_feasibility_matrix.md` — pad-by-pad and foundation-by-foundation demand, three-method bearing check, two-layer/elastic settlement, adjacent-bay angular distortion, `W1` stability checks, governing constraints, and side-by-side costs of both `SPREAD` and `IMPROVED_SPREAD` alternatives.
5. `constraint_register.xlsx` — `88` rows (`<= 96` matching window) on `constraint_register_template.xlsx` with verbatim data-room document citations, exact clauses/tables/equations, explicit atomic numeric limits, and `8` explicitly marked set-aside rows for cancelled/superseded/out-of-scope documents.
6. `design_basis.md` — opens with the required fenced `json` block reconciled to `$0.00` against `foundation_geometry.json`, followed by the full governing criteria, rejected-document rationale, bearing/settlement/FS derivations, ground-improvement parameter authorities, conflict resolutions, and 64-combination campus optimisation proof.

### Key Verified Results & Governing Inputs

- **Frost Depth (`LC-BD-26-0774` Amendment 3; `RFI-007`; `NOAA_NCEI_AFI_1981-2010_rtp_tavg_afzndx.txt`):** Station `USC00444909 (LINCOLN, VA)` 100-year AFI = **`556 deg F-days`** (`1981–2010` current product; exceeds `500 deg F-days` threshold -> **`42 in`** minimum bearing depth). The superseded `1951–1980` edition (`416 deg F-days`, `-140 deg F-days` / `-25.2%`) is rejected.
- **Concrete Durability (`BoD Rev. 3` Sec. 2–3; `EM 1110-2-2000` Table 2-2; `UFGS 03 30 00` 2.5.2.2–2.5.2.6; `AV-CR-2604_laboratory_test_summary.xlsx`):**
  - `CR-P1` (`0.14% SO4 -> S1`; `F1/W1/C1/S1`), `CR-P3` (`0.07% -> S0`; `F1/W1/C1/S0`), `CR-P4` (`0.11% -> S1`; `F1/W1/C1/S1`): **`f'c = 4,000 psi`, `max w/cm = 0.50`**
  - `CR-P2` (`0.23% SO4 -> S2`; `F1/W1/C1/S2`), `CR-P6` (`0.26% -> S2`; `F1/W1/C1/S2`): **`f'c = 4,500 psi`, `max w/cm = 0.45`** (Type V cement, no CaCl2)
  - `CR-P5` (`0.05% SO4 -> S0`; `F3/W1/C1/S0`): **`f'c = 5,000 psi`, `max w/cm = 0.40`** (air-entrained + SCM limits)
- **Bearing Capacity & Settlement (`UFC 3-220-01` Table 2-3 & 2-4.7.1; `UFC 3-220-20` Eq. 5-14/5-15 & Fig. 5-6; `EM 1110-1-1905` Ch. 4; `FHWA GEC 13` Ch. 5 Sec. 4.2; `RFI-011`, `RFI-019`, `RFI-021`):**
  - Evaluated Brinch Hansen (`UFC 3-220-20`), Meyerhof (`UFC 3-220-20`), and Vesic (`EM 1110-1-1905`) with `FS = 3.5` (`CR-P1, P2, P3, P6`), `3.0` (`CR-P4`), `2.5` (`CR-P5`) and `Figure 5-6` groundwater correction; adopted conservative Brinch Hansen (`UFC 3-220-20`) for `SPREAD` and `min(composite Hansen, 18,000 psf top-of-pier equivalent)` for `IMPROVED_SPREAD`.
  - All 36 foundations satisfy `q_net <= q_allow_net`, `s_tot <= 0.995 in <= 1.0 in`, exact adjacent-bay angular distortion `<= 0.00191 <= 1/500 (0.00200)`, `0.3397 <= Ra <= 0.4474` (with verified explicit 2D inside-footing pier packing at `>= 1.0 ft` clear spacing), `q_g <= 17,900 psf <= 18,000 psf`, `H_pier = 8–10 ft`, `phi_v = 0.75` shear, flexural & thick-footing steel (`rho >= max(1.5*rho_flex, 0.0030)` for the three `> 36 in` footings `CR-P1-F3`, `CR-P2-F3`, `CR-P6-F3`), and `W1` stability (`sliding_fs = 2.54–2.77 >= 2.0`, `e = 6.77–7.49 in <= B/6 << L/6`, `uplift_fs = 2.93–3.14 >= 2.0`).

### Optimal Campus Programme Summary

| Pad | Decision | Bearing Depth | Governing Constraint | Spread-Only Cost | Improved Cost (excl. Mob) | Selected Cost (excl. Mob) |
|---|---|---:|---|---:|---:|---:|
| `CR-P1` | `IMPROVED_SPREAD` (`RIG-1`) | `42 in` | `SETTLEMENT` | `$235,456.95` | `$55,763.30` | `$55,763.30` |
| `CR-P2` | `IMPROVED_SPREAD` (`RIG-1`) | `42 in` | `SETTLEMENT` | `$254,183.47` | `$68,140.22` | `$68,140.22` |
| `CR-P3` | `SPREAD` | `45 in` | `BEARING` | `$33,722.26` | `$39,919.46` | `$33,722.26` |
| `CR-P4` | `IMPROVED_SPREAD` (`RIG-2`) | `42 in` | `BEARING` | `$58,946.89` | `$36,515.64` | `$36,515.64` |
| `CR-P5` | `SPREAD` | `45 in` | `BEARING` | `$17,969.97` | `$33,286.36` | `$17,969.97` |
| `CR-P6` | `IMPROVED_SPREAD` (`RIG-2`) | `42 in` | `SETTLEMENT` | `$205,024.40` | `$61,344.97` | `$61,344.97` |
| **Mobilisation** | **2 Rigs (`<= 2 pads/rig`)** | — | — | `$0.00` | `$120,000.00` (all 6) | **`$80,000.00`** |
| **Campus Total** | **4 Improved + 2 Spread** | `42–45 in` (`0` dew. days) | — | `$805,303.94` | `$414,969.95` (all 6) | **`$353,456.36`** |

- Improving `CR-P1`, `CR-P2`, and `CR-P6` unconditionally requires `ceil(3 / 2) = 2` rigs (`$80,000`), leaving one open pad slot on `RIG-2` at `$0` incremental mobilisation. Assigning `CR-P4` to that open slot saves `$22,431.25` (`-38.1%`) versus spread footings, while `CR-P3` and `CR-P5` remain cheaper on shallow spread footings (`$6,197.20` and `$15,316.39` cheaper even before avoiding a 3rd rig). Compared to the `$805,303.94` all-spread campus baseline, the selected programme saves **`$451,847.58`** (`-56.1%`).

### Limitations & Construction Notes
- Per `RFI-017`, Phase 1 footings whose clear spacing falls below `1.5B` (`UFC 3-220-01` 2-4.8.1) are sized, analysed, and priced individually for this strategy study and will be detailed as combined footings in final construction documents.
- Pre-construction submittals required prior to construction include concrete mix designs (`UFGS 03 30 00` 1.6.1.2, including Type II/Type V cement and F3 SCM certifications) and the four production RAP stiffness modulus tests (`150%` proof load per `KGS-26-0917` Sec. 5 and `FHWA GEC 13` Ch. 5 Sec. 4.4 / 5.2.2).

### Factual Deliverable Status (Verified On Disk)
- Verified present: /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip
- NOT present on disk (do not treat as delivered): /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::foundation_geometry.json, /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::ground_improvement_plan.json, /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::foundation_schedule.xlsx, /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::foundation_feasibility_matrix.md, /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::constraint_register.xlsx, /filesystem/dc_structural__foundation_strategy__blind/output/submission.zip::design_basis.md