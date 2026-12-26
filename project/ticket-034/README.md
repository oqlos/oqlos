# Ticket 034: Align HUI hold and artificial-lung defaults with calibrated hui-profiles.oql

- **ID**: ticket-034
- **Owner**: agent:antigravity
- **Status**: IN_PROGRESS
- **Workflow state**: EDIT
- **Created**: 2026-12-27

## Goal and scope

Align fallback defaults in `oqlos/hardware/hui_hold.py` and `oqlos/hardware/hui_lung_recipe.py` with the calibrated live profile in `oql-scenario/layers/hardware/hui-profiles.oql` (confirmed via `GET http://127.0.0.1:8202/api/v1/hardware/hui/actions` and approved by owner):
- `head-inflate`: `("valve-2",)`, `70.0%`
- `head-deflate`: `("valve-3",)`, `70.0%`
- `lp-pwm-plus5` / `lp-pwm-plus10`: `("valve-5",)`, `15.0%` / `50.0%`
- `lp-pwm-minus5` / `lp-pwm-minus10`: `("valve-6",)`, `15.0%` / `50.0%`
- `lp-bleed`: `("valve-4",)`, `0.0%` (unchanged)
- `artificial_lung`: `valve-7`, `stroke_steps=4531` (2026-12-11 calibration), `speed_steps_per_second=11000` (`raw=110_000_000`), `start_direction="left"`, `cycles=150`, `pause=0.0`, `ramp_seconds=0.0`, `acceleration=2_147_483_647`.

## Acceptance criteria

- [x] AC-01: `hui_hold.py` and `hui_lung_recipe.py` match calibrated `hui-profiles.oql` values.
- [x] AC-02: `tests/firmware/test_hui_actions.py` and HUI firmware suites pass.
- [x] AC-03: `./project/governance-check.sh` reports `GOV-PASS`.
