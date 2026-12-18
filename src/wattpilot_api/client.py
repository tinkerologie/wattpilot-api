"""Async WebSocket client for Fronius Wattpilot devices."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import inspect
import json
import logging
import math
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Coroutine

import websockets
import websockets.asyncio.client

from wattpilot_api.auth import (
    compute_auth_response,
    generate_token,
    hash_password,
    sign_secured_message,
)
from wattpilot_api.definition import ApiDefinition, load_api_definition
from wattpilot_api.exceptions import (
    AuthenticationError,
    CommandError,
    CommandTimeoutError,
    ConnectionError,
    PropertyError,
)
from wattpilot_api.models import AuthHashType, CloudInfo, DeviceInfo, LoadMode

_LOGGER = logging.getLogger(__name__)

WPFLEX_DEVICE_TYPE = "wattpilot_flex"
CLOUD_API_BASE_URL = "https://app.wattpilot.io/app"

type PropertyCallback = Callable[[str, Any], Any]
type MessageCallback = Callable[[dict[str, Any]], Any]
type ConnectionCallback = Callable[[bool], Any]

_SECONDS_PER_DAY = 86400
_UINT32_MAX = 0xFFFFFFFF
# A deltaStatus can arrive before the fullStatus chunks (seen on firmware 42.5).
# Readiness from deltas alone waits this long for a fullStatus to start.
_DELTA_ONLY_INIT_GRACE = 2.0


def _is_local_dst_active(at: float | None = None) -> bool:
    """Return whether daylight saving time is in effect in the system timezone.

    ``datetime.now().astimezone()`` yields a fixed-offset ``datetime.timezone``
    whose ``dst()`` is always ``None``, so it cannot be used for this check.
    ``time.localtime()`` consults the system timezone rules instead.

    Args:
        at: POSIX timestamp to check. Defaults to the current time.
    """
    return time.localtime(at).tm_isdst > 0


class Wattpilot:
    """Async client for a Fronius Wattpilot wallbox.

    Usage::

        async with Wattpilot("192.168.1.100", "mypassword") as wp:
            print(wp.power)
            await wp.set_power(16)
    """

    def __init__(
        self,
        host: str,
        password: str,
        serial: str | None = None,
        *,
        cloud: bool = False,
        connect_timeout: float = 30.0,
        init_timeout: float = 30.0,
        auto_reconnect: bool = True,
        reconnect_delay_min: float = 5.0,
        reconnect_delay_max: float = 300.0,
        command_timeout: float = 10.0,
    ) -> None:
        self._host = host
        self._password = password
        self._cloud = cloud
        self._connect_timeout = connect_timeout
        self._init_timeout = init_timeout
        self._auto_reconnect = auto_reconnect
        self._reconnect_delay_min = reconnect_delay_min
        self._reconnect_delay_max = reconnect_delay_max
        self._command_timeout = command_timeout

        self._device = DeviceInfo(serial=serial or "")
        self._hashed_password: bytes = b""
        self._hashed_password_key: tuple[str, str, AuthHashType] | None = None
        self._auth_hash_type = AuthHashType.PBKDF2

        if cloud:
            self._url = f"wss://app.wattpilot.io/app/{serial or ''}?version=1.2.9"
        else:
            self._url = f"ws://{host}/ws"

        self._ws: websockets.asyncio.client.ClientConnection | None = None
        self._message_loop_task: asyncio.Task[None] | None = None
        self._request_id = 0
        self._connected = False
        self._all_props: dict[str, Any] = {}
        self._all_props_initialized = False
        self._session_ready = False
        self._session_id = 0
        self._disconnecting = False

        self._connected_event = asyncio.Event()
        self._initialized_event = asyncio.Event()
        self._transport_drop_event = asyncio.Event()
        self._auth_error: AuthenticationError | ConnectionError | None = None
        self._transport_error: Exception | None = None
        self._handshake_pending = False

        # Static identity caches preserved across reconnects
        self._version: str | None = None
        self._firmware: str | None = None

        # Dynamic session & property caches (initialized by _reset_dynamic_state)
        self._last_message_at: datetime.datetime | None
        self._partial_full_status_in_progress: bool
        self._full_status_seen: bool
        self._delta_init_handle: asyncio.TimerHandle | None = None
        self._voltage1: float | None
        self._voltage2: float | None
        self._voltage3: float | None
        self._voltage_n: float | None
        self._amps1: float | None
        self._amps2: float | None
        self._amps3: float | None
        self._power1: float | None
        self._power2: float | None
        self._power3: float | None
        self._power_n: float | None
        self._power: float | None
        self._amp: int | None
        self._wifi_ssid: str | None
        self._mode: int | None
        self._car_connected: int | None
        self._allow_charging: bool | None
        self._access_state: int | None
        self._cable_type: int | None
        self._cable_lock: int | None
        self._frequency: float | None
        self._phases: Any
        self._energy_counter_since_start: float | None
        self._energy_counter_total: float | None
        self._error_state: int | None
        self._cae: bool | None
        self._cak: str | None
        self._reset_dynamic_state()

        # Lazy-loaded API definition for type coercion
        self._api_def_cache: ApiDefinition | None = None

        # setValue commands awaiting the charger's acknowledgement, by request id
        self._pending_commands: dict[str, asyncio.Future[None]] = {}

        # Callbacks
        self._property_callbacks: list[PropertyCallback] = []
        # Strong references keep fire-and-forget callback tasks alive until done
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._connection_notify_task: asyncio.Task[Any] | None = None
        self._message_callbacks: list[MessageCallback] = []
        self._connection_callbacks: list[ConnectionCallback] = []

    # ---- Context manager ----

    async def __aenter__(self) -> Wattpilot:
        """Enter the async context manager by connecting."""
        try:
            await self.connect()
        except BaseException:
            await self.disconnect()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        """Exit the async context manager by disconnecting."""
        await self.disconnect()

    # ---- Connection lifecycle ----

    async def _wait_for_connect_event(
        self,
        event: asyncio.Event,
        timeout: float,
        timeout_msg: str,
        lost_msg: str,
    ) -> None:
        """Wait for an authentication/initialization event or message loop exit."""
        loop_task = self._message_loop_task
        if loop_task is None or loop_task.done():
            if self._auth_error is not None:
                await self.disconnect()
                raise self._auth_error
            await self.disconnect()
            err = ConnectionError(lost_msg)
            if self._transport_error is not None:
                err.__cause__ = self._transport_error
            raise err

        event_wait_task = asyncio.create_task(event.wait())
        drop_wait_task = asyncio.create_task(self._transport_drop_event.wait())
        try:
            done, _ = await asyncio.wait(
                {event_wait_task, drop_wait_task, loop_task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
        finally:
            event_wait_task.cancel()
            drop_wait_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await event_wait_task
            with contextlib.suppress(asyncio.CancelledError):
                await drop_wait_task

        if self._auth_error is not None:
            await self.disconnect()
            raise self._auth_error

        if event is self._connected_event and event.is_set():
            return

        if drop_wait_task in done or self._transport_drop_event.is_set() or loop_task.done():
            if not self._auto_reconnect:
                await self.disconnect()
            err = ConnectionError(lost_msg)
            if self._transport_error is not None:
                err.__cause__ = self._transport_error
            raise err

        if event.is_set():
            return

        await self.disconnect()
        raise ConnectionError(timeout_msg)

    async def connect(self) -> None:
        """Open the WebSocket and authenticate."""
        if self._connected:
            if not self._all_props_initialized:
                try:
                    await asyncio.wait_for(self._initialized_event.wait(), self._init_timeout)
                except TimeoutError as exc:
                    await self.disconnect()
                    msg = "Timeout waiting for property initialization"
                    raise ConnectionError(msg) from exc
            return

        if self._message_loop_task is not None or self._ws is not None:
            await self.disconnect()

        self._connected_event.clear()
        self._initialized_event.clear()
        self._transport_drop_event.clear()
        self._auth_error = None
        self._transport_error = None
        self._handshake_pending = True

        try:
            self._ws = await websockets.asyncio.client.connect(self._url)
            self._message_loop_task = asyncio.create_task(self._message_loop())
            self._message_loop_task.add_done_callback(
                lambda t: (
                    _LOGGER.error("Message loop task failed: %s", t.exception())
                    if not t.cancelled() and t.exception() is not None
                    else None
                )
            )

            await self._wait_for_connect_event(
                self._connected_event,
                self._connect_timeout,
                "Timeout waiting for authentication",
                "Connection lost during authentication",
            )

            await self._wait_for_connect_event(
                self._initialized_event,
                self._init_timeout,
                "Timeout waiting for property initialization",
                "Connection lost before property initialization",
            )

            _LOGGER.info("Connected to Wattpilot %s", self._device.serial)
        finally:
            self._handshake_pending = False

    async def disconnect(self) -> None:
        """Close the WebSocket connection."""
        self._fail_pending_commands(
            ConnectionError("Disconnected before the command was acknowledged")
        )
        self._disconnecting = True
        try:
            task = self._message_loop_task
            self._message_loop_task = None
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

            ws = self._ws
            self._ws = None
            if ws is not None:
                await ws.close()

            self._connected_event.clear()
            self._transport_drop_event.clear()
        finally:
            self._disconnecting = False

        self._handle_disconnect()

    def _reset_dynamic_state(self) -> None:
        """Clear cached dynamic properties while preserving static device identity."""
        self._last_message_at = None
        self._partial_full_status_in_progress = False
        self._full_status_seen = False
        self._cancel_delta_init_timer()
        self._all_props.clear()
        self._voltage1 = None
        self._voltage2 = None
        self._voltage3 = None
        self._voltage_n = None
        self._amps1 = None
        self._amps2 = None
        self._amps3 = None
        self._power1 = None
        self._power2 = None
        self._power3 = None
        self._power_n = None
        self._power = None
        self._amp = None
        self._wifi_ssid = None
        self._mode = None
        self._car_connected = None
        self._allow_charging = None
        self._access_state = None
        self._cable_type = None
        self._cable_lock = None
        self._frequency = None
        self._phases = None
        self._energy_counter_since_start = None
        self._energy_counter_total = None
        self._error_state = None
        self._cae = None
        self._cak = None

    def _handle_disconnect(self) -> None:
        """Invalidate dynamic session state and emit ready -> disconnected edge."""
        self._connected = False
        self._all_props_initialized = False
        self._initialized_event.clear()
        if not self._handshake_pending and self._auth_error is None:
            self._connected_event.clear()
        self._reset_dynamic_state()

        if self._session_ready:
            self._session_ready = False
            self._notify_connection_change(False)

    def _mark_session_ready(self) -> None:
        """Mark property initialization complete and emit ready transition once."""
        self._all_props_initialized = True
        self._initialized_event.set()
        if self._connected and not self._session_ready:
            self._session_ready = True
            self._notify_connection_change(True)

    def _schedule_callback_task(
        self,
        coro: Coroutine[Any, Any, Any],
        error_label: str,
    ) -> asyncio.Task[Any]:
        """Schedule an async callback task with lifecycle tracking and error logging."""
        task: asyncio.Task[Any] = asyncio.create_task(coro)
        self._background_tasks.add(task)

        def _on_done(done_task: asyncio.Task[Any]) -> None:
            self._background_tasks.discard(done_task)
            if not done_task.cancelled() and (exc := done_task.exception()) is not None:
                _LOGGER.error("%s failed: %s", error_label, exc, exc_info=exc)

        task.add_done_callback(_on_done)
        return task

    def _clear_connection_notify_task(self, done_task: asyncio.Task[Any]) -> None:
        """Release the tail reference once no newer connection notification is queued."""
        if self._connection_notify_task is done_task:
            self._connection_notify_task = None

    def _notify_connection_change(self, connected: bool) -> None:
        """Emit a connection-state transition to all registered callbacks."""
        for cb in list(self._connection_callbacks):
            if inspect.iscoroutinefunction(cb):
                previous = self._connection_notify_task

                async def _run_async_cb(
                    callback: ConnectionCallback = cb,
                    prev: asyncio.Task[Any] | None = previous,
                ) -> None:
                    if prev is not None:
                        await asyncio.wait({prev})
                    await callback(connected)

                task = self._schedule_callback_task(_run_async_cb(), "Connection callback")
                self._connection_notify_task = task
                task.add_done_callback(self._clear_connection_notify_task)
            else:
                try:
                    cb(connected)
                except Exception as exc:
                    _LOGGER.error("Connection callback failed: %s", exc, exc_info=exc)

    # ---- Read-only properties ----

    @property
    def connected(self) -> bool:
        return self._connected

    @property
    def session_id(self) -> int:
        """Monotonic session counter incremented on each successful authentication."""
        return self._session_id

    @property
    def last_message_at(self) -> datetime.datetime | None:
        """UTC timestamp of the last valid decoded JSON WebSocket message, or None."""
        return self._last_message_at

    @property
    def serial(self) -> str:
        return self._device.serial

    @property
    def name(self) -> str:
        return self._device.name

    @property
    def hostname(self) -> str:
        return self._device.hostname

    @property
    def manufacturer(self) -> str:
        return self._device.manufacturer

    @property
    def device_type(self) -> str:
        return self._device.device_type

    @property
    def protocol(self) -> int:
        return self._device.protocol

    @property
    def secured(self) -> int:
        return self._device.secured

    @property
    def version(self) -> str | None:
        return self._version or self._device.version or None

    @property
    def firmware(self) -> str | None:
        return self._firmware

    @property
    def voltage1(self) -> float | None:
        return self._voltage1

    @property
    def voltage2(self) -> float | None:
        return self._voltage2

    @property
    def voltage3(self) -> float | None:
        return self._voltage3

    @property
    def voltage_n(self) -> float | None:
        return self._voltage_n

    @property
    def amps1(self) -> float | None:
        return self._amps1

    @property
    def amps2(self) -> float | None:
        return self._amps2

    @property
    def amps3(self) -> float | None:
        return self._amps3

    @property
    def power1(self) -> float | None:
        return self._power1

    @property
    def power2(self) -> float | None:
        return self._power2

    @property
    def power3(self) -> float | None:
        return self._power3

    @property
    def power_n(self) -> float | None:
        return self._power_n

    @property
    def power(self) -> float | None:
        return self._power

    @property
    def amp(self) -> int | None:
        return self._amp

    @property
    def current(self) -> int | None:
        """Charging current in amperes."""
        return self._amp

    @property
    def dynamic_current(self) -> int | None:
        """Dynamic charging current in amperes (amx)."""
        return self._all_props.get("amx")

    @property
    def mode(self) -> int | None:
        return self._mode

    @property
    def car_connected(self) -> int | None:
        return self._car_connected

    @property
    def allow_charging(self) -> bool | None:
        return self._allow_charging

    @property
    def access_state(self) -> int | None:
        return self._access_state

    @property
    def cable_type(self) -> int | None:
        return self._cable_type

    @property
    def cable_lock(self) -> int | None:
        return self._cable_lock

    @property
    def frequency(self) -> float | None:
        return self._frequency

    @property
    def phases(self) -> Any:
        return self._phases

    @property
    def phases_in_use(self) -> int:
        """Number of phases currently in use for charging (0 to 3)."""
        if isinstance(self._phases, list):
            if len(self._phases) >= 6:
                return sum(1 for p in self._phases[3:6] if bool(p))
            return sum(1 for p in self._phases if bool(p))
        if isinstance(self._phases, int) and self._phases in (1, 2, 3):
            return self._phases
        return 0

    @property
    def energy_counter_since_start(self) -> float | None:
        return self._energy_counter_since_start

    @property
    def energy_counter_total(self) -> float | None:
        return self._energy_counter_total

    @property
    def error_state(self) -> int | None:
        return self._error_state

    @property
    def wifi_ssid(self) -> str | None:
        return self._wifi_ssid

    @property
    def cae(self) -> bool | None:
        return self._cae

    @property
    def cak(self) -> str | None:
        return self._cak

    @property
    def all_properties(self) -> dict[str, Any]:
        return dict(self._all_props)

    @property
    def properties_initialized(self) -> bool:
        return self._all_props_initialized

    # ---- Additional typed properties ----

    # Device info

    @property
    def variant(self) -> str | None:
        """Device variant (e.g. ``'11kW'``, ``'22kW'``)."""
        return self._all_props.get("var")

    @property
    def model(self) -> str | None:
        """Device model / type string."""
        return self._all_props.get("typ")

    # Charging state

    @property
    def car_state(self) -> int | None:
        """Car connection state (use :class:`CarStatus` enum)."""
        return self._all_props.get("car")

    @property
    def cable_unlock_status(self) -> int | None:
        """Cable unlock status."""
        return self._all_props.get("cus")

    @property
    def charging_reason(self) -> int | None:
        """Detailed charging reason / model status."""
        return self._all_props.get("modelStatus")

    @property
    def force_state(self) -> int | None:
        """Force charging state (use :class:`ForceState` enum)."""
        return self._all_props.get("frc")

    @property
    def active_transaction_chip(self) -> int | None:
        """Active RFID transaction chip ID."""
        return self._all_props.get("trx")

    # Configuration

    @property
    def button_lock(self) -> int | None:
        """Button / access lock level."""
        return self._all_props.get("bac")

    @property
    def daylight_saving(self) -> int | None:
        """Daylight saving time mode (``1`` = enabled)."""
        return self._all_props.get("tds")

    @property
    def phase_switch_mode(self) -> int | None:
        """Phase switching mode (use :class:`PhaseSwitchMode` enum)."""
        return self._all_props.get("psm")

    # Diagnostics

    @property
    def inverter_info(self) -> Any:
        """Connected inverter information."""
        return self._all_props.get("cci")

    @property
    def wifi_connection_info(self) -> Any:
        """WiFi connection details (SSID, IP, netmask, etc.)."""
        return self._all_props.get("ccw")

    @property
    def lock_feedback(self) -> int | None:
        """Lock feedback status."""
        return self._all_props.get("ffb")

    @property
    def effective_lock_setting(self) -> int | None:
        """Effective lock setting."""
        return self._all_props.get("lck")

    @property
    def local_time(self) -> str | None:
        """Local time as reported by the charger."""
        return self._all_props.get("loc")

    @property
    def wifi_signal_strength(self) -> int | None:
        """WiFi signal strength (RSSI in dBm)."""
        return self._all_props.get("rssi")

    @property
    def temperature(self) -> Any:
        """Temperature sensor readings."""
        return self._all_props.get("tma")

    @property
    def uptime_ms(self) -> int | None:
        """Device uptime in milliseconds."""
        return self._all_props.get("rbt")

    @property
    def reboot_count(self) -> int | None:
        """Number of device reboots."""
        return self._all_props.get("rbc")

    @property
    def websocket_queue_size(self) -> int | None:
        """WebSocket send queue size."""
        return self._all_props.get("qsw")

    @property
    def http_clients(self) -> int | None:
        """Number of connected HTTP clients."""
        return self._all_props.get("wcch")

    @property
    def websocket_clients(self) -> int | None:
        """Number of connected WebSocket clients."""
        return self._all_props.get("wccw")

    @property
    def wifi_status(self) -> int | None:
        """WiFi connection status."""
        return self._all_props.get("wst")

    # RFID

    @property
    def rfid_cards(self) -> Any:
        """Configured RFID cards."""
        return self._all_props.get("cards")

    # PV / Solar

    @property
    def pv_surplus_enabled(self) -> bool | None:
        """Whether PV surplus charging is enabled."""
        return self._all_props.get("fup")

    @property
    def pv_surplus_start_power(self) -> float | None:
        """PV surplus start power threshold in watts."""
        return self._all_props.get("fst")

    @property
    def pv_battery_threshold(self) -> float | None:
        """PV battery minimum threshold."""
        return self._all_props.get("fam")

    @property
    def min_charging_time(self) -> int | None:
        """Minimum charging time in seconds."""
        return self._all_props.get("fmt")

    @property
    def next_trip_energy(self) -> float | None:
        """Planned energy for next trip in Wh."""
        return self._all_props.get("fte")

    @property
    def next_trip_time(self) -> int | None:
        """Planned departure time for next trip (seconds since midnight)."""
        return self._all_props.get("ftt")

    # Firmware

    @property
    def installed_firmware_version(self) -> str | None:
        """Currently installed firmware version."""
        return self._firmware

    @property
    def available_firmware_versions(self) -> list[str]:
        """List of available firmware versions for update."""
        val = self._all_props.get("onv")
        if isinstance(val, list):
            return [str(v) for v in val]
        if isinstance(val, str) and val:
            return [val]
        return []

    @property
    def firmware_update_available(self) -> bool:
        """Whether a firmware update is available."""
        available = self.available_firmware_versions
        if not available:
            return False
        installed = self.firmware
        if not installed:
            return bool(available)
        return any(v != installed for v in available)

    # Cloud API

    @property
    def cloud_enabled(self) -> bool | None:
        """Whether the go-e Cloud API is enabled."""
        return self._cae

    @property
    def cloud_api_key(self) -> str | None:
        """Cloud API key (available when cloud is enabled)."""
        return self._cak

    @property
    def cloud_api_url(self) -> str | None:
        """Cloud API base URL for this device."""
        if not self._cae or not self.serial:
            return None
        return f"{CLOUD_API_BASE_URL}/{self.serial}"

    # ---- Commands ----

    async def set_property(self, name: str, value: Any) -> None:
        """Set a single property on the device.

        Values are automatically coerced to the type expected by the charger
        protocol (based on the API definition's ``jsonType``).

        Waits for the charger's acknowledgement. Raises :class:`CommandError` when
        the charger rejects the value, :class:`CommandTimeoutError` when it does not
        answer within ``command_timeout``, and :class:`ConnectionError` when the
        connection closes first.
        """
        value = self._coerce_value(name, value)
        self._request_id += 1
        request_id = self._request_id
        message: dict[str, Any] = {
            "type": "setValue",
            "requestId": request_id,
            "key": name,
            "value": value,
        }
        secure = self._device.secured is not None and self._device.secured > 0
        key = self._normalize_request_id(request_id)
        acknowledgement: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._pending_commands[key] = acknowledgement
        try:
            await self._send(message, secure=secure)
            try:
                async with asyncio.timeout(self._command_timeout):
                    await acknowledgement
            except TimeoutError as exc:
                msg = f"No acknowledgement for {name} (requestId={request_id})"
                raise CommandTimeoutError(msg) from exc
        finally:
            self._pending_commands.pop(key, None)

    async def set_current(self, amperage: int) -> None:
        """Set the charging current in amperes (persisted to EEPROM)."""
        await self.set_property("amp", amperage)

    async def set_power(self, amperage: int) -> None:
        """Set the charging current in amperes (deprecated alias for set_current).

        .. deprecated:: 1.5.0
            Use :meth:`set_current` instead.
        """
        import warnings

        warnings.warn(
            "set_power is deprecated and sets current in amperes; use set_current instead",
            DeprecationWarning,
            stacklevel=2,
        )
        await self.set_current(amperage)

    async def set_dynamic_current(self, amperage: int) -> None:
        """Set the volatile dynamic charging current limit in amperes (amx)."""
        await self.set_property("amx", amperage)

    async def set_mode(self, mode: LoadMode) -> None:
        """Set the load mode."""
        await self.set_property("lmo", int(mode))

    async def set_next_trip(
        self,
        departure_time: datetime.time | datetime.datetime,
    ) -> None:
        """Schedule the next trip departure time.

        Handles timestamp conversion and DST adjustment automatically
        based on the charger's ``tds`` (daylight-saving) property.

        The ``tds`` property indicates which DST *scheme* is configured
        (``1`` = European Summer Time, ``2`` = US Daylight Time), **not**
        whether DST is currently active.  The offset is only applied when
        the system's local timezone reports that DST is in effect.
        """
        if isinstance(departure_time, datetime.datetime):
            departure_time = departure_time.time()

        timestamp = departure_time.hour * 3600 + departure_time.minute * 60 + departure_time.second

        tds = self._all_props.get("tds")
        if tds is not None and int(tds) in (1, 2) and _is_local_dst_active():
            # ``ftt`` is seconds since midnight: a departure after 23:00 wraps.
            timestamp = (timestamp + 3600) % _SECONDS_PER_DAY

        await self.set_property("ftt", timestamp)

    async def set_next_trip_energy(self, energy_wh: int | float) -> None:
        """Set the energy requirement for the next trip in Wh.

        The value is written to ``fte``, which uses Wh on the wire, the same unit
        as :attr:`next_trip_energy`. The value is rounded to a whole Wh.

        ``esk`` is set to ``True`` only so the Fronius app shows energy in its
        kWh display mode. It does not change the unit of ``fte``.

        Raises :class:`ValueError` if *energy_wh* is negative, not finite, or
        rounds above the ``uint32`` range of ``fte``. Nothing is written in that
        case.
        """
        if not math.isfinite(energy_wh) or energy_wh < 0:
            raise ValueError(f"energy_wh must be a finite value >= 0, got {energy_wh}")
        wh = round(energy_wh)
        if wh > _UINT32_MAX:
            raise ValueError(f"energy_wh must be <= {_UINT32_MAX}, got {energy_wh}")
        await self.set_property("esk", True)
        await self.set_property("fte", wh)

    async def enable_cloud_api(self, *, timeout: float = 10.0) -> CloudInfo:
        """Enable the go-e Cloud API and wait for the API key.

        Returns a :class:`CloudInfo` with the API key and URL.
        Raises :class:`ConnectionError` if the API key is not received
        within *timeout* seconds. The write itself is acknowledged within
        ``command_timeout`` (see :meth:`set_property`).
        """
        await self.set_property("cae", True)

        elapsed = 0.0
        while elapsed < timeout:
            if self._cak and self._cak != "":
                return CloudInfo(
                    enabled=True,
                    api_key=self._cak,
                    url=f"{CLOUD_API_BASE_URL}/{self.serial}",
                )
            await asyncio.sleep(1)
            elapsed += 1

        msg = "Timeout waiting for cloud API key"
        raise ConnectionError(msg)

    async def disable_cloud_api(self) -> None:
        """Disable the go-e Cloud API."""
        await self.set_property("cae", False)

    async def install_firmware_update(
        self,
        version: str | None = None,
        *,
        timeout: float = 120.0,
    ) -> None:
        """Install a firmware update and wait for the charger to reboot.

        If *version* is not specified, the first available version is used.
        Raises :class:`PropertyError` if no updates are available.
        Raises :class:`ConnectionError` on timeout. *timeout* covers the reboot;
        the ``oct`` write is acknowledged within ``command_timeout``.
        """
        if version is None:
            versions = self.available_firmware_versions
            if not versions:
                msg = "No firmware updates available"
                raise PropertyError(msg)
            version = versions[0]

        await self.set_property("oct", version)

        elapsed = 0.0
        while self.connected and elapsed < timeout:
            await asyncio.sleep(1)
            elapsed += 1

        if self.connected:
            msg = "Charger did not disconnect for firmware update"
            raise ConnectionError(msg)

        await self.disconnect()

        while elapsed < timeout:
            with contextlib.suppress(Exception):
                await self.connect()
                return
            await asyncio.sleep(2)
            elapsed += 2

        msg = "Timeout reconnecting after firmware update"
        raise ConnectionError(msg)

    # ---- Type coercion ----

    def _get_api_def(self) -> ApiDefinition:
        """Lazily load and cache the API definition."""
        if self._api_def_cache is None:
            self._api_def_cache = load_api_definition(split_properties=False)
        return self._api_def_cache

    def _coerce_value(self, name: str, value: Any) -> Any:
        """Coerce *value* to the protocol type expected for property *name*."""
        if isinstance(value, SimpleNamespace):
            return value.__dict__

        api_def = self._get_api_def()
        prop_def = api_def.properties.get(name)
        if prop_def is None:
            return value

        json_type = prop_def.get("jsonType", "")
        if not json_type:
            return value

        return self._coerce_to_json_type(value, json_type, name)

    def _coerce_to_json_type(self, value: Any, json_type: str, name: str) -> Any:
        """Convert *value* to the specified JSON type for property *name*."""
        match json_type:
            case "boolean":
                if isinstance(value, bool):
                    return value
                if isinstance(value, str):
                    lower = value.lower()
                    if lower in ("true", "1", "yes"):
                        return True
                    if lower in ("false", "0", "no"):
                        return False
                    msg = f"Cannot convert '{value}' to bool for property '{name}'"
                    raise PropertyError(msg)
                if isinstance(value, int | float):
                    return bool(value)
                msg = f"Cannot convert {type(value).__name__} to bool for property '{name}'"
                raise PropertyError(msg)
            case "integer":
                if isinstance(value, bool):
                    return int(value)
                if isinstance(value, int):
                    return value
                if isinstance(value, float):
                    return int(value)
                if isinstance(value, str):
                    with contextlib.suppress(ValueError):
                        return int(value)
                    with contextlib.suppress(ValueError):
                        return int(float(value))
                    msg = f"Cannot convert '{value}' to int for property '{name}'"
                    raise PropertyError(msg)
                msg = f"Cannot convert {type(value).__name__} to int for property '{name}'"
                raise PropertyError(msg)
            case "float":
                if isinstance(value, bool):
                    return float(value)
                if isinstance(value, int | float):
                    return float(value)
                if isinstance(value, str):
                    with contextlib.suppress(ValueError):
                        return float(value)
                    msg = f"Cannot convert '{value}' to float for property '{name}'"
                    raise PropertyError(msg)
                msg = f"Cannot convert {type(value).__name__} to float for property '{name}'"
                raise PropertyError(msg)
            case "string":
                return str(value)
            case _:
                return value

    # ---- Callbacks ----

    def on_property_change(self, callback: PropertyCallback) -> Callable[[], None]:
        """Register a property-change callback. Returns an unsubscribe function."""
        self._property_callbacks.append(callback)

        def unsubscribe() -> None:
            self._property_callbacks.remove(callback)

        return unsubscribe

    def on_message(self, callback: MessageCallback) -> Callable[[], None]:
        """Register a raw-message callback. Returns an unsubscribe function."""
        self._message_callbacks.append(callback)

        def unsubscribe() -> None:
            self._message_callbacks.remove(callback)

        return unsubscribe

    def on_connection_change(self, callback: ConnectionCallback) -> Callable[[], None]:
        """Register a connection-state callback. Returns an unsubscribe function."""
        self._connection_callbacks.append(callback)
        removed = False

        def unsubscribe() -> None:
            nonlocal removed
            if removed:
                return
            removed = True
            with contextlib.suppress(ValueError):
                self._connection_callbacks.remove(callback)

        return unsubscribe

    # ---- Internal: message loop ----

    async def _message_loop(self) -> None:
        assert self._ws is not None
        reconnect_delay = self._reconnect_delay_min
        try:
            while True:
                try:
                    async for raw in self._ws:
                        if isinstance(raw, bytes):
                            raw = raw.decode("utf-8")
                        try:
                            await self._handle_message(raw)
                        except websockets.exceptions.ConnectionClosed:
                            raise
                        except Exception as exc:
                            _LOGGER.exception("Error handling message: %s", exc)
                            if not self._connected_event.is_set():
                                if self._handshake_pending:
                                    if isinstance(exc, AuthenticationError | ConnectionError):
                                        self._auth_error = exc
                                    else:
                                        wrapped = ConnectionError(f"Error during handshake: {exc}")
                                        wrapped.__cause__ = exc
                                        self._auth_error = wrapped
                                    self._connected_event.set()
                                elif isinstance(exc, AuthenticationError):
                                    self._auth_error = exc
                                    self._connected_event.set()
                        if self._auth_error is not None and (
                            self._handshake_pending
                            or isinstance(self._auth_error, AuthenticationError)
                        ):
                            break
                except websockets.exceptions.ConnectionClosed as exc:
                    _LOGGER.info("WebSocket connection closed")
                    self._transport_error = exc
                    self._transport_drop_event.set()
                    lost = ConnectionError("Connection closed before the command was acknowledged")
                    lost.__cause__ = exc
                    self._fail_pending_commands(lost)
                else:
                    if self._auth_error is None:
                        _LOGGER.info("WebSocket connection closed normally")
                        self._transport_drop_event.set()
                    self._fail_pending_commands(
                        ConnectionError("Connection closed before the command was acknowledged")
                    )

                self._handle_disconnect()

                if not self._auto_reconnect:
                    break

                # Stop reconnecting on authentication failure — retrying with the
                # same rejected credentials would loop forever.
                if self._auth_error is not None:
                    _LOGGER.error(
                        "Not reconnecting after authentication failure: %s",
                        self._auth_error,
                    )
                    break

                _LOGGER.info("Reconnecting in %.0fs...", reconnect_delay)
                await asyncio.sleep(reconnect_delay)
                try:
                    self._all_props_initialized = False
                    self._partial_full_status_in_progress = False
                    self._full_status_seen = False
                    self._cancel_delta_init_timer()
                    self._connected_event.clear()
                    self._initialized_event.clear()
                    self._transport_drop_event.clear()
                    self._ws = await websockets.asyncio.client.connect(self._url)
                    reconnect_delay = self._reconnect_delay_min
                except (OSError, websockets.exceptions.WebSocketException) as exc:
                    reconnect_delay = min(reconnect_delay * 2, self._reconnect_delay_max)
                    _LOGGER.warning("Reconnect failed: %s, retrying in %.0fs", exc, reconnect_delay)
        finally:
            self._fail_pending_commands(
                ConnectionError("Connection closed before the command was acknowledged")
            )
            if not self._disconnecting:
                self._handle_disconnect()

    async def _handle_message(self, raw: str) -> None:
        _LOGGER.debug("Message received: %s", raw)
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            err_msg = f"Expected JSON object message, got {type(msg).__name__}"
            raise TypeError(err_msg)
        self._last_message_at = datetime.datetime.now(datetime.UTC)

        # Fire raw message callbacks
        for cb in self._message_callbacks:
            if inspect.iscoroutinefunction(cb):
                await cb(msg)
            else:
                cb(msg)

        msg_type = msg.get("type", "")
        ns = json.loads(raw, object_hook=lambda d: SimpleNamespace(**d))

        match msg_type:
            case "hello":
                self._on_hello(ns)
            case "authRequired":
                await self._on_auth_required(ns)
            case "authSuccess":
                self._on_auth_success(ns)
            case "authError":
                self._on_auth_error(ns)
            case "fullStatus":
                self._on_full_status(ns)
            case "deltaStatus":
                self._on_delta_status(ns)
            case "response":
                self._on_response(ns)
            case "clearInverters" | "updateInverter":
                pass
            case _:
                _LOGGER.debug("Unhandled message type: %s", msg_type)

    def _on_hello(self, msg: SimpleNamespace) -> None:
        serial = getattr(msg, "serial", None)
        if not serial:
            msg_err = "Malformed hello message: missing serial"
            _LOGGER.error(msg_err)
            raise ConnectionError(msg_err)
        _LOGGER.info("Connected to Wattpilot serial %s", serial)
        self._device.serial = serial
        if hasattr(msg, "hostname"):
            self._device.name = msg.hostname
            self._device.hostname = msg.hostname
        if hasattr(msg, "friendly_name"):
            self._device.friendly_name = msg.friendly_name
        if hasattr(msg, "version"):
            self._device.version = msg.version
        self._device.manufacturer = getattr(msg, "manufacturer", "")
        self._device.device_type = getattr(msg, "devicetype", "")
        self._device.protocol = getattr(msg, "protocol", 0)
        if hasattr(msg, "secured"):
            self._device.secured = msg.secured

    async def _on_auth_required(self, msg: SimpleNamespace) -> None:
        raw_hash = getattr(msg, "hash", None)
        if raw_hash:
            try:
                self._auth_hash_type = AuthHashType(raw_hash)
            except ValueError as exc:
                msg_err = f"Unsupported authentication hash type: {raw_hash}"
                _LOGGER.error(msg_err)
                raise AuthenticationError(msg_err) from exc
        elif self._device.device_type == WPFLEX_DEVICE_TYPE:
            self._auth_hash_type = AuthHashType.BCRYPT
        else:
            self._auth_hash_type = AuthHashType.PBKDF2

        try:
            await self._ensure_hashed_password()
        except Exception as exc:
            msg_err = f"Password hashing failed: {exc}"
            _LOGGER.error(msg_err)
            raise AuthenticationError(msg_err) from exc
        if not self._hashed_password:
            msg_err = "Cannot authenticate: password or device serial is missing"
            _LOGGER.error(msg_err)
            raise AuthenticationError(msg_err)

        token1 = getattr(msg, "token1", None)
        token2 = getattr(msg, "token2", None)
        if not token1 or not token2:
            msg_err = "Malformed authRequired message: missing token1 or token2"
            _LOGGER.error(msg_err)
            raise AuthenticationError(msg_err)

        token3 = generate_token()
        auth_hash = compute_auth_response(token1, token2, token3, self._hashed_password)
        response = {"type": "auth", "token3": token3, "hash": auth_hash}
        await self._send(response)

    def _on_auth_success(self, msg: SimpleNamespace) -> None:
        self._session_id += 1
        self._connected = True
        self._connected_event.set()
        _LOGGER.info("Authentication successful")
        if self._all_props_initialized:
            self._mark_session_ready()

    def _on_auth_error(self, msg: SimpleNamespace) -> None:
        error_msg = getattr(msg, "message", "Unknown auth error")
        _LOGGER.error("Authentication failed: %s", error_msg)
        self._auth_error = AuthenticationError(error_msg)
        self._connected_event.set()  # Unblock connect() so it can check _auth_error

    def _on_full_status(self, msg: SimpleNamespace) -> None:
        self._full_status_seen = True
        self._cancel_delta_init_timer()
        props = msg.status.__dict__
        for key, value in props.items():
            self._update_property(key, value)
        if getattr(msg, "partial", False):
            self._partial_full_status_in_progress = True
        else:
            self._partial_full_status_in_progress = False
            self._mark_session_ready()

    def _on_delta_status(self, msg: SimpleNamespace) -> None:
        props = msg.status.__dict__
        for key, value in props.items():
            self._update_property(key, value)
        if (
            not self._all_props_initialized
            and not self._full_status_seen
            and self._delta_init_handle is None
        ):
            # Devices that never send fullStatus become ready from deltas alone,
            # but only after a fullStatus had time to start: otherwise the session
            # would be ready with an almost empty property cache.
            self._delta_init_handle = asyncio.get_running_loop().call_later(
                _DELTA_ONLY_INIT_GRACE, self._on_delta_init_grace_elapsed
            )

    def _on_delta_init_grace_elapsed(self) -> None:
        self._delta_init_handle = None
        if not self._full_status_seen and not self._all_props_initialized:
            self._mark_session_ready()

    def _cancel_delta_init_timer(self) -> None:
        if self._delta_init_handle is not None:
            self._delta_init_handle.cancel()
            self._delta_init_handle = None

    @staticmethod
    def _normalize_request_id(request_id: Any) -> str:
        """Match ids sent as int, echoed as str, or wrapped as "<id>sm" when signed."""
        return str(request_id).removesuffix("sm")

    def _on_response(self, msg: SimpleNamespace) -> None:
        request_id = getattr(msg, "requestId", None)
        pending = self._pending_commands.get(self._normalize_request_id(request_id))
        if msg.success:
            # Resolve first: a failing property callback must not turn an accepted
            # write into a timeout. The caller resumes only after this returns.
            if pending is not None and not pending.done():
                pending.set_result(None)
            status = getattr(msg, "status", None)
            if isinstance(status, SimpleNamespace):
                for name, value in status.__dict__.items():
                    self._update_property(name, value)
            return

        message = getattr(msg, "message", None) or "unknown"
        if pending is None:
            _LOGGER.error("Command failed (requestId=%s): %s", request_id, message)
            return
        _LOGGER.debug("Command rejected (requestId=%s): %s", request_id, message)
        if not pending.done():
            pending.set_exception(
                CommandError(f"Charger rejected the command (requestId={request_id}): {message}")
            )

    def _fail_pending_commands(self, exc: BaseException) -> None:
        """Fail every command still awaiting acknowledgement; safe to call repeatedly."""
        pending, self._pending_commands = self._pending_commands, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(exc)

    def _update_property(self, name: str, value: Any) -> None:
        self._all_props[name] = value

        match name:
            case "acs":
                self._access_state = value
            case "cbl":
                self._cable_type = value
            case "fhz":
                self._frequency = value
            case "pha":
                self._phases = value
            case "wh":
                self._energy_counter_since_start = value
            case "err":
                self._error_state = value
            case "ust":
                self._cable_lock = value
            case "eto":
                self._energy_counter_total = value
            case "cae":
                self._cae = value
            case "cak":
                self._cak = value
            case "lmo":
                self._mode = value
            case "car":
                self._car_connected = value
            case "alw":
                self._allow_charging = value
            case "nrg":
                self._voltage1 = value[0]
                self._voltage2 = value[1]
                self._voltage3 = value[2]
                self._voltage_n = value[3]
                self._amps1 = value[4]
                self._amps2 = value[5]
                self._amps3 = value[6]
                self._power1 = value[7] * 0.001
                self._power2 = value[8] * 0.001
                self._power3 = value[9] * 0.001
                self._power_n = value[10] * 0.001
                self._power = value[11] * 0.001
            case "amp":
                self._amp = value
            case "version":
                self._version = value
            case "fwv":
                self._firmware = value
            case "wss":
                self._wifi_ssid = value
            case "ccw":
                # Current firmware reports the connected AP here rather than
                # in ``wss``; the value is an object carrying the SSID.
                ssid = getattr(value, "ssid", None)
                if ssid:
                    self._wifi_ssid = ssid

        # Fire property callbacks
        for cb in self._property_callbacks:
            if inspect.iscoroutinefunction(cb):
                self._schedule_callback_task(cb(name, value), "Property callback")
            else:
                cb(name, value)

    async def _ensure_hashed_password(self) -> None:
        """Ensure password hash is computed and cached for current credentials."""
        if not self._password or not self._device.serial:
            self._hashed_password = b""
            self._hashed_password_key = None
            return

        cache_key = (self._password, self._device.serial, self._auth_hash_type)
        if cache_key == self._hashed_password_key and self._hashed_password:
            return

        hashed = await asyncio.to_thread(
            hash_password, self._password, self._device.serial, self._auth_hash_type
        )
        self._hashed_password = hashed
        self._hashed_password_key = cache_key

    async def _send(self, message: dict[str, Any], *, secure: bool = False) -> None:
        if self._ws is None:
            msg = "Not connected"
            raise ConnectionError(msg)

        if secure:
            message = sign_secured_message(message, self._hashed_password)

        _LOGGER.debug("Sending: %s", json.dumps(message))
        await self._ws.send(json.dumps(message))

    def __str__(self) -> str:
        if not self.connected:
            return "Not connected"
        lines = [
            f"Wattpilot: {self.name}",
            f"Serial: {self.serial}",
            f"Connected: {self.connected}",
            f"Car Connected: {self.car_connected}",
            f"Charge Status: {self.allow_charging}",
            f"Mode: {self.mode}",
            f"Power: {self.amp}",
        ]
        if self.power is not None:
            lines.append(
                f"Charge: {self.power:.2f}kW -- "
                f"{self.voltage1}V/{self.voltage2}V/{self.voltage3}V -- "
                f"{self.amps1:.2f}A/{self.amps2:.2f}A/{self.amps3:.2f}A -- "
                f"{self.power1:.2f}kW/{self.power2:.2f}kW/{self.power3:.2f}kW"
            )
        return "\n".join(lines)
