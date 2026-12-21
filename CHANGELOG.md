# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.10.0] - 2026-12-21

### Added
- `MqttBridge.add_command(topic_filter, handler)` registers a public handler for an own command topic. The bridge subscribes to the filter on every broker connection and calls the handler for matching messages, so a project does not have to override `_on_mqtt_message()`. A failing handler is logged and does not stop the bridge ([#78](https://github.com/tinkerologie/wattpilot-api/issues/78)).
- `MqttConfig.extra_subscriptions` (default empty). `MqttBridge` subscribes to these topic filters on every broker connection, so also after a reconnect and also in read-only mode. A subclass that handles its own command topics no longer has to override `_connect()` to subscribe ([#76](https://github.com/tinkerologie/wattpilot-api/issues/76)).
- The README links the community project [`wattpilot-mqtt-bridge`](https://github.com/sidey79/wattpilot-mqtt-bridge), which runs `MqttBridge` as a container (`ghcr.io/sidey79/wattpilot-mqtt-bridge`) ([#60](https://github.com/tinkerologie/wattpilot-api/issues/60)).

## [1.9.0] - 2026-12-19

### Added
- `MqttBridge` reconnects to the broker after a connection loss. It uses exponential backoff from `MqttConfig.reconnect_delay_min` (default 1 s) to `reconnect_delay_max` (default 60 s). After a reconnect, it publishes `online` again, subscribes to the set topics again and publishes the current property values again. `HomeAssistantDiscovery` sends its discovery configs again. `MqttConfig.auto_reconnect` (default `True`) disables the reconnect. `MqttConfig.reconnect_max_attempts` (default `None`, no limit) stops the bridge after a number of failed attempts in a sequence ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).
- `MqttBridge.wait_closed()` returns after `stop()`. It raises the last `aiomqtt.MqttError` if the bridge stops reconnecting, so a container can stop and start again. `MqttBridge.connected` and `MqttBridge.on_connection_change(callback)` tell the caller about the broker connection. The callback gets `True` or `False`, can be sync or async, and the method returns a function that removes the callback ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).
- `MqttConfig.read_only` (default `False`). In read-only mode, `MqttBridge` does not subscribe to the set topics and does not write MQTT commands to the charger. `HomeAssistantDiscovery` shows writable properties as sensors without a `command_topic` and removes the retained control config of an earlier writable run ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).
- `wattpilotshell` reads `MQTT_READ_ONLY`, `MQTT_AUTO_RECONNECT`, `MQTT_RECONNECT_DELAY_MIN`, `MQTT_RECONNECT_DELAY_MAX` and `MQTT_RECONNECT_MAX_ATTEMPTS`. ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).

### Fixed
- A malformed `.../set` payload (for example `abc` for an integer property, or bytes that are not UTF-8) no longer stops the MQTT listener. Before this fix, the bridge ignored all later set commands and did not log an error. The bridge now logs the payload and continues ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).
- The bridge matches set topics against the escaped topic template. Regex characters in a topic base, for example `.`, match only themselves, and a topic with more levels does not match ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).
- While the broker is not connected, the bridge does not try to publish property changes, so the log does not fill with `MQTT publish failed` errors ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).

