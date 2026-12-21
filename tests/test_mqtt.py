"""Tests for the MQTT bridge helpers and MqttBridge class."""

from __future__ import annotations

import asyncio
import contextlib
import json
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from wattpilot_api.definition import ApiDefinition, load_api_definition
from wattpilot_api.models import MqttConfig
from wattpilot_api.mqtt import (
    MqttBridge,
    _topic_matches,
    decode_property,
    encode_property,
    map_property,
    map_value,
    remap_property,
    remap_value,
    substitute_topic,
)
from wattpilot_api.utils import JSONNamespaceEncoder


class TestJSONNamespaceEncoder:
    def test_simple_namespace(self) -> None:
        from types import SimpleNamespace

        ns = SimpleNamespace(a=1, b="two")
        result = json.dumps(ns, cls=JSONNamespaceEncoder)
        assert '"a": 1' in result
        assert '"b": "two"' in result

    def test_regular_object_fallback(self) -> None:
        with pytest.raises(TypeError):
            json.dumps(object(), cls=JSONNamespaceEncoder)


class TestMapValue:
    def test_no_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "amp"}
        assert map_value(pd, 16) == 16

    def test_with_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default", "4": "Eco"}}
        assert map_value(pd, 3) == "Default"
        assert map_value(pd, 4) == "Eco"

    def test_none_value(self) -> None:
        pd: dict[str, Any] = {"key": "amp", "valueMap": {"1": "one"}}
        assert map_value(pd, None) is None

    def test_unmapped_value(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default"}}
        assert map_value(pd, 99) == 99


class TestMapProperty:
    def test_scalar(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default"}}
        assert map_property(pd, 3) == "Default"

    def test_array(self) -> None:
        pd: dict[str, Any] = {
            "key": "arr",
            "jsonType": "array",
            "valueMap": {"1": "on", "0": "off"},
        }
        result = map_property(pd, [1, 0, 1])
        assert result == ["on", "off", "on"]

    def test_none(self) -> None:
        pd: dict[str, Any] = {"key": "x"}
        assert map_property(pd, None) is None


class TestRemapValue:
    def test_no_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "amp"}
        assert remap_value(pd, 16) == 16

    def test_with_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default", "4": "Eco"}}
        assert remap_value(pd, "Default") == 3
        assert remap_value(pd, "Eco") == 4

    def test_unmapped_value(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default"}}
        assert remap_value(pd, "Unknown") == "Unknown"


class TestRemapProperty:
    def test_scalar(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "valueMap": {"3": "Default"}}
        assert remap_property(pd, "Default") == 3

    def test_array(self) -> None:
        pd: dict[str, Any] = {
            "key": "arr",
            "jsonType": "array",
            "valueMap": {"1": "on", "0": "off"},
        }
        result = remap_property(pd, ["on", "off"])
        assert result == [1, 0]


class TestEncodeProperty:
    def test_integer(self) -> None:
        pd: dict[str, Any] = {"key": "amp", "jsonType": "integer"}
        assert encode_property(pd, 16) == 16

    def test_boolean(self) -> None:
        pd: dict[str, Any] = {"key": "alw", "jsonType": "boolean"}
        assert encode_property(pd, True) == "true"

    def test_array(self) -> None:
        pd: dict[str, Any] = {"key": "nrg", "jsonType": "array"}
        result = encode_property(pd, [1, 2, 3])
        assert result == "[1, 2, 3]"

    def test_object(self) -> None:
        pd: dict[str, Any] = {"key": "obj", "jsonType": "object"}
        result = encode_property(pd, {"a": 1})
        assert '"a"' in result

    def test_none(self) -> None:
        pd: dict[str, Any] = {"key": "x", "jsonType": "integer"}
        assert encode_property(pd, None) == "null"

    def test_with_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "jsonType": "integer", "valueMap": {"3": "Default"}}
        assert encode_property(pd, 3) == "Default"

    def test_string_type(self) -> None:
        pd: dict[str, Any] = {"key": "wss", "jsonType": "string"}
        assert encode_property(pd, "MyWiFi") == "MyWiFi"


class TestDecodeProperty:
    def test_integer(self) -> None:
        pd: dict[str, Any] = {"key": "amp", "jsonType": "integer"}
        assert decode_property(pd, 16) == 16

    def test_array(self) -> None:
        pd: dict[str, Any] = {"key": "nrg", "jsonType": "array"}
        result = decode_property(pd, "[1, 2, 3]")
        assert result == [1, 2, 3]

    def test_object(self) -> None:
        pd: dict[str, Any] = {"key": "obj", "jsonType": "object"}
        result = decode_property(pd, '{"a": 1}')
        assert result == {"a": 1}

    def test_with_value_map(self) -> None:
        pd: dict[str, Any] = {"key": "lmo", "jsonType": "integer", "valueMap": {"3": "Default"}}
        assert decode_property(pd, "Default") == 3

    def test_integer_string(self) -> None:
        pd: dict[str, Any] = {"key": "amp", "jsonType": "integer"}
        assert decode_property(pd, "42") == 42

    def test_float_string(self) -> None:
        pd: dict[str, Any] = {"key": "fhz", "jsonType": "float"}
        assert decode_property(pd, "50.5") == 50.5

    def test_boolean_true(self) -> None:
        pd: dict[str, Any] = {"key": "alw", "jsonType": "boolean"}
        assert decode_property(pd, "true") is True

    def test_boolean_false(self) -> None:
        pd: dict[str, Any] = {"key": "alw", "jsonType": "boolean"}
        assert decode_property(pd, "false") is False

    def test_string_type(self) -> None:
        pd: dict[str, Any] = {"key": "wss", "jsonType": "string"}
        assert decode_property(pd, "hello") == "hello"


class TestSubstituteTopic:
    def test_basic_substitution(self) -> None:
        result = substitute_topic(
            "{baseTopic}/properties/{propName}",
            {"propName": "amp"},
            topic_base="wattpilot",
        )
        assert result == "wattpilot/properties/amp"

    def test_tilde_expansion(self) -> None:
        result = substitute_topic(
            "~/set",
            {"propName": "amp"},
            topic_property_base="{baseTopic}/properties/{propName}",
            topic_base="wattpilot",
        )
        assert result == "wattpilot/properties/amp/set"

    def test_no_tilde_expansion(self) -> None:
        result = substitute_topic(
            "~/set",
            {},
            topic_property_base="base",
            expand_tilde=False,
        )
        assert result == "~/set"

    def test_multiple_placeholders(self) -> None:
        result = substitute_topic(
            "{baseTopic}/{serialNumber}/{propName}",
            {"serialNumber": "123", "propName": "amp"},
            topic_base="wp",
        )
        assert result == "wp/123/amp"

    def test_braces_in_value_are_escaped(self) -> None:
        """Values containing { or } are escaped and do not raise KeyError."""
        result = substitute_topic(
            "{baseTopic}/properties/{propName}",
            {"propName": "a{b}"},
            topic_base="wattpilot",
        )
        # Braces are escaped to prevent format-string injection; doubles appear in output
        assert result == "wattpilot/properties/a{{b}}"
        assert "KeyError" not in repr(result)

    def test_braces_in_topic_base_are_escaped(self) -> None:
        """Braces in topic_base are escaped and do not raise KeyError."""
        result = substitute_topic(
            "{baseTopic}/properties/{propName}",
            {"propName": "amp"},
            topic_base="watt{pilot",
        )
        assert result == "watt{{pilot/properties/amp"


def _make_mock_wp() -> MagicMock:
    wp = MagicMock()
    wp.serial = "12345678"
    wp.all_properties = {"amp": 16, "lmo": 3}
    wp.on_property_change = MagicMock(return_value=MagicMock())
    wp.set_property = AsyncMock()
    return wp


def _make_config(**kwargs: Any) -> MqttConfig:
    defaults = {
        "host": "localhost",
        "port": 1883,
        "client_id": "test",
        "topic_base": "wattpilot",
        "topic_property_base": "{baseTopic}/properties/{propName}",
        "topic_property_set": "~/set",
        "topic_property_state": "~/state",
        "topic_available": "{baseTopic}/available",
    }
    return MqttConfig(**(defaults | kwargs))


def _make_api_def() -> ApiDefinition:
    return ApiDefinition(
        properties={
            "amp": {"key": "amp", "jsonType": "integer", "rw": "R/W"},
            "lmo": {"key": "lmo", "jsonType": "integer", "rw": "R/W", "valueMap": {"3": "Default"}},
            "car": {"key": "car", "jsonType": "integer", "rw": "R"},
        }
    )


class TestMqttBridgeInit:
    def test_init(self) -> None:
        wp = _make_mock_wp()
        config = _make_config()
        api_def = _make_api_def()
        bridge = MqttBridge(wp, config, api_def)
        assert bridge.properties == []

    def test_init_with_properties(self) -> None:
        wp = _make_mock_wp()
        config = _make_config(properties=["amp", "lmo"])
        api_def = _make_api_def()
        bridge = MqttBridge(wp, config, api_def)
        assert bridge.properties == ["amp", "lmo"]

    def test_properties_setter(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge.properties = ["amp"]
        assert bridge.properties == ["amp"]


class TestMqttBridgePublish:
    async def test_publish_property(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        bridge._properties = ["amp"]

        await bridge.publish_property({"key": "amp", "jsonType": "integer"}, 16)
        bridge._client.publish.assert_called_once()
        call_args = bridge._client.publish.call_args
        assert "amp" in call_args[0][0]

    async def test_publish_property_no_client(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = None
        # Should not raise
        await bridge.publish_property({"key": "amp", "jsonType": "integer"}, 16)

    async def test_publish_property_not_in_list(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        bridge._properties = ["lmo"]

        await bridge.publish_property({"key": "amp", "jsonType": "integer"}, 16)
        bridge._client.publish.assert_not_called()

    async def test_publish_property_forced(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        bridge._properties = ["lmo"]

        await bridge.publish_property({"key": "amp", "jsonType": "integer"}, 16, force=True)
        bridge._client.publish.assert_called_once()

    async def test_publish_with_child_props(self) -> None:
        wp = _make_mock_wp()
        wp.all_properties = {"nrg": [230, 231, 232]}
        api_def = ApiDefinition(
            properties={
                "nrg": {"key": "nrg", "jsonType": "array"},
                "nrg_v1": {
                    "key": "nrg_v1",
                    "parentProperty": "nrg",
                    "valueRef": "0",
                    "jsonType": "integer",
                },
            }
        )
        bridge = MqttBridge(wp, _make_config(), api_def)
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        bridge._properties = ["nrg"]

        pd = {
            "key": "nrg",
            "jsonType": "array",
            "childProps": [
                {"key": "nrg_v1", "parentProperty": "nrg", "valueRef": "0", "jsonType": "integer"}
            ],
        }
        await bridge.publish_property(pd, [230, 231, 232])
        assert bridge._client.publish.call_count == 2


class TestMqttBridgeStartStop:
    @patch("wattpilot_api.mqtt.aiomqtt.Client")
    async def test_start(self, mock_client_cls: MagicMock) -> None:
        mock_client = MagicMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.publish = AsyncMock()
        mock_client.subscribe = AsyncMock()
        mock_client.messages = self._make_async_iter([])
        mock_client_cls.return_value = mock_client

        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        await bridge.start()

        assert bridge._client is not None
        mock_client.publish.assert_called_once()
        mock_client.subscribe.assert_called_once()
        wp.on_property_change.assert_called_once()

        # Clean up
        bridge._listen_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bridge._listen_task

    @pytest.mark.parametrize(
        ("config_kwargs", "expected_user", "expected_password"),
        [
            ({}, None, None),
            ({"username": "user", "password": "secret"}, "user", "secret"),
            ({"username": "user"}, "user", None),
        ],
    )
    @patch("wattpilot_api.mqtt.aiomqtt.Client")
    async def test_start_passes_credentials(
        self,
        mock_client_cls: MagicMock,
        config_kwargs: dict[str, str],
        expected_user: str | None,
        expected_password: str | None,
    ) -> None:
        mock_client = MagicMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.publish = AsyncMock()
        mock_client.subscribe = AsyncMock()
        mock_client.messages = self._make_async_iter([])
        mock_client_cls.return_value = mock_client

        bridge = MqttBridge(_make_mock_wp(), _make_config(**config_kwargs), _make_api_def())
        await bridge.start()

        kwargs = mock_client_cls.call_args.kwargs
        assert kwargs["username"] == expected_user
        assert kwargs["password"] == expected_password

        assert bridge._listen_task is not None
        bridge._listen_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bridge._listen_task

    @patch("wattpilot_api.mqtt.aiomqtt.Client")
    async def test_start_registers_last_will(self, mock_client_cls: MagicMock) -> None:
        mock_client = MagicMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.publish = AsyncMock()
        mock_client.subscribe = AsyncMock()
        mock_client.messages = self._make_async_iter([])
        mock_client_cls.return_value = mock_client

        bridge = MqttBridge(_make_mock_wp(), _make_config(), _make_api_def())
        await bridge.start()

        will = mock_client_cls.call_args.kwargs["will"]
        assert will.topic == bridge._subst(bridge._config.topic_available, {})
        assert will.payload == "offline"
        assert will.qos == 0
        assert will.retain is True

        assert bridge._listen_task is not None
        bridge._listen_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await bridge._listen_task

    async def test_stop_with_client(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        bridge._client.__aexit__ = AsyncMock()
        bridge._unsubscribe_props = MagicMock()
        bridge._listen_task = asyncio.create_task(asyncio.sleep(100))

        await bridge.stop()
        assert bridge._client is None
        assert bridge._listen_task is None
        assert bridge._unsubscribe_props is None

    async def test_stop_no_client(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        await bridge.stop()  # Should not raise

    @staticmethod
    def _make_async_iter(items: list[Any]) -> Any:
        class _AsyncIter:
            def __init__(self, data: list[Any]) -> None:
                self._data = iter(data)

            def __aiter__(self) -> _AsyncIter:
                return self

            async def __anext__(self) -> Any:
                try:
                    return next(self._data)
                except StopIteration:
                    raise StopAsyncIteration from None

        return _AsyncIter(items)


class TestMqttBridgeOnPropertyChange:
    def test_on_property_change_unknown(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()

        # Unknown property should not raise
        bridge._on_property_change("unknown_prop", 42)

    async def test_on_property_change_known(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()

        # Should schedule publish (needs a running event loop for create_task)
        bridge._on_property_change("amp", 16)
        for _ in range(5):  # let the task and its done-callback run
            await asyncio.sleep(0)
        bridge._client.publish.assert_awaited()
        assert bridge._publish_tasks == set()

    async def test_on_property_change_publish_failure_is_logged(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock(side_effect=RuntimeError("broker gone"))

        with patch("wattpilot_api.mqtt._LOGGER") as logger:
            bridge._on_property_change("amp", 16)
            for _ in range(5):
                await asyncio.sleep(0)
        logger.error.assert_called_once()
        assert bridge._publish_tasks == set()


class TestMqttBridgeOnMqttMessage:
    async def test_set_value(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "wattpilot/properties/amp/set"
        msg.payload = b"10"

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_called_once_with("amp", 10)

    async def test_set_value_rejected_is_logged_and_contained(self) -> None:
        from wattpilot_api.exceptions import CommandError

        wp = _make_mock_wp()
        wp.set_property = AsyncMock(side_effect=CommandError("amp out of range"))
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "wattpilot/properties/amp/set"
        msg.payload = b"99"

        with patch("wattpilot_api.mqtt._LOGGER") as logger:
            await bridge._on_mqtt_message(msg)
        logger.error.assert_called_once()
        assert "amp out of range" in str(logger.error.call_args)

    async def test_set_value_readonly(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "wattpilot/properties/car/set"
        msg.payload = b"1"

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_not_called()

    @pytest.mark.parametrize(
        ("prop", "payload", "expected"),
        [("ftt", b"28800", 28800), ("fte", b"21600", 21600), ("fre", b"true", True)],
    )
    async def test_set_value_next_trip_properties(
        self, prop: str, payload: bytes, expected: Any
    ) -> None:
        """MqttBridge accepts /set for the writable next-trip properties (#62)."""
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), load_api_definition())

        msg = MagicMock()
        msg.topic = f"wattpilot/properties/{prop}/set"
        msg.payload = payload

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_called_once_with(prop, expected)

    async def test_set_value_unknown_prop(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "wattpilot/properties/unknown/set"
        msg.payload = b"1"

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_not_called()

    async def test_non_matching_topic(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "other/topic"
        msg.payload = b"1"

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_not_called()

    async def test_set_value_bytes_payload(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())

        msg = MagicMock()
        msg.topic = "wattpilot/properties/amp/set"
        msg.payload = b"16"

        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_called_once()


# ---- Broker reconnect and read-only mode (#73) ----


class _FakeBroker:
    """Stands in for the broker: records traffic and makes fake aiomqtt clients."""

    def __init__(self) -> None:
        self.clients: list[_FakeClient] = []
        self.fail_connects = 0
        self.fail_state_publish = False
        self.published: list[tuple[str, Any, bool]] = []
        self.subscribed: list[str] = []

    def factory(self, **kwargs: Any) -> _FakeClient:
        client = _FakeClient(self, kwargs)
        self.clients.append(client)
        return client


class _FakeClient:
    def __init__(self, broker: _FakeBroker, kwargs: dict[str, Any]) -> None:
        self._broker = broker
        self.kwargs = kwargs
        self.queue: asyncio.Queue[Any] = asyncio.Queue()
        self.exited = False
        self.fail_publish = False

    async def __aenter__(self) -> _FakeClient:
        if self._broker.fail_connects > 0:
            self._broker.fail_connects -= 1
            import aiomqtt

            raise aiomqtt.MqttError("[Errno 61] Connection refused")
        return self

    async def __aexit__(self, *args: Any) -> None:
        self.exited = True

    async def publish(
        self, topic: str, payload: Any = None, qos: int = 0, retain: bool = False
    ) -> None:
        import aiomqtt

        if self.fail_publish or (self._broker.fail_state_publish and topic.endswith("/state")):
            raise aiomqtt.MqttError("Operation timed out")
        self._broker.published.append((topic, payload, retain))

    async def subscribe(self, topic: str) -> None:
        self._broker.subscribed.append(topic)

    @property
    def messages(self) -> Any:
        async def _gen() -> Any:
            while True:
                item = await self.queue.get()
                if item is StopAsyncIteration:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item

        return _gen()

    def drop(self) -> None:
        """Simulate a lost broker connection."""
        import aiomqtt

        self.queue.put_nowait(aiomqtt.MqttError("Disconnected during message iteration"))


async def _wait_until(predicate: Any, timeout: float = 2.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.005)


def _fast_config(**kwargs: Any) -> MqttConfig:
    return _make_config(reconnect_delay_min=0.01, reconnect_delay_max=0.02, **kwargs)


class TestMqttBridgeReconnect:
    async def test_reconnects_resubscribes_and_republishes(self) -> None:
        broker = _FakeBroker()
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _fast_config(), _make_api_def())
        events: list[bool] = []
        bridge.on_connection_change(events.append)

        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert bridge.connected is True
            broker.published.clear()
            broker.subscribed.clear()

            broker.clients[0].drop()
            await _wait_until(lambda: len(events) == 3)

            assert events == [True, False, True]
            assert bridge.connected is True
            assert len(broker.clients) == 2
            assert broker.clients[0].exited is True
            # A new client re-announces availability, re-subscribes and republishes.
            assert broker.published[0] == ("wattpilot/available", "online", True)
            assert broker.subscribed == ["wattpilot/properties/+/set"]
            assert ("wattpilot/properties/amp/state", "16", True) in broker.published
            assert ("wattpilot/properties/lmo/state", "Default", True) in broker.published

            # Set commands work on the new connection.
            msg = MagicMock()
            msg.topic = "wattpilot/properties/amp/set"
            msg.payload = b"10"
            broker.clients[1].queue.put_nowait(msg)
            await _wait_until(lambda: wp.set_property.await_count == 1)
            wp.set_property.assert_awaited_once_with("amp", 10)

            await bridge.stop()
            await bridge.wait_closed()
        assert broker.published[-1] == ("wattpilot/available", "offline", True)
        assert events == [True, False, True]

    async def test_backoff_doubles_up_to_max(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        with (
            patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory),
            patch("wattpilot_api.mqtt._LOGGER") as logger,
        ):
            await bridge.start()
            broker.fail_connects = 3
            broker.clients[0].drop()
            await _wait_until(lambda: len(broker.clients) == 5 and bridge.connected)
            await bridge.stop()

        delays = [
            c.args[1] for c in logger.info.call_args_list if c.args[0].startswith("Reconnecting")
        ]
        assert delays == [0.01, 0.02, 0.02, 0.02]
        assert logger.warning.call_count >= 4  # loss + 3 failed attempts

    async def test_no_auto_reconnect_wait_closed_raises(self) -> None:
        import aiomqtt

        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(auto_reconnect=False), _make_api_def())
        events: list[bool] = []
        bridge.on_connection_change(events.append)
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            broker.clients[0].drop()
            with pytest.raises(aiomqtt.MqttError, match="Disconnected"):
                await asyncio.wait_for(bridge.wait_closed(), 2)
        assert events == [True, False]
        assert bridge.connected is False
        assert len(broker.clients) == 1
        # stop() after giving up is safe and clears the error.
        await bridge.stop()
        await bridge.wait_closed()

    async def test_gives_up_after_max_attempts(self) -> None:
        import aiomqtt

        broker = _FakeBroker()
        bridge = MqttBridge(
            _make_mock_wp(), _fast_config(reconnect_max_attempts=2), _make_api_def()
        )
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            broker.fail_connects = 99
            broker.clients[0].drop()
            with pytest.raises(aiomqtt.MqttError, match="Connection refused"):
                await asyncio.wait_for(bridge.wait_closed(), 2)
        assert len(broker.clients) == 3  # first connection + 2 failed attempts

    async def test_message_stream_end_is_a_connection_loss(self) -> None:
        import aiomqtt

        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(auto_reconnect=False), _make_api_def())
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            broker.clients[0].queue.put_nowait(StopAsyncIteration)
            with pytest.raises(aiomqtt.MqttError, match="stream ended"):
                await asyncio.wait_for(bridge.wait_closed(), 2)

    async def test_republish_failure_is_logged(self) -> None:
        broker = _FakeBroker()
        events: list[bool] = []
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        bridge.on_connection_change(events.append)
        with (
            patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory),
            patch("wattpilot_api.mqtt._LOGGER") as logger,
        ):
            await bridge.start()
            broker.fail_state_publish = True
            broker.clients[0].drop()
            await _wait_until(lambda: len(events) == 3)
            await bridge.stop()
        assert any("Republish" in c.args[0] for c in logger.warning.call_args_list)

    async def test_connect_closes_client_when_setup_fails(self) -> None:
        import aiomqtt

        broker = _FakeBroker()
        original = broker.factory

        def failing_factory(**kwargs: Any) -> _FakeClient:
            client = original(**kwargs)
            client.fail_publish = True
            return client

        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        with (
            patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=failing_factory),
            pytest.raises(aiomqtt.MqttError),
        ):
            await bridge.start()
        assert broker.clients[0].exited is True
        assert bridge.connected is False

    async def test_stop_ignores_failed_offline_publish(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            broker.clients[0].fail_publish = True
            await bridge.stop()
        assert broker.clients[0].exited is True
        assert bridge.connected is False

    async def test_wait_closed_before_start_returns(self) -> None:
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        await asyncio.wait_for(bridge.wait_closed(), 1)

    async def test_property_change_while_disconnected_is_skipped(self) -> None:
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        bridge._on_property_change("amp", 16)
        assert bridge._publish_tasks == set()


class TestMqttBridgeConnectionCallbacks:
    async def test_async_callback_awaited_and_errors_isolated(self) -> None:
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        seen: list[bool] = []

        async def async_cb(state: bool) -> None:
            seen.append(state)

        def bad_cb(state: bool) -> None:
            raise RuntimeError("boom")

        bridge.on_connection_change(bad_cb)
        bridge.on_connection_change(async_cb)
        with patch("wattpilot_api.mqtt._LOGGER") as logger:
            await bridge._notify_connection_change(True)
        assert seen == [True]
        logger.exception.assert_called_once()

    async def test_unsubscribe(self) -> None:
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        seen: list[bool] = []
        unsubscribe = bridge.on_connection_change(seen.append)
        unsubscribe()
        unsubscribe()  # a second call does nothing
        await bridge._notify_connection_change(False)
        assert seen == []


class TestMqttBridgeExtraSubscriptions:
    async def test_subscribed_on_start_and_after_reconnect(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(
            _make_mock_wp(),
            _fast_config(extra_subscriptions=["wattpilot/refresh/set", "wattpilot/x/+/set"]),
            _make_api_def(),
        )
        events: list[bool] = []
        bridge.on_connection_change(events.append)
        expected = [
            "wattpilot/properties/+/set",
            "wattpilot/refresh/set",
            "wattpilot/x/+/set",
        ]
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert broker.subscribed == expected
            broker.subscribed.clear()
            broker.clients[0].drop()
            await _wait_until(lambda: len(events) == 3)
            assert broker.subscribed == expected
            await bridge.stop()

    async def test_subscribed_in_read_only_mode(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(
            _make_mock_wp(),
            _fast_config(read_only=True, extra_subscriptions=["wattpilot/refresh/set"]),
            _make_api_def(),
        )
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert broker.subscribed == ["wattpilot/refresh/set"]
            await bridge.stop()

    async def test_base_bridge_ignores_extra_topic_messages(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(
            wp, _fast_config(extra_subscriptions=["wattpilot/refresh/set"]), _make_api_def()
        )
        msg = MagicMock()
        msg.topic = "wattpilot/refresh/set"
        msg.payload = b"1"
        await bridge._on_mqtt_message(msg)
        wp.set_property.assert_not_called()

    def test_default_is_empty(self) -> None:
        assert MqttConfig().extra_subscriptions == []


class TestMqttBridgeAddCommand:
    @pytest.mark.parametrize(
        ("topic_filter", "topic", "expected"),
        [
            ("a/b", "a/b", True),
            ("a/b", "a/c", False),
            ("a/+/c", "a/x/c", True),
            ("a/+/c", "a/x/d", False),
            ("a/+", "a/x/c", False),
            ("a/b/c", "a/b", False),
            ("a/#", "a/x/c", True),
            ("a/#", "a", True),
            ("#", "x/y", True),
        ],
    )
    def test_topic_matching(self, topic_filter: str, topic: str, expected: bool) -> None:
        assert _topic_matches(topic_filter, topic) is expected

    async def test_handlers_run_sync_and_async_also_read_only(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _fast_config(read_only=True), _make_api_def())
        seen: list[str] = []

        async def async_handler(message: Any) -> None:
            seen.append(f"async:{message.topic}")

        bridge.add_command("wattpilot/refresh/set", lambda m: seen.append(f"sync:{m.topic}"))
        bridge.add_command("wattpilot/x/+/set", async_handler)
        for topic in ("wattpilot/refresh/set", "wattpilot/x/1/set", "wattpilot/other"):
            msg = MagicMock()
            msg.topic = topic
            msg.payload = b"1"
            await bridge._on_mqtt_message(msg)
        assert seen == ["sync:wattpilot/refresh/set", "async:wattpilot/x/1/set"]
        wp.set_property.assert_not_called()

    async def test_command_match_skips_property_set_handling(self) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _fast_config(), _make_api_def())
        seen: list[Any] = []
        bridge.add_command("wattpilot/properties/amp/set", seen.append)
        msg = MagicMock()
        msg.topic = "wattpilot/properties/amp/set"
        msg.payload = b"16"
        await bridge._on_mqtt_message(msg)
        assert len(seen) == 1
        wp.set_property.assert_not_called()

    async def test_failing_handler_is_logged_and_others_run(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        seen: list[Any] = []

        def boom(_message: Any) -> None:
            raise ValueError("bad payload")

        bridge.add_command("wattpilot/cmd", boom)
        bridge.add_command("wattpilot/cmd", seen.append)
        msg = MagicMock()
        msg.topic = "wattpilot/cmd"
        with caplog.at_level("ERROR"):
            await bridge._on_mqtt_message(msg)
        assert len(seen) == 1
        assert "bad payload" in caplog.text

    async def test_subscribed_on_start_and_after_reconnect_without_duplicates(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(
            _make_mock_wp(),
            _fast_config(extra_subscriptions=["wattpilot/refresh/set"]),
            _make_api_def(),
        )
        bridge.add_command("wattpilot/refresh/set", lambda m: None)
        bridge.add_command("wattpilot/cmd/+", lambda m: None)
        events: list[bool] = []
        bridge.on_connection_change(events.append)
        expected = ["wattpilot/properties/+/set", "wattpilot/refresh/set", "wattpilot/cmd/+"]
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert broker.subscribed == expected
            broker.subscribed.clear()
            broker.clients[0].drop()
            await _wait_until(lambda: len(events) == 3)
            assert broker.subscribed == expected
            await bridge.stop()

    async def test_add_command_while_connected_raises_and_remove_works(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        remove = bridge.add_command("wattpilot/cmd", lambda m: None)
        remove()
        remove()  # a second call does nothing
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert broker.subscribed == ["wattpilot/properties/+/set"]
            with pytest.raises(RuntimeError, match="before start"):
                bridge.add_command("wattpilot/cmd", lambda m: None)
            await bridge.stop()


class TestMqttBridgeReadOnly:
    async def test_read_only_does_not_subscribe_or_write(self) -> None:
        broker = _FakeBroker()
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _fast_config(read_only=True), _make_api_def())
        assert bridge.read_only is True
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            assert broker.subscribed == []
            msg = MagicMock()
            msg.topic = "wattpilot/properties/amp/set"
            msg.payload = b"10"
            await bridge._on_mqtt_message(msg)
            # It still publishes availability and state.
            assert ("wattpilot/available", "online", True) in broker.published
            await bridge.stop()
        wp.set_property.assert_not_called()

    def test_read_only_defaults_to_false(self) -> None:
        bridge = MqttBridge(_make_mock_wp(), _make_config(), _make_api_def())
        assert bridge.read_only is False
        assert MqttConfig().auto_reconnect is True
        assert MqttConfig().reconnect_max_attempts is None


class TestMqttBridgeMalformedPayload:
    @pytest.mark.parametrize("payload", [b"abc", b"\xff\xfe", b"1.5"])
    async def test_malformed_payload_is_logged_and_skipped(self, payload: bytes) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(), _make_api_def())
        msg = MagicMock()
        msg.topic = "wattpilot/properties/amp/set"
        msg.payload = payload
        with patch("wattpilot_api.mqtt._LOGGER") as logger:
            await bridge._on_mqtt_message(msg)
        wp.set_property.assert_not_called()
        logger.error.assert_called_once()

    async def test_listener_survives_malformed_payload(self) -> None:
        broker = _FakeBroker()
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _fast_config(), _make_api_def())
        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=broker.factory):
            await bridge.start()
            bad, good = MagicMock(), MagicMock()
            bad.topic = good.topic = "wattpilot/properties/amp/set"
            bad.payload, good.payload = b"abc", b"12"
            broker.clients[0].queue.put_nowait(bad)
            broker.clients[0].queue.put_nowait(good)
            await _wait_until(lambda: wp.set_property.await_count == 1)
            await bridge.stop()
        wp.set_property.assert_awaited_once_with("amp", 12)


class TestMqttBridgeSetTopicMatching:
    @pytest.mark.parametrize(
        ("topic", "expected"),
        [
            ("wattpilot.v2/properties/amp/set", True),
            ("wattpilotXv2/properties/amp/set", False),  # "." is not a wildcard
            ("wattpilot.v2/properties/amp/set/extra", False),
            ("wattpilot.v2/properties/a/b/set", False),
        ],
    )
    async def test_set_topic_is_escaped_and_full_match(self, topic: str, expected: bool) -> None:
        wp = _make_mock_wp()
        bridge = MqttBridge(wp, _make_config(topic_base="wattpilot.v2"), _make_api_def())
        msg = MagicMock()
        msg.topic = topic
        msg.payload = b"10"
        await bridge._on_mqtt_message(msg)
        assert wp.set_property.await_count == (1 if expected else 0)

    async def test_stop_during_connect_setup_closes_client(self) -> None:
        broker = _FakeBroker()
        bridge = MqttBridge(_make_mock_wp(), _fast_config(), _make_api_def())
        gate = asyncio.Event()

        original = broker.factory

        def slow_factory(**kwargs: Any) -> _FakeClient:
            client = original(**kwargs)

            async def slow_publish(*args: Any, **kw: Any) -> None:
                await gate.wait()

            client.publish = slow_publish  # type: ignore[method-assign]
            return client

        with patch("wattpilot_api.mqtt.aiomqtt.Client", side_effect=slow_factory):
            task = asyncio.create_task(bridge.start())
            await _wait_until(lambda: len(broker.clients) == 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert broker.clients[0].exited is True
        assert bridge.connected is False
