# Wattpilot API

This file gives the domain vocabulary for `wattpilot-api`. `wattpilot-api` is the async Python library for Fronius Wattpilot EV chargers.

## Language

**Next Trip Energy**:
The target quantity of electrical energy that the charger must supply before the scheduled Next Trip departure. The unit is always watt-hours (Wh), the same as the native energy units of the charger (`fte`).
_Avoid_: Next trip kWh, trip energy kWh

**Energy Display Mode**:
A display preference (`esk`) in the Fronius mobile app. It sets if you enter Next Trip targets in the app UI as energy (kWh) or as driving range (km). It does not change the underlying wire unit of the charger.
_Avoid_: Energy unit switch, wire unit flag
