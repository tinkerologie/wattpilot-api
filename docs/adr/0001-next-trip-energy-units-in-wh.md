---
status: accepted
---

# Keep Next Trip Energy in watt-hours (Wh)

`Wattpilot.next_trip_energy` and `Wattpilot.set_next_trip_energy` both use watt-hours (Wh), not kilowatt-hours (kWh). There are three reasons:

1. The wire protocol of the charger stores `fte` as an integer in Wh.
2. All other energy properties on `Wattpilot` (`energy_counter_since_start`, `energy_counter_total`) use Wh.
3. `esk` ("energy set kWh") is only a display-mode flag that the charger stores for the Fronius app. It is not a wire-unit switch.

## Considered Options

- **Option A — kWh on both getter and setter**: Convert `round(energy_kwh * 1000)` on write and divide by `1000` on read. We rejected this option for two reasons. First, `next_trip_energy` would then be inconsistent with all other energy properties on `Wattpilot`. Second, it breaks downstream `ha-wattpilot` installations. These installations specify `wattpilot-api>=1.7.0` with no upper bound, and they give Wh directly to `set_next_trip_energy`.
- **Option B — Wh getter, kWh setter**: Keep `next_trip_energy` in Wh and multiply by `1000` in `set_next_trip_energy`. We rejected this option because it also breaks `ha-wattpilot`. Also, different units on the getter and the setter cause a round-trip hazard.

## Consequences

- `set_next_trip_energy` has this behavior:
  - It accepts `energy_wh: int | float`.
  - It rejects negative values with `ValueError`.
  - It sets `esk = True`, thus the Fronius app stays in energy display mode.
  - It writes `round(energy_wh)` to `fte`.
- Existing positional callers that give Wh (including `ha-wattpilot`) continue to work, with no breaking change.
- If a keyword caller gives `energy_kwh=`, the call fails immediately with `TypeError`. Without this failure, the call would silently write 1000× too little energy.