### Changed
- `SECURITY.md` no longer lists pip-audit and Bandit runs as a security control ([#73](https://github.com/tinkerologie/wattpilot-api/issues/73)).

## [1.8.0] - 2026-12-19

### Fixed
- A `deltaStatus` that arrives before the first `fullStatus` no longer marks the session ready. Before this fix, `connect()` and `async with` could return, and `on_connection_change(True)` could fire, while `all_properties` and the named properties such as `amp` were still empty or `None`. On a Wattpilot with firmware 42.5, this occurred in approximately 1 of 8 connections. A device that sends only `deltaStatus` messages still becomes ready, 2 seconds after the first delta ([#71](https://github.com/tinkerologie/wattpilot-api/issues/71)).
- `set_next_trip_energy` raises `ValueError` if the value is not finite (`nan`, `inf`). It also raises `ValueError` if the rounded value is more than the `uint32` maximum of `fte`. The check occurs before the method writes `esk` or `fte`. Before this fix, `nan` and `inf` wrote `esk` and then failed in `round()`, so the charger kept a partial change ([#71](https://github.com/tinkerologie/wattpilot-api/issues/71)).
- `set_next_trip` wraps the DST-adjusted departure time at midnight. With DST active, 23:30 now writes `ftt = 1800` (00:30), not `88200` ([#71](https://github.com/tinkerologie/wattpilot-api/issues/71)).
- `set_next_trip` adds the one-hour DST offset when `tds` is `1` or `2` and DST is active in the system timezone. The previous check used `datetime.now().astimezone().dst()`. That value is always `None` for the fixed-offset timezone that `astimezone()` returns, so the method did not add the offset ([#61](https://github.com/tinkerologie/wattpilot-api/issues/61)).

### Added
- `MqttBridge.start()` registers an MQTT Last Will on `topic_available` (payload `offline`, QoS 0, retained). If the process stops without a clean disconnect, the broker publishes `offline`. Thus the retained `online` value does not stay incorrect. A clean `stop()` continues to publish `offline` itself ([#64](https://github.com/tinkerologie/wattpilot-api/issues/64)).
- `MqttConfig` has the optional fields `username` and `password` (default `None`, no authentication). `MqttBridge.start()` sends them to the broker. `wattpilotshell` reads them from `MQTT_USERNAME` and `MQTT_PASSWORD`. `repr()` does not show the password ([#64](https://github.com/tinkerologie/wattpilot-api/issues/64)).
- `wattpilot.yaml` has `rw: R/W`, `type`, `category`, `alias`, `title` and `description` for the Next Trip properties `ftt`, `fte` and `fre`. `ftt` is the departure time in seconds since midnight. `fte` is the energy target in Wh. Thus `MqttBridge` accepts `.../set` commands for these properties. The description of `fre` is not confirmed on a device ([#62](https://github.com/tinkerologie/wattpilot-api/issues/62)).
- `GLOSSARY.md` gives the domain terms. ADR-0001 (`docs/adr/0001-next-trip-energy-units-in-wh.md`) records the decision that Next Trip Energy (`fte`) uses Wh, and that `esk` only sets the app display mode ([#63](https://github.com/tinkerologie/wattpilot-api/issues/63)).
- The documentation (`README.md`, `CONTRIBUTING.md`, `SECURITY.md`, `GLOSSARY.md` and ADR-0001) uses ASD-STE100 Simplified Technical English. The README shows the Next Trip setters, the MQTT broker credentials and the Last Will. The README example uses `set_current`, not the deprecated `set_power`. `CONTRIBUTING.md` gives the correct minimum Python version (3.12). `SECURITY.md` no longer lists the OSV.dev, pip-audit and Bandit CI scans, which the CI does not run, and states that actions are pinned to a commit SHA ([#71](https://github.com/tinkerologie/wattpilot-api/issues/71)).

### Changed
- **Breaking for keyword callers:** `Wattpilot.set_next_trip_energy` takes `energy_wh: int | float`, not `energy_kwh`. The unit is Wh, the same as `next_trip_energy` and the `fte` wire unit. Calls with a positional argument do not change. A call with the keyword `energy_kwh=` raises `TypeError`. Before, it wrote 1000 times too little energy ([#63](https://github.com/tinkerologie/wattpilot-api/issues/63)).
- `set_next_trip_energy` raises `ValueError` for a negative `energy_wh` before it writes `esk` or `fte`. It writes `round(energy_wh)` to `fte` as a whole number. The docstring tells that `esk = True` only sets the display mode of the Fronius app. It does not change the unit of `fte` ([#63](https://github.com/tinkerologie/wattpilot-api/issues/63)).

## [1.7.0] - 2026-12-13

### Added
- Added `Wattpilot.on_connection_change(callback)` and the `ConnectionCallback` type alias for edge-triggered session readiness notifications (`True` once authenticated and initial status is loaded; `False` immediately on disconnect after dynamic state is cleared), supporting sync and async callbacks with exception isolation and unsubscribe support ([#57](https://github.com/tinkerologie/wattpilot-api/issues/57)).
- Added read-only `Wattpilot.session_id` (monotonic `int` counter starting at `0`, incremented on each `authSuccess` and preserved across disconnects) and `Wattpilot.last_message_at` (timezone-aware UTC `datetime | None` updated on every valid decoded JSON WebSocket message and reset to `None` on disconnect) for session identity and liveness tracking ([#58](https://github.com/tinkerologie/wattpilot-api/issues/58)).

### Changed
- Centralized disconnect cleanup across unexpected WebSocket drops, normal stream closes, message-loop exits, and explicit `disconnect()` calls so `connected` and `properties_initialized` immediately flip to `False`, `all_properties` is cleared, `last_message_at` resets to `None`, and dynamic named property caches reset to `None`, while static device identity metadata (`serial`, `name`, `hostname`, `friendly_name`, `manufacturer`, `device_type`, `protocol`, `secured`, `version`, `firmware`) is preserved ([#57](https://github.com/tinkerologie/wattpilot-api/issues/57), [#58](https://github.com/tinkerologie/wattpilot-api/issues/58)).

## [1.6.1] - 2026-11-27

### Added
- Added `pdt` (PV Battery Discharges Until) property definition with `jsonType: integer` and Home Assistant discovery metadata to `wattpilot.yaml`, ensuring `set_property("pdt", ...)` coerces numeric inputs to `int` (`uint8`) ([#46](https://github.com/tinkerologie/wattpilot-api/issues/46)).

## [1.6.0] - 2026-10-27

### Changed
- `set_property` and every helper built on it (`set_current`, `set_power`, `set_dynamic_current`, `set_mode`, `set_next_trip`, `set_next_trip_energy`, `enable_cloud_api`, `disable_cloud_api`, `install_firmware_update`) now wait for the charger's acknowledgement of the `setValue` request. They raise `CommandError` with the charger's message when the charger rejects the value, `CommandTimeoutError` when no acknowledgement arrives in time, and `ConnectionError` when the connection closes or `disconnect()` is called first ([#38](https://github.com/tinkerologie/wattpilot-api/issues/38)). Previously a rejection was only logged, and the caller could not tell that the change was not applied.

- Python 3.15 is supported and tested in CI (3.12 to 3.15). The test suite fails on any warning, so deprecated APIs are caught on every supported Python version.
- Removed the unused `pydantic` runtime dependency and its mypy plugin settings.
- Removed the `License ::` classifier, which PEP 639 deprecates when `license` is an SPDX expression.
- Async property callbacks and MQTT publishes are scheduled with `asyncio.create_task` and kept referenced until they finish, as the asyncio documentation requires; failures are logged instead of silently discarded.
- The integration tests use `set_current` instead of the deprecated `set_power`.

### Added
- `command_timeout` constructor option (default 10 seconds) for the acknowledgement wait.
- `CommandTimeoutError`, a subclass of `CommandError`.

### Fixed
- The MQTT bridge logs a rejected write and keeps processing further set commands.
- The integration test instructions no longer contain device credentials.

## [1.5.1] - 2026-10-19

### Changed
- Pull requests get path labels and at most one type label, `bug` or `enhancement`, from the shared tinkerologie PR labeler. Dependabot pull requests whose largest update is a patch or minor version merge automatically once the checks and commit statuses on their head commit have finished without a failure (a Codecov check that is still pending is not waited for; a Codecov failure blocks); majors, and pull requests with open review threads, stay for review.
- Release workflows hardened (least-privilege job permissions, no expressions in shell scripts, no persisted checkout credentials, no dependency caches); scheduled workflows run on Australia/Brisbane time. Relicensed from MIT to the Apache License 2.0; NOTICE retains the MIT notice for earlier releases.
- Workflow layout tidied after the release hardening (no behaviour change): blank-line layout restored in `ci.yml`, `release.yml`.
- Tinkerologie-Bot governance report updated to v1.4.3: an older run can no longer post a stale report after a newer run passed. Workflow formatting tidied.
- Repository standardised to the tinkerologie layout (STANDARDS.md in tinkerologie/.github): workflows renamed to the standard set (CI, Validate, Release, PR Governance, ...), every action pinned to a commit SHA, shared Dependabot, `.editorconfig`, `.gitattributes` and `CODEOWNERS` files, and organization-wide labels and community files.
- Tinkerologie-Bot's comment is now a readable "Pull request checklist": each problem is a numbered heading with plain-English guidance and its items listed underneath, and report updates for a pull request are serialised, so an older run can never overwrite a newer one.
- Contribution governance: issues without a `bug` or `enhancement` label are labeled automatically when their type can be determined (issues labeled `question`, `duplicate`, `invalid`, `wontfix`, or `no-type` are skipped), so CodeRabbit can plan them. Pull requests that conflict with the default branch are labeled, and their authors are notified in a comment. Stale issues and pull requests are labeled after 14 days without activity and closed 30 days later. PR governance now re-validates a human-authored, non-draft PR when a bot such as CodeRabbit edits its description, instead of skipping the check and reporting a pass, only maintainers with write access may use `None` instead of linking an issue, and a link to an issue that does not exist now fails the check. Codecov patch coverage must now reach 90%.
- Tinkerologie-Bot now posts one comment on pull requests that fail PR governance, listing every problem to fix, and updates it once they are fixed. PR governance runs from the default branch's workflow (`pull_request_target`), so a pull request cannot change its own check.
- Configured Codecov GitHub Actions workflow for tokenless coverage uploads

### Fixed
- A transport drop during the initial WebSocket handshake now correctly raises `ConnectionError` instead of being misclassified as an `AuthenticationError`, no longer stops automatic reconnection, and `connect()` detects lost connections during initialization promptly ([#25](https://github.com/tinkerologie/wattpilot-api/issues/25)).
- Password hash computation (PBKDF2 and bcrypt) is now cached per `(password, serial, hash_type)` and offloaded to a worker thread via `asyncio.to_thread`, eliminating event loop stalls on connection/reconnection and removing redundant constructor hashing ([#26](https://github.com/tinkerologie/wattpilot-api/issues/26)).

## [1.5.0] - 2026-09-20

### Added

- **`set_current(amperage)` and `current` property** — Added explicit current setting and readback in amperes (`amp`), resolving terminology confusion between power (W/kW) and current (A) ([#20](https://github.com/tinkerologie/wattpilot-api/issues/20)).
- **`set_dynamic_current(amperage)` and `dynamic_current` property** — Added support for volatile dynamic current adjustment via the `amx` property without writing to device flash/EEPROM, ideal for frequent solar surplus charging adjustments.
- **`phases_in_use` property** — Reports the count of active charging phases (0-3) derived from the `pha` property.
- **Support for firmware 42.x authentication changes** — Dynamic negotiation of hash algorithms advertised in `authRequired` (including `bcrypt` on Home models) and relaxed serial constraint in bcrypt salt encoding to accept alphanumeric serial strings ([#16](https://github.com/tinkerologie/wattpilot-api/issues/16)).

### Changed

- **`set_power(amperage)` deprecated** — Emits a `DeprecationWarning` directing callers to `set_current(amperage)` ([#20](https://github.com/tinkerologie/wattpilot-api/issues/20)).
- **Resilient message-processing loop** — Handshake and per-message exceptions are now captured and surfaced directly during `connect()`, preventing misleading 30-second timeouts on malformed frames or authentication failures ([#16](https://github.com/tinkerologie/wattpilot-api/issues/16)).

## [1.4.0] - 2026-05-29

### Added

- **Automatic reconnection** — the client now transparently reconnects when the WebSocket connection drops (Wi-Fi roaming, AP/router reboot, charger firmware reboot, etc.). Reconnect attempts use exponential backoff. New `Wattpilot` constructor options: `auto_reconnect` (default `True`), `reconnect_delay_min` (default `5.0s`), and `reconnect_delay_max` (default `300.0s`). Set `auto_reconnect=False` to preserve the previous fire-once behaviour. Reconnect failures are now caught narrowly (`OSError`, `websockets.exceptions.WebSocketException`) rather than via a bare `except`, and the backoff interval is configurable for deterministic testing.

### Fixed

- **`wifi_ssid` now populates on current firmware** — the connected SSID is read from the `ccw` (currently-connected-WiFi) object reported by recent firmware (verified against firmware `42.5`), in addition to the legacy `wss` key. Previously `wifi_ssid` always returned `None` on these devices.

### Removed

- **Dead `ast` property branch** — `_update_property` no longer maps the non-existent `ast` key to `access_state`. Access state is fully handled by the real `acs` key (confirmed live: devices send `acs`, never `ast`). The synthetic test that injected a fake `ast` value was replaced with one exercising the real `acs` key.

## [1.3.0] - 2026-04-12

### Security

- **OWASP A03 (Injection)** — `substitute_topic` in `mqtt.py` now sanitises all substitution values by escaping `{` and `}` characters before passing them to `str.format`. This prevents an MQTT-sourced topic component (e.g. a property name containing braces) from being interpreted as an additional format specifier, which could have caused an unexpected `KeyError` or unintended template expansion.
- **OWASP A06 (Vulnerable & Outdated Components)** — Added `dependabot.yml` with weekly automated pull requests for both Python (`pip`) and GitHub Actions dependencies.
- **OWASP A06 (Vulnerable & Outdated Components)** — New `security.yml` GitHub Actions workflow runs on every push, pull request, and weekly schedule with three scanners:
  - **OSV.dev** (`google/osv-scanner-action`) — scans the dependency graph against the Open Source Vulnerability database and uploads SARIF results to GitHub Security.
  - **Bandit** — SAST scan of the `src/` tree; results uploaded as a SARIF report to GitHub Security.
  - **pip-audit** — audits installed project dependencies against the Python Advisory Database.
- **SECURITY.md** — Added responsible-disclosure policy, list of supported versions, and a description of all security controls in the library.

## [1.2.0] - 2026-02-12

### Added

- Migrate to Pydantic completed

## [1.1.0] - 2026-02-11

### Added

- **50+ typed properties** on `Wattpilot` — device info (`variant`, `model`), charging state (`car_state`, `force_state`, `charging_reason`, `cable_unlock_status`), configuration (`button_lock`, `daylight_saving`, `phase_switch_mode`), diagnostics (`wifi_signal_strength`, `temperature`, `uptime_ms`, `reboot_count`, `wifi_status`, `websocket_clients`, `http_clients`), PV/solar (`pv_surplus_enabled`, `pv_surplus_start_power`, `pv_battery_threshold`, `min_charging_time`, `next_trip_energy`, `next_trip_time`), RFID (`rfid_cards`), and structured data (`inverter_info`, `wifi_connection_info`) ([#5](https://github.com/tinkerologie/wattpilot-api/issues/5))
- **`set_property()` type coercion** — values are automatically converted to the type expected by the charger protocol based on the YAML API definition's `jsonType`. Strings like `"16"` are coerced to `int`, `"true"` to `bool`, etc. `SimpleNamespace` objects are converted to dicts. Invalid conversions raise `PropertyError` ([#2](https://github.com/tinkerologie/wattpilot-api/issues/2))
- **`set_next_trip(departure_time)`** — high-level method that handles timestamp conversion and automatic DST adjustment based on the charger's `tds` property. Supports both European Summer Time (`tds=1`) and US Daylight Time (`tds=2`) ([#3](https://github.com/tinkerologie/wattpilot-api/issues/3))
- **`set_next_trip_energy(energy_kwh)`** — sets the next trip energy target, automatically enabling kWh unit mode (`esk=True`) first ([#3](https://github.com/tinkerologie/wattpilot-api/issues/3))
- **`enable_cloud_api()` / `disable_cloud_api()`** — high-level cloud API management with automatic API key polling. `enable_cloud_api()` returns a `CloudInfo` dataclass with `enabled`, `api_key`, and `url` fields ([#4](https://github.com/tinkerologie/wattpilot-api/issues/4))
- **`cloud_enabled`, `cloud_api_key`, `cloud_api_url`** properties for cloud API status ([#4](https://github.com/tinkerologie/wattpilot-api/issues/4))
- **`install_firmware_update(version)`** — sends the update command, waits for the charger to reboot, and automatically reconnects. Raises `PropertyError` if no updates available, `ConnectionError` on timeout ([#6](https://github.com/tinkerologie/wattpilot-api/issues/6))
- **`installed_firmware_version`, `available_firmware_versions`, `firmware_update_available`** properties for firmware update management ([#6](https://github.com/tinkerologie/wattpilot-api/issues/6))
- **New enums**: `ForceState` (Neutral/Off/On), `PhaseSwitchMode` (Auto/Force_1/Force_3)
- **`CloudInfo` dataclass** — returned by `enable_cloud_api()` with `enabled`, `api_key`, `url` fields
- **Lazy-loaded API definition** in the client for property type validation
- **63 new unit tests** covering all new features (304 total, 100% coverage maintained)
- **12 new integration tests** validated against real hardware

### Fixed

- **`connect()` early return path** — when called while already connected but property initialization hasn't completed, `connect()` now waits for initialization instead of returning immediately. Raises `ConnectionError` on timeout ([#1](https://github.com/tinkerologie/wattpilot-api/issues/1))
- **`set_next_trip()` US DST handling** — DST adjustment (+3600s) now applies for both European Summer Time (`tds=1`) and US Daylight Time (`tds=2`) ([#3](https://github.com/tinkerologie/wattpilot-api/issues/3))
- **`test_nrg_array` integration test** — made resilient to timing-dependent property arrival

## [1.0.0] - 2026-02-10

Complete async rewrite of the library. This is a **breaking change** from 0.2.x.

### Added
- **Fully async API** using `asyncio` and `websockets>=14.0` — compatible with Home Assistant
- **Async context manager** support: `async with Wattpilot(...) as wp:`
- **bcrypt authentication** for Wattpilot Flex devices (Home FLEX 11 C6, FLEX 22kW, etc.)
  - Automatic detection via `hash` attribute in `authRequired` message
  - Fallback detection via `devicetype: wattpilot_flex` for early Flex firmware
  - bcrypt.js-compatible custom base64 encoding for serial-based salt generation
- **Async MQTT bridge** using `aiomqtt>=2.0` (replaces sync `paho-mqtt`)
- **Async CLI shell** using `prompt_toolkit>=3.0` (replaces sync `cmd2`)
- **Structured exception hierarchy**: `WattpilotError` → `ConnectionError`, `AuthenticationError`, `PropertyError`, `CommandError`
- **Type-safe enums and dataclasses** in `models.py`:
  - `LoadMode`, `CarStatus`, `AccessState`, `ErrorState`, `CableLockMode` (IntEnum)
  - `AuthHashType` (StrEnum)
  - `MqttConfig`, `HaConfig`, `DeviceInfo` (dataclasses)
- **`ApiDefinition` dataclass** with `load_api_definition()` — YAML-driven property metadata as a first-class library feature
- **Full type hints** throughout, verified with `mypy --strict`
- **PEP 561** `py.typed` marker for downstream type checking
- **100% test coverage** — 241 unit tests + 18 integration tests against real hardware
- **Pre-commit hooks** with ruff, ruff-format, mypy, and standard checks
- **PEP 621 packaging** with hatchling build backend
- **Configurable timeouts** for connection and property initialization
- **Sync and async callback support** — property change callbacks can be regular functions or coroutines
- **Graceful error handling** for unknown properties from newer firmware versions

### Changed
- **Package renamed**: `wattpilot` → `wattpilot-api` (import as `wattpilot_api`)
- **Python requirement**: `>=3.10` → `>=3.12`
- **All I/O is async**: `connect()` → `await wp.connect()`, `set_power()` → `await wp.set_power()`
- **Property accessors** use snake_case: `carConnected` → `car_connected`, `AllowCharging` → `allow_charging`, `WifiSSID` → `wifi_ssid`
- **Raw values stored** instead of mapped strings — `wp.error_state` returns `0` (int), not `"Unknown Error"` (str). Use `ErrorState(wp.error_state)` for the enum.
- **No global mutable state** — all state lives in class instances
- **Modular architecture**: 8 focused modules instead of 2 monolithic files
- **Dependencies replaced**:
  - `websocket-client` → `websockets>=14.0`
  - `paho-mqtt` → `aiomqtt>=2.0`
  - `cmd2` → `prompt-toolkit>=3.0`

### Fixed
- **Flex authentication failure** — original library only supported PBKDF2, causing "Wrong password" on all Flex devices ([joscha82/wattpilot#46](https://github.com/joscha82/wattpilot/issues/46))
- **paho-mqtt v2.0 crash** — `mqtt.Client(client_id)` broke in paho-mqtt 2.0 which requires `callback_api_version` ([joscha82/wattpilot#43](https://github.com/joscha82/wattpilot/issues/43))
- **Unknown property crashes** (`'acl'`, `'rfd'`, `'loty'`) — newer firmware sends properties not in the hardcoded value maps, causing `KeyError` and reconnect loops ([joscha82/wattpilot#36](https://github.com/joscha82/wattpilot/issues/36), [joscha82/wattpilot#34](https://github.com/joscha82/wattpilot/issues/34))
- **Process termination after hours** — sync `websocket-client` + threading had no robust reconnection ([joscha82/wattpilot#33](https://github.com/joscha82/wattpilot/issues/33))
- **Cannot reconnect** — calling `connect()` after connection loss raised "socket is already opened" ([joscha82/wattpilot#31](https://github.com/joscha82/wattpilot/issues/31))
- **Child property MQTT publishing** — split properties like `nrg_ptotal` were not updated when listed in `MQTT_PROPERTIES` ([joscha82/wattpilot#28](https://github.com/joscha82/wattpilot/issues/28))
- **MQTT set value type errors** — payloads arrived as strings but device expects integers; proper type conversion based on `jsonType` ([joscha82/wattpilot#23](https://github.com/joscha82/wattpilot/issues/23))
- **Version property** returns `None` — now falls back to the version from the hello message when not present in status data

### Removed
- `setup.py`, `setup.cfg` — replaced by `pyproject.toml`
- `cmd2` dependency — replaced by `prompt-toolkit`
- `websocket-client` dependency — replaced by `websockets`
- `paho-mqtt` dependency — replaced by `aiomqtt`
- Global mutable state (`wp`, `wpdef`, `mqtt_client` module globals)
- Docker/docker-compose files (out of scope for the library)

---

## Migration Guide

### From 0.2.x to 1.0.0

This is a full rewrite. Key changes:

**Package name:**
```python
# Before
from wattpilot import Wattpilot

# After
from wattpilot_api import Wattpilot
```

**Async API:**
```python
# Before (sync + threading)
wp = Wattpilot("192.168.1.100", "password")
wp.connect()
time.sleep(5)
print(wp.amp)

# After (async)
async with Wattpilot("192.168.1.100", "password") as wp:
    print(wp.amp)
    await wp.set_power(16)
```

**Property names (snake_case):**
| Before | After |
|---|---|
| `wp.carConnected` | `wp.car_connected` |
| `wp.AllowCharging` | `wp.allow_charging` |
| `wp.WifiSSID` | `wp.wifi_ssid` |
| `wp.cableType` | `wp.cable_type` |
| `wp.cableLock` | `wp.cable_lock` |
| `wp.errorState` | `wp.error_state` |
| `wp.energyCounterSinceStart` | `wp.energy_counter_since_start` |
| `wp.energyCounterTotal` | `wp.energy_counter_total` |
| `wp.allProps` | `wp.all_properties` |
| `wp.allPropsInitialized` | `wp.properties_initialized` |

**Callbacks:**
```python
# Before
wp.add_event_handler(Event.WP_PROPERTY, callback)

# After
unsub = wp.on_property_change(callback)  # returns unsubscribe function
unsub()  # to remove
```

**Raw values instead of mapped strings:**
```python
# Before
wp.mode  # "Default" (string)

# After
wp.mode  # 3 (int) — use LoadMode(wp.mode) for LoadMode.DEFAULT
```

---

## Pre-1.0 History

### [0.2.x] - 2024

- MQTT bridge, Home Assistant discovery, interactive shell
- Property value mapping, child property support
- bcrypt auth stub (non-functional)

### [0.1.0] - 2022

- Initial reverse-engineered WebSocket API implementation
- PBKDF2 authentication, local LAN connectivity
- Core `Wattpilot` class with threading-based WebSocket

---

## Security

This project implements a reverse-engineered API. Security measures in place:
- Passwords are hashed client-side (PBKDF2 or bcrypt) before transmission
- HMAC-SHA256 signatures protect setValue commands over unsecured connections
- Always use strong, unique passwords for Wattpilot devices

Report security issues privately to the maintainers.
