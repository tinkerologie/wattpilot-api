---
status: accepted
---

# Keep Next Trip Energy in watt-hours (Wh)

`Wattpilot.next_trip_energy` and `Wattpilot.set_next_trip_energy` both use watt-hours (Wh) rather than kilowatt-hours (kWh). The charger's wire protocol stores `fte` as an integer in Wh, every other energy property on `Wattpilot` (`energy_counter_since_start`, `energy_counter_total`) uses Wh, and `esk` ("energy set kWh") is only a display-mode flag stored for the Fronius app rather than a wire-unit switch.

## Considered Options

- **Option A — kWh on both getter and setter**: Convert `round(energy_kwh * 1000)` on write and divide by `1000` on read. Rejected because it makes `next_trip_energy` inconsistent with every other energy property on `Wattpilot` and breaks downstream `ha-wattpilot` installations (which specify `wattpilot-api>=1.7.0` with no upper bound and pass Wh directly into `set_next_trip_energy`).
- **Option B — Wh getter, kWh setter**: Keep `next_trip_energy` in Wh and multiply by `1000` in `set_next_trip_energy`. Rejected for the same `ha-wattpilot` breakage and because asymmetric getter/setter units create a round-trip hazard.

## Consequences

- `set_next_trip_energy` accepts `energy_wh: int | float`, rejects negative values with `ValueError`, sets `esk = True` so the Fronius app stays in energy display mode, and writes `round(energy_wh)` to `fte`.
- Existing positional callers passing Wh (including `ha-wattpilot`) continue working without a breaking change, while any keyword caller passing `energy_kwh=` fails immediately with `TypeError` instead of silently writing 1000× too little energy.
