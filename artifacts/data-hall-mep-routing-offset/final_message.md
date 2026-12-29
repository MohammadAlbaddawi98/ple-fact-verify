All three A-601 schedule discrepancies identified by the independent verifier have been confirmed via 2×-zoomed inspection of `input/A-601.png`, fixed at the root in `output/solution.py`, propagated into the Fact Ledger, and regenerated across `output/model.ifc` and `output/reconciliation.json`.

### Repairs Applied & Re-Verified on Disk

1. **PDU Height (`1950 mm` → `1959 mm`, `A-601` Power Distribution Unit Schedule):**
   - Updated `PDU-01`–`PDU-04` height to `1959.0 mm` (`Z_PDU_TOP = 1959.0`), shifting the 1800 mm NEC 110.26(E) dedicated space to `z = 1959..3759 mm` and updating `CHWClearanceFromTop_mm` / `vertical_clearance_from_pdu_top_to_chw_mm` from `2320.0 mm` to `2329.0 mm` (`1959.0 - (-370.0)`).
   - Reopened `output/model.ifc` confirms all 4 `IfcElectricDistributionBoard` solids span `z = [0.0, 1959.0] mm`, `Pset_DCM_Equipment.Height_mm = 1959.0`, `Pset_DCM_Equipment.CHWClearanceFromTop_mm = 2329.0`, and `output/reconciliation.json` reflects `2329.0 mm` and `762x813x1959`.
2. **Perimeter CRAH Height (`1950 mm` → `2000 mm`, `A-601` CRAH Schedule):**
   - Updated `CRAH-01`–`CRAH-04` height to `2000.0 mm` and updated the `A-601` entry in `output/reconciliation.json` to `1200x900x2000`.
   - Reopened `output/model.ifc` confirms all 16 `IfcUnitaryEquipment` CRAHs (4 perimeter + 12 in-row) span `z = [0.0, 2000.0] mm` with `Pset_DCM_Equipment.Height_mm = 2000.0`.
3. **Cabinet Design Load (`10.0` → `8.0 kW/cab`, `A-601` Cabinet Schedule):**
   - Updated `Pset_DCM_Rack.DesignLoad_kW` to `8.0` across all 94 racks (`RACK-A01`–`RACK-D27`), giving `752.0 kW` total IT design load, and documented `8.0 kW/cab` in `output/reconciliation.json`.

### Verified Deliverables & Post-Repair Audit Summary

- `/app/files/dc_model__hall_seed005_d100__mep_routing/output/solution.py` (63,939 bytes)
- `/app/files/dc_model__hall_seed005_d100__mep_routing/output/model.ifc` (487,861 bytes)
- `/app/files/dc_model__hall_seed005_d100__mep_routing/output/reconciliation.json` (9,903 bytes)

**Reopened-IFC & Export Checks (all passing after repair):**
- **Schema & Units:** `0` errors under `ifcopenshell.validate(..., express_rules=True)`; `IfcSIUnit(LENGTHUNIT, MILLI, METRE)`; `0` non-2D profile points; `396 / 396` solids tessellated cleanly; extent `X=[0.000, 27.000] m`, `Y=[0.000, 24.000] m`, `Z=[-0.598, 3.050] m`.
- **Clash Gate:** `0` hard clashes (`> 2.0 mm`) and `0` minor overlaps (`> 0.05 mm`) across all `78,210` solid pairs.
- **Connectivity & Coverage:** `CT-1` (`45.89 m`, 4/4), `BW-1` (`64.02 m`, 4/4), `CHW-1` (`71.08 m`, 4/4) all connected to `(0, 12470)`; `100.0%` coverage across Rows A–D within `2500 mm`; worst `CHW-1` 2D distance to any of the 16 CRAHs = `1831.3 mm`.
- **Code Compliance:** `0` headroom violations, `0` sprinkler standoff violations (min clearance `1955.0 mm` in-aisle / `3089.6 mm` ceiling `>= 460 mm`), min `CT-1`–`BW-1` separation `314.50 mm >= 300 mm`, `0` PDU dedicated-space violations (`CHW` `2329.0 mm` below PDU top `+1959 mm`), max busway unsupported span `1365.72 mm <= 1500 mm`.
- **`audit_deliverables`:** **PASS** on all three output files; zero stale `1950` heights or `2320` clearances remain.