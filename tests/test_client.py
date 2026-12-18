"""Tests for the async Wattpilot client."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
import websockets
import websockets.asyncio.server

import wattpilot_api.client as client_mod
from wattpilot_api.client import Wattpilot
from wattpilot_api.exceptions import (
    AuthenticationError,
    CommandError,
    CommandTimeoutError,
    ConnectionError,
    PropertyError,
)
from wattpilot_api.models import AuthHashType, CloudInfo, LoadMode

from .conftest import (
    SAMPLE_AUTH_REQUIRED,
    SAMPLE_AUTH_SUCCESS,
    SAMPLE_DELTA_STATUS,
    SAMPLE_FULL_STATUS,
    SAMPLE_HELLO,
    SAMPLE_HOST,
    SAMPLE_PASSWORD,
    SAMPLE_SERIAL,
    MockWattpilotServer,
)


class TestWattpilotInit:
    def test_local_url(self) -> None:
        wp = Wattpilot("192.168.1.100", "pw")
        assert wp._url == "ws://192.168.1.100/ws"
        assert wp.connected is False

    def test_cloud_url(self) -> None:
        wp = Wattpilot("unused", "pw", serial="ABCD1234", cloud=True)
        assert "wss://app.wattpilot.io/app/ABCD1234" in wp._url
        assert "version=1.2.9" in wp._url

    def test_cloud_url_no_serial(self) -> None:
        wp = Wattpilot("unused", "pw", cloud=True)
        assert "wss://app.wattpilot.io/app/" in wp._url

    def test_initial_state(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp.connected is False
        assert wp.properties_initialized is False
        assert wp.all_properties == {}
        assert wp.serial == ""
        assert wp.name == ""
        assert wp.power is None
        assert wp.amp is None


class TestWattpilotConnect:
    async def test_connect_and_authenticate(self, mock_server: MockWattpilotServer) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        assert wp.connected is True
        assert wp.properties_initialized is True
        assert wp.serial == SAMPLE_SERIAL
        assert wp.name == f"Wattpilot_{SAMPLE_SERIAL}"
        assert wp.manufacturer == "fronius"
        assert wp.device_type == "wattpilot"
        await wp.disconnect()

    async def test_context_manager(self, mock_server: MockWattpilotServer) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        async with wp:
            assert wp.connected is True
        assert wp.connected is False

    async def test_context_manager_connect_failure_cleans_up(self) -> None:
        """When connect() raises inside __aenter__, disconnect() stops the loop task."""
        wp = Wattpilot("127.0.0.1", "secret", auto_reconnect=True)

        async def failing_connect() -> None:
            """Simulate connection error with active loop task."""

            async def dummy_loop() -> None:
                """Dummy loop task."""
                await asyncio.sleep(10.0)

            wp._message_loop_task = asyncio.create_task(dummy_loop())
            raise ConnectionError("Connection failed")

        wp.connect = failing_connect  # type: ignore[assignment]
        with pytest.raises(ConnectionError, match="Connection failed"):
            async with wp:
                pass

        assert wp._message_loop_task is None

    async def test_auth_failure(self, mock_server: MockWattpilotServer) -> None:
        mock_server.auth_success = False
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        with pytest.raises(AuthenticationError, match="Wrong password"):
            await wp.connect()
        await wp.disconnect()

    async def test_double_connect(self, wattpilot_client: Wattpilot) -> None:
        # Second connect should be a no-op
        await wattpilot_client.connect()
        assert wattpilot_client.connected is True
        assert wattpilot_client.properties_initialized is True

    async def test_connect_early_return_init_timeout(
        self,
    ) -> None:
        """connect() early return raises on init timeout if not initialized."""
        wp = Wattpilot("host", "pw", init_timeout=0.1)
        # Simulate: connected but not initialized
        wp._connected = True
        wp._all_props_initialized = False
        wp._initialized_event.clear()

        with pytest.raises(ConnectionError, match="initialization"):
            await wp.connect()
        assert wp.connected is False

    async def test_disconnect_not_connected(self) -> None:
        wp = Wattpilot("host", "pw")
        await wp.disconnect()  # Should not raise


class TestWattpilotProperties:
    async def test_full_status_properties(self, wattpilot_client: Wattpilot) -> None:
        wp = wattpilot_client
        assert wp.amp == 16
        assert wp.allow_charging is True
        assert wp.car_connected == 2
        assert wp.mode == 3
        assert wp.access_state == 0
        assert wp.error_state == 1
        assert wp.cable_lock == 0
        assert wp.cable_type == 20
        assert wp.frequency == 50.0
        assert wp.phases == 7
        assert wp.energy_counter_since_start == 1234.5
        assert wp.energy_counter_total == 56789.0
        assert wp.cae is True
        assert wp.cak == "testapikey"
        assert wp.firmware == "40.1"
        assert wp.wifi_ssid == "MyWiFi"
        assert wp.version == "36.3"

    async def test_nrg_properties(self, wattpilot_client: Wattpilot) -> None:
        wp = wattpilot_client
        assert wp.voltage1 == 230
        assert wp.voltage2 == 231
        assert wp.voltage3 == 232
        assert wp.voltage_n == 0
        assert wp.amps1 == 10.5
        assert wp.amps2 == 11.0
        assert wp.amps3 == 10.8
        assert wp.power1 == pytest.approx(2.415, rel=1e-3)
        assert wp.power2 == pytest.approx(2.541, rel=1e-3)
        assert wp.power3 == pytest.approx(2.506, rel=1e-3)
        assert wp.power_n == 0.0
        assert wp.power == pytest.approx(7.462, rel=1e-3)

    async def test_all_properties_dict(self, wattpilot_client: Wattpilot) -> None:
        props = wattpilot_client.all_properties
        assert isinstance(props, dict)
        assert "amp" in props
        assert "nrg" in props
        assert props["amp"] == 16

    async def test_delta_status_updates(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        await mock_server.send_to_all(SAMPLE_DELTA_STATUS)
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 10
        assert wattpilot_client.voltage1 == 235

    async def test_device_info(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.hostname == f"Wattpilot_{SAMPLE_SERIAL}"
        assert wattpilot_client.protocol == 2
        assert wattpilot_client.secured == 1


class TestWattpilotCommands:
    async def test_set_property(self, wattpilot_client: Wattpilot) -> None:
        await wattpilot_client.set_property("amp", 10)
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 10

    async def test_set_current(self, wattpilot_client: Wattpilot) -> None:
        await wattpilot_client.set_current(8)
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 8
        assert wattpilot_client.current == 8

    async def test_set_dynamic_current(self, wattpilot_client: Wattpilot) -> None:
        await wattpilot_client.set_dynamic_current(12)
        await asyncio.sleep(0.1)
        assert wattpilot_client.dynamic_current == 12

    async def test_set_power(self, wattpilot_client: Wattpilot) -> None:
        import warnings

        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            await wattpilot_client.set_power(8)
            assert len(w) == 1
            assert issubclass(w[-1].category, DeprecationWarning)
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 8

    async def test_set_mode(self, wattpilot_client: Wattpilot) -> None:
        await wattpilot_client.set_mode(LoadMode.ECO)
        await asyncio.sleep(0.1)
        assert wattpilot_client.mode == 4

    async def test_send_not_connected(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(ConnectionError, match="Not connected"):
            await wp._send({"type": "test"})


class TestWattpilotCallbacks:
    async def test_sync_property_callback(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        received: list[tuple[str, Any]] = []

        def callback(name: str, value: Any) -> None:
            received.append((name, value))

        unsub = wattpilot_client.on_property_change(callback)
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 7}})
        await asyncio.sleep(0.1)

        assert any(name == "amp" and value == 7 for name, value in received)
        unsub()

    async def test_async_property_callback(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        received: list[tuple[str, Any]] = []

        async def callback(name: str, value: Any) -> None:
            received.append((name, value))

        unsub = wattpilot_client.on_property_change(callback)
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 6}})
        await asyncio.sleep(0.2)

        assert any(name == "amp" and value == 6 for name, value in received)
        unsub()

    async def test_message_callback(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        received: list[dict[str, Any]] = []

        def callback(msg: dict[str, Any]) -> None:
            received.append(msg)

        unsub = wattpilot_client.on_message(callback)
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 5}})
        await asyncio.sleep(0.1)

        assert any(msg["type"] == "deltaStatus" for msg in received)
        unsub()

    async def test_unsubscribe(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        received: list[tuple[str, Any]] = []

        def callback(name: str, value: Any) -> None:
            received.append((name, value))

        unsub = wattpilot_client.on_property_change(callback)
        unsub()
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 99}})
        await asyncio.sleep(0.1)

        assert not any(name == "amp" and value == 99 for name, value in received)


class TestWattpilotStr:
    async def test_connected_str(self, wattpilot_client: Wattpilot) -> None:
        s = str(wattpilot_client)
        assert "Wattpilot" in s
        assert SAMPLE_SERIAL in s
        assert "Connected: True" in s

    def test_disconnected_str(self) -> None:
        wp = Wattpilot("host", "pw")
        assert str(wp) == "Not connected"


class TestWattpilotPartialStatus:
    async def test_partial_full_status(self, mock_server: MockWattpilotServer) -> None:
        mock_server.send_partial = True
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        assert wp.connected is True
        assert wp.properties_initialized is True
        assert wp.amp == 16  # From the non-partial full status
        await wp.disconnect()


class TestWattpilotResponse:
    async def test_failed_response(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        # Send a failed response directly
        await mock_server.send_to_all(
            {
                "type": "response",
                "requestId": "99",
                "success": False,
                "message": "value must be bool",
            }
        )
        await asyncio.sleep(0.1)
        # Should not crash, just log

    async def test_unknown_message_type(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        await mock_server.send_to_all({"type": "unknownType", "data": 123})
        await asyncio.sleep(0.1)
        # Should not crash

    async def test_clear_inverters(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        await mock_server.send_to_all({"type": "clearInverters", "partial": True})
        await asyncio.sleep(0.1)

    async def test_update_inverter(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        await mock_server.send_to_all({"type": "updateInverter", "partial": False, "id": "test"})
        await asyncio.sleep(0.1)


class TestWattpilotTimeout:
    async def test_auth_timeout(self) -> None:
        """Test that connect raises ConnectionError on auth timeout."""

        async def _no_auth_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for _ in ws:
                pass  # Don't respond to auth

        server = await websockets.asyncio.server.serve(_no_auth_handler, "127.0.0.1", 0)
        port = None
        for sock in server.sockets:
            port = sock.getsockname()[1]
            break
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=0.5,
                init_timeout=0.5,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(ConnectionError, match="Timeout waiting for authentication"):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_init_timeout(self) -> None:
        """Test that connect raises ConnectionError on init timeout."""

        async def _no_status_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))

        server = await websockets.asyncio.server.serve(_no_status_handler, "127.0.0.1", 0)
        port = None
        for sock in server.sockets:
            port = sock.getsockname()[1]
            break
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=0.5,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(
                ConnectionError,
                match="Timeout waiting for property initialization",
            ):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()


class TestWattpilotResilienceAndAuth:
    """Tests for message-loop error surfacing and firmware 42.x auth compatibility (Issue #16)."""

    async def test_hello_missing_serial(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps({"type": "hello"}))
            async for _ in ws:
                pass

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(SAMPLE_HOST, SAMPLE_PASSWORD, connect_timeout=1.0)
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(ConnectionError, match="missing serial"):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_auth_required_missing_tokens(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps({"type": "authRequired"}))
            async for _ in ws:
                pass

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(SAMPLE_HOST, SAMPLE_PASSWORD, serial=SAMPLE_SERIAL, connect_timeout=1.0)
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(AuthenticationError, match="missing token1 or token2"):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_auth_required_unsupported_hash(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "unsupported_algo",
                    }
                )
            )
            async for _ in ws:
                pass

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(SAMPLE_HOST, SAMPLE_PASSWORD, serial=SAMPLE_SERIAL, connect_timeout=1.0)
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(
                AuthenticationError, match="Unsupported authentication hash type: unsupported_algo"
            ):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_auth_required_missing_credentials(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for _ in ws:
                pass

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(SAMPLE_HOST, "", serial="", connect_timeout=1.0)
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(AuthenticationError, match="password or device serial is missing"):
                await wp.connect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_auth_required_bcrypt_home_device_success(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "bcrypt",
                    }
                )
            )
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=1.0,
                init_timeout=1.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()
            assert wp.connected is True
            assert wp._auth_hash_type == AuthHashType.BCRYPT
            await wp.disconnect()
        finally:
            server.close()
            await server.wait_closed()

    def test_phases_in_use_property(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp.phases_in_use == 0
        wp._phases = [True, True, True, True, False, False]
        assert wp.phases_in_use == 1
        wp._phases = [True, True, True, True, True, True]
        assert wp.phases_in_use == 3
        wp._phases = [True, False, False]
        assert wp.phases_in_use == 1
        wp._phases = 1
        assert wp.phases_in_use == 1
        wp._phases = 2
        assert wp.phases_in_use == 2
        wp._phases = 3
        assert wp.phases_in_use == 3
        wp._phases = 4
        assert wp.phases_in_use == 0
        wp._phases = "invalid"
        assert wp.phases_in_use == 0

    async def test_message_loop_generic_exception_surfaces_during_auth(self) -> None:
        async def _handler(ws: Any) -> None:
            """Send malformed JSON to trigger decoding error during auth."""
            await ws.send("not-valid-json{{")
            async for _ in ws:
                pass

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(iter(server.sockets)).getsockname()[1]
        try:
            wp = Wattpilot(SAMPLE_HOST, SAMPLE_PASSWORD, serial=SAMPLE_SERIAL, connect_timeout=1.0)
            wp._url = f"ws://127.0.0.1:{port}/ws"
            with pytest.raises(ConnectionError, match="Error during handshake") as exc_info:
                await wp.connect()
            assert isinstance(exc_info.value.__cause__, json.JSONDecodeError)
        finally:
            server.close()
            await server.wait_closed()


class TestWattpilotEdgeCases:
    async def test_bytes_message(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """Cover the bytes decoding branch in _message_loop."""
        for ws in mock_server._connections:
            msg = json.dumps({"type": "deltaStatus", "status": {"amp": 12}})
            await ws.send(msg.encode("utf-8"))
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 12

    async def test_async_message_callback(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """Cover the async message callback branch."""
        received: list[dict[str, Any]] = []

        async def async_cb(msg: dict[str, Any]) -> None:
            received.append(msg)

        unsub = wattpilot_client.on_message(async_cb)
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 3}})
        await asyncio.sleep(0.2)

        assert any(m.get("type") == "deltaStatus" for m in received)
        unsub()

    async def test_fullstatus_without_partial(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """Cover _on_full_status else branch (no 'partial' attribute)."""
        await mock_server.send_to_all(
            {
                "type": "fullStatus",
                "status": {"amp": 20},
            }
        )
        await asyncio.sleep(0.1)
        assert wattpilot_client.amp == 20

    async def test_acs_property(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """Cover the 'acs' (access state) case in _update_property."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"acs": 1}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.access_state == 1

    async def test_ccw_wifi_ssid(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """Connected SSID is taken from the 'ccw' object on current firmware."""
        await mock_server.send_to_all(
            {"type": "deltaStatus", "status": {"ccw": {"ssid": "Hamilton"}}}
        )
        await asyncio.sleep(0.1)
        assert wattpilot_client.wifi_ssid == "Hamilton"

    async def test_ccw_without_ssid_ignored(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """A 'ccw' object without an SSID leaves wifi_ssid unchanged."""
        wattpilot_client._wifi_ssid = "Existing"
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"ccw": {}}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.wifi_ssid == "Existing"

    async def test_ensure_hashed_password_empty_password(self) -> None:
        """Cover early return and cache clearing in helper when password is empty."""
        wp = Wattpilot("host", "password")
        wp._device.serial = "12345678"
        await wp._ensure_hashed_password()
        assert wp._hashed_password != b""
        assert wp._hashed_password_key is not None

        wp._password = ""
        await wp._ensure_hashed_password()
        assert wp._hashed_password == b""
        assert wp._hashed_password_key is None

    async def test_ensure_hashed_password_empty_serial(self) -> None:
        """Cover early return and cache clearing in helper when serial is empty."""
        wp = Wattpilot("host", "password")
        wp._device.serial = "12345678"
        await wp._ensure_hashed_password()
        assert wp._hashed_password != b""
        assert wp._hashed_password_key is not None

        wp._device.serial = ""
        await wp._ensure_hashed_password()
        assert wp._hashed_password == b""
        assert wp._hashed_password_key is None


class TestWattpilotAuthVariants:
    async def test_auth_with_explicit_hash_type(self) -> None:
        """Cover authRequired with explicit hash field."""

        async def _hash_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "pbkdf2",
                    }
                )
            )
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))

        server = await websockets.asyncio.server.serve(_hash_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()
            assert wp.connected is True
            await wp.disconnect()
        finally:
            server.close()
            await server.wait_closed()

    async def test_flex_device_bcrypt(self) -> None:
        """Cover the bcrypt fallback for WPFlex devices."""

        async def _flex_handler(ws: Any) -> None:
            hello = dict(SAMPLE_HELLO)
            hello["devicetype"] = "wattpilot_flex"
            await ws.send(json.dumps(hello))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))

        server = await websockets.asyncio.server.serve(_flex_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()
            assert wp.connected is True
            assert wp._auth_hash_type.value == "bcrypt"
            await wp.disconnect()
        finally:
            server.close()
            await server.wait_closed()


class TestWattpilotDeltaBeforeInit:
    async def test_delta_initializes(self) -> None:
        """Cover delta status marking initialization complete."""

        async def _delta_first_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps({"type": "deltaStatus", "status": {"amp": 7}}))

        server = await websockets.asyncio.server.serve(_delta_first_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()
            assert wp.connected is True
            assert wp.properties_initialized is True
            assert wp.amp == 7
            await wp.disconnect()
        finally:
            server.close()
            await server.wait_closed()


class TestWattpilotConnectionClosed:
    async def test_server_closes_connection(self, mock_server: MockWattpilotServer) -> None:
        """Cover the ConnectionClosed exception handler in _message_loop."""
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        assert wp.connected is True

        # Close all server-side connections
        for ws in list(mock_server._connections):
            await ws.close()
        await asyncio.sleep(0.2)
        assert wp.connected is False

    async def test_auto_reconnect_after_drop(self, mock_server: MockWattpilotServer) -> None:
        """Client reconnects automatically after the connection is dropped."""
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=0.05,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        assert wp.connected is True

        # Drop the connection from the server side.
        for ws in list(mock_server._connections):
            await ws.close()

        for _ in range(60):
            await asyncio.sleep(0.05)
            if wp.connected:
                break
        assert wp.connected is True

        await wp.disconnect()

    async def test_reconnect_backoff_doubles(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Reconnect delay doubles while the target stays unreachable."""
        wp = Wattpilot(
            "127.0.0.1",
            "pw",
            auto_reconnect=True,
            reconnect_delay_min=1.0,
            reconnect_delay_max=8.0,
        )
        # Port 1 has nothing listening, so every reconnect attempt fails.
        wp._url = "ws://127.0.0.1:1/ws"

        class AbruptWS:
            def __aiter__(self) -> AbruptWS:
                return self

            async def __anext__(self) -> bytes:
                raise websockets.exceptions.ConnectionClosedError(None, None)

            async def close(self) -> None:
                pass

        wp._ws = AbruptWS()  # type: ignore[assignment]

        delays: list[float] = []
        real_sleep = asyncio.sleep

        async def capture_sleep(delay: float) -> None:
            delays.append(delay)
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", capture_sleep)

        task = asyncio.create_task(wp._message_loop())
        for _ in range(100):
            await real_sleep(0.01)
            if len(delays) >= 2:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        assert delays[0] == 1.0
        assert delays[1] == 2.0

    async def test_no_reconnect_on_auth_error(self) -> None:
        """An authentication failure stops the reconnect loop instead of looping."""
        wp = Wattpilot("host", "pw", auto_reconnect=True, reconnect_delay_min=0.01)

        class EndedWS:
            def __aiter__(self) -> EndedWS:
                return self

            async def __anext__(self) -> bytes:
                raise StopAsyncIteration

            async def close(self) -> None:
                pass

        wp._ws = EndedWS()  # type: ignore[assignment]
        wp._auth_error = AuthenticationError("bad credentials")

        # Must return promptly (break) rather than sleeping and retrying forever.
        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert wp.connected is False


class TestPasswordHashCaching:
    """Tests for issue #26: PBKDF2/bcrypt hash caching and offloading."""

    async def test_no_hashing_in_constructor(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Constructing a Wattpilot with serial does not hash password before authentication."""
        calls: list[tuple[str, str, AuthHashType]] = []
        orig_hash = client_mod.hash_password

        def counting_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Record hash call arguments and delegate to real hash_password."""
            calls.append((pw, s, ht))
            return orig_hash(pw, s, ht)

        monkeypatch.setattr(client_mod, "hash_password", counting_hash)

        wp = Wattpilot("host", "secret", serial="12345678")
        assert len(calls) == 0
        assert wp._hashed_password == b""
        assert wp._hashed_password_key is None

    async def test_connect_disconnect_thrice_caches_hash(
        self, mock_server: MockWattpilotServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Connect and disconnect the same instance three times performs only one hash."""
        calls: list[tuple[str, str, AuthHashType]] = []
        orig_hash = client_mod.hash_password

        def counting_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Record hash call arguments and delegate to real hash_password."""
            calls.append((pw, s, ht))
            return orig_hash(pw, s, ht)

        monkeypatch.setattr(client_mod, "hash_password", counting_hash)

        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        for _ in range(3):
            await wp.connect()
            await wp.disconnect()

        assert len(calls) == 1
        assert calls[0] == (SAMPLE_PASSWORD, SAMPLE_SERIAL, AuthHashType.PBKDF2)
        assert wp._hashed_password == orig_hash(SAMPLE_PASSWORD, SAMPLE_SERIAL, AuthHashType.PBKDF2)

    async def test_direct_helper_cache_invalidation_and_reuse(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Helper caches unchanged inputs and recomputes only when inputs change."""
        calls: list[tuple[str, str, AuthHashType]] = []
        orig_hash = client_mod.hash_password

        def counting_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Record hash call arguments and delegate to real hash_password."""
            calls.append((pw, s, ht))
            return orig_hash(pw, s, ht)

        monkeypatch.setattr(client_mod, "hash_password", counting_hash)

        wp = Wattpilot("host", "secret", serial="12345678")
        await wp._ensure_hashed_password()
        assert len(calls) == 1

        # Repeated call with same inputs: no extra hashing
        await wp._ensure_hashed_password()
        assert len(calls) == 1

        # Change password: one extra hash
        wp._password = "newsecret"
        await wp._ensure_hashed_password()
        assert len(calls) == 2

        # Repeated call: no extra hash
        await wp._ensure_hashed_password()
        assert len(calls) == 2

        # Change serial: one extra hash
        wp._device.serial = "87654321"
        await wp._ensure_hashed_password()
        assert len(calls) == 3

        # Change hash type: one extra hash
        wp._auth_hash_type = AuthHashType.BCRYPT
        await wp._ensure_hashed_password()
        assert len(calls) == 4

        # Repeat: no extra hash
        await wp._ensure_hashed_password()
        assert len(calls) == 4

    async def test_auto_reconnect_does_not_rehash(
        self, mock_server: MockWattpilotServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Auto-reconnect with unchanged hello and algorithm does not compute hash again."""
        calls: list[tuple[str, str, AuthHashType]] = []
        orig_hash = client_mod.hash_password

        def counting_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Record hash call arguments and delegate to real hash_password."""
            calls.append((pw, s, ht))
            return orig_hash(pw, s, ht)

        monkeypatch.setattr(client_mod, "hash_password", counting_hash)

        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=0.05,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        assert len(calls) == 1
        initial_ws = wp._ws
        assert initial_ws is not None

        # Drop the connection from the server side
        for ws in list(mock_server._connections):
            await ws.close()

        for _ in range(60):
            if not wp.connected:
                break
            await asyncio.sleep(0.01)
        assert wp.connected is False

        for _ in range(60):
            await asyncio.sleep(0.05)
            if wp._ws is not initial_ws and wp.connected:
                break
        assert wp._ws is not initial_ws
        assert wp.connected is True
        assert len(calls) == 1

        await wp.disconnect()

    async def test_hashing_offloaded_to_thread_responsiveness(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hashing runs in a worker thread and does not block the asyncio event loop."""
        started_event = asyncio.Event()
        progress_event = asyncio.Event()
        release_gate = threading.Event()
        loop = asyncio.get_running_loop()

        def blocking_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Block hash completion until release gate is set to test concurrency."""
            loop.call_soon_threadsafe(started_event.set)
            release_gate.wait(timeout=5.0)
            return b"test_hash"

        monkeypatch.setattr(client_mod, "hash_password", blocking_hash)

        wp = Wattpilot("host", "secret", serial="12345678")

        async def background_progress() -> None:
            """Signal progress after hash thread has started."""
            await started_event.wait()
            progress_event.set()

        progress_task = asyncio.create_task(background_progress())
        hash_task = asyncio.create_task(wp._ensure_hashed_password())

        try:
            await asyncio.wait_for(progress_event.wait(), timeout=3.0)
            assert progress_event.is_set()
        finally:
            release_gate.set()
            await hash_task
            await progress_task

        assert wp._hashed_password == b"test_hash"

    async def test_hashing_failure_raises_authentication_error(
        self, mock_server: MockWattpilotServer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Hashing failure raises AuthenticationError during connect and leaves cache key None."""

        def failing_hash(pw: str, s: str, ht: AuthHashType) -> bytes:
            """Simulate hashing computation failure."""
            raise RuntimeError("Hashing computation failed")

        monkeypatch.setattr(client_mod, "hash_password", failing_hash)

        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        with pytest.raises(AuthenticationError, match="Hashing computation failed"):
            await wp.connect()

        assert wp._hashed_password == b""
        assert wp._hashed_password_key is None


class TestAuthHandshakeConnectionDrop:
    """Tests for issue #25: Connection drop during authentication and initialization."""

    async def test_connection_drop_during_handshake_raises_connection_error(self) -> None:
        """Transport abort during auth handshake raises ConnectionError promptly and reconnects."""
        server_attempts = 0

        async def handler(ws: Any) -> None:
            """Server handler that sends authRequired and aborts transport abruptly."""
            nonlocal server_attempts
            server_attempts += 1
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "pbkdf2",
                    }
                )
            )
            # Close connection abruptly without close frame
            ws.transport.abort()

        server = await websockets.asyncio.server.serve(handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                "127.0.0.1",
                "secret",
                connect_timeout=10.0,
                init_timeout=10.0,
                auto_reconnect=True,
                reconnect_delay_min=0.05,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            with pytest.raises(
                ConnectionError, match="Connection lost during authentication"
            ) as exc_info:
                await asyncio.wait_for(wp.connect(), timeout=3.0)

            assert not isinstance(exc_info.value, AuthenticationError)
            assert wp._auth_error is None
            assert wp.connected is False
            # When auto_reconnect=True, the loop task remains active to reconnect in background
            assert wp._message_loop_task is not None

            # Verify background reconnection continues after handshake transport drop
            for _ in range(50):
                await asyncio.sleep(0.01)
                if server_attempts >= 2:
                    break
            assert server_attempts >= 2

            await wp.disconnect()
            assert wp._message_loop_task is None
        finally:
            server.close()
            await server.wait_closed()

    async def test_connection_drop_during_handshake_no_reconnect_when_disabled(self) -> None:
        """Transport abort during handshake halts without reconnect when disabled."""
        server_attempts = 0

        async def handler(ws: Any) -> None:
            """Server handler that sends authRequired and aborts transport abruptly."""
            nonlocal server_attempts
            server_attempts += 1
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "pbkdf2",
                    }
                )
            )
            ws.transport.abort()

        server = await websockets.asyncio.server.serve(handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                "127.0.0.1",
                "secret",
                connect_timeout=10.0,
                init_timeout=10.0,
                auto_reconnect=False,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            with pytest.raises(
                ConnectionError, match="Connection lost during authentication"
            ) as exc_info:
                await asyncio.wait_for(wp.connect(), timeout=3.0)

            assert not isinstance(exc_info.value, AuthenticationError)
            assert wp._auth_error is None
            assert wp.connected is False
            assert wp._message_loop_task is None
            assert server_attempts == 1
        finally:
            server.close()
            await server.wait_closed()

    async def test_connection_drop_after_auth_success_before_status(self) -> None:
        """Transport abort after authSuccess before fullStatus raises ConnectionError promptly."""

        async def handler(ws: Any) -> None:
            """Server handler that drops transport after sending authSuccess."""
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "pbkdf2",
                    }
                )
            )
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    # Abruptly drop transport before sending properties
                    ws.transport.abort()
                    break

        server = await websockets.asyncio.server.serve(handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                "127.0.0.1",
                "secret",
                connect_timeout=10.0,
                init_timeout=10.0,
                auto_reconnect=False,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            with pytest.raises(
                ConnectionError, match="Connection lost before property initialization"
            ):
                await asyncio.wait_for(wp.connect(), timeout=3.0)

            assert wp.connected is False
            assert wp._message_loop_task is None
        finally:
            server.close()
            await server.wait_closed()

    async def test_auth_error_after_auth_success_raises_authentication_error(self) -> None:
        """authError sent with open socket raises AuthenticationError promptly."""

        async def handler(ws: Any) -> None:
            """Server handler that sends authError after authSuccess."""
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(
                json.dumps(
                    {
                        "type": "authRequired",
                        "token1": "a" * 32,
                        "token2": "b" * 32,
                        "hash": "pbkdf2",
                    }
                )
            )
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("type") == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps({"type": "authError", "message": "Late rejection"}))
                    # keep socket open until client disconnects
                    await ws.wait_closed()
                    break

        server = await websockets.asyncio.server.serve(handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                "127.0.0.1",
                "secret",
                connect_timeout=10.0,
                init_timeout=10.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            with pytest.raises(AuthenticationError, match="Late rejection"):
                await asyncio.wait_for(wp.connect(), timeout=3.0)

            assert wp.connected is False
            assert wp._message_loop_task is None
        finally:
            server.close()
            await server.wait_closed()

    async def test_reconnect_on_transport_drop_during_handshake_when_not_pending(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When not in initial connect, ConnectionClosed triggers auto-reconnect."""
        wp = Wattpilot("host", "secret", auto_reconnect=True, reconnect_delay_min=0.01)
        wp._handshake_pending = False

        class HandshakeDropWS:
            """Mock websocket simulating transport drop on send."""

            def __init__(self) -> None:
                """Initialize message queue and index."""
                self.messages = [
                    json.dumps(SAMPLE_HELLO),
                    json.dumps(SAMPLE_AUTH_REQUIRED),
                ]
                self.index = 0

            def __aiter__(self) -> HandshakeDropWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Yield next message or finish."""
                if self.index < len(self.messages):
                    msg = self.messages[self.index]
                    self.index += 1
                    return msg
                raise StopAsyncIteration

            async def send(self, data: str) -> None:
                """Simulate transport drop on send."""
                raise websockets.exceptions.ConnectionClosedError(None, None)

            async def close(self) -> None:
                """No-op close."""
                pass

        wp._ws = HandshakeDropWS()  # type: ignore[assignment]

        reconnect_attempts = 0

        async def fake_connect(url: str) -> Any:
            """Count reconnect attempts and return new mock socket."""
            nonlocal reconnect_attempts
            reconnect_attempts += 1
            return HandshakeDropWS()

        monkeypatch.setattr(websockets.asyncio.client, "connect", fake_connect)

        real_sleep = asyncio.sleep

        async def fast_sleep(delay: float) -> None:
            """Fast sleep replacement for testing."""
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)

        task = asyncio.create_task(wp._message_loop())
        for _ in range(50):
            await real_sleep(0.01)
            if reconnect_attempts >= 1:
                break

        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

        assert wp._auth_error is None
        assert reconnect_attempts >= 1
        assert isinstance(wp._transport_error, websockets.exceptions.ConnectionClosed)

    async def test_fake_socket_auth_error_no_reconnect(self) -> None:
        """authError message stops the message loop with no reconnection attempts."""
        wp = Wattpilot("host", "secret", auto_reconnect=True, reconnect_delay_min=0.01)

        class AuthErrorWS:
            """Mock websocket sending authError."""

            def __init__(self) -> None:
                """Initialize authError message queue."""
                self.messages = [
                    json.dumps({"type": "authError", "message": "Denied"}),
                ]
                self.index = 0

            def __aiter__(self) -> AuthErrorWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Yield authError message then block."""
                if self.index < len(self.messages):
                    msg = self.messages[self.index]
                    self.index += 1
                    return msg
                # Keep socket open
                await asyncio.sleep(10.0)
                raise StopAsyncIteration

            async def close(self) -> None:
                """No-op close."""
                pass

        wp._ws = AuthErrorWS()  # type: ignore[assignment]
        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert wp.connected is False
        assert isinstance(wp._auth_error, AuthenticationError)

    async def test_fake_socket_handshake_pending_drop_no_reconnect(self) -> None:
        """When auto_reconnect is False and handshake drops, loop halts without reconnecting."""
        wp = Wattpilot("host", "secret", auto_reconnect=False)
        wp._handshake_pending = True

        class EndedDropWS:
            """Mock websocket that immediately raises ConnectionClosedError."""

            def __aiter__(self) -> EndedDropWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Raise ConnectionClosedError on read."""
                raise websockets.exceptions.ConnectionClosedError(None, None)

            async def close(self) -> None:
                """No-op close."""
                pass

        wp._ws = EndedDropWS()  # type: ignore[assignment]
        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert wp.connected is False
        assert wp._auth_error is None
        assert isinstance(wp._transport_error, websockets.exceptions.ConnectionClosed)

    async def test_reconnect_ignores_malformed_message_when_handshake_not_pending(self) -> None:
        """Malformed message during background reconnect is logged and does not halt loop."""
        wp = Wattpilot("host", "secret", auto_reconnect=False)
        wp._handshake_pending = False
        wp._connected_event.clear()

        class MalformedThenSuccessWS:
            """Mock websocket yielding invalid JSON followed by authSuccess."""

            def __init__(self) -> None:
                """Initialize message sequence."""
                self.messages = [
                    "invalid-json{",
                    json.dumps(SAMPLE_AUTH_SUCCESS),
                ]
                self.index = 0

            def __aiter__(self) -> MalformedThenSuccessWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Yield message or terminate with ConnectionClosedOK."""
                if self.index < len(self.messages):
                    msg = self.messages[self.index]
                    self.index += 1
                    return msg
                raise websockets.exceptions.ConnectionClosedOK(None, None)

            async def close(self) -> None:
                """No-op close."""
                pass

        fake_ws = MalformedThenSuccessWS()
        seen: list[str] = []
        wp.on_message(lambda msg: seen.append(msg.get("type", "")))
        wp._ws = fake_ws  # type: ignore[assignment]
        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert fake_ws.index == 2
        assert "authSuccess" in seen
        assert wp._auth_error is None
        assert wp.connected is False

    async def test_reconnect_stops_on_auth_error_exception_when_handshake_not_pending(self) -> None:
        """AuthenticationError raised during background reconnect stops reconnection."""
        wp = Wattpilot("host", "secret", auto_reconnect=True, reconnect_delay_min=0.01)
        wp._handshake_pending = False
        wp._connected_event.clear()

        class RaisingWS:
            """Mock websocket yielding custom message."""

            def __aiter__(self) -> RaisingWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Yield message."""
                return json.dumps({"type": "custom"})

            async def close(self) -> None:
                """No-op close."""
                pass

        async def raising_handle(raw: str) -> None:
            """Simulate handler raising AuthenticationError."""
            raise AuthenticationError("Handshake auth failed")

        wp._handle_message = raising_handle  # type: ignore[assignment]
        wp._ws = RaisingWS()  # type: ignore[assignment]
        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert wp.connected is False
        assert isinstance(wp._auth_error, AuthenticationError)

    async def test_reconnect_clears_connected_event_so_auth_error_is_recorded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Reconnect path clears _connected_event so authentication errors halt reconnection."""
        wp = Wattpilot("host", "secret", auto_reconnect=True, reconnect_delay_min=0.01)
        wp._handshake_pending = False
        wp._connected_event.set()

        class InitialDropWS:
            """Socket that immediately drops."""

            def __aiter__(self) -> InitialDropWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Trigger loop exit."""
                raise StopAsyncIteration

            async def close(self) -> None:
                """No-op close."""
                pass

        class ReconnectAuthErrorWS:
            """Socket yielding message on reconnect."""

            def __aiter__(self) -> ReconnectAuthErrorWS:
                """Return async iterator."""
                return self

            async def __anext__(self) -> str:
                """Yield custom message."""
                return json.dumps({"type": "custom"})

            async def close(self) -> None:
                """No-op close."""
                pass

        wp._ws = InitialDropWS()  # type: ignore[assignment]
        event_cleared_at_reconnect = False

        async def fake_connect(url: str) -> Any:
            """Return socket for reconnected attempt and record event state."""
            nonlocal event_cleared_at_reconnect
            event_cleared_at_reconnect = not wp._connected_event.is_set()
            return ReconnectAuthErrorWS()

        monkeypatch.setattr(websockets.asyncio.client, "connect", fake_connect)

        real_sleep = asyncio.sleep

        async def fast_sleep(delay: float) -> None:
            """Fast sleep."""
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "sleep", fast_sleep)

        async def raising_handle(raw: str) -> None:
            """Simulate handler raising AuthenticationError."""
            raise AuthenticationError("Auth failed on reconnect")

        wp._handle_message = raising_handle  # type: ignore[assignment]

        await asyncio.wait_for(wp._message_loop(), timeout=1.0)
        assert event_cleared_at_reconnect is True
        assert wp.connected is False
        assert isinstance(wp._auth_error, AuthenticationError)
        assert str(wp._auth_error) == "Auth failed on reconnect"

    async def test_connect_disconnects_existing_loop_task_before_handshake(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Calling connect() when a previous loop task exists cancels and awaits it first."""
        wp = Wattpilot("host", "secret")
        cancelled = False

        async def dummy_loop() -> None:
            """Dummy loop that records cancellation."""
            nonlocal cancelled
            try:
                await asyncio.sleep(10.0)
            except asyncio.CancelledError:
                cancelled = True
                raise

        old_task = asyncio.create_task(dummy_loop())
        await asyncio.sleep(0)  # let dummy_loop start
        wp._message_loop_task = old_task
        wp._connected = False

        async def failing_connect(url: str) -> Any:
            """Simulate connection failure on connect attempt."""
            raise OSError("connection refused")

        monkeypatch.setattr(websockets.asyncio.client, "connect", failing_connect)
        with pytest.raises(OSError):
            await wp.connect()

        assert cancelled is True
        assert old_task.done()

    async def test_connect_disconnects_stale_ws_when_loop_task_none(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Calling connect() when socket exists without loop task closes it first."""
        wp = Wattpilot("host", "secret")
        closed = False

        class StaleWS:
            """Fake websocket to track close calls."""

            async def close(self) -> None:
                """Mark websocket as closed."""
                nonlocal closed
                closed = True

        wp._ws = StaleWS()  # type: ignore[assignment]
        wp._message_loop_task = None

        async def failing_connect(url: str) -> Any:
            """Simulate connection failure on connect attempt."""
            raise OSError("connection refused")

        monkeypatch.setattr(websockets.asyncio.client, "connect", failing_connect)
        with pytest.raises(OSError):
            await wp.connect()

        assert closed is True
        assert wp._ws is None

    async def test_wait_for_connect_event_pre_finished_task(self) -> None:
        """Cover _wait_for_connect_event when loop_task is None or already done."""
        wp = Wattpilot("host", "secret")
        wp._message_loop_task = None
        wp._transport_error = RuntimeError("transport dropped")

        event = asyncio.Event()
        with pytest.raises(ConnectionError, match="lost") as exc_info:
            await wp._wait_for_connect_event(event, 1.0, "timeout", "lost")
        assert exc_info.value.__cause__ is wp._transport_error

        # Pre-finished/absent task with _transport_error is None
        wp._transport_error = None
        with pytest.raises(ConnectionError, match="lost") as exc_info_none:
            await wp._wait_for_connect_event(event, 1.0, "timeout", "lost")
        assert exc_info_none.value.__cause__ is None

        # Now test with _auth_error already set
        wp._auth_error = AuthenticationError("Pre-existing auth failure")
        with pytest.raises(AuthenticationError, match="Pre-existing auth failure"):
            await wp._wait_for_connect_event(event, 1.0, "timeout", "lost")

    async def test_wait_for_connect_event_task_finishes_during_wait_without_error(self) -> None:
        """Cover _wait_for_connect_event when loop finishes during wait without error."""
        wp = Wattpilot("host", "secret")
        wp._transport_error = None

        async def fast_finish() -> None:
            """Complete cleanly without error."""
            return

        wp._message_loop_task = asyncio.create_task(fast_finish())
        event = asyncio.Event()
        with pytest.raises(ConnectionError, match="lost") as exc_info:
            await wp._wait_for_connect_event(event, 1.0, "timeout", "lost")
        assert exc_info.value.__cause__ is None

    async def test_wait_for_connect_event_timeout(self) -> None:
        """Cover _wait_for_connect_event timeout."""
        wp = Wattpilot("host", "secret")

        async def endless() -> None:
            """Run indefinitely to cause timeout."""
            await asyncio.sleep(10.0)

        task = asyncio.create_task(endless())
        wp._message_loop_task = task
        event = asyncio.Event()
        try:
            with pytest.raises(ConnectionError, match="Custom timeout message"):
                await wp._wait_for_connect_event(event, 0.01, "Custom timeout message", "lost")
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task


# ---- Issue #5: Additional typed properties ----


class TestNewProperties:
    """Tests for additional typed properties from issue #5."""

    async def test_device_info_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.variant == "11kW"
        assert wattpilot_client.model == "wattpilot_home"

    async def test_charging_state_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.car_state == 2
        assert wattpilot_client.cable_unlock_status == 0
        assert wattpilot_client.charging_reason == 1
        assert wattpilot_client.force_state == 0
        assert wattpilot_client.active_transaction_chip is None

    async def test_config_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.button_lock == 0
        assert wattpilot_client.daylight_saving == 0
        assert wattpilot_client.phase_switch_mode == 1

    async def test_diagnostic_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.lock_feedback == 0
        assert wattpilot_client.effective_lock_setting == 0
        assert wattpilot_client.local_time == "2026-02-11T12:00:00"
        assert wattpilot_client.wifi_signal_strength == -65
        assert wattpilot_client.temperature == [25.5, 26.0]
        assert wattpilot_client.uptime_ms == 86400000
        assert wattpilot_client.reboot_count == 5
        assert wattpilot_client.websocket_queue_size == 0
        assert wattpilot_client.http_clients == 2
        assert wattpilot_client.websocket_clients == 1
        assert wattpilot_client.wifi_status == 3

    async def test_inverter_and_wifi_info(self, wattpilot_client: Wattpilot) -> None:
        cci = wattpilot_client.inverter_info
        assert isinstance(cci, dict) or hasattr(cci, "__dict__")
        ccw = wattpilot_client.wifi_connection_info
        assert ccw is not None

    async def test_rfid_cards(self, wattpilot_client: Wattpilot) -> None:
        cards = wattpilot_client.rfid_cards
        assert isinstance(cards, list)
        assert len(cards) == 1

    async def test_pv_solar_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.pv_surplus_enabled is False
        assert wattpilot_client.pv_surplus_start_power == 1500.0
        assert wattpilot_client.pv_battery_threshold == 80.0
        assert wattpilot_client.min_charging_time == 300
        assert wattpilot_client.next_trip_energy == 20000.0
        assert wattpilot_client.next_trip_time == 28800

    async def test_firmware_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.installed_firmware_version == "40.1"
        assert wattpilot_client.available_firmware_versions == ["40.2", "40.3"]
        assert wattpilot_client.firmware_update_available is True

    async def test_cloud_properties(self, wattpilot_client: Wattpilot) -> None:
        assert wattpilot_client.cloud_enabled is True
        assert wattpilot_client.cloud_api_key == "testapikey"
        assert wattpilot_client.cloud_api_url is not None
        assert SAMPLE_SERIAL in wattpilot_client.cloud_api_url  # type: ignore[operator]

    async def test_firmware_not_available(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """firmware_update_available is False when onv is empty."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"onv": []}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.firmware_update_available is False

    async def test_firmware_available_single_string(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """available_firmware_versions handles a single string value."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"onv": "41.0"}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.available_firmware_versions == ["41.0"]

    async def test_firmware_available_empty_string(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """available_firmware_versions handles empty string."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"onv": ""}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.available_firmware_versions == []

    async def test_firmware_update_available_no_firmware(self) -> None:
        """firmware_update_available when firmware is not yet received."""
        wp = Wattpilot("host", "pw")
        wp._all_props["onv"] = ["41.0"]
        assert wp.firmware_update_available is True

    async def test_firmware_update_same_version(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """firmware_update_available is False when onv matches installed."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"onv": ["40.1"]}})
        await asyncio.sleep(0.1)
        assert wattpilot_client.firmware_update_available is False

    async def test_cloud_url_disabled(self) -> None:
        """cloud_api_url is None when cloud is disabled."""
        wp = Wattpilot("host", "pw")
        assert wp.cloud_api_url is None

    async def test_cloud_url_no_serial(self) -> None:
        """cloud_api_url is None when serial is empty."""
        wp = Wattpilot("host", "pw")
        wp._cae = True
        assert wp.cloud_api_url is None

    def test_uninitialized_new_properties(self) -> None:
        """New properties return None when client is not connected."""
        wp = Wattpilot("host", "pw")
        assert wp.variant is None
        assert wp.model is None
        assert wp.car_state is None
        assert wp.force_state is None
        assert wp.temperature is None
        assert wp.rfid_cards is None
        assert wp.pv_surplus_enabled is None
        assert wp.available_firmware_versions == []
        assert wp.firmware_update_available is False


# ---- Issue #2: Type coercion ----


class TestTypeCoercion:
    """Tests for set_property() type coercion from issue #2."""

    def test_coerce_bool_native(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("cae", True) is True
        assert wp._coerce_value("cae", False) is False

    def test_coerce_bool_from_string(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("cae", "true") is True
        assert wp._coerce_value("cae", "True") is True
        assert wp._coerce_value("cae", "1") is True
        assert wp._coerce_value("cae", "yes") is True
        assert wp._coerce_value("cae", "false") is False
        assert wp._coerce_value("cae", "False") is False
        assert wp._coerce_value("cae", "0") is False
        assert wp._coerce_value("cae", "no") is False

    def test_coerce_bool_from_int(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("cae", 1) is True
        assert wp._coerce_value("cae", 0) is False

    def test_coerce_bool_invalid_string(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("cae", "maybe")

    def test_coerce_bool_invalid_type(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("cae", [1, 2, 3])

    def test_coerce_int_native(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("amp", 16) == 16

    def test_coerce_int_from_bool(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("amp", True) == 1

    def test_coerce_int_from_float(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("amp", 16.7) == 16

    def test_coerce_pdt_to_int(self) -> None:
        wp = Wattpilot("host", "pw")
        from_float = wp._coerce_value("pdt", 49.0)
        assert from_float == 49
        assert type(from_float) is int
        from_str = wp._coerce_value("pdt", "49")
        assert from_str == 49
        assert type(from_str) is int

    def test_coerce_int_from_string(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("amp", "16") == 16

    def test_coerce_int_from_float_string(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("amp", "16.7") == 16

    def test_coerce_int_invalid_string(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("amp", "not_a_number")

    def test_coerce_int_invalid_type(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("amp", [1, 2])

    def test_coerce_float_native(self) -> None:
        wp = Wattpilot("host", "pw")
        # fst is a float property (pv surplus start power)
        assert wp._coerce_value("fst", 1500.0) == 1500.0

    def test_coerce_float_from_bool(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("fst", True) == 1.0

    def test_coerce_float_from_int(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("fst", 1500) == 1500.0

    def test_coerce_float_from_string(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("fst", "1500.5") == 1500.5

    def test_coerce_float_invalid_string(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("fst", "abc")

    def test_coerce_float_invalid_type(self) -> None:
        wp = Wattpilot("host", "pw")
        with pytest.raises(PropertyError, match="Cannot convert"):
            wp._coerce_value("fst", {"key": "val"})

    def test_coerce_string(self) -> None:
        wp = Wattpilot("host", "pw")
        # cak is a string property (cloud API key)
        assert wp._coerce_value("cak", "mykey") == "mykey"
        assert wp._coerce_value("cak", 40) == "40"

    def test_coerce_simplenamespace(self) -> None:
        wp = Wattpilot("host", "pw")
        ns = SimpleNamespace(a=1, b="hello")
        result = wp._coerce_value("anything", ns)
        assert result == {"a": 1, "b": "hello"}

    def test_coerce_unknown_property(self) -> None:
        wp = Wattpilot("host", "pw")
        assert wp._coerce_value("unknown_prop_xyz", 42) == 42

    def test_coerce_no_json_type(self) -> None:
        """Properties without jsonType in the API def should pass through."""
        wp = Wattpilot("host", "pw")
        api_def = wp._get_api_def()
        # Add a fake property with no jsonType
        api_def.properties["_test_no_type"] = {"key": "_test_no_type"}
        assert wp._coerce_value("_test_no_type", "whatever") == "whatever"

    def test_coerce_array_passthrough(self) -> None:
        """Array/object types pass through without conversion."""
        wp = Wattpilot("host", "pw")
        val = [1, 2, 3]
        # nrg is an array type
        assert wp._coerce_value("nrg", val) is val

    def test_get_api_def_cached(self) -> None:
        """API definition is loaded once and cached."""
        wp = Wattpilot("host", "pw")
        api1 = wp._get_api_def()
        api2 = wp._get_api_def()
        assert api1 is api2


# ---- Issue #3: set_next_trip ----


class TestSetNextTrip:
    async def test_set_next_trip_from_time(self, wattpilot_client: Wattpilot) -> None:
        """set_next_trip with a time object."""
        t = datetime.time(8, 0, 0)  # 8:00 AM
        await wattpilot_client.set_next_trip(t)
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 28800  # 8*3600

    async def test_set_next_trip_from_datetime(self, wattpilot_client: Wattpilot) -> None:
        """set_next_trip with a datetime extracts time component."""
        dt = datetime.datetime(2026, 6, 15, 7, 30, 0)
        await wattpilot_client.set_next_trip(dt)
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 27000  # 7*3600 + 30*60

    async def test_set_next_trip_with_dst(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """set_next_trip adjusts +3600 when DST is enabled and currently active."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"tds": 1}})
        await asyncio.sleep(0.1)

        with patch.object(client_mod, "_is_local_dst_active", return_value=True):
            await wattpilot_client.set_next_trip(datetime.time(8, 0, 0))
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 32400  # 8*3600 + 3600

    async def test_set_next_trip_with_dst_wraps_past_midnight(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """A DST-adjusted departure after 23:00 wraps to seconds since midnight."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"tds": 1}})
        await asyncio.sleep(0.1)

        with patch.object(client_mod, "_is_local_dst_active", return_value=True):
            await wattpilot_client.set_next_trip(datetime.time(23, 30, 0))
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 1800  # 00:30

    async def test_set_next_trip_with_us_dst(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """set_next_trip adjusts +3600 when US Daylight Time (tds=2) and DST active."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"tds": 2}})
        await asyncio.sleep(0.1)

        with patch.object(client_mod, "_is_local_dst_active", return_value=True):
            await wattpilot_client.set_next_trip(datetime.time(8, 0, 0))
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 32400  # 8*3600 + 3600

    async def test_set_next_trip_dst_enabled_but_not_active(
        self,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
    ) -> None:
        """set_next_trip does NOT adjust when DST is enabled but not currently active."""
        await mock_server.send_to_all({"type": "deltaStatus", "status": {"tds": 1}})
        await asyncio.sleep(0.1)

        with patch.object(client_mod, "_is_local_dst_active", return_value=False):
            await wattpilot_client.set_next_trip(datetime.time(8, 0, 0))
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 28800  # 8*3600

    @pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX only")
    @pytest.mark.parametrize(
        ("tz_name", "timestamp", "expected"),
        [
            ("Europe/Berlin", 1784116800, True),  # 2026-07-15 12:00 UTC (summer)
            ("Europe/Berlin", 1768478400, False),  # 2026-01-15 12:00 UTC (winter)
            ("America/New_York", 1784116800, True),
            ("UTC", 1784116800, False),
        ],
    )
    def test_is_local_dst_active_uses_real_timezone_rules(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tz_name: str,
        timestamp: int,
        expected: bool,
    ) -> None:
        """DST detection follows the system timezone without any stubbing (#61)."""
        monkeypatch.setenv("TZ", tz_name)
        time.tzset()
        try:
            assert client_mod._is_local_dst_active(timestamp) is expected
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_is_local_dst_active_defaults_to_current_time(self) -> None:
        """Without an argument the helper evaluates the current time."""
        assert isinstance(client_mod._is_local_dst_active(), bool)

    @pytest.mark.skipif(not hasattr(time, "tzset"), reason="time.tzset is POSIX only")
    @pytest.mark.parametrize(
        ("timestamp", "expected_trip_time"),
        [
            (1784116800, 32400),  # 2026-07-15 12:00 UTC, CEST: 8*3600 + 3600
            (1768478400, 28800),  # 2026-01-15 12:00 UTC, CET: 8*3600
        ],
    )
    async def test_set_next_trip_end_to_end_with_real_timezone(
        self,
        monkeypatch: pytest.MonkeyPatch,
        wattpilot_client: Wattpilot,
        mock_server: MockWattpilotServer,
        timestamp: int,
        expected_trip_time: int,
    ) -> None:
        """set_next_trip applies the DST hour using real Europe/Berlin rules (#61).

        Only the clock is pinned (``time.localtime()`` without argument returns
        the given instant); the timezone rules and the helper are not stubbed.
        """
        monkeypatch.setenv("TZ", "Europe/Berlin")
        time.tzset()
        real_localtime = time.localtime
        try:
            await mock_server.send_to_all({"type": "deltaStatus", "status": {"tds": 1}})
            await asyncio.sleep(0.1)

            def pinned_localtime(at: float | None = None) -> time.struct_time:
                return real_localtime(timestamp if at is None else at)

            with patch.object(client_mod.time, "localtime", pinned_localtime):
                await wattpilot_client.set_next_trip(datetime.time(8, 0, 0))
            await asyncio.sleep(0.1)
            assert wattpilot_client.next_trip_time == expected_trip_time
        finally:
            monkeypatch.undo()
            time.tzset()

    async def test_set_next_trip_no_dst(self, wattpilot_client: Wattpilot) -> None:
        """set_next_trip without DST (tds=0)."""
        t = datetime.time(6, 30, 0)
        await wattpilot_client.set_next_trip(t)
        await asyncio.sleep(0.1)
        assert wattpilot_client.next_trip_time == 23400  # 6*3600 + 30*60

    async def test_set_next_trip_energy(self, wattpilot_client: Wattpilot) -> None:
        """set_next_trip_energy sets esk=True then fte, in Wh."""
        await wattpilot_client.set_next_trip_energy(15000)
        await asyncio.sleep(0.2)
        assert wattpilot_client.all_properties.get("esk") is True
        assert wattpilot_client.next_trip_energy == 15000

    async def test_set_next_trip_energy_float_is_rounded_to_int_wh(
        self, wattpilot_client: Wattpilot
    ) -> None:
        """A float Wh value is written as a whole-number Wh (uint32 on the wire)."""
        await wattpilot_client.set_next_trip_energy(21599.6)
        await asyncio.sleep(0.2)
        assert wattpilot_client.next_trip_energy == 21600
        assert isinstance(wattpilot_client.next_trip_energy, int)

    async def test_set_next_trip_energy_int_wh(self, wattpilot_client: Wattpilot) -> None:
        """An int Wh value is written unchanged."""
        await wattpilot_client.set_next_trip_energy(21600)
        await asyncio.sleep(0.2)
        assert wattpilot_client.all_properties.get("esk") is True
        assert wattpilot_client.next_trip_energy == 21600

    async def test_set_next_trip_energy_rejects_negative_without_writing(
        self, wattpilot_client: Wattpilot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A negative value raises ValueError before esk or fte is written."""
        calls: list[tuple[str, object]] = []

        async def record(name: str, value: object) -> None:
            calls.append((name, value))

        monkeypatch.setattr(wattpilot_client, "set_property", record)
        with pytest.raises(ValueError, match="energy_wh"):
            await wattpilot_client.set_next_trip_energy(-1)
        assert calls == []

    @pytest.mark.parametrize(
        "bad_value",
        [float("nan"), float("inf"), float("-inf"), 4_294_967_296, 4_294_967_295.6],
    )
    async def test_set_next_trip_energy_rejects_unwritable_without_writing(
        self,
        wattpilot_client: Wattpilot,
        monkeypatch: pytest.MonkeyPatch,
        bad_value: float,
    ) -> None:
        """Non-finite or above-uint32 values raise ValueError before esk or fte is written."""
        calls: list[tuple[str, object]] = []

        async def record(name: str, value: object) -> None:
            calls.append((name, value))

        monkeypatch.setattr(wattpilot_client, "set_property", record)
        with pytest.raises(ValueError, match="energy_wh"):
            await wattpilot_client.set_next_trip_energy(bad_value)
        assert calls == []

    async def test_set_next_trip_energy_accepts_uint32_max(
        self, wattpilot_client: Wattpilot, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The largest uint32 value is still written."""
        calls: list[tuple[str, object]] = []

        async def record(name: str, value: object) -> None:
            calls.append((name, value))

        monkeypatch.setattr(wattpilot_client, "set_property", record)
        await wattpilot_client.set_next_trip_energy(4_294_967_295)
        assert calls == [("esk", True), ("fte", 4_294_967_295)]

    async def test_set_next_trip_energy_keyword_energy_kwh_is_rejected(
        self, wattpilot_client: Wattpilot
    ) -> None:
        """The old keyword name fails loudly instead of writing 1000x too little."""
        with pytest.raises(TypeError):
            await wattpilot_client.set_next_trip_energy(energy_kwh=15.0)  # type: ignore[call-arg]


# ---- Issue #4: Cloud API ----


class TestCloudAPI:
    async def test_enable_cloud_api(self, wattpilot_client: Wattpilot) -> None:
        """enable_cloud_api returns CloudInfo when cak is already available."""
        info = await wattpilot_client.enable_cloud_api(timeout=2.0)
        assert isinstance(info, CloudInfo)
        assert info.enabled is True
        assert info.api_key == "testapikey"
        assert SAMPLE_SERIAL in info.url

    async def test_disable_cloud_api(self, wattpilot_client: Wattpilot) -> None:
        """disable_cloud_api sets cae to False."""
        await wattpilot_client.disable_cloud_api()
        await asyncio.sleep(0.1)
        assert wattpilot_client.cloud_enabled is False

    async def test_enable_cloud_api_timeout(self) -> None:
        """enable_cloud_api raises on timeout when API key never appears."""

        async def _no_cak_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    status = dict(SAMPLE_FULL_STATUS)
                    status["status"] = dict(status["status"])
                    status["status"]["cak"] = ""
                    await ws.send(json.dumps(status))
                elif msg["type"] == "securedMsg":
                    inner = json.loads(msg["data"])
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response",
                                "requestId": inner["requestId"],
                                "success": True,
                                "status": {inner["key"]: inner["value"]},
                            }
                        )
                    )

        server = await websockets.asyncio.server.serve(_no_cak_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()

            with pytest.raises(ConnectionError, match="Timeout waiting for cloud API key"):
                await wp.enable_cloud_api(timeout=2.0)
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()


# ---- Issue #6: Firmware update ----


class TestFirmwareUpdate:
    async def test_install_firmware_no_versions(self, wattpilot_client: Wattpilot) -> None:
        """install_firmware_update raises when no versions available."""
        # Clear onv
        wattpilot_client._all_props["onv"] = []
        with pytest.raises(PropertyError, match="No firmware updates available"):
            await wattpilot_client.install_firmware_update()

    async def test_install_firmware_explicit_version(self) -> None:
        """install_firmware_update with explicit version, full reboot cycle."""

        async def _firmware_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))
                elif msg["type"] == "securedMsg":
                    inner = json.loads(msg["data"])
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response",
                                "requestId": inner["requestId"],
                                "success": True,
                                "status": {inner["key"]: inner["value"]},
                            }
                        )
                    )
                    if inner.get("key") == "oct":
                        await asyncio.sleep(0.1)
                        await ws.close()
                        return

        server = await websockets.asyncio.server.serve(_firmware_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()
            assert wp.connected is True

            await wp.install_firmware_update("40.3", timeout=15.0)
            assert wp.connected is True
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()

    async def test_install_firmware_auto_version(self) -> None:
        """install_firmware_update picks first available version when none specified."""

        async def _firmware_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))
                elif msg["type"] == "securedMsg":
                    inner = json.loads(msg["data"])
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response",
                                "requestId": inner["requestId"],
                                "success": True,
                                "status": {inner["key"]: inner["value"]},
                            }
                        )
                    )
                    if inner.get("key") == "oct":
                        await asyncio.sleep(0.1)
                        await ws.close()
                        return

        server = await websockets.asyncio.server.serve(_firmware_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()

            await wp.install_firmware_update(timeout=15.0)
            assert wp.connected is True
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()

    async def test_install_firmware_disconnect_timeout(self, wattpilot_client: Wattpilot) -> None:
        """install_firmware_update raises when charger doesn't disconnect."""
        with pytest.raises(ConnectionError, match="did not disconnect"):
            await wattpilot_client.install_firmware_update("40.3", timeout=1.5)

    async def test_install_firmware_reconnect_timeout(self) -> None:
        """install_firmware_update raises when charger doesn't come back."""
        call_count = 0

        async def _handler(ws: Any) -> None:
            nonlocal call_count
            call_count += 1

            if call_count > 1:
                # Subsequent connections: never respond to auth → triggers timeout
                async for _ in ws:
                    pass
                return

            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))
                elif msg["type"] == "securedMsg":
                    inner = json.loads(msg["data"])
                    await ws.send(
                        json.dumps(
                            {
                                "type": "response",
                                "requestId": inner["requestId"],
                                "success": True,
                                "status": {inner["key"]: inner["value"]},
                            }
                        )
                    )
                    if inner.get("key") == "oct":
                        await asyncio.sleep(0.1)
                        await ws.close()
                        return

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=2.0,
                init_timeout=2.0,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"
            await wp.connect()

            with pytest.raises(ConnectionError, match="Timeout reconnecting"):
                await wp.install_firmware_update("40.3", timeout=3.0)
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()


class TestSetValueResponses:
    """set_property waits for the charger's acknowledgement of its own request (#38)."""

    async def test_acknowledged_write_updates_property(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.string_request_ids = True
        await wattpilot_client.set_property("amp", 11)
        assert wattpilot_client.amp == 11
        assert wattpilot_client._pending_commands == {}

    async def test_failing_sync_callback_does_not_fail_accepted_write(
        self, wattpilot_client: Wattpilot
    ) -> None:
        def broken(name: str, value: Any) -> None:
            raise RuntimeError("callback bug")

        wattpilot_client.on_property_change(broken)
        wattpilot_client._command_timeout = 2.0
        await wattpilot_client.set_property("amp", 9)
        assert wattpilot_client.amp == 9

    async def test_rejected_value_raises_with_charger_message(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "reject"
        with pytest.raises(CommandError, match="fwv has no setter") as err:
            await wattpilot_client.set_property("fwv", "1.0")
        assert not isinstance(err.value, CommandTimeoutError)
        assert wattpilot_client._pending_commands == {}

    async def test_rejection_without_message_reports_unknown(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "reject_silent"
        with pytest.raises(CommandError, match="unknown"):
            await wattpilot_client.set_property("amp", 10)

    async def test_helpers_raise_on_rejection(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "reject"
        with pytest.raises(CommandError):
            await wattpilot_client.set_current(8)
        with pytest.raises(CommandError):
            await wattpilot_client.set_mode(LoadMode.ECO)

    async def test_missing_acknowledgement_times_out(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "ignore"
        wattpilot_client._command_timeout = 0.2
        with pytest.raises(CommandTimeoutError, match="amp"):
            await wattpilot_client.set_property("amp", 10)
        assert wattpilot_client._pending_commands == {}
        # A late answer for the timed-out request is ignored.
        wattpilot_client._on_response(
            SimpleNamespace(type="response", requestId="1", success=False, message="late")
        )

    async def test_request_id_forms_match(self, wattpilot_client: Wattpilot) -> None:
        loop = asyncio.get_running_loop()
        plain: asyncio.Future[None] = loop.create_future()
        signed: asyncio.Future[None] = loop.create_future()
        wattpilot_client._pending_commands = {"7": plain, "8": signed}
        wattpilot_client._on_response(
            SimpleNamespace(type="response", requestId="7", success=True, status=SimpleNamespace())
        )
        wattpilot_client._on_response(
            SimpleNamespace(type="response", requestId="8sm", success=True, status=None)
        )
        assert plain.done()
        assert signed.done()

    async def test_concurrent_writes_resolve_out_of_order(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "ignore"
        first = asyncio.create_task(wattpilot_client.set_property("amp", 10))
        second = asyncio.create_task(wattpilot_client.set_property("fna", "x"))
        while len(wattpilot_client._pending_commands) < 2:
            await asyncio.sleep(0.01)
        ids = sorted(wattpilot_client._pending_commands, key=int)
        wattpilot_client._on_response(
            SimpleNamespace(type="response", requestId=ids[1], success=False, message="bad name")
        )
        wattpilot_client._on_response(
            SimpleNamespace(
                type="response",
                requestId=ids[0],
                success=True,
                status=SimpleNamespace(amp=10),
            )
        )
        await first
        with pytest.raises(CommandError, match="bad name"):
            await second
        assert wattpilot_client.amp == 10

    async def test_connection_loss_fails_pending_command(
        self, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "close"
        wp = Wattpilot(
            host=f"127.0.0.1:{mock_server.port}",
            password=SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        try:
            with pytest.raises(ConnectionError, match="Connection closed"):
                await wp.set_property("amp", 10)
        finally:
            await wp.disconnect()

    async def test_disconnect_fails_pending_command(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "ignore"
        request = asyncio.create_task(wattpilot_client.set_property("amp", 10))
        while not wattpilot_client._pending_commands:
            await asyncio.sleep(0.01)
        await wattpilot_client.disconnect()
        with pytest.raises(ConnectionError, match="Disconnected"):
            await request

    async def test_send_failure_removes_pending_entry(self, wattpilot_client: Wattpilot) -> None:
        with (
            patch.object(wattpilot_client, "_send", side_effect=ConnectionError("Not connected")),
            pytest.raises(ConnectionError),
        ):
            await wattpilot_client.set_property("amp", 10)
        assert wattpilot_client._pending_commands == {}

    async def test_cancelled_caller_removes_pending_entry(
        self, wattpilot_client: Wattpilot, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.set_value_mode = "ignore"
        request = asyncio.create_task(wattpilot_client.set_property("amp", 10))
        while not wattpilot_client._pending_commands:
            await asyncio.sleep(0.01)
        request.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await request
        assert wattpilot_client._pending_commands == {}

    async def test_unsolicited_responses(self, wattpilot_client: Wattpilot) -> None:
        wattpilot_client._on_response(
            SimpleNamespace(
                type="response", requestId="41", success=True, status=SimpleNamespace(amp=7)
            )
        )
        assert wattpilot_client.amp == 7
        with patch.object(client_mod._LOGGER, "error") as log_error:
            wattpilot_client._on_response(
                SimpleNamespace(type="response", requestId="42", success=False, message="no")
            )
        log_error.assert_called_once()

    async def test_fail_pending_commands_is_idempotent(self, wattpilot_client: Wattpilot) -> None:
        done: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        done.cancel()
        wattpilot_client._pending_commands = {"9": done}
        wattpilot_client._fail_pending_commands(ConnectionError("closing"))
        wattpilot_client._fail_pending_commands(ConnectionError("closing"))
        wattpilot_client._pending_commands = {"10": done}
        wattpilot_client._on_response(
            SimpleNamespace(type="response", requestId="10", success=True)
        )
        assert done.cancelled()


class TestCallbackTasks:
    async def test_async_callback_failure_is_logged(self, wattpilot_client: Wattpilot) -> None:
        async def broken(name: str, value: Any) -> None:
            raise RuntimeError("callback bug")

        wattpilot_client.on_property_change(broken)
        with patch.object(client_mod._LOGGER, "error") as log_error:
            wattpilot_client._update_property("amp", 12)
            for _ in range(5):
                await asyncio.sleep(0)
        log_error.assert_called_once()
        assert wattpilot_client._background_tasks == set()


class TestDisconnectInvalidationAndConnectionCallback:
    """Tests for disconnect state invalidation and on_connection_change (#57)."""

    async def test_explicit_disconnect_invalidates_dynamic_state_and_preserves_identity(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()

        # Sanity check: connected with populated dynamic state and identity metadata
        assert wp.connected is True
        assert wp.properties_initialized is True
        assert wp.all_properties != {}
        assert wp.allow_charging is True
        assert wp.power == pytest.approx(7.462, rel=1e-3)
        assert wp.power1 == pytest.approx(2.415, rel=1e-3)
        assert wp.power2 == pytest.approx(2.541, rel=1e-3)
        assert wp.power3 == pytest.approx(2.506, rel=1e-3)
        assert wp.power_n == 0.0
        assert wp.voltage1 == 230
        assert wp.voltage2 == 231
        assert wp.voltage3 == 232
        assert wp.voltage_n == 0
        assert wp.amps1 == 10.5
        assert wp.amps2 == 11.0
        assert wp.amps3 == 10.8
        assert wp.amp == 16
        assert wp.current == 16
        assert wp.mode == 3
        assert wp.car_connected == 2
        assert wp.access_state == 0
        assert wp.cable_type == 20
        assert wp.cable_lock == 0
        assert wp.frequency == 50.0
        assert wp.phases == 7
        assert wp.energy_counter_since_start == 1234.5
        assert wp.energy_counter_total == 56789.0
        assert wp.error_state == 1
        assert wp.wifi_ssid == "MyWiFi"
        assert wp.cae is True
        assert wp.cak == "testapikey"

        await wp.disconnect()

        # Dynamic state is invalidated immediately
        assert wp.connected is False
        assert wp.properties_initialized is False
        assert wp.all_properties == {}
        assert wp.allow_charging is None
        assert wp.power is None
        assert wp.power1 is None
        assert wp.power2 is None
        assert wp.power3 is None
        assert wp.power_n is None
        assert wp.voltage1 is None
        assert wp.voltage2 is None
        assert wp.voltage3 is None
        assert wp.voltage_n is None
        assert wp.amps1 is None
        assert wp.amps2 is None
        assert wp.amps3 is None
        assert wp.amp is None
        assert wp.current is None
        assert wp.dynamic_current is None
        assert wp.mode is None
        assert wp.car_connected is None
        assert wp.access_state is None
        assert wp.cable_type is None
        assert wp.cable_lock is None
        assert wp.frequency is None
        assert wp.phases is None
        assert wp.phases_in_use == 0
        assert wp.energy_counter_since_start is None
        assert wp.energy_counter_total is None
        assert wp.error_state is None
        assert wp.wifi_ssid is None
        assert wp.cae is None
        assert wp.cak is None
        assert wp.cloud_enabled is None
        assert wp.cloud_api_key is None
        assert wp.cloud_api_url is None

        # Static device identity metadata is preserved
        assert wp.serial == SAMPLE_SERIAL
        assert wp.name == f"Wattpilot_{SAMPLE_SERIAL}"
        assert wp.hostname == f"Wattpilot_{SAMPLE_SERIAL}"
        assert wp.manufacturer == "fronius"
        assert wp.device_type == "wattpilot"
        assert wp.protocol == 2
        assert wp.secured == 1
        assert wp.version == "36.3"
        assert wp.firmware == "40.1"
        assert wp.installed_firmware_version == "40.1"

    async def test_unexpected_server_drop_invalidates_state_immediately_during_backoff(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=10.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        try:
            assert wp.connected is True
            assert wp.properties_initialized is True
            assert wp.allow_charging is True
            assert wp.power is not None

            # Abrupt transport drop from server side (no close frame)
            for ws in list(mock_server._connections):
                ws.transport.abort()

            for _ in range(100):
                if not wp.connected:
                    break
                await asyncio.sleep(0.01)

            # Immediately invalidated even while sleeping in reconnect backoff window
            assert wp.connected is False
            assert wp.properties_initialized is False
            assert wp.all_properties == {}
            assert wp.allow_charging is None
            assert wp.power is None
            assert wp.car_connected is None
            assert wp.mode is None
            assert wp.amp is None

            # Static device identity preserved during outage
            assert wp.serial == SAMPLE_SERIAL
            assert wp.name == f"Wattpilot_{SAMPLE_SERIAL}"
            assert wp.hostname == f"Wattpilot_{SAMPLE_SERIAL}"
            assert wp.manufacturer == "fronius"
            assert wp.device_type == "wattpilot"
            assert wp.firmware == "40.1"
            assert wp.version == "36.3"
        finally:
            await wp.disconnect()

    async def test_normal_server_close_invalidates_state(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"
        await wp.connect()
        try:
            assert wp.allow_charging is True
            assert wp.all_properties != {}

            for ws in list(mock_server._connections):
                await ws.close()

            for _ in range(100):
                if not wp.connected:
                    break
                await asyncio.sleep(0.01)

            assert wp.connected is False
            assert wp.properties_initialized is False
            assert wp.all_properties == {}
            assert wp.allow_charging is None
            assert wp.power is None
            assert wp.car_connected is None
            assert wp.mode is None
            assert wp.amp is None
            assert wp.serial == SAMPLE_SERIAL
            assert wp.firmware == "40.1"
            assert wp.version == "36.3"
        finally:
            await wp.disconnect()

    async def test_on_connection_change_sync_lifecycle_and_unsubscribe(
        self, mock_server: MockWattpilotServer
    ) -> None:
        import wattpilot_api

        assert "ConnectionCallback" in wattpilot_api.__all__
        assert hasattr(client_mod, "ConnectionCallback")

        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        snapshots: list[tuple[bool, bool, bool, bool, bool | None]] = []

        def on_conn(connected: bool) -> None:
            snapshots.append(
                (
                    connected,
                    wp.connected,
                    wp.properties_initialized,
                    bool(wp.all_properties),
                    wp.allow_charging,
                )
            )

        unsub = wp.on_connection_change(on_conn)
        await wp.connect()

        # Fired True once fullStatus completed with valid state
        assert snapshots == [(True, True, True, True, True)]

        # Subsequent deltaStatus frames do not re-emit True
        await mock_server.send_to_all(SAMPLE_DELTA_STATUS)
        await asyncio.sleep(0.1)
        assert wp.amp == 10
        assert len(snapshots) == 1

        # Explicit disconnect fires False once after state is already invalidated
        await wp.disconnect()
        assert snapshots == [
            (True, True, True, True, True),
            (False, False, False, False, None),
        ]

        # Repeated disconnect() suppresses duplicate False
        await wp.disconnect()
        assert len(snapshots) == 2

        # Unsubscribe detaches listener (and is safe to call more than once)
        unsub()
        unsub()
        await wp.connect()
        await wp.disconnect()
        assert len(snapshots) == 2

    async def test_on_connection_change_waits_for_final_partial_full_status(
        self, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.send_partial = True
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        observed: list[tuple[bool, int | None]] = []
        wp.on_connection_change(lambda state: observed.append((state, wp.car_connected)))

        await wp.connect()
        # Partial frame only had alw/amp; car_connected is only in the final frame
        assert observed == [(True, 2)]

        await wp.disconnect()
        assert observed == [(True, 2), (False, None)]

    async def test_on_connection_change_fires_on_delta_only_init(self) -> None:
        async def _delta_only_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps({"type": "deltaStatus", "status": {"amp": 7}}))

        server = await websockets.asyncio.server.serve(_delta_only_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
                auto_reconnect=False,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            observed: list[tuple[bool, bool, bool, int | None]] = []
            wp.on_connection_change(
                lambda state: observed.append(
                    (state, wp.connected, wp.properties_initialized, wp.all_properties.get("amp"))
                )
            )

            await wp.connect()
            assert observed == [(True, True, True, 7)]

            await wp.disconnect()
            assert observed == [
                (True, True, True, 7),
                (False, False, False, None),
            ]
        finally:
            server.close()
            await server.wait_closed()

    async def test_on_connection_change_no_false_when_drop_before_ready(self) -> None:
        async def _partial_then_drop_handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(
                        json.dumps(
                            {
                                "type": "fullStatus",
                                "partial": True,
                                "status": {"alw": True, "amp": 16},
                            }
                        )
                    )
                    ws.transport.abort()
                    break

        server = await websockets.asyncio.server.serve(_partial_then_drop_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        try:
            wp = Wattpilot(
                SAMPLE_HOST,
                SAMPLE_PASSWORD,
                serial=SAMPLE_SERIAL,
                connect_timeout=5.0,
                init_timeout=5.0,
                auto_reconnect=False,
            )
            wp._url = f"ws://127.0.0.1:{port}/ws"

            events: list[bool] = []
            wp.on_connection_change(events.append)

            with pytest.raises(ConnectionError, match="Connection lost before property"):
                await wp.connect()

            # Never became ready -> no False notification emitted, partial state cleared
            assert events == []
            assert wp.connected is False
            assert wp.properties_initialized is False
            assert wp.all_properties == {}
            assert wp.allow_charging is None
            assert wp.amp is None
        finally:
            server.close()
            await server.wait_closed()

    async def test_on_connection_change_auto_reconnect_and_failed_attempts(self) -> None:
        server = MockWattpilotServer()
        port = await server.start()
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=0.05,
            reconnect_delay_max=0.1,
        )
        wp._url = f"ws://127.0.0.1:{port}/ws"

        events: list[bool] = []
        wp.on_connection_change(events.append)

        restarted_server: MockWattpilotServer | None = None
        try:
            await wp.connect()
            assert events == [True]

            # Stop the server so the active connection drops AND subsequent reconnect attempts fail
            await server.stop()

            for _ in range(100):
                if len(events) >= 2:
                    break
                await asyncio.sleep(0.01)

            # Wait through several failed reconnect cycles to verify no duplicate False events
            await asyncio.sleep(0.25)
            assert events == [True, False]
            assert wp.connected is False
            assert wp.properties_initialized is False
            assert wp.all_properties == {}

            # Bring a new server up on the same port and verify reconnect fires True
            restarted_server = MockWattpilotServer(port=port)
            await restarted_server.start()

            for _ in range(100):
                if len(events) >= 3:
                    break
                await asyncio.sleep(0.02)

            assert events == [True, False, True]
            assert wp.connected is True
            assert wp.properties_initialized is True
            assert wp.allow_charging is True
        finally:
            await wp.disconnect()
            await server.stop()
            if restarted_server is not None:
                await restarted_server.stop()

    async def test_on_connection_change_async_callback(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        received: list[bool] = []
        done_event = asyncio.Event()

        async def on_conn(connected: bool) -> None:
            received.append(connected)
            if len(received) == 2:
                done_event.set()

        unsub = wp.on_connection_change(on_conn)
        await wp.connect()
        await asyncio.sleep(0.05)
        assert received == [True]

        await wp.disconnect()
        await asyncio.wait_for(done_event.wait(), timeout=2.0)
        assert received == [True, False]

        # After unsubscribe, no more callbacks fire
        unsub()
        await wp.connect()
        await asyncio.sleep(0.05)
        await wp.disconnect()
        await asyncio.sleep(0.05)
        assert received == [True, False]

    async def test_on_connection_change_exceptions_isolated_and_self_unsub(
        self, mock_server: MockWattpilotServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        sync_seen: list[bool] = []
        async_seen: list[bool] = []
        one_shot_seen: list[bool] = []
        async_done = asyncio.Event()

        def failing_sync(connected: bool) -> None:
            raise RuntimeError(f"sync boom {connected}")

        async def failing_async(connected: bool) -> None:
            raise RuntimeError(f"async boom {connected}")

        unsub_one_shot: Any = None

        def one_shot(connected: bool) -> None:
            one_shot_seen.append(connected)
            unsub_one_shot()

        def healthy_sync(connected: bool) -> None:
            sync_seen.append(connected)

        async def healthy_async(connected: bool) -> None:
            async_seen.append(connected)
            if len(async_seen) == 2:
                async_done.set()

        wp.on_connection_change(failing_sync)
        wp.on_connection_change(failing_async)
        unsub_one_shot = wp.on_connection_change(one_shot)
        wp.on_connection_change(healthy_sync)
        wp.on_connection_change(healthy_async)

        with caplog.at_level("ERROR", logger="wattpilot_api.client"):
            await wp.connect()
            await asyncio.sleep(0.05)

            # Message loop is still healthy and processes deltaStatus
            await mock_server.send_to_all(SAMPLE_DELTA_STATUS)
            await asyncio.sleep(0.05)
            assert wp.amp == 10

            await wp.disconnect()
            await asyncio.wait_for(async_done.wait(), timeout=2.0)
            for _ in range(5):
                await asyncio.sleep(0)

        assert sync_seen == [True, False]
        assert async_seen == [True, False]
        assert one_shot_seen == [True]
        assert "sync boom True" in caplog.text
        assert "sync boom False" in caplog.text
        assert "async boom True" in caplog.text
        assert "async boom False" in caplog.text

    async def test_delta_status_between_partial_and_final_full_status_does_not_mark_ready(
        self,
    ) -> None:
        send_final = asyncio.Event()

        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(
                        json.dumps(
                            {
                                "type": "fullStatus",
                                "partial": True,
                                "status": {"alw": True, "amp": 16},
                            }
                        )
                    )
                    await ws.send(
                        json.dumps(
                            {
                                "type": "deltaStatus",
                                "status": {"amp": 12},
                            }
                        )
                    )
                    await send_final.wait()
                    await ws.send(
                        json.dumps(
                            {
                                "type": "fullStatus",
                                "partial": False,
                                "status": {"car": 2},
                            }
                        )
                    )

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{port}/ws"

        events: list[bool] = []
        wp.on_connection_change(events.append)

        connect_task = asyncio.create_task(wp.connect())
        try:
            for _ in range(100):
                if wp.amp == 12:
                    break
                await asyncio.sleep(0.01)

            assert wp.amp == 12
            assert wp.connected is True
            assert wp.properties_initialized is False
            assert events == []
            assert not connect_task.done()

            send_final.set()
            await connect_task

            assert wp.properties_initialized is True
            assert wp.car_connected == 2
            assert events == [True]
        finally:
            if not connect_task.done():
                send_final.set()
                with contextlib.suppress(BaseException):
                    await connect_task
            await wp.disconnect()
            server.close()
            await server.wait_closed()

        assert events == [True, False]
        assert wp._partial_full_status_in_progress is False

    async def test_delta_before_first_full_status_does_not_mark_ready(self) -> None:
        """Firmware 42.5 can send a deltaStatus before the fullStatus chunks.

        The session must not become ready with an empty property cache (#71).
        """
        send_full = asyncio.Event()

        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps({"type": "deltaStatus", "status": {"rbt": 1}}))
                    await send_full.wait()
                    await ws.send(
                        json.dumps({"type": "fullStatus", "partial": True, "status": {"amp": 16}})
                    )
                    await ws.send(
                        json.dumps({"type": "fullStatus", "partial": False, "status": {"car": 2}})
                    )

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{port}/ws"
        observed: list[tuple[bool, int | None]] = []
        wp.on_connection_change(lambda state: observed.append((state, wp.amp)))

        connect_task = asyncio.create_task(wp.connect())
        try:
            for _ in range(100):
                if wp.all_properties.get("rbt") == 1:
                    break
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.05)
            assert wp.properties_initialized is False
            assert observed == []
            assert not connect_task.done()

            send_full.set()
            await connect_task
            assert wp.properties_initialized is True
            assert wp.amp == 16
            assert observed == [(True, 16)]
        finally:
            send_full.set()
            if not connect_task.done():
                with contextlib.suppress(BaseException):
                    await connect_task
            await wp.disconnect()
            server.close()
            await server.wait_closed()

    async def test_delta_init_grace_timer_is_cancelled_on_disconnect(self) -> None:
        """A pending delta-only grace timer must not mark a closed session ready."""

        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))
                    await ws.send(json.dumps({"type": "deltaStatus", "status": {"amp": 7}}))

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{port}/ws"
        events: list[bool] = []
        wp.on_connection_change(events.append)
        connect_task = asyncio.create_task(wp.connect())
        try:
            for _ in range(100):
                if wp._delta_init_handle is not None:
                    break
                await asyncio.sleep(0.01)
            assert wp._delta_init_handle is not None
            connect_task.cancel()
            with contextlib.suppress(BaseException):
                await connect_task
            await wp.disconnect()
            assert wp._delta_init_handle is None
            assert wp.properties_initialized is False
            assert events == []
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()

    async def test_status_before_auth_success_still_promotes_session_ready(self) -> None:
        async def _handler(ws: Any) -> None:
            await ws.send(json.dumps(SAMPLE_HELLO))
            await ws.send(json.dumps(SAMPLE_AUTH_REQUIRED))
            async for raw in ws:
                msg = json.loads(raw)
                if msg["type"] == "auth":
                    await ws.send(json.dumps(SAMPLE_FULL_STATUS))
                    await ws.send(json.dumps(SAMPLE_AUTH_SUCCESS))

        server = await websockets.asyncio.server.serve(_handler, "127.0.0.1", 0)
        port = next(s.getsockname()[1] for s in server.sockets)
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{port}/ws"

        observed: list[tuple[bool, bool, bool, int]] = []
        wp.on_connection_change(
            lambda state: observed.append(
                (state, wp.connected, wp.properties_initialized, wp.session_id)
            )
        )

        try:
            await wp.connect()
            assert wp.connected is True
            assert wp.properties_initialized is True
            assert wp.session_id == 1
            assert observed == [(True, True, True, 1)]
        finally:
            await wp.disconnect()
            server.close()
            await server.wait_closed()

        assert observed == [(True, True, True, 1), (False, False, False, 1)]

    async def test_disconnect_completes_teardown_before_notifying_and_allows_reconnect(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        sync_false_state: list[tuple[bool, bool, bool, bool]] = []
        async_false_state: list[tuple[bool, bool, bool, bool]] = []
        async_events: list[bool] = []
        reconnected = asyncio.Event()
        did_reconnect = False

        def sync_cb(connected: bool) -> None:
            if not connected:
                sync_false_state.append(
                    (
                        wp._ws is None,
                        wp._message_loop_task is None,
                        wp._transport_drop_event.is_set(),
                        wp.connected,
                    )
                )

        async def async_cb(connected: bool) -> None:
            nonlocal did_reconnect
            async_events.append(connected)
            if not connected:
                async_false_state.append(
                    (
                        wp._ws is None,
                        wp._message_loop_task is None,
                        wp._transport_drop_event.is_set(),
                        wp.connected,
                    )
                )
                if not did_reconnect:
                    did_reconnect = True
                    await wp.connect()
            elif did_reconnect:
                reconnected.set()

        wp.on_connection_change(sync_cb)
        wp.on_connection_change(async_cb)

        await wp.connect()
        try:
            await wp.disconnect()
            await asyncio.wait_for(reconnected.wait(), timeout=2.0)

            assert sync_false_state == [(True, True, False, False)]
            assert async_false_state == [(True, True, False, False)]
            assert async_events == [True, False, True]
            assert wp.connected is True
            assert wp.properties_initialized is True
            assert wp.session_id == 2
        finally:
            await wp.disconnect()

    async def test_on_connection_change_async_callbacks_serialized_across_rapid_transitions(
        self, wattpilot_client: Wattpilot, caplog: pytest.LogCaptureFixture
    ) -> None:
        trace: list[tuple[str, bool]] = []
        finished = asyncio.Event()
        fail_once = True

        async def flaky_cb(connected: bool) -> None:
            nonlocal fail_once
            if fail_once and connected:
                fail_once = False
                raise RuntimeError("transient callback failure")

        async def ordered_cb(connected: bool) -> None:
            trace.append(("start", connected))
            await asyncio.sleep(0.03 if connected else 0.005)
            trace.append(("end", connected))
            if len(trace) == 6:
                finished.set()

        wattpilot_client.on_connection_change(flaky_cb)
        wattpilot_client.on_connection_change(ordered_cb)

        with caplog.at_level("ERROR", logger="wattpilot_api.client"):
            wattpilot_client._notify_connection_change(True)
            wattpilot_client._notify_connection_change(False)
            wattpilot_client._notify_connection_change(True)

            await asyncio.wait_for(finished.wait(), timeout=2.0)
            for _ in range(5):
                await asyncio.sleep(0)

        assert trace == [
            ("start", True),
            ("end", True),
            ("start", False),
            ("end", False),
            ("start", True),
            ("end", True),
        ]
        assert "transient callback failure" in caplog.text
        assert wattpilot_client._connection_notify_task is None
        assert wattpilot_client._background_tasks == set()

    async def test_on_connection_change_double_unsubscribe_only_removes_own_registration(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        events: list[bool] = []

        def on_conn(connected: bool) -> None:
            events.append(connected)

        unsub1 = wp.on_connection_change(on_conn)
        unsub2 = wp.on_connection_change(on_conn)

        # Calling unsub1 twice must NOT remove unsub2's registration
        unsub1()
        unsub1()

        await wp.connect()
        await wp.disconnect()
        assert events == [True, False]

        # Now unsub2 removes the remaining registration (and is idempotent)
        unsub2()
        unsub2()
        await wp.connect()
        await wp.disconnect()
        assert events == [True, False]


class TestSessionLiveness:
    """Tests for monotonic session_id and UTC last_message_at (#58)."""

    async def test_session_id_initial_connect_frames_and_disconnect(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        assert wp.session_id == 0
        with pytest.raises(AttributeError):
            wp.session_id = 99  # type: ignore[misc]

        await wp.connect()
        try:
            assert wp.session_id == 1

            # Subsequent deltaStatus and response frames do not change session_id
            await mock_server.send_to_all(SAMPLE_DELTA_STATUS)
            for _ in range(100):
                if wp.amp == 10:
                    break
                await asyncio.sleep(0.01)
            assert wp.amp == 10
            assert wp.session_id == 1

            await wp.set_property("amp", 12)
            assert wp.amp == 12
            assert wp.session_id == 1
        finally:
            await wp.disconnect()

        # session_id never resets on disconnect
        assert wp.session_id == 1

    async def test_last_message_at_updates_on_valid_frames_and_ignores_malformed_json(
        self, mock_server: MockWattpilotServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        assert wp.last_message_at is None
        with pytest.raises(AttributeError):
            wp.last_message_at = datetime.datetime.now(datetime.UTC)  # type: ignore[misc]

        before_connect = datetime.datetime.now(datetime.UTC)
        await wp.connect()
        after_connect = datetime.datetime.now(datetime.UTC)
        try:
            t_init = wp.last_message_at
            assert t_init is not None
            assert t_init.tzinfo == datetime.UTC
            assert before_connect <= t_init <= after_connect
            assert wp.session_id == 1

            # deltaStatus advances last_message_at without changing session_id
            await asyncio.sleep(0.01)
            await mock_server.send_to_all(SAMPLE_DELTA_STATUS)
            for _ in range(100):
                if wp.amp == 10:
                    break
                await asyncio.sleep(0.01)
            t_delta = wp.last_message_at
            assert t_delta is not None
            assert t_delta.tzinfo == datetime.UTC
            assert t_delta > t_init
            assert wp.session_id == 1

            # response frame advances last_message_at without changing session_id
            await asyncio.sleep(0.01)
            await wp.set_property("amp", 12)
            t_response = wp.last_message_at
            assert t_response is not None
            assert t_response.tzinfo == datetime.UTC
            assert t_response > t_delta
            assert wp.session_id == 1

            # Malformed non-JSON frame must NOT update last_message_at
            await asyncio.sleep(0.01)
            with caplog.at_level("ERROR", logger="wattpilot_api.client"):
                for ws in list(mock_server._connections):
                    await ws.send("not valid json {{{")
                for _ in range(100):
                    if "Error handling message" in caplog.text:
                        break
                    await asyncio.sleep(0.01)
            assert "Error handling message" in caplog.text
            assert wp.last_message_at == t_response
            assert wp.session_id == 1

            # Subsequent valid frame still advances last_message_at
            await asyncio.sleep(0.01)
            await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 14}})
            for _ in range(100):
                if wp.amp == 14:
                    break
                await asyncio.sleep(0.01)
            assert wp.amp == 14
            assert wp.last_message_at is not None
            assert wp.last_message_at > t_response
            assert wp.session_id == 1
        finally:
            await wp.disconnect()

    async def test_explicit_disconnect_resets_last_message_at_and_preserves_session_id(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        observed: list[tuple[bool, int, datetime.datetime | None]] = []
        wp.on_connection_change(
            lambda state: observed.append((state, wp.session_id, wp.last_message_at))
        )

        await wp.connect()
        assert wp.session_id == 1
        assert wp.last_message_at is not None
        assert wp.last_message_at.tzinfo == datetime.UTC

        await wp.disconnect()

        assert wp.last_message_at is None
        assert wp.session_id == 1
        assert len(observed) == 2
        assert observed[0][0] is True
        assert observed[0][1] == 1
        assert observed[0][2] is not None
        assert observed[0][2].tzinfo == datetime.UTC
        assert observed[1] == (False, 1, None)

    async def test_unexpected_drop_resets_last_message_at_during_backoff_and_preserves_session_id(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=10.0,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        observed: list[tuple[bool, int, datetime.datetime | None]] = []
        wp.on_connection_change(
            lambda state: observed.append((state, wp.session_id, wp.last_message_at))
        )

        await wp.connect()
        try:
            assert wp.session_id == 1
            assert wp.last_message_at is not None

            for ws in list(mock_server._connections):
                ws.transport.abort()

            for _ in range(100):
                if len(observed) >= 2:
                    break
                await asyncio.sleep(0.01)

            assert wp.connected is False
            assert wp.last_message_at is None
            assert wp.session_id == 1
            assert len(observed) == 2
            assert observed[1] == (False, 1, None)
        finally:
            await wp.disconnect()

    async def test_auth_failure_leaves_session_id_zero_and_last_message_at_none(
        self, mock_server: MockWattpilotServer
    ) -> None:
        mock_server.auth_success = False
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        with pytest.raises(AuthenticationError, match="Wrong password"):
            await wp.connect()

        assert wp.session_id == 0
        assert wp.last_message_at is None

    async def test_reconnect_increments_session_id_and_refreshes_last_message_at(
        self, mock_server: MockWattpilotServer
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=True,
            reconnect_delay_min=0.05,
            reconnect_delay_max=0.1,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        observed: list[tuple[bool, int, datetime.datetime | None]] = []
        wp.on_connection_change(
            lambda state: observed.append((state, wp.session_id, wp.last_message_at))
        )

        await wp.connect()
        try:
            t1 = wp.last_message_at
            assert wp.session_id == 1
            assert t1 is not None
            assert t1.tzinfo == datetime.UTC

            # Drop active connection and let auto-reconnect establish session 2
            await asyncio.sleep(0.01)
            for ws in list(mock_server._connections):
                ws.transport.abort()

            for _ in range(100):
                if len(observed) >= 3:
                    break
                await asyncio.sleep(0.02)

            assert len(observed) == 3
            assert observed[0] == (True, 1, t1)
            assert observed[1] == (False, 1, None)
            assert observed[2][0] is True
            assert observed[2][1] == 2
            t2 = observed[2][2]
            assert t2 is not None
            assert t2.tzinfo == datetime.UTC
            assert t2 > t1
            assert wp.session_id == 2
            assert wp.last_message_at == t2

            # Manual disconnect followed by connect increments session_id to 3
            await wp.disconnect()
            assert wp.session_id == 2
            assert wp.last_message_at is None
            assert observed[3] == (False, 2, None)

            await asyncio.sleep(0.01)
            await wp.connect()
            t3 = wp.last_message_at
            assert wp.session_id == 3
            assert t3 is not None
            assert t3.tzinfo == datetime.UTC
            assert t3 > t2
            assert observed[4] == (True, 3, t3)
        finally:
            await wp.disconnect()

    async def test_last_message_at_ignores_non_object_json_loopback(
        self, mock_server: MockWattpilotServer, caplog: pytest.LogCaptureFixture
    ) -> None:
        wp = Wattpilot(
            SAMPLE_HOST,
            SAMPLE_PASSWORD,
            serial=SAMPLE_SERIAL,
            connect_timeout=5.0,
            init_timeout=5.0,
            auto_reconnect=False,
        )
        wp._url = f"ws://127.0.0.1:{mock_server.port}/ws"

        await wp.connect()
        try:
            t_before = wp.last_message_at
            assert t_before is not None
            assert t_before.tzinfo == datetime.UTC

            raw_messages: list[dict[str, Any]] = []
            wp.on_message(raw_messages.append)

            await asyncio.sleep(0.01)
            with caplog.at_level("ERROR", logger="wattpilot_api.client"):
                for payload in ("null", "123", "[]"):
                    for ws in list(mock_server._connections):
                        await ws.send(payload)
                for _ in range(100):
                    if (
                        sum(
                            1
                            for rec in caplog.records
                            if "Error handling message" in rec.getMessage()
                        )
                        >= 3
                    ):
                        break
                    await asyncio.sleep(0.01)

            error_records = [
                rec for rec in caplog.records if "Error handling message" in rec.getMessage()
            ]
            assert len(error_records) == 3
            assert wp.last_message_at == t_before
            assert raw_messages == []

            # A subsequent valid JSON object still advances last_message_at
            await asyncio.sleep(0.01)
            await mock_server.send_to_all({"type": "deltaStatus", "status": {"amp": 15}})
            for _ in range(100):
                if wp.amp == 15:
                    break
                await asyncio.sleep(0.01)
            assert wp.amp == 15
            assert wp.last_message_at is not None
            assert wp.last_message_at > t_before
            assert len(raw_messages) == 1
        finally:
            await wp.disconnect()
