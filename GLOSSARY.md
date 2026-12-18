# Wattpilot API

Domain vocabulary for `wattpilot-api`, the async Python library for Fronius Wattpilot EV chargers.

## Language

**Next Trip Energy**:
The target amount of electrical energy to deliver before the scheduled Next Trip departure, always expressed in watt-hours (Wh) to match the charger's native energy units (`fte`).
_Avoid_: Next trip kWh, trip energy kWh

**Energy Display Mode**:
A Fronius mobile app display preference (`esk`) selecting whether Next Trip targets are entered as energy (kWh) or driving range (km) in the app UI; it does not change the charger's underlying wire unit.
_Avoid_: Energy unit switch, wire unit flag
