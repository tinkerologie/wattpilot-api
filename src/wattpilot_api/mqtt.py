"""Async MQTT bridge for publishing Wattpilot properties."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import aiomqtt

from wattpilot_api.definition import ApiDefinition, get_child_property_value
from wattpilot_api.exceptions import WattpilotError
from wattpilot_api.utils import JSONNamespaceEncoder

if TYPE_CHECKING:
    from wattpilot_api.client import Wattpilot
    from wattpilot_api.models import MqttConfig

_LOGGER = logging.getLogger(__name__)


# ---- Value encoding / decoding helpers ----


def map_value(pd: dict[str, Any], value: Any) -> Any:
    """Apply a forward value-map (numeric -> human-readable)."""
    if value is None:
        return None
    if "valueMap" in pd:
        key = str(value)
        if key in pd["valueMap"]:
            return pd["valueMap"][key]
        _LOGGER.warning(
            "Unable to map value '%s' of property '%s' - using unmapped value!",
            value,
            pd["key"],
        )
    return value


def map_property(pd: dict[str, Any], value: Any) -> Any:
    """Map a complete property value (scalar or array)."""
    if value and "jsonType" in pd and pd["jsonType"] == "array":
        return [map_value(pd, v) for v in value]
    return map_value(pd, value)


def remap_value(pd: dict[str, Any], mapped_value: Any) -> Any:
    """Reverse value-map (human-readable -> numeric)."""
    if "valueMap" not in pd:
        return mapped_value
    vm = pd["valueMap"]
    if mapped_value in vm.values():
        raw_key = list(vm.keys())[list(vm.values()).index(mapped_value)]
        return json.loads(str(raw_key))
    _LOGGER.warning(
        "Unable to remap value '%s' of property '%s' - using mapped value!",
        mapped_value,
        pd["key"],
    )
    return mapped_value


def remap_property(pd: dict[str, Any], mapped_value: Any) -> Any:
    """Reverse-map a complete property value (scalar or array)."""
    if "jsonType" in pd and pd["jsonType"] == "array":
        return [remap_value(pd, v) for v in mapped_value]
    return remap_value(pd, mapped_value)


def encode_property(pd: dict[str, Any], value: Any) -> Any:
    """Encode a property value for MQTT publication (with value mapping)."""
    mapped = map_property(pd, value)
    if value is None or ("jsonType" in pd and pd["jsonType"] in ("array", "object", "boolean")):
        return json.dumps(mapped, cls=JSONNamespaceEncoder)
    return mapped


def decode_property(pd: dict[str, Any], value: Any) -> Any:
    """Decode a property value received from MQTT (reverse mapping)."""
    json_type = pd.get("jsonType", "")
    decoded = json.loads(value) if json_type in ("array", "object") else value
    remapped = remap_property(pd, decoded)
    # Type-convert string values that were not remapped by a valueMap
    if isinstance(remapped, str):
        if json_type == "integer":
            return int(remapped)
        if json_type == "float":
            return float(remapped)
        if json_type == "boolean":
            return remapped.lower() == "true"
    return remapped


def _sanitise_topic_value(value: str) -> str:
    """Escape ``{`` and ``}`` in a value so it cannot be misinterpreted as a format
    specifier when the value is later substituted into a topic template via
    :func:`str.format`.  This prevents unexpected ``KeyError`` or value injection
    when the value originates from an untrusted source such as an MQTT message topic.
    """
    return value.replace("{", "{{").replace("}", "}}")


def substitute_topic(
    template: str,
    values: dict[str, str],
    *,
    topic_property_base: str = "",
    topic_base: str = "",
    expand_tilde: bool = True,
) -> str:
    """Substitute ``{placeholders}`` in an MQTT topic template.

    Values are sanitised before substitution so that any ``{`` / ``}`` characters
    inside a value cannot be interpreted as additional format specifiers (OWASP A03).
    """
    s = template
    if expand_tilde:
        s = re.sub(r"^~", topic_property_base, s)
    safe_values = {k: _sanitise_topic_value(v) for k, v in values.items()}
    all_values = {"baseTopic": _sanitise_topic_value(topic_base)} | safe_values
    return s.format(**all_values)


type BridgeConnectionCallback = Callable[[bool], Any]
type CommandHandler = Callable[[aiomqtt.Message], Any]


def _topic_matches(topic_filter: str, topic: str) -> bool:
    """Return ``True`` if *topic* matches the MQTT topic filter (``+`` and ``#``)."""
    filter_levels = topic_filter.split("/")
    topic_levels = topic.split("/")
    for index, level in enumerate(filter_levels):
        if level == "#":
            return True
        if index >= len(topic_levels) or level not in ("+", topic_levels[index]):
            return False
    return len(filter_levels) == len(topic_levels)


class MqttBridge:
    """Async MQTT bridge that publishes Wattpilot property changes.

    After :meth:`start`, a background task reads set commands from the broker.
    If the broker connection is lost and ``MqttConfig.auto_reconnect`` is set,
    the bridge reconnects with exponential backoff. :meth:`wait_closed` tells
    the caller when the bridge stops for good.
    """

    def __init__(
        self,
        wattpilot: Wattpilot,
        config: MqttConfig,
        api_def: ApiDefinition,
    ) -> None:
        self._wp = wattpilot
        self._config = config
        self._api_def = api_def
        # The client is None while the bridge is not connected to the broker.
        self._client: aiomqtt.Client | None = None
        self._unsubscribe_props: Any = None
        self._unsubscribe_msgs: Any = None
        self._listen_task: asyncio.Task[None] | None = None
        # Strong references keep fire-and-forget publish tasks alive until done
        self._publish_tasks: set[asyncio.Task[None]] = set()
        self._properties: list[str] = list(config.properties) if config.properties else []
        self._connection_callbacks: list[BridgeConnectionCallback] = []
        self._commands: list[tuple[str, CommandHandler]] = []
        self._closed = asyncio.Event()
        self._closed.set()
        self._lost_error: aiomqtt.MqttError | None = None
        # Escape the configured topic, so that regex characters in it (".", "+")
        # match only themselves. The property name is one topic level.
        placeholder = "WATTPILOTPROPNAME"
        set_topic = self._subst(config.topic_property_set, {"propName": placeholder})
        self._set_topic_re = re.compile(re.escape(set_topic).replace(placeholder, "([^/]+)", 1))

    @property
    def properties(self) -> list[str]:
        return self._properties

    @properties.setter
    def properties(self, value: list[str]) -> None:
        self._properties = value

    @property
    def connected(self) -> bool:
        """Return ``True`` while the bridge has a connection to the broker."""
        return self._client is not None

    @property
    def read_only(self) -> bool:
        """Return ``True`` if the bridge does not accept set commands."""
        return self._config.read_only

    def on_connection_change(self, callback: BridgeConnectionCallback) -> Callable[[], None]:
        """Register a callback for broker connection changes.

        The callback gets ``True`` when the bridge connects or reconnects, and
        ``False`` when it loses the connection. It can be sync or async.
        Exceptions in the callback are logged. Returns a function that removes
        the callback.
        """
        self._connection_callbacks.append(callback)

        def _unsubscribe() -> None:
            with contextlib.suppress(ValueError):
                self._connection_callbacks.remove(callback)

        return _unsubscribe

    def add_command(self, topic_filter: str, handler: CommandHandler) -> Callable[[], None]:
        """Register a handler for an own command topic.

        *topic_filter* is an MQTT topic filter (``+`` and ``#`` are allowed). The bridge
        subscribes to it on every broker connection, also after a reconnect and also in
        read-only mode. *handler* gets the :class:`aiomqtt.Message` and can be sync or
        async. A message that matches a filter is not handled as a property set command.
        An exception in a handler is logged and does not stop the bridge.

        Call this before :meth:`start`. Raises :class:`RuntimeError` while the bridge is
        connected, because the topic would not be subscribed. Returns a function that
        removes the handler.
        """
        if self.connected:
            raise RuntimeError("add_command() must be called before start()")
        entry = (topic_filter, handler)
        self._commands.append(entry)

        def _remove() -> None:
            with contextlib.suppress(ValueError):
                self._commands.remove(entry)

        return _remove

    async def start(self) -> None:
        """Connect to the MQTT broker and start publishing.

        Registers a Last Will so the broker publishes ``offline`` (retained) on
        ``topic_available`` if the connection is lost without a clean disconnect.

        Raises :class:`aiomqtt.MqttError` if the first connection fails.
        """
        self._lost_error = None
        await self._connect()

        # Determine which properties to publish
        if not self._properties:
            self._properties = list(self._wp.all_properties.keys())

        # Register property callback
        self._unsubscribe_props = self._wp.on_property_change(self._on_property_change)

        self._closed.clear()
        await self._notify_connection_change(True)

        # Read set commands and reconnect in the background
        self._listen_task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        """Disconnect from the MQTT broker."""
        if self._listen_task is not None:
            self._listen_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listen_task
            self._listen_task = None

        if self._unsubscribe_props is not None:
            self._unsubscribe_props()
            self._unsubscribe_props = None

        if self._client is not None:
            client, self._client = self._client, None
            available_topic = self._subst(self._config.topic_available, {})
            with contextlib.suppress(aiomqtt.MqttError):
                await client.publish(available_topic, payload="offline", qos=0, retain=True)
            await client.__aexit__(None, None, None)

        self._lost_error = None
        self._closed.set()

    async def wait_closed(self) -> None:
        """Wait until the bridge stops.

        Returns after :meth:`stop`. Raises the last :class:`aiomqtt.MqttError`
        if the bridge lost the broker connection and does not reconnect, because
        ``auto_reconnect`` is off or ``reconnect_max_attempts`` failed in a row.
        """
        await self._closed.wait()
        if self._lost_error is not None:
            raise self._lost_error

    async def publish_property(
        self,
        pd: dict[str, Any],
        value: Any,
        *,
        force: bool = False,
    ) -> None:
        """Publish a single property value to MQTT.

        Does nothing while the bridge is not connected to the broker.
        """
        if self._client is None:
            return

        prop_name = pd["key"]
        if not (force or not self._properties or prop_name in self._properties):
            return

        topic = self._subst(
            self._config.topic_property_state,
            {"propName": prop_name, "serialNumber": self._wp.serial},
        )
        encoded = encode_property(pd, value)
        await self._client.publish(topic, str(encoded), retain=True)

        # Publish child properties
        if "childProps" in pd:
            for cpd in pd["childProps"]:
                child_value = get_child_property_value(
                    self._api_def, self._wp.all_properties, cpd["key"]
                )
                await self.publish_property(cpd, child_value, force=True)

    def _on_property_change(self, name: str, value: Any) -> None:
        """Sync callback — schedules async publish."""
        if self._client is None:
            return
        pd = self._api_def.properties.get(name)
        if pd is None:
            return
        task = asyncio.create_task(self.publish_property(pd, value))
        self._publish_tasks.add(task)
        task.add_done_callback(self._on_publish_done)

    def _on_publish_done(self, task: asyncio.Task[None]) -> None:
        self._publish_tasks.discard(task)
        if not task.cancelled() and (exc := task.exception()) is not None:
            _LOGGER.error("MQTT publish failed: %s", exc)

    # ---- Internal: connection lifecycle ----

    async def _connect(self) -> None:
        """Open a new broker connection, publish ``online`` and subscribe.

        A new client is made for each connection: after an unexpected disconnect,
        an aiomqtt 2.x client does not wait for the next CONNACK.
        """
        available_topic = self._subst(self._config.topic_available, {})
        client = aiomqtt.Client(
            hostname=self._config.host,
            port=self._config.port,
            identifier=self._config.client_id,
            username=self._config.username,
            password=self._config.password,
            # Last Will: the broker publishes "offline" if this process dies without a
            # clean disconnect, so the retained "online" value cannot go stale.
            will=aiomqtt.Will(topic=available_topic, payload="offline", qos=0, retain=True),
        )
        await client.__aenter__()
        try:
            await client.publish(available_topic, payload="online", qos=0, retain=True)
            if not self._config.read_only:
                set_topic = self._subst(self._config.topic_property_set, {"propName": "+"})
                await client.subscribe(set_topic)
            extra = [*self._config.extra_subscriptions, *(f for f, _ in self._commands)]
            for topic in dict.fromkeys(extra):
                await client.subscribe(topic)
        except BaseException:
            # Also on cancellation (stop() during a reconnect): close the new client.
            with contextlib.suppress(Exception):
                await client.__aexit__(None, None, None)
            raise
        self._client = client

    async def _run(self) -> None:
        """Read set commands, and reconnect when the broker connection is lost."""
        try:
            while True:
                error = await self._listen()
                await self._handle_connection_loss(error)
                if not await self._reconnect(error):
                    return
        finally:
            self._closed.set()

    async def _listen(self) -> aiomqtt.MqttError:
        """Process set commands until the connection is lost; return the error."""
        client = self._client
        if client is None:  # pragma: no cover - _run only listens when connected
            return aiomqtt.MqttError("Not connected")
        try:
            async for message in client.messages:
                await self._on_mqtt_message(message)
        except aiomqtt.MqttError as exc:
            return exc
        return aiomqtt.MqttError("MQTT message stream ended")

    async def _handle_connection_loss(self, error: aiomqtt.MqttError) -> None:
        client, self._client = self._client, None
        _LOGGER.warning("Lost connection to MQTT broker: %s", error)
        if client is not None:
            # Releases the client; it returns at once after an unexpected disconnect.
            with contextlib.suppress(aiomqtt.MqttError):
                await client.__aexit__(None, None, None)
        await self._notify_connection_change(False)

    async def _reconnect(self, error: aiomqtt.MqttError) -> bool:
        """Reconnect with exponential backoff. Return ``False`` to give up."""
        if not self._config.auto_reconnect:
            self._lost_error = error
            _LOGGER.error("MQTT broker connection lost and auto_reconnect is off")
            return False

        delay = self._config.reconnect_delay_min
        attempts = 0
        while True:
            max_attempts = self._config.reconnect_max_attempts
            if max_attempts is not None and attempts >= max_attempts:
                self._lost_error = error
                _LOGGER.error(
                    "Giving up on the MQTT broker after %d reconnect attempts: %s",
                    attempts,
                    error,
                )
                return False
            _LOGGER.info("Reconnecting to MQTT broker in %.1fs...", delay)
            await asyncio.sleep(delay)
            attempts += 1
            try:
                await self._connect()
            except aiomqtt.MqttError as exc:
                error = exc
                _LOGGER.warning("MQTT reconnect attempt %d failed: %s", attempts, exc)
                delay = min(delay * 2, self._config.reconnect_delay_max)
                continue
            _LOGGER.info("Reconnected to MQTT broker")
            await self._republish_properties()
            await self._notify_connection_change(True)
            return True

    async def _republish_properties(self) -> None:
        """Publish the current values again after a reconnect.

        A broker that restarts without persistence loses the retained values.
        """
        all_props = self._wp.all_properties
        for name in self._properties:
            pd = self._api_def.properties.get(name)
            if pd is not None and name in all_props:
                try:
                    await self.publish_property(pd, all_props[name])
                except aiomqtt.MqttError as exc:
                    _LOGGER.warning("Republish of '%s' failed: %s", name, exc)
                    return

    async def _notify_connection_change(self, connected: bool) -> None:
        for callback in list(self._connection_callbacks):
            try:
                result = callback(connected)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                _LOGGER.exception("MQTT connection callback failed")

    async def _on_mqtt_message(self, message: aiomqtt.Message) -> None:
        """Handle an incoming MQTT message (own command or property set command)."""
        topic = str(message.topic)
        handlers = [(f, h) for f, h in self._commands if _topic_matches(f, topic)]
        if handlers:
            await self._run_commands(handlers, message)
            return
        if self._config.read_only:
            return
        match = self._set_topic_re.fullmatch(str(message.topic))
        if not match:
            return

        name = match.group(1)
        pd = self._api_def.properties.get(name)
        if pd is None:
            _LOGGER.warning("Unknown property '%s' in MQTT set command", name)
            return
        if pd.get("rw", "R") == "R":
            _LOGGER.warning("Property '%s' is not writable", name)
            return

        raw_payload = message.payload
        try:
            payload_str = (
                raw_payload.decode("utf-8") if isinstance(raw_payload, bytes) else str(raw_payload)
            )
            value = decode_property(pd, payload_str)
        except (ValueError, TypeError) as exc:
            # A malformed payload must not stop processing further MQTT commands.
            _LOGGER.error("Invalid MQTT set payload for '%s': %r (%s)", name, raw_payload, exc)
            return
        _LOGGER.info("MQTT set command: %s = %s", name, value)
        try:
            await self._wp.set_property(name, value)
        except WattpilotError as exc:
            # One rejected write must not stop processing further MQTT commands.
            _LOGGER.error("MQTT set command for '%s' failed: %s", name, exc)

    async def _run_commands(
        self, handlers: list[tuple[str, CommandHandler]], message: aiomqtt.Message
    ) -> None:
        for topic_filter, handler in handlers:
            try:
                result = handler(message)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                # One failing handler must not stop processing further MQTT commands.
                _LOGGER.error("MQTT command handler for '%s' failed: %s", topic_filter, exc)

    def _subst(self, template: str, extra: dict[str, str]) -> str:
        return substitute_topic(
            template,
            extra,
            topic_property_base=self._config.topic_property_base,
            topic_base=self._config.topic_base,
        )
