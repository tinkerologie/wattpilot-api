# wattpilot-api

[![CI](https://github.com/tinkerologie/wattpilot-api/actions/workflows/ci.yml/badge.svg)](https://github.com/tinkerologie/wattpilot-api/actions/workflows/ci.yml)
[![PyPI version](https://badge.fury.io/py/wattpilot-api.svg)](https://badge.fury.io/py/wattpilot-api)
[![Python versions](https://img.shields.io/pypi/pyversions/wattpilot-api.svg)](https://pypi.org/project/wattpilot-api/)
[![codecov](https://codecov.io/gh/tinkerologie/wattpilot-api/graph/badge.svg?token=VC2EcDe58V)](https://codecov.io/gh/tinkerologie/wattpilot-api)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)

This is an async Python library for Fronius Wattpilot Wallbox devices.

The library connects to Wattpilot EV chargers over WebSocket. It uses a reverse-engineered API. The official Wattpilot.Solar mobile app uses the same protocol.

The library gives you these functions:

- Real-time property synchronization
- An MQTT bridge
- Home Assistant discovery
- An interactive CLI shell

## Features

- **Fully async** — The library uses `asyncio` and `websockets`. It is compatible with Home Assistant.
- **All Wattpilot hardware** — The library supports standard (V2) and Flex models. It uses PBKDF2 and bcrypt authentication.
- **388+ properties** — You can get each charger property in real time.
- **MQTT bridge** — The bridge uses `aiomqtt` to publish properties and to subscribe to commands.
- **Home Assistant discovery** — The library makes entities automatically, with the correct device classes.
- **Interactive shell** — The async CLI uses `prompt_toolkit` and has TAB completion.
- **Type-safe** — The library has full type hints, passes `mypy --strict`, and has a PEP 561 `py.typed` marker.
- **100% test coverage** — The library has more than 430 unit tests and 31 integration tests.

## Requirements

- Python 3.12+
- Access to a Fronius Wattpilot charger on the local network

## Installation

```bash
pip install wattpilot-api
```

For development, use this command:

```bash
pip install -e ".[dev]"
```

## Quick Start

### As a library

```python
import asyncio
from wattpilot_api import Wattpilot, LoadMode


async def main():
    async with Wattpilot("192.168.1.100", "your_password") as wp:
        # Read properties
        print(f"Serial: {wp.serial}")
        print(f"Firmware: {wp.firmware}")
        print(f"Power: {wp.power:.2f} kW")
        print(f"Amperage: {wp.amp} A")
        print(f"Car connected: {wp.car_connected}")
        print(f"Mode: {LoadMode(wp.mode).name}")

        # Set charging amperage
        await wp.set_power(16)

        # Set charging mode
        await wp.set_mode(LoadMode.ECO)

        # Register a callback for property changes
        def on_change(name, value):
            print(f"{name} = {value}")

        unsub = wp.on_property_change(on_change)

        # Access all 388+ raw properties
        for key, value in sorted(wp.all_properties.items()):
            print(f"  {key} = {value}")

        unsub()  # unsubscribe when done


asyncio.run(main())
```

### Interactive shell

```bash
export WATTPILOT_HOST=192.168.1.100
export WATTPILOT_PASSWORD=your_password
wattpilotshell
```

### With MQTT and Home Assistant

```bash
export WATTPILOT_HOST=192.168.1.100
export WATTPILOT_PASSWORD=your_password
export MQTT_ENABLED=true
export MQTT_HOST=your_mqtt_broker
# Optional, only if the broker requires authentication
export MQTT_USERNAME=your_mqtt_user
export MQTT_PASSWORD=your_mqtt_password
# Optional: publish values only, and do not accept set commands
export MQTT_READ_ONLY=true
# Optional: reconnect settings (defaults: true, 1, 60, no limit)
export MQTT_AUTO_RECONNECT=true
export MQTT_RECONNECT_DELAY_MIN=1
export MQTT_RECONNECT_DELAY_MAX=60
export MQTT_RECONNECT_MAX_ATTEMPTS=10
export HA_ENABLED=true
wattpilotshell
```

## Supported Hardware

| Device | Auth | Status |
|---|---|---|
| Wattpilot Home (V2) | PBKDF2 | Tested |
| Wattpilot Home FLEX 11 C6 | bcrypt | Supported |
| Wattpilot Home FLEX 22kW | bcrypt | Supported |
| Wattpilot (cloud via Fronius API) | PBKDF2 | Supported |

The library finds the authentication algorithm automatically:

1. If the `authRequired` message has a `hash` field, the library uses that algorithm.
2. If there is no `hash` field and `devicetype` is `wattpilot_flex`, the library uses bcrypt.
3. In all other conditions, the library uses PBKDF2 (the default).

## API Reference

### Wattpilot Client

```python
from wattpilot_api import Wattpilot

# Constructor
wp = Wattpilot(
    host="192.168.1.100",
    password="your_password",
    serial=None,  # auto-detected from device
    cloud=False,  # True for Fronius cloud connection
    connect_timeout=30.0,  # seconds
    init_timeout=30.0,  # seconds
    command_timeout=10.0,  # seconds to wait for a command acknowledgement
)

# Connect / disconnect
await wp.connect()
await wp.disconnect()

# Or use as async context manager
async with Wattpilot("192.168.1.100", "password") as wp:
    ...
```

### Properties

| Property | Type | Description |
|---|---|---|
| `wp.connected` | `bool` | Connection status |
| `wp.session_id` | `int` | Monotonic session counter (it increases at each `authSuccess` and does not change after a disconnect) |
| `wp.last_message_at` | `datetime \| None` | UTC timestamp of the last valid decoded JSON WebSocket message (`None` if not connected) |
| `wp.serial` | `str` | Device serial number |
| `wp.name` | `str` | Device name |
| `wp.manufacturer` | `str` | Manufacturer ("fronius") |
| `wp.device_type` | `str` | Device type ("wattpilot_V2", "wattpilot_flex") |
| `wp.version` | `str` | Firmware version |
| `wp.amp` | `int` | Current amperage setting |
| `wp.mode` | `int` | Charging mode (3=Default, 4=Eco, 5=NextTrip) |
| `wp.car_connected` | `int` | Car status (1=No car, 2=Charging, 3=Ready, 4=Complete) |
| `wp.allow_charging` | `bool` | Shows if charging is allowed |
| `wp.voltage1/2/3` | `float` | Phase voltages |
| `wp.amps1/2/3` | `float` | Phase currents |
| `wp.power1/2/3` | `float` | Phase power (kW) |
| `wp.power` | `float` | Total power (kW) |
| `wp.frequency` | `float` | Grid frequency (Hz) |
| `wp.energy_counter_since_start` | `float` | Session energy (Wh) |
| `wp.energy_counter_total` | `float` | Lifetime energy (Wh) |
| `wp.error_state` | `int` | Error code |
| `wp.cable_type` | `int` | Cable capacity (A) |
| `wp.cable_lock` | `int` | Lock mode |
| `wp.access_state` | `int` | Access state |
| `wp.phases` | `list` | Phase configuration |
| `wp.all_properties` | `dict` | All 388+ raw properties |

### Commands

```python
await wp.set_current(16)  # Set the charging current in A (6-32)
await wp.set_mode(LoadMode.ECO)  # Set charging mode
await wp.set_next_trip(datetime.time(7, 30))  # Set the Next Trip departure time
await wp.set_next_trip_energy(21600)  # Set the Next Trip energy target in Wh
await wp.set_property("fna", "MyCharger")  # Set any writable property
```

Commands wait for the acknowledgement from the charger. A command raises one of these exceptions:

- `CommandError` if the charger rejects the value (for example, a read-only key).
- `CommandTimeoutError` if no acknowledgement arrives within `command_timeout`.
- `ConnectionError` if the connection closes first.

`set_next_trip_energy` uses Wh, the same unit as `next_trip_energy` and the `fte` property. Refer to [ADR-0001](docs/adr/0001-next-trip-energy-units-in-wh.md). The method raises `ValueError` before it writes a value in these conditions:

- The value is negative.
- The value is not finite (`nan` or `inf`).
- The rounded value is more than the `uint32` maximum.

If DST is active in the system timezone and `tds` is `1` or `2`, `set_next_trip` adds one hour to the departure time.

### Callbacks

```python
# Sync or async callbacks supported
unsub = wp.on_property_change(lambda name, value: print(f"{name}={value}"))
unsub()  # unsubscribe

unsub = wp.on_message(lambda msg: print(msg["type"]))
unsub()

# Edge-triggered session readiness (True once initialized, False on disconnect)
unsub = wp.on_connection_change(lambda ready: print(f"ready={ready}"))
unsub()
```

If the connection stops, or if you call `disconnect()`, the library changes the properties as follows:

- The library immediately clears the dynamic properties or sets them to `None`. Examples are `all_properties`, `allow_charging`, `power`, `car_connected` and `last_message_at`.
- The library keeps `session_id` and the static device identity metadata. This metadata is `serial`, `name`, `hostname`, `manufacturer`, `device_type`, `version` and `firmware`.

Async `on_message` callbacks run inline in the receive loop. Do not `await` a command (for example, `set_property`) in such a callback. The acknowledgement cannot arrive while the loop is blocked, thus the command times out. Use `asyncio.create_task()` to schedule the command.

### Enums

```python
from wattpilot_api import LoadMode, CarStatus, ErrorState, AccessState, CableLockMode

LoadMode(wp.mode)  # LoadMode.DEFAULT / ECO / NEXTTRIP
CarStatus(wp.car_connected)  # CarStatus.NO_CAR / CHARGING / READY / COMPLETE
```

### Exceptions

```python
from wattpilot_api import (
    AuthenticationError,
    CommandError,
    CommandTimeoutError,
    ConnectionError,
    WattpilotError,
)

try:
    await wp.connect()
except AuthenticationError:
    print("Device or local credentials rejected authentication")
except ConnectionError:
    print("Cannot reach device or connection lost during handshake")

try:
    await wp.set_property("amp", 16)
except CommandTimeoutError:
    print("The charger did not acknowledge the command in time")
except CommandError as err:
    print(f"The charger rejected the command: {err}")
```

## MQTT Bridge

The `MqttBridge` class publishes property changes to MQTT. It also subscribes to set commands.

```python
from wattpilot_api import Wattpilot, MqttBridge, MqttConfig
from wattpilot_api.definition import load_api_definition

api_def = load_api_definition()
config = MqttConfig(host="localhost", port=1883)
# If the broker requires authentication, set username and password:
# config = MqttConfig(host="localhost", username="user", password="secret")

async with Wattpilot("192.168.1.100", "password") as wp:
    bridge = MqttBridge(wp, config, api_def)
    await bridge.start()
    # ... bridge publishes property changes to MQTT
    await bridge.stop()
```

`MqttBridge.start()` registers an MQTT Last Will on `topic_available`. If the process stops without a clean disconnect, the broker publishes the retained value `offline`. `repr()` of `MqttConfig` does not show the password.

#### Broker reconnect

If the bridge loses the connection to the broker, it reconnects automatically. The bridge does these steps:

1. It waits `reconnect_delay_min` seconds (default 1). After each failed attempt, it doubles the wait, to a maximum of `reconnect_delay_max` seconds (default 60).
2. It makes a new connection and publishes `online` again.
3. It subscribes to the set topics again.
4. It publishes the current value of each selected property again. This is necessary if the broker restarts without persistence.

`HomeAssistantDiscovery` also sends its discovery configs again after a reconnect.

To stop after a number of failed attempts in a sequence, set `reconnect_max_attempts`. To disable the reconnect, set `auto_reconnect=False`. Use `wait_closed()` to know when the bridge stops for good:

```python
bridge = MqttBridge(wp, MqttConfig(host="localhost", reconnect_max_attempts=10), api_def)
bridge.on_connection_change(lambda connected: print("broker connected:", connected))
await bridge.start()
await bridge.wait_closed()  # raises aiomqtt.MqttError when the bridge stops reconnecting
```

`wait_closed()` returns without an error after `stop()`. A container can let the error stop the process, and the container runtime can then start it again.

#### Read-only mode

Set `read_only=True` to publish values only. In read-only mode, the bridge does not subscribe to the set topics and does not write MQTT commands to the charger. `HomeAssistantDiscovery` shows writable properties as sensors without a `command_topic`. It also removes the retained control config of an earlier writable run.

#### Extra subscriptions

`MqttConfig.extra_subscriptions` is a list of additional topic filters. The bridge subscribes to them on the first connection and again after every reconnect, also in read-only mode. The bridge itself handles only the property set topics. A subclass handles the messages of the extra topics in `_on_mqtt_message()`:

```python
class MyBridge(MqttBridge):
    async def _on_mqtt_message(self, message: aiomqtt.Message) -> None:
        if str(message.topic) == "wattpilot/refresh/set":
            ...  # own command
        else:
            await super()._on_mqtt_message(message)


bridge = MyBridge(
    wp, MqttConfig(host="localhost", extra_subscriptions=["wattpilot/refresh/set"]), api_def
)
```

#### Own command topics

`MqttBridge.add_command(topic_filter, handler)` registers a handler for an own command topic without a subclass. The filter can use `+` and `#`. The handler gets the `aiomqtt.Message` and can be sync or async. The bridge subscribes to the filter on every connection, also after a reconnect and also in read-only mode. A message that matches a filter does not reach the property set handling. A handler that raises an exception is logged, and the bridge goes on. Call `add_command()` before `start()`; it raises `RuntimeError` while the bridge is connected. It returns a function that removes the handler.

```python
async def refresh(message: aiomqtt.Message) -> None: ...


bridge = MqttBridge(wp, MqttConfig(host="localhost"), api_def)
bridge.add_command("wattpilot/refresh/set", refresh)
await bridge.start()
```

#### Running the bridge in Docker

[`wattpilot-mqtt-bridge`](https://github.com/sidey79/wattpilot-mqtt-bridge) is a separate community project that runs `Wattpilot` and `MqttBridge` as a long-lived container, for use without an interactive terminal. It is published as the image `ghcr.io/sidey79/wattpilot-mqtt-bridge`. It is read-only by default, accepts the charger password from a file or a Docker secret, and exits when the broker is lost so that the container runtime can restart it. It is not maintained by this project; see its README for setup and supported versions.

## Home Assistant Discovery

```python
from wattpilot_api import HomeAssistantDiscovery, HaConfig

ha = HomeAssistantDiscovery(wp, bridge, HaConfig(enabled=True), api_def)
await ha.discover_all()
await ha.publish_initial_values()
```

## Development

```bash
# Install with dev dependencies
pip install -e ".[dev]"

# Run tests (100% coverage required)
pytest --cov=wattpilot_api --cov-report=term-missing --cov-fail-under=100

# Run integration tests against a real device
WATTPILOT_HOST=192.168.1.100 WATTPILOT_PASSWORD=password pytest -m integration -v

# Lint and type check
ruff check src/ tests/
mypy src/wattpilot_api/

# Pre-commit (runs ruff, ruff-format, mypy)
pre-commit run --all-files
```

## Project Structure

```
src/wattpilot_api/
├── __init__.py          # Public API exports
├── client.py            # Async WebSocket client
├── auth.py              # PBKDF2 + bcrypt authentication
├── models.py            # Enums and dataclasses
├── exceptions.py        # Exception hierarchy
├── definition.py        # YAML property metadata loader
├── mqtt.py              # Async MQTT bridge
├── discovery.py         # Home Assistant MQTT discovery
├── shell.py             # Async CLI shell
├── py.typed             # PEP 561 marker
└── resources/
    └── wattpilot.yaml   # Property definitions (3300+ lines)
```

## API Sources

The WebSocket API was reverse-engineered from these sources:

- [go-eCharger API v1](https://github.com/goecharger/go-eCharger-API-v1/blob/master/go-eCharger%20API%20v1%20EN.md)
- [go-eCharger API v2](https://github.com/goecharger/go-eCharger-API-v2/blob/main/apikeys-en.md)

## Changelog

Refer to [CHANGELOG.md](CHANGELOG.md) for the version history, the migration guide, and the fixes for upstream issues.

## License

This project uses the Apache License 2.0. Refer to [LICENSE](LICENSE) for the details. Earlier releases used the MIT license. Refer to [NOTICE](NOTICE).

## Disclaimer

This project uses a reverse-engineered API. Fronius does not officially support this project. You use it at your own risk.
